#!/usr/bin/env python3
"""One personal recruiter invite per member, stored in personal_invites.json.

Bot-created invites report the bot as inviter; invite_rewards.py looks up
by_code so uses are credited to the mapped human member instead.

Discord's max_age only allows 0 (never) or up to 7 days, so 14-day expiry
is enforced here via created_at timestamps and prune_expired().
"""
import fcntl
import json
import os
from datetime import datetime, timedelta, timezone

import dapi

# Match the public invite 9uhbTshACX, which points at #welcome-center
INVITE_CHANNEL = "1479803361657098280"
PATH = "/data/discord/personal_invites.json"
LOCK = "/data/discord/personal_invites.json.lock"
PAUSE_PATH = "/data/discord/invite_rewards_pause.json"
MAX_AGE_DAYS = 14


def rewards_paused(path=None):
    """True when invite rewards are paused (e.g. during Top.gg review)."""
    path = path or PAUSE_PATH
    try:
        with open(path) as f:
            data = json.load(f)
        return bool(isinstance(data, dict) and data.get("paused"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return False

DM_TEXT = (
    "🔗 **Your personal invite link:** {url}\n"
    "Share this link within 14 days with **2 friends** who stay in the server to automatically unlock 🤝 Recruiter!"
)


def _now():
    return datetime.now(timezone.utc)


def _now_iso(now=None):
    return (now or _now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(ts):
    if not ts:
        return None
    s = str(ts).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_expired(ts, max_age_days=MAX_AGE_DAYS, now=None):
    """True if created_at is at least max_age_days old."""
    created = _parse_ts(ts)
    if created is None:
        return False
    now = now or _now()
    return (now - created) >= timedelta(days=max_age_days)


def _empty():
    return {"by_user": {}, "by_code": {}, "created_at": {}}


def _normalize(data):
    if not isinstance(data, dict):
        return _empty()
    by_user = {str(k): str(v) for k, v in (data.get("by_user") or {}).items() if k and v}
    by_code = {str(k): str(v) for k, v in (data.get("by_code") or {}).items() if k and v}
    created_at = {str(k): str(v) for k, v in (data.get("created_at") or {}).items() if k and v}
    return {"by_user": by_user, "by_code": by_code, "created_at": created_at}


def _backfill_created_at(data, now=None):
    """Record created_at as now for any known code that lacks a timestamp."""
    iso = _now_iso(now)
    changed = False
    for code in data.get("by_code") or {}:
        if not data["created_at"].get(code):
            data["created_at"][code] = iso
            changed = True
    return changed


def _drop_code(data, code):
    uid = data["by_code"].pop(code, None)
    if uid and data["by_user"].get(uid) == code:
        del data["by_user"][uid]
    data["created_at"].pop(code, None)


def _load_unlocked():
    try:
        with open(PATH) as f:
            return _normalize(json.load(f))
    except FileNotFoundError:
        return _empty()
    except Exception:
        return _empty()


def _save_unlocked(data):
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(_normalize(data), f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PATH)


def _lock():
    return open(LOCK, "a")


def load():
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_SH)
        return _load_unlocked()


def by_code():
    return load().get("by_code") or {}


def invite_url(code):
    return f"https://discord.gg/{code}"


def _invite_exists(code):
    try:
        dapi.req("GET", f"/invites/{code}")
        return True
    except dapi.HTTPErr as e:
        if e.code in (404, 410) or "10006" in str(e):
            return False
        raise


def _create_invite(user_id):
    inv = dapi.req(
        "POST",
        f"/channels/{INVITE_CHANNEL}/invites",
        {"max_age": 0, "max_uses": 0, "unique": True, "temporary": False},
        reason=f"Personal recruiter invite for user {user_id}",
    )
    code = str((inv or {}).get("code") or "")
    if not code:
        raise RuntimeError("Discord created an invite without a code")
    return code


def _delete_discord_invite(code):
    try:
        dapi.req("DELETE", f"/invites/{code}")
        return True
    except dapi.HTTPErr as e:
        if e.code in (404, 410) or "10006" in str(e):
            return True
        print(f"personal invite delete failed code={code} HTTP {e.code}", flush=True)
        return False
    except Exception as e:
        print(f"personal invite delete failed code={code} {type(e).__name__}: {e}", flush=True)
        return False


def get_or_create_personal_invite(user_id, force=False):
    """Return https://discord.gg/<code>, creating and saving a new invite if needed.

    If force=True, always create a brand-new 14-day invite, delete the user's
    previous personal invite on Discord if one existed, and store a fresh
    created_at timestamp.
    """
    if force:
        return regenerate_personal_invite(user_id)
    user_id = str(user_id)
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = _load_unlocked()
        changed = _backfill_created_at(data)
        code = data["by_user"].get(user_id)
        if code and is_expired(data["created_at"].get(code)):
            code = None
        if changed:
            _save_unlocked(data)
    if code:
        try:
            if _invite_exists(code):
                return invite_url(code)
        except Exception:
            # Network/rate-limit during verify: keep the known mapping.
            return invite_url(code)
    new_code = _create_invite(user_id)
    now_iso = _now_iso()
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = _load_unlocked()
        existing = data["by_user"].get(user_id)
        if existing and existing != new_code and existing != (code or None):
            if not is_expired(data["created_at"].get(existing)):
                # Another writer already stored a different live code; keep it.
                return invite_url(existing)
        if code and data["by_code"].get(code) == user_id:
            _drop_code(data, code)
        if existing and existing != new_code:
            _drop_code(data, existing)
        data["by_user"][user_id] = new_code
        data["by_code"][new_code] = user_id
        data["created_at"][new_code] = now_iso
        _save_unlocked(data)
    return invite_url(new_code)


def prune_expired(max_age_days=MAX_AGE_DAYS):
    """Delete personal invites older than max_age_days from Discord and state.

    Returns the number of codes removed. 404/already-gone deletes still count
    as cleaned up. A failed delete leaves the mapping in place for a later retry.
    Missing created_at values are recorded as now and are not expired.
    """
    now = _now()
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = _load_unlocked()
        if _backfill_created_at(data, now):
            _save_unlocked(data)
        expired = [
            (code, data["by_code"][code])
            for code, ts in (data.get("created_at") or {}).items()
            if code in data["by_code"] and is_expired(ts, max_age_days, now)
        ]
    pruned = 0
    for code, uid in expired:
        if not _delete_discord_invite(code):
            continue
        removed = False
        with _lock() as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            data = _load_unlocked()
            if code in data["by_code"] or code in data["created_at"]:
                _drop_code(data, code)
                _save_unlocked(data)
                removed = True
        if removed and uid:
            send_expired_invite_dm(uid)
        pruned += 1
    return pruned


EXPIRED_DM_TEXT = (
    "⏳ Your personal recruiter invite link for **Ghost Squad 👻** has expired after 14 days.\n"
    "You can DM the Owner if you'd like another one!"
)


def send_expired_invite_dm(user_id):
    """DM a member when their 14-day personal recruiter invite link expires."""
    user_id = str(user_id)
    if rewards_paused():
        print(f"expired invite DM skipped (paused for Top.gg review) user={user_id}", flush=True)
        return False
    try:
        ch = dapi.req("POST", "/users/@me/channels", {"recipient_id": user_id})
        chan_id = str((ch or {}).get("id") or "")
        if not chan_id:
            return False
        dapi.req(
            "POST",
            f"/channels/{chan_id}/messages",
            {"content": EXPIRED_DM_TEXT, "allowed_mentions": {"parse": []}},
        )
        return True
    except Exception as e:
        if _dm_blocked(e):
            print(f"expired invite DM skipped (DMs closed) user={user_id}", flush=True)
        else:
            print(f"expired invite DM failed user={user_id} {type(e).__name__}: {e}", flush=True)
        return False


def _dm_blocked(err):
    if isinstance(err, dapi.HTTPErr) and err.code in (403, 50007):
        return True
    text = str(err)
    return "50007" in text or "Cannot send messages to this user" in text


def regenerate_personal_invite(user_id):
    """Always create a brand-new 14-day personal invite, replacing any previous one."""
    user_id = str(user_id)
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = _load_unlocked()
        changed = _backfill_created_at(data)
        prev_code = data["by_user"].get(user_id)
        if changed:
            _save_unlocked(data)
    new_code = _create_invite(user_id)
    now_iso = _now_iso()
    old_codes = set()
    if prev_code:
        old_codes.add(prev_code)
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = _load_unlocked()
        existing = data["by_user"].get(user_id)
        if existing:
            old_codes.add(existing)
        for old in list(old_codes):
            if old != new_code:
                _drop_code(data, old)
        data["by_user"][user_id] = new_code
        data["by_code"][new_code] = user_id
        data["created_at"][new_code] = now_iso
        _save_unlocked(data)
    for old in old_codes:
        if old and old != new_code:
            _delete_discord_invite(old)
    return invite_url(new_code)


def _deliver_personal_invite_dm(user_id, url):
    """Send the personal-invite DM. Returns True only if the message was posted."""
    if rewards_paused():
        print(f"personal invite DM skipped (paused for Top.gg review) user={user_id}", flush=True)
        return False
    try:
        ch = dapi.req("POST", "/users/@me/channels", {"recipient_id": user_id})
        chan_id = str((ch or {}).get("id") or "")
        if not chan_id:
            print(f"personal invite DM skipped (no channel) user={user_id}", flush=True)
            return False
        dapi.req(
            "POST",
            f"/channels/{chan_id}/messages",
            {"content": DM_TEXT.format(url=url), "allowed_mentions": {"parse": []}},
        )
        return True
    except Exception as e:
        if _dm_blocked(e):
            print(f"personal invite DM skipped (DMs closed) user={user_id}", flush=True)
        else:
            print(f"personal invite DM failed user={user_id} {type(e).__name__}: {e}", flush=True)
        return False


def issue_personal_invite(user_id, force=True, dm=True):
    """Create or reuse a personal invite and optionally DM it.

    Returns (url, dm_sent). url is None if invite creation failed.
    dm_sent is True only when a DM was actually delivered.
    """
    user_id = str(user_id)
    if rewards_paused():
        print(f"personal invite skipped (paused for Top.gg review) user={user_id}", flush=True)
        return None, False
    try:
        url = get_or_create_personal_invite(user_id, force=force)
    except Exception as e:
        print(f"personal invite create failed user={user_id} {type(e).__name__}: {e}", flush=True)
        return None, False
    if not dm:
        return url, False
    return url, _deliver_personal_invite_dm(user_id, url)


def send_personal_invite_dm(user_id):
    """Create/get the member's personal invite and DM it.

    The invite is still saved if the member has DMs closed (403 / 50007).
    Returns the invite URL, or None if invite creation itself failed.
    """
    url, _dm_sent = issue_personal_invite(user_id, force=False, dm=True)
    return url
