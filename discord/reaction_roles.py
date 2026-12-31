#!/usr/bin/env python3
"""Sync #get-roles reactions to self-roles. Adds the role if someone reacted; removes it if they no longer react. Skips bots."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, sys, urllib.error, urllib.parse, urllib.request

G = "1465029066401779815"
CFG = "/data/discord/reaction_roles.json"
API = "https://discord.com/api/v10"
H = {
    "Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": "GhostBot (local, 1.0)",
}

def req(m, u, b=None):
    r = urllib.request.Request(
        API + u, method=m, headers=H,
        data=json.dumps(b).encode() if b is not None else None,
    )
    try:
        d = urllib.request.urlopen(r, timeout=30).read()
        return json.loads(d) if d else None
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Discord {e.code} {m} {u}: {err}") from e

def reaction_users(channel_id, message_id, emoji):
    enc = urllib.parse.quote(emoji, safe="")
    users, after = [], None
    while True:
        q = f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}?limit=100"
        if after:
            q += f"&after={after}"
        page = req("GET", q) or []
        users.extend(page)
        if len(page) < 100:
            break
        after = page[-1]["id"]
        if not after:
            break
    return users

def main():
    try:
        cfg = json.load(open(CFG))
        channel_id, message_id = cfg["channel_id"], cfg["message_id"]
        role_map = cfg["roles"]
        members = req("GET", f"/guilds/{G}/members?limit=1000")
        added = removed = 0
        for emoji, role_id in role_map.items():
            users = reaction_users(channel_id, message_id, emoji)
            reacted = {u["id"] for u in users if not u.get("bot")}
            for m in members:
                user = m["user"]
                if user.get("bot"):
                    continue
                has = role_id in (m.get("roles") or [])
                user_id = user["id"]
                if user_id in reacted and not has:
                    req("PUT", f"/guilds/{G}/members/{user_id}/roles/{role_id}")
                    m.setdefault("roles", []).append(role_id)
                    added += 1
                    print(f"added {emoji} to {user.get('username')} ({user_id})")
                elif has and user_id not in reacted:
                    req("DELETE", f"/guilds/{G}/members/{user_id}/roles/{role_id}")
                    m["roles"] = [x for x in m.get("roles") or [] if x != role_id]
                    removed += 1
                    print(f"removed {emoji} from {user.get('username')} ({user_id})")
        print(f"reaction roles: added {added}, removed {removed}")
    except Exception as e:
        if '"code": 10003' in str(e) or '"code": 10008' in str(e):  # panel channel/message deleted on purpose (replaced by / commands)
            print("reaction roles: panel message is gone (removed on purpose); nothing to sync")
            return
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
