#!/usr/bin/env python3
"""Print a concise plain-text summary of The Ghost Community for the past 7 days."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, sys, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

G = "1465029066401779815"
API = "https://discord.com/api/v10"
TZ = ZoneInfo("America/New_York")
STRIKES = "/data/discord/strikes.json"
YOUTUBE = "/data/discord/youtube_posted.json"
H = {
    "Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": "GhostBot (local, 1.0)",
}

def req(m, u):
    r = urllib.request.Request(API + u, method=m, headers=H)
    d = urllib.request.urlopen(r, timeout=30).read()
    return json.loads(d) if d else None

def parse_dt(s):
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def fmt(dt):
    return dt.astimezone(TZ).strftime("%a %b %-d, %-I:%M %p") + " America/New_York"

def main():
    try:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=7)
        members = req("GET", f"/guilds/{G}/members?limit=1000")
        humans = [m for m in members if not m["user"].get("bot")]
        bots = [m for m in members if m["user"].get("bot")]
        joins = []
        for m in humans:
            jt = parse_dt(m.get("joined_at"))
            if jt and jt >= cutoff:
                joins.append((jt, m["user"].get("global_name") or m["user"].get("username"), m["user"]["id"]))
        joins.sort()

        print(f"Ghost Squad 👻 — weekly summary")
        print(f"Window: {fmt(cutoff)}  →  {fmt(now)}")
        print()
        print(f"Members: {len(humans)} humans, {len(bots)} bots, {len(members)} total")
        if joins:
            print(f"Joins in the last 7 days: {len(joins)}")
            for jt, name, mid in joins:
                print(f"  - {name} joined {fmt(jt)}")
        else:
            print("Joins in the last 7 days: 0")

        print()
        print("Spam strikes / timeouts:")
        warns = timeouts = 0
        if os.path.exists(STRIKES):
            st = json.load(open(STRIKES))
            events = st.get("events", [])
            recent = []
            for ev in events:
                at = parse_dt(ev.get("at"))
                if at and at >= cutoff:
                    recent.append((at, ev))
            recent.sort()
            if not recent:
                print("  none in the last 7 days")
            else:
                for at, ev in recent:
                    if ev.get("action") == "timeout":
                        timeouts += 1
                        hours = ev.get("hours")
                        print(f"  - timeout ({hours}h, strike {ev.get('strike')}) user {ev.get('user')} at {fmt(at)}")
                    else:
                        warns += 1
                        print(f"  - warning (strike {ev.get('strike')}) user {ev.get('user')} at {fmt(at)}")
            active = st.get("strikes") or {}
            if active:
                print("  Current counts:")
                for uid, n in active.items():
                    n = n["n"] if isinstance(n, dict) else n
                    print(f"    {uid}: {n}")
        else:
            print("  no strikes.json yet")

        print()
        print("YouTube uploads posted to Discord:")
        if os.path.exists(YOUTUBE):
            raw = json.load(open(YOUTUBE))
            items = []
            if isinstance(raw, dict) and raw.get("meta"):
                for vid, info in raw["meta"].items():
                    at = parse_dt(info.get("posted_at") or info.get("published"))
                    if at and at >= cutoff:
                        items.append((at, vid, info))
                items.sort()
                if items:
                    for at, vid, info in items:
                        typ = info.get("type") or "video"
                        title = info.get("title") or vid
                        kind = "Short" if typ == "short" else "video"
                        when = "posted" if info.get("posted_at") else "published"
                        print(f"  - {kind}: {title} ({when} {fmt(at)})")
                else:
                    dated = bool(raw.get("meta"))
                    print("  none with dates in the last 7 days" if dated else "  youtube_posted.json has no dates")
            elif isinstance(raw, list):
                print(f"  {len(raw)} posted id(s) on file, but no dates are stored")
            else:
                print("  no dated posts on file")
        else:
            print("  no youtube_posted.json yet")
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
