#!/usr/bin/env python3
"""Delete Discord's 'X pinned a message to this channel' system notices (message type 6)."""
from __future__ import annotations

import sys
sys.path.insert(0, "/data/discord")
import bot_env
bot_env.inherit_discord_tokens()

import time
import dapi

OUR_BOTS = {
    "1572385649699328010",  # Grok
    "1572668063776776193",  # Update Grok
    "1572676660745084958",  # Grok Enforcer
    "1577537888827216033",  # DJ grok
}

GUILDS = ("1465029066401779815", "1577836105427066923")
TEXTISH = {0, 5, 15}  # text, announcement, forum (messages live in threads)


def is_ours(msg):
    return str((msg.get("author") or {}).get("id") or "") in OUR_BOTS


def _req(method, path, req=None):
    if req is not None:
        return req(method, path)
    # Longer 429 wait for sweeps across many channels.
    return dapi.req(method, path, max_wait=30.0)


def delete_notice_id(channel_id, message_id, req=None):
    if not channel_id or not message_id:
        return False
    try:
        import case_guard
        if case_guard.is_protected(channel_id):   # 📁 Case Files: only Discord's own pin notice (type 6) may be removed
            m = _req("GET", f"/channels/{channel_id}/messages/{message_id}", req)
            if (m or {}).get("type") != 6:
                return False
    except Exception:
        return False
    try:
        _req("DELETE", f"/channels/{channel_id}/messages/{message_id}", req)
        return True
    except Exception as e:
        code = getattr(e, "code", None)
        if code in (404, 10008) or "HTTP 404" in str(e) or "Unknown Message" in str(e):
            return False
        raise


def _matches(msg, pinned_id=None):
    if msg.get("type") != 6:
        return False
    if not pinned_id:
        return True
    ref = (msg.get("message_reference") or {}).get("message_id")
    return (not ref) or str(ref) == str(pinned_id)


def delete_pin_notices(channel_id, pinned_id=None, req=None, attempts=5):
    """After a pin, delete the matching type-6 system notice. Retries because the notice can lag."""
    deleted = 0
    for i in range(max(1, attempts)):
        try:
            msgs = _req("GET", f"/channels/{channel_id}/messages?limit=25", req) or []
        except Exception as e:
            code = getattr(e, "code", None)
            if code in (404, 10003) or "HTTP 404" in str(e):
                return deleted
            if i >= attempts - 1:
                raise
            time.sleep(0.4)
            continue
        found = False
        for msg in msgs:
            if not _matches(msg, pinned_id):
                continue
            if delete_notice_id(channel_id, msg["id"], req):
                deleted += 1
                found = True
        if found:
            return deleted
        time.sleep(0.35)
    return deleted


def _collect_channel_ids(guild_id):
    ids = []
    chans = _req("GET", f"/guilds/{guild_id}/channels") or []
    for ch in chans:
        typ = ch.get("type")
        if typ in TEXTISH or typ in (11, 12):
            ids.append(ch["id"])
    try:
        active = _req("GET", f"/guilds/{guild_id}/threads/active") or {}
        for th in active.get("threads") or []:
            ids.append(th["id"])
    except Exception:
        pass
    # Public archived threads on text/forum/announcement channels.
    for ch in chans:
        if ch.get("type") not in (0, 5, 15):
            continue
        before = None
        for _ in range(10):
            q = f"/channels/{ch['id']}/threads/archived/public?limit=100"
            if before:
                q += f"&before={before}"
            try:
                data = _req("GET", q) or {}
            except Exception:
                break
            threads = data.get("threads") or []
            for th in threads:
                ids.append(th["id"])
                before = th.get("thread_metadata", {}).get("archive_timestamp") or th.get("id")
            if not data.get("has_more") or not threads:
                break
    # unique, stable
    out, seen = [], set()
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _messages_to_scan(channel_id):
    msgs = []
    try:
        pins = _req("GET", f"/channels/{channel_id}/pins") or []
    except Exception:
        pins = []
    try:
        recent = _req("GET", f"/channels/{channel_id}/messages?limit=100") or []
        msgs.extend(recent)
    except Exception:
        pass
    seen = {m["id"] for m in msgs if m.get("id")}
    for pin in pins:
        pid = pin.get("id")
        if not pid:
            continue
        try:
            around = _req("GET", f"/channels/{channel_id}/messages?around={pid}&limit=50") or []
        except Exception:
            around = []
        for m in around:
            if m.get("id") and m["id"] not in seen:
                msgs.append(m)
                seen.add(m["id"])
    return msgs


def sweep_guilds(guilds=GUILDS):
    """Delete existing type-6 pin notices in both servers. Returns (deleted, scanned_channels, errors)."""
    deleted = 0
    scanned = 0
    errors = []
    details = []
    for g in guilds:
        try:
            ids = _collect_channel_ids(g)
        except Exception as e:
            errors.append(f"list {g}: {type(e).__name__}")
            continue
        for cid in ids:
            scanned += 1
            try:
                msgs = _messages_to_scan(cid)
                for msg in msgs:
                    if msg.get("type") != 6:
                        continue
                    if delete_notice_id(cid, msg["id"]):
                        deleted += 1
                        author = (msg.get("author") or {}).get("username") or (msg.get("author") or {}).get("id")
                        details.append((g, cid, msg["id"], author))
            except Exception as e:
                errors.append(f"{cid}: {type(e).__name__}: {str(e)[:80]}")
    return deleted, scanned, errors, details


if __name__ == "__main__":
    if "--sweep" in sys.argv:
        n, scanned, errors, details = sweep_guilds()
        print(f"pin_clean sweep: deleted {n} type-6 notices in {scanned} channels")
        for g, cid, mid, author in details:
            print(f"  deleted {mid} in {cid} author={author}")
        for e in errors:
            print("  error", e)
        sys.exit(0 if not errors else 1)
