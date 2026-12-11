"""Grok Enforcer spam, mention, link, and invite filters for Ghost Squad.

Discord AutoMod is off. Enforcer deletes the message and feeds the hit into
the spam_strikes flow (warn on the first strike, then a timeout that grows
by an hour each time, HQ log, member record).

Exempt: the Owner (🧪 test DM only), the 👑 Owner role, Admins, Moderators,
and bots. Helper is not exempt.

Anti-links exempt channels and Admin/Mod roles come from the disabled
"Assistance • Anti Links" rule in automod_backup_20261205.json. YouTube and
TikTok links from the Owner are allowed. Discord invites are blocked
everywhere except #📢│self-promo (existing self_promo.py rules stay). Invites
to Ghost Squad (discord.gg/rVfzrECPM7 and the server's own invite codes)
are allowed everywhere.

Never prints tokens.
"""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

D = "/data/discord"
G = "1465029066401779815"
HQ = "1577836105427066923"
API = "https://discord.com/api/v10"

OWNER_USER = "1516119617980989466"
OWNER_ROLE = "1577842508099100813"   # 👑 Owner
ADMIN_ROLE = "1477990595736899634"
MOD_ROLE = "1572407906169782353"     # 🛡️ Moderator
ALERTS = "1577838639394721892"       # #🚨│automod-alerts
SELF_PROMO_FALLBACK = "1578669451190997082"

# From the disabled Assistance • Anti Links / Anti Invites rules.
LINK_EXEMPT_ROLES = frozenset({ADMIN_ROLE, MOD_ROLE})
LINK_EXEMPT_CHANNELS = frozenset({
    "1477983522424885249",  # ⭐│level-up
    "1577838639394721892",  # 🚨│automod-alerts
    "1561914548347215942",  # 🔗│links
    "1515933463763746888",  # pending (applications)
    "1479803361657098280",  # 🎉│welcome-center
    "1515933060569370734",  # accepted (applications)
    "1515933809302962197",  # denied (applications)
    "1561918863074132118",  # 📅│stream-schedule
})

# Permanent + previously public Ghost Squad invites (compared case-insensitively).
SQUAD_INVITE_CODES = frozenset({"rvfzrecpm7", "9uhbtshacx"})

# Discord AutoMod spam / mention defaults we are replacing.
FLOOD_COUNT = 5
FLOOD_WINDOW = 5.0
DUP_COUNT = 3
DUP_WINDOW = 15.0
MENTION_LIMIT = 20          # more than this unique mentions is a hit
RATE_COOLDOWN = 10.0        # after a flood/dup strike, delete extras without stacking strikes

# Old Anti Links regex.
LINK_RE = re.compile(r"(?i)(?:https?://|www\.)\S{2,}")
MENTION_RE = re.compile(r"<@!?(\d+)>|<@&(\d+)>")
EVERYONE_RE = re.compile(r"@(?:everyone|here)\b")
# Trailing punctuation often sticks to a regex URL match.
_URL_TRIM = ".,;:!?)]}>\"'"

STATE = f"{D}/strikes.json"
SOURCE = "spam_filter"
BY = "Grok Enforcer"

_hist_lock = threading.Lock()
_history = {}          # uid -> list[{ts, mid, text}]
_cooldown = {}         # uid -> monotonic/ts until
_own_codes = set(SQUAD_INVITE_CODES)
_foreign_codes = set()
_seen = {}
_chan_names = {}


def reset():
    """Clear in-memory history, cooldowns, caches. For tests. Does not touch strikes.json."""
    with _hist_lock:
        _history.clear()
        _cooldown.clear()
    _foreign_codes.clear()
    _own_codes.clear()
    _own_codes.update(SQUAD_INVITE_CODES)
    _seen.clear()
    _chan_names.clear()


def _token(kind="mod"):
    from bot_env import ensure_discord_tokens
    ensure_discord_tokens()
    if kind == "main":
        return os.environ.get("DISCORD_BOT_TOKEN") or ""
    return os.environ.get("DISCORD_MOD_BOT_TOKEN") or os.environ.get("DISCORD_BOT_TOKEN") or ""


