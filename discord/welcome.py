#!/usr/bin/env python3
"""Post a custom welcome in #welcome-center for members not yet welcomed.

Also grants 👻 Ghost as a safety net (gateway.py already grants it on join).
Skips bots, pending members, and anyone with ⏳ Restricted.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, urllib.request
import youtube_fam, personal_invites
import verify as V
G="1465029066401779815"; WELCOME="1479803361657098280"; RULES="1535948700839575595"; START_HERE="1572636241202258000"
GHOST="1572406494962516070"
STATE="/data/discord/welcomed.json"
H={"Authorization":"Bot "+os.environ["DISCORD_BOT_TOKEN"],"Content-Type":"application/json","User-Agent":"GhostBot (local, 1.0)"}
def req(m,u,b=None):
    r=urllib.request.Request("https://discord.com/api/v10"+u,method=m,headers=H,data=json.dumps(b).encode() if b else None)
    d=urllib.request.urlopen(r).read(); return json.loads(d) if d else None
seen=set(json.load(open(STATE))) if os.path.exists(STATE) else set()
members=req("GET",f"/guilds/{G}/members?limit=1000")
for m in members:
    if (m.get("user") or {}).get("bot"):
        continue
    try:
        V.grant_on_join(m)
    except Exception as e:
        print(f"ghost grant failed {(m.get('user') or {}).get('id')} {type(e).__name__}")
new=[m for m in members if m["user"]["id"] not in seen and not m["user"].get("bot") and GHOST in (m.get("roles") or [])]
for m in new:
    user_id=m["user"]["id"]
    yt=" Welcome from YouTube!" if youtube_fam.is_pending(user_id) else ""
    req("POST",f"/channels/{WELCOME}/messages",{"content":f"👻 Welcome to **Ghost Squad 👻**, <@{user_id}>! Glad you're here. Start in <#{START_HERE}>, read <#{RULES}>, then come say hi and keep an eye out for new uploads from @Youtube_ghost8.{yt}","allowed_mentions":{"users":[user_id]}})
    try:
        personal_invites.send_personal_invite_dm(user_id)
    except Exception as e:
        print(f"personal invite failed {user_id} {type(e).__name__}")
    if yt:
        youtube_fam.pop_pending(user_id)
    seen.add(user_id)
# Do not mark pending/restricted members (no Ghost yet) as welcomed.
seen.update(m["user"]["id"] for m in members if m["user"].get("bot") or GHOST in (m.get("roles") or []))
json.dump(sorted(seen),open(STATE,"w"))
print(f"welcomed {len(new)}")
