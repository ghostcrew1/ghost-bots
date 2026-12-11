#!/usr/bin/env python3
"""Post new Youtube_ghost8 uploads to #new-videos / #new-shorts with a role ping."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import argparse, json, os, sys, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET

G = "1465029066401779815"
NEW_VIDEOS = "1572389324677316611"
NEW_SHORTS = "1572389440079274120"
YT_CHANNEL = "UCvkQv0zbNGAK491Bt7ipYaw"
ROLE_NAME = "🔔 YouTube Pings"
ROLE_ID = "1572397209700401267"
STATE = "/data/discord/youtube_posted.json"
UA = "GhostBot (local, 1.0)"
API = "https://discord.com/api/v10"
NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

H = {
    "Authorization": "Bot " + os.environ["DISCORD_SYSTEM_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": UA,
}

def req(m, u, b=None, ignore=False):
    r = urllib.request.Request(
        API + u, method=m, headers=H,
        data=json.dumps(b).encode() if b else None,
    )
    try:
        d = urllib.request.urlopen(r, timeout=30).read()
        return json.loads(d) if d else None
    except urllib.error.HTTPError as e:
        if ignore:
            return None
        err = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Discord {e.code} {m} {u}: {err}") from e

def fetch_feed(url):
    r = urllib.request.Request(url, headers={"User-Agent": UA})
    data = urllib.request.urlopen(r, timeout=30).read()
    root = ET.fromstring(data)
    out = []
    for e in root.findall("atom:entry", NS):
        vid = e.find("yt:videoId", NS)
        title = e.find("atom:title", NS)
        pub = e.find("atom:published", NS)
        if vid is None or pub is None:
            continue
        published = datetime.fromisoformat(pub.text.replace("Z", "+00:00"))
        out.append({"id": vid.text, "title": title.text if title is not None and title.text else "", "published": published})
    return out

def is_live(vid):
    try:
        r = urllib.request.Request("https://www.youtube.com/watch?v=" + vid, headers={"User-Agent": UA})
        h = urllib.request.urlopen(r, timeout=20).read().decode("utf-8", "ignore")
        return '"isLiveContent":true' in h or '"isLive":true' in h
    except Exception:
        return False

def load_uploads():
    suffix = YT_CHANNEL[2:]
    base = "https://www.youtube.com/feeds/videos.xml?playlist_id="
    classified = {}
    for typ, pl in (("short", "UUSH"), ("video", "UULF"), ("live", "UULV")):
        for item in fetch_feed(base + pl + suffix):
            if item["id"] not in classified:
                item["type"] = typ
                classified[item["id"]] = item
    for item in fetch_feed(base + "UU" + suffix):
        if item["id"] not in classified:
            item["type"] = "video"
            classified[item["id"]] = item
    return list(classified.values())

def ensure_role(create=True):
    roles = req("GET", f"/guilds/{G}/roles")
    for r in roles:
        if r["id"] == ROLE_ID or r["name"] in (ROLE_NAME, "YouTube Pings"):
            return r["id"]
    if not create:
        raise RuntimeError(f"{ROLE_NAME} role not found")
    created = req("POST", f"/guilds/{G}/roles", {
        "name": ROLE_NAME,
        "permissions": "0",
        "mentionable": True,
        "color": 0xFF0000,
    })
    return created["id"]

def load_state():
    if not os.path.exists(STATE):
        return set(), {}
    raw = json.load(open(STATE))
    if isinstance(raw, list):
        return set(raw), {}
    return set(raw.get("ids", [])), dict(raw.get("meta", {}))

def save_state(seen, meta):
    json.dump({"ids": sorted(seen), "meta": {k: meta[k] for k in sorted(meta) if k in seen}}, open(STATE, "w"), indent=2)

def post_one(item, role_id):
    typ = item["type"]
    ch = NEW_SHORTS if typ == "short" else NEW_VIDEOS
    kind = "Short" if typ == "short" else "video"
    url = f"https://youtube.com/shorts/{item['id']}" if typ == "short" else f"https://youtu.be/{item['id']}"
    title = " ".join(item["title"].split())
    content = f"🔔 <@&{role_id}> New {kind} from Youtube_ghost8: **{title}**\n{url}"
    msg = req("POST", f"/channels/{ch}/messages", {
        "content": content,
        "allowed_mentions": {"roles": [role_id]},
    })
    req("POST", f"/channels/{ch}/messages/{msg['id']}/crosspost", ignore=True)
    return ch, msg["id"]

def add_votes(ch, mid):
    import time, urllib.parse
    for e in ("👍", "👎"):
        try:
            req("PUT", f"/channels/{ch}/messages/{mid}/reactions/{urllib.parse.quote(e)}/@me")
        except Exception as ex:
            print(f"reaction {e} failed: {ex}", file=sys.stderr)
        time.sleep(0.4)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-days", type=int, default=None)
    ap.add_argument("--dry-run", "--status", dest="dry_run", action="store_true",
                    help="List what would be posted; do not post or change state")
    args = ap.parse_args()
    import fcntl
    _lk = open("/data/tmp/lock-youtube_post.py", "a")
    fcntl.flock(_lk, fcntl.LOCK_EX)  # one run at a time so nothing is posted twice
    try:
        if "DISCORD_SYSTEM_BOT_TOKEN" not in os.environ:
            raise RuntimeError("DISCORD_SYSTEM_BOT_TOKEN is not set")
        role_id = ensure_role(create=not args.dry_run)
        uploads = load_uploads()
        seen, meta = load_state()
        first_normal = args.backfill_days is None and not seen
        window = args.backfill_days if args.backfill_days is not None else 2
        cutoff = datetime.now(timezone.utc) - timedelta(days=window)
        to_post = []
        for item in sorted(uploads, key=lambda x: x["published"]):
            if item["id"] in seen:
                continue
            if item["type"] == "live" or (item["published"] >= cutoff and is_live(item["id"])):
                seen.add(item["id"])
                meta[item["id"]] = {"published": item["published"].isoformat(), "type": "live", "title": item["title"], "skipped": "live"}
                continue
            if item["published"] >= cutoff:
                to_post.append(item)
            elif first_normal:
                seen.add(item["id"])
                meta[item["id"]] = {
                    "published": item["published"].isoformat(),
                    "type": item["type"],
                    "title": item["title"],
                    "skipped": "older-than-window",
                }
        if args.dry_run:
            print(f"dry-run: would post {len(to_post)}, already seen {len(seen)}")
            for item in to_post:
                print(f"  would post {item['type']} {item['id']} {item['published'].isoformat()} {item['title']}")
            return
        posted = []
        now = datetime.now(timezone.utc).isoformat()
        for item in to_post:
            ch, mid = post_one(item, role_id)
            seen.add(item["id"])
            meta[item["id"]] = {
                "published": item["published"].isoformat(),
                "posted_at": now,
                "type": item["type"],
                "title": item["title"],
                "channel_id": ch,
                "message_id": mid,
            }
            save_state(seen, meta)
            add_votes(ch, mid)
            posted.append((item, ch, mid))
        save_state(seen, meta)
        mode = f"backfill {window}d" if args.backfill_days is not None else "normal"
        print(f"{mode}: posted {len(posted)}, seen {len(seen)}")
        for item, ch, mid in posted:
            print(f"  {item['type']} {item['id']} {item['published'].isoformat()} -> {ch} {mid} {item['title']}")
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