def _api(method, path, body=None, *, kind="mod", reason=None, timeout=15):
    token = _token(kind)
    if not token:
        return 0, {"error": "no token"}
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": "Bot " + token,
        "Content-Type": "application/json",
        "User-Agent": "GhostBot (local, 1.0)",
    }
    if reason:
        headers["X-Audit-Log-Reason"] = reason[:512]
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read() or b""
        try:
            payload = json.loads(raw) if raw else {"status": e.code}
        except Exception:
            payload = {"status": e.code}
        return e.code, payload
    except Exception as e:
        return 0, {"error": type(e).__name__}


def channel_name(channel_id, api=_api):
    cid = str(channel_id or "")
    if not cid:
        return ""
    if cid in _chan_names:
        return _chan_names[cid]
    code, data = api("GET", f"/channels/{cid}", kind="mod")
    name = ""
    if code == 200 and isinstance(data, dict):
        name = data.get("name") or ""
    _chan_names[cid] = name
    return name


def self_promo_channel_id():
    try:
        import self_promo
        cid = self_promo.channel_id()
        if cid:
            return str(cid)
    except Exception:
        pass
    return SELF_PROMO_FALLBACK


def is_self_promo_channel(channel_id):
    cid = str(channel_id or "")
    if not cid:
        return False
    if cid == self_promo_channel_id():
        return True
    try:
        import self_promo
        return bool(self_promo.is_self_promo_channel(cid))
    except Exception:
        return False


def is_bot_or_webhook(msg):
    author = (msg or {}).get("author") or {}
    return bool(author.get("bot") or (msg or {}).get("webhook_id"))


def member_roles(msg):
    return {str(r) for r in (((msg or {}).get("member") or {}).get("roles") or [])}


def is_staff_exempt(msg):
    """Admin, Mod, or 👑 Owner role (not the Owner user — he still gets a test DM)."""
    if is_bot_or_webhook(msg):
        return True
    roles = member_roles(msg)
    return bool(roles & {ADMIN_ROLE, MOD_ROLE, OWNER_ROLE})


def _dedupe_key(msg):
    mid = str((msg or {}).get("id") or "")
    if mid:
        return "m:" + mid
    author = (msg or {}).get("author") or {}
    return "x:" + "|".join((
        str(author.get("id") or ""),
        str((msg or {}).get("channel_id") or ""),
        str((msg or {}).get("content") or "")[:80],
    ))


def already_seen(msg, now=None, ttl=120):
    key = _dedupe_key(msg)
    now = time.monotonic() if now is None else now
    stale = [k for k, t in _seen.items() if now - t > ttl]
    for k in stale:
        _seen.pop(k, None)
    if key in _seen:
        return True
    _seen[key] = now
    return False


