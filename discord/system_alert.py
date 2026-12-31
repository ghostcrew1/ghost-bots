#!/usr/bin/env python3
"""Owner DMs go through Ghost Alerts (ghost_alerts.py); channel alerts go through Update Grok (the system bot)."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, sys, urllib.error, urllib.request

API = "https://discord.com/api/v10"
OWNER = "1516119617980989466"
LOG_CHANNEL = "1577838383386853426"  # Ghost HQ #📋maintenance-vc-access-log
SYS_ID = "1572668063776776193"


def _token():
    bot_env.inherit_discord_tokens()
    t = os.environ.get("DISCORD_SYSTEM_BOT_TOKEN")
    if not t:
        raise SystemExit(
            "DISCORD_SYSTEM_BOT_TOKEN is not set and could not be inherited from a live bot process"
        )
    return t


def req(method, path, body=None, *, owner_dm=False, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    h = {
        "Authorization": "Bot " + _token(),
        "Content-Type": "application/json",
        "User-Agent": "UpdateGrok (local, 1.0)",
    }
    r = urllib.request.Request(API + path, method=method, headers=h, data=data)
    opener = quiet._orig if owner_dm else urllib.request.urlopen
    try:
        raw = opener(r, timeout=timeout).read()
        return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"HTTP {e.code} {method} {path}: {err}") from e


def dm(text, embeds=None):
    """DM the Owner. Since Dec 14, 2026 owner notification DMs go out from Ghost Alerts (ghost_alerts.notify_mark),
    not Update Grok. If Ghost Alerts fails it is logged only; never falls back to another bot."""
    import ghost_alerts
    m = ghost_alerts.notify_mark(text, embeds=embeds)
    if not m:
        raise RuntimeError("Ghost Alerts DM to the Owner failed (see ghost_alerts.log)")
    return m


def _dm_update_grok_legacy(text, embeds=None):
    """Old path (Update Grok). Kept for reference only; no longer used for Owner DMs."""
    ch = req("POST", "/users/@me/channels", {"recipient_id": OWNER}, owner_dm=True)
    body = {"content": text, "allowed_mentions": {"parse": []}}
    if embeds:
        body["embeds"] = embeds
    return req("POST", f"/channels/{ch['id']}/messages", body, owner_dm=True)


def channel(channel_id, text=None, embeds=None, *, ping_owner=False, silent=False):
    """Post to a server channel. Owner DMs are not used here.

    silent=True sets flag 4096 (no notification). ping_owner mentions Mark.
    """
    body = {}
    content = text or ""
    if ping_owner and f"<@{OWNER}>" not in content:
        content = (f"<@{OWNER}> " + content).strip()
    try:
        import names
        if names.is_hq_channel(channel_id):
            if content:
                content = names.annotate(content)
            if embeds:
                embeds = names.annotate_payload({"embeds": embeds})["embeds"]
    except Exception:
        pass
    if content:
        body["content"] = content
    if embeds:
        body["embeds"] = embeds
    if ping_owner:
        body["allowed_mentions"] = {"users": [OWNER]}
    else:
        body["allowed_mentions"] = {"parse": []}
    if silent:
        body["flags"] = int(body.get("flags") or 0) | 4096
    return req("POST", f"/channels/{channel_id}/messages", body)


def main():
    if len(sys.argv) < 3:
        print("usage: python3 system_alert.py dm TEXT\n"
              "       python3 system_alert.py channel CHANNEL_ID TEXT", file=sys.stderr)
        return 2
    cmd = sys.argv[1]
    if cmd == "dm":
        m = dm(" ".join(sys.argv[2:]))
        print(m["id"])
        return 0
    if cmd == "channel":
        m = channel(sys.argv[2], " ".join(sys.argv[3:]))
        print(m["id"])
        return 0
    print("unknown command", cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
