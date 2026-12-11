#!/usr/bin/env python3
"""Delete Update Grok's DMs to the Owner older than 1 hour, except pinned ones, ones in dm_keep.json, or pending password/approval DMs.

Pass --now to delete all of Update Grok's DMs in that channel except pinned/kept link DMs, with no age limit.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet

import bot_env; bot_env.inherit_discord_tokens()
import os, json, time, datetime, sys, urllib.error, urllib.request
T = os.environ["DISCORD_SYSTEM_BOT_TOKEN"]; OWNER = "1516119617980989466"; D = "/data/discord"
H = {"Authorization": "Bot " + T, "User-Agent": "DiscordBot (ghost,1)", "Content-Type": "application/json"}

def call(m, p, b=None):
    for _ in range(6):
        try:
            r = urllib.request.Request("https://discord.com/api/v10" + p, method=m, headers=H, data=json.dumps(b).encode() if b is not None else None)
            d = urllib.request.urlopen(r, timeout=15).read(); return json.loads(d) if d else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code == 429:
                try: wait = float(json.loads(raw or b"{}").get("retry_after", 2))
                except Exception: wait = 2
                time.sleep(wait + 0.5); continue
            if e.code == 404:
                return None
            raise

def msg_time(m):
    t = m.get("timestamp") or ""
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.datetime.fromisoformat(t)

try: keep = set(str(x) for x in json.load(open(f"{D}/dm_keep.json")))
except Exception: keep = set()
try:
    ta = json.load(open(f"{D}/test_access.json"))
    keep |= set(str(x) for x in (ta.get("pw_pending") or {}))
    keep |= set(str(x) for x in (ta.get("dm_remind") or {}))
except Exception:
    pass
dmc = call("POST", "/users/@me/channels", {"recipient_id": OWNER})["id"]
me = call("GET", "/users/@me")["id"]
now = "--now" in sys.argv or "--all" in sys.argv
cut = None if now else (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1))
before = None; deleted = 0
while True:
    msgs = call("GET", f"/channels/{dmc}/messages?limit=100" + (f"&before={before}" if before else "")) or []
    if not msgs: break
    for m in msgs:
        if m["author"]["id"] != me or m.get("pinned") or m["id"] in keep:
            continue
        if m.get("reactions"):  # still waiting on the Owner (e.g. password ✅/❌)
            continue
        if cut is not None:
            try:
                if msg_time(m) >= cut:
                    continue
            except Exception:
                continue
        try:
            call("DELETE", f"/channels/{dmc}/messages/{m['id']}")
            deleted += 1
            time.sleep(0.4)
        except Exception:
            pass
    before = msgs[-1]["id"]
    if len(msgs) < 100: break
print(f"update_dm_cleanup: deleted {deleted}" + (" (no age limit)" if now else " (older than 1 hour)"))