def normalize_text(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _trim_url(raw):
    return (raw or "").rstrip(_URL_TRIM)


def extract_urls(text):
    urls = []
    for m in LINK_RE.finditer(text or ""):
        u = _trim_url(m.group(0))
        if u:
            urls.append(u)
    return urls


def url_host(url):
    raw = _trim_url(url or "")
    if not raw:
        return ""
    if raw.lower().startswith("www."):
        raw = "http://" + raw
    try:
        return (urllib.parse.urlparse(raw).hostname or "").lower().lstrip(".")
    except Exception:
        return ""


def is_youtube_or_tiktok(url):
    host = url_host(url)
    if not host:
        return False
    return (
        host == "youtu.be"
        or host == "tiktok.com"
        or host.endswith(".youtube.com")
        or host == "youtube.com"
        or host.endswith(".tiktok.com")
    )


def extract_invite_codes(text):
    try:
        import self_promo
        return list(self_promo.extract_invite_codes(text or ""))
    except Exception:
        # Same shape as self_promo.INVITE_RE, used only if that import fails.
        rx = re.compile(
            r"(?i)(?:https?://)?(?:(?:www|ptb|canary)\.)?"
            r"(?:discord(?:app)?\.com/invite|discord\.gg)/([a-zA-Z0-9-]+)"
        )
        codes, seen = [], set()
        for m in rx.finditer(text or ""):
            code = m.group(1)
            key = code.lower()
            if key in seen:
                continue
            seen.add(key)
            codes.append(code)
        return codes


def remember_squad_code(code):
    if code:
        _own_codes.add(str(code).lower())


def is_squad_invite(code, api=None):
    """True if this invite belongs to Ghost Squad. Caches results. Never prints tokens."""
    key = str(code or "").lower()
    if not key:
        return False
    if key in _own_codes:
        return True
    if key in _foreign_codes:
        return False
    api = api or _api
    code_n, data = api("GET", f"/invites/{code}", kind="main")
    gid = ""
    if code_n == 200 and isinstance(data, dict):
        guild = data.get("guild") or {}
        gid = str(guild.get("id") or "")
    if gid == G:
        remember_squad_code(key)
        return True
    if code_n in (200, 404):
        _foreign_codes.add(key)
    return False


def refresh_own_invites(api=None):
    """Load current Ghost Squad invite codes (MANAGE_GUILD). Safe to fail."""
    api = api or _api
    status, data = api("GET", f"/guilds/{G}/invites", kind="main")
    if status != 200 or not isinstance(data, list):
        return list(_own_codes)
    for inv in data:
        if isinstance(inv, dict) and inv.get("code"):
            remember_squad_code(inv["code"])
    return list(_own_codes)


def unique_mention_count(msg, content=None):
    """Unique user + role mentions, plus @everyone/@here. Matches AutoMod mention_total_limit."""
    users = {str(u.get("id") or u) for u in ((msg or {}).get("mentions") or []) if u}
    users.discard("")
    roles = {str(r) for r in ((msg or {}).get("mention_roles") or []) if r}
    roles.discard("")
    text = content if content is not None else ((msg or {}).get("content") or "")
    for m in MENTION_RE.finditer(text or ""):
        if m.group(1):
            users.add(m.group(1))
        if m.group(2):
            roles.add(m.group(2))
    extra = 0
    if (msg or {}).get("mention_everyone") or EVERYONE_RE.search(text or ""):
        extra = 1
    return len(users) + len(roles) + extra


def _note(uid, mid, text, now):
    with _hist_lock:
        bucket = _history.setdefault(str(uid), [])
        bucket.append({"ts": float(now), "mid": str(mid or ""), "text": normalize_text(text)})
        cutoff = float(now) - max(FLOOD_WINDOW, DUP_WINDOW) - 1
        _history[str(uid)] = [e for e in bucket if e["ts"] >= cutoff]


def _rate_hit(uid, now):
    """Return 'duplicate' or 'flood' if the just-recorded history trips a rate rule."""
    with _hist_lock:
        bucket = list(_history.get(str(uid) or "") or [])
    now = float(now)
    dups = {}
    for e in bucket:
        if now - e["ts"] <= DUP_WINDOW and e["text"]:
            dups[e["text"]] = dups.get(e["text"], 0) + 1
    if any(n >= DUP_COUNT for n in dups.values()):
        return "duplicate"
    recent = [e for e in bucket if now - e["ts"] <= FLOOD_WINDOW]
    if len(recent) >= FLOOD_COUNT:
        return "flood"
    return None


def _clear_history(uid):
    with _hist_lock:
        _history.pop(str(uid), None)


def _set_cooldown(uid, now, seconds=RATE_COOLDOWN):
    with _hist_lock:
        _cooldown[str(uid)] = float(now) + float(seconds)


def _on_cooldown(uid, now):
    with _hist_lock:
        until = _cooldown.get(str(uid) or "") or 0
    return float(now) < float(until)


def detect(msg, *, content=None, now=None, api=None, uid=None, channel_id=None):
    """Return a hit dict {kind, reason, detail} or None. Records rate history for non-empty msgs.

    kind is one of: mention, invite, link, duplicate, flood.
    """
    now = time.time() if now is None else float(now)
    uid = str(uid or ((msg or {}).get("author") or {}).get("id") or "")
    cid = str(channel_id or (msg or {}).get("channel_id") or "")
    text = content if content is not None else ((msg or {}).get("content") or "")
    mid = str((msg or {}).get("id") or "")
    in_promo = is_self_promo_channel(cid)

    mentions = unique_mention_count(msg, content=text)
    if mentions > MENTION_LIMIT:
        return {"kind": "mention", "reason": "mention spam",
                "detail": f"{mentions} unique mentions"}

    if not in_promo:
        codes = extract_invite_codes(text)
        foreign = [c for c in codes if not is_squad_invite(c, api=api)]
        if foreign:
            return {"kind": "invite", "reason": "a Discord invite to another server",
                    "detail": foreign[0]}

        if cid not in LINK_EXEMPT_CHANNELS:
            urls = extract_urls(text)
            # Invites are handled above; don't also treat them as "outside links".
            outside = []
            for u in urls:
                if extract_invite_codes(u):
                    continue
                outside.append(u)
            if outside:
                only_yt = all(is_youtube_or_tiktok(u) for u in outside)
                if not (only_yt and uid == OWNER_USER):
                    return {"kind": "link", "reason": "an outside link",
                            "detail": outside[0]}

    _note(uid, mid, text, now)
    if _on_cooldown(uid, now):
        return {"kind": "flood", "reason": "message flooding", "detail": "cooldown",
                "cooldown": True}
    rate = _rate_hit(uid, now)
    if rate == "duplicate":
        return {"kind": "duplicate", "reason": "repeated duplicate messages",
                "detail": (normalize_text(text) or "duplicate")[:80]}
    if rate == "flood":
        return {"kind": "flood", "reason": "message flooding",
                "detail": f"{FLOOD_COUNT} messages in {int(FLOOD_WINDOW)}s"}
    return None


def _load_state():
    try:
        d = json.load(open(STATE))
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {"last": None, "strikes": {}, "events": []}
    except Exception:
        return {"last": None, "strikes": {}, "events": []}


def _save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def next_strike_number(uid, state=None, summary=None):
    """Next strike count, carrying over record strikes and prior severe actions."""
    uid = str(uid)
    st = state if state is not None else _load_state()
    prev = (st.get("strikes") or {}).get(uid, 0)
    prev_n = (prev["n"] if isinstance(prev, dict) else prev) or 0
    try:
        if summary is None:
            import member_records as MR
            summary = MR.summary(uid)
        if summary:
            prev_n = max(int(prev_n), int((summary.get("counts") or {}).get("strike") or 0))
            if prev_n == 0 and summary.get("severe"):
                prev_n = 1
    except Exception:
        pass
    return int(prev_n) + 1


def warn_text(uid, kind):
    uid = str(uid)
    if kind == "mention":
        body = "too many mentions"
    elif kind == "link":
        body = "no outside links in this channel"
    elif kind == "invite":
        body = "only Ghost Squad invites are allowed here"
    else:
        body = "no spamming"
    return (f"⚠️ <@{uid}>, this is your warning: {body}. "
            "Next time is a 1-hour timeout, and it goes up an hour each time after that.")


def timeout_alert_text(uid, hours, n):
    return f"⏱️ <@{uid}> got a {hours}-hour timeout for spamming again (strike {n})."


def timeout_hq_text(uid, hours, n, kind=None):
    label = {
        "mention": "the mention-spam filter",
        "link": "the link filter",
        "invite": "the invite filter",
        "duplicate": "the spam filter",
        "flood": "the spam filter",
    }.get(kind or "", "the spam filter")
    return f"⏱️ **Timeout** — <@{uid}> got a {hours}-hour timeout from {label} (strike {n})."


def apply_strike(uid, channel_id, kind, *, api=None, now=None, record=None,
                 log_ban=None, state=None, summary=None, warn_channel=True):
    """Warn or timeout through the existing strike ladder. Returns a result dict."""
    api = api or _api
    uid = str(uid)
    cid = str(channel_id or "")
    now = time.time() if now is None else float(now)
    n = next_strike_number(uid, state=state, summary=summary)
    out = {"n": n, "action": "warn", "hours": 0, "warned": False, "timed_out": False}

    def rec(kind_, reason, **extra):
        if record:
            return record(uid, kind_, reason, **extra)
        try:
            import member_records as MR
            return MR.add(uid, kind_, reason, BY, source="bot", **extra)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "member record write failed", type(e).__name__, flush=True)
            return None

    if n == 1:
        if warn_channel and cid:
            api("POST", f"/channels/{cid}/messages",
                {"content": warn_text(uid, kind), "allowed_mentions": {"users": [uid]}},
                kind="mod")
        rec("strike", f"spam filter strike {n} ({kind})")
        out["warned"] = True
        ev_action = "warn"
    else:
        hours = n - 1
        until = (datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
                 + datetime.timedelta(hours=hours)).isoformat()
        reason = f"Spam filter strike {n}"
        code, _body = api("PATCH", f"/guilds/{G}/members/{uid}",
                          {"communication_disabled_until": until},
                          kind="mod", reason=reason)
        if code not in (200, 201, 204):
            code, _body = api("PATCH", f"/guilds/{G}/members/{uid}",
                              {"communication_disabled_until": until},
                              kind="main", reason=reason)
        if code in (200, 201, 204):
            out["timed_out"] = True
            out["action"] = "timeout"
            out["hours"] = hours
            ev_action = "timeout"
            rec("strike", f"spam filter strike {n} ({kind})")
            rec("timeout", f"spam filter strike {n} ({kind})", duration=f"{hours}h")
            api("POST", f"/channels/{ALERTS}/messages",
                {"content": timeout_alert_text(uid, hours, n), "allowed_mentions": {"parse": []}},
                kind="mod")
            hq = timeout_hq_text(uid, hours, n, kind)
            out["hq"] = hq
            if log_ban:
                log_ban(hq)
            else:
                try:
                    import admin_log
                    admin_log.log_ban_bg(hq, admin_log.ORANGE)
                except Exception:
                    pass
        else:
            rec("strike", f"spam filter strike {n} ({kind})")
            out["warned"] = True
            ev_action = "warn"

    # Persist strikes.json (shared with the legacy poll script).
    if state is None:
        lockf = open(STATE + ".lock", "a+")
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX)
            st = _load_state()
            st.setdefault("strikes", {})
            st.setdefault("events", [])
            st["strikes"][uid] = n
            st["events"].append({
                "user": uid, "strike": n, "at": datetime.datetime.fromtimestamp(
                    now, datetime.timezone.utc).isoformat(),
                "action": ev_action, "kind": kind,
                **({"hours": out["hours"]} if out["hours"] else {}),
            })
            _save_state(st)
        finally:
            try:
                fcntl.flock(lockf, fcntl.LOCK_UN)
            finally:
                lockf.close()
    else:
        state.setdefault("strikes", {})
        state.setdefault("events", [])
        state["strikes"][uid] = n
        state["events"].append({
            "user": uid, "strike": n, "at": "t", "action": ev_action, "kind": kind,
            **({"hours": out["hours"]} if out["hours"] else {}),
        })
    return out


def _delete_message(msg, api):
    mid, cid = str((msg or {}).get("id") or ""), str((msg or {}).get("channel_id") or "")
    if not mid or not cid:
        return False
    code, _body = api("DELETE", f"/channels/{cid}/messages/{mid}", kind="mod")
    if code not in (200, 201, 204, 404):
        code, _body = api("DELETE", f"/channels/{cid}/messages/{mid}", kind="main")
    return code in (200, 201, 204, 404)


def on_squad_message(msg, *, api=None, now=None, record=None, log_ban=None,
                     lookup_channel=None, dm=None, state=None, summary=None,
                     content=None):
    """Entry point from mod_gateway.py. Never raises."""
    out = {
        "handled": False, "skipped": None, "owner_test": False, "deleted": False,
        "warned": False, "timed_out": False, "kind": None, "uid": None, "dm": None,
        "n": 0,
    }
    try:
        if not msg:
            out["skipped"] = "empty"
            return out
        author = msg.get("author") or {}
        uid = str(author.get("id") or "")
        out["uid"] = uid
        gid = str(msg.get("guild_id") or "")
        # Owner is also watched in Ghost HQ (log-only). Everyone else stays Ghost Squad only.
        if uid != OWNER_USER and gid != G:
            out["skipped"] = "not squad"
            return out
        if uid == OWNER_USER and gid not in (G, HQ):
            out["skipped"] = "not squad"
            return out
        typ = msg.get("type")
        if typ not in (None, 0, 19):
            out["skipped"] = "system"
            return out
        if is_bot_or_webhook(msg):
            out["skipped"] = "bot"
            return out
        if not uid:
            out["skipped"] = "no user"
            return out
        if is_staff_exempt(msg) and uid != OWNER_USER:
            out["skipped"] = "exempt"
            return out
        if already_seen(msg):
            out["skipped"] = "duplicate"
            return out
        prod_default = api is None and dm is None and record is None   # real gateway call (tests inject these)
        api = api or _api
        if content is None:
            try:
                import automod_language as AL
                content = AL.message_content(msg, api=api)
            except Exception:
                content = msg.get("content") or ""
        hit = detect(msg, content=content, now=now, api=api, uid=uid,
                     channel_id=msg.get("channel_id"))
        if not hit:
            out["skipped"] = "clean"
            return out
        out["kind"] = hit["kind"]
        out["reason"] = hit["reason"]
        out["detail"] = hit.get("detail")
        cid = str(msg.get("channel_id") or "")
        ch_name = ""
        if lookup_channel:
            ch_name = lookup_channel(cid) or ""
        elif cid:
            ch_name = channel_name(cid, api=api)

        if prod_default:   # 🗂️ archive the caught message into the member's HQ case thread (the Owner's is log-only)
            try:
                import case_purge
                case_purge.log_filter_hit(dict(msg, content=content or msg.get("content") or ""),
                                          f"spam filter ({hit['kind']}: {str(hit.get('reason') or '')[:80]})",
                                          source="Grok Enforcer spam filter", channel_name=ch_name or None,
                                          deleted=(uid != OWNER_USER))
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "case archive error", type(e).__name__, flush=True)
        if uid == OWNER_USER:
            # Owner: never delete, warn, record, or time out.
            word = str(hit.get("detail") or hit["reason"])[:80]
            try:
                import automod_language as AL
                sent = AL.send_owner_test_dm(ch_name, word, hit["reason"],
                                             api=api, dm=dm, now=now)
                out["dm"] = sent.get("text")
                out["dm_ok"] = sent.get("ok")
                out["scheduled"] = sent.get("scheduled")
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "owner spam test dm error", type(e).__name__, flush=True)
            out["handled"] = True
            out["owner_test"] = True
            return out

        deleted = _delete_message(msg, api)
        out["deleted"] = deleted
        if hit.get("cooldown"):
            # Same flood burst: delete only, no stacked strike.
            out["handled"] = True
            out["skipped"] = "cooldown"
            return out
        strike = apply_strike(uid, cid, hit["kind"], api=api, now=now, record=record,
                              log_ban=log_ban, state=state, summary=summary)
        out["handled"] = True
        out["n"] = strike.get("n") or 0
        out["warned"] = bool(strike.get("warned"))
        out["timed_out"] = bool(strike.get("timed_out"))
        out["hours"] = strike.get("hours") or 0
        out["hq"] = strike.get("hq")
        if hit["kind"] in ("flood", "duplicate"):
            _clear_history(uid)
            _set_cooldown(uid, now if now is not None else time.time())
        return out
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "spam filter error", type(e).__name__, flush=True)
        out["skipped"] = "error"
        return out


def on_startup():
    try:
        n = len(refresh_own_invites())
        print("spam filter squad invites cached", n, flush=True)
    except Exception as e:
        print("spam filter invite cache failed", type(e).__name__, flush=True)
