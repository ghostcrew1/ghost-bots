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

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
YTDLP = "/home/box/.local/bin/yt-dlp"
UNKNOWN_DATE = datetime.min.replace(tzinfo=timezone.utc)  # fallback item whose publish date could not be read

def watch_page(vid):
    """Watch-page HTML (follows the redirect old live streams give the plain bot User-Agent). Retries on 429."""
    import time
    for attempt in range(3):
        for ua in (UA, BROWSER_UA):
            try:
                r = urllib.request.Request("https://www.youtube.com/watch?v=" + vid, headers={"User-Agent": ua, "Accept-Language": "en-US"})
                h = urllib.request.urlopen(r, timeout=20).read().decode("utf-8", "ignore")
                if '"videoDetails"' in h or "publishDate" in h or "uploadDate" in h or "dateText" in h:
                    return h
            except Exception:
                pass
        time.sleep(3 * (attempt + 1))
    return ""

def is_live(vid):
    h = watch_page(vid)
    return '"isLiveContent":true' in h or '"isLive":true' in h

def page_published(vid):
    """(published datetime or None, exact) from the watch page.
    exact=True: full ISO timestamp. exact=False: only the calendar date ("Oct 18, 2026"), returned as
    00:00 UTC that day; callers must then only trust it when the whole day is before/after the cutoff."""
    import re, time
    for attempt in range(2):
        h = watch_page(vid)
        m = re.search(r'"(?:publishDate|uploadDate)":"([^"]+)"', h) or re.search(r'itemprop="(?:datePublished|uploadDate)" content="([^"]+)"', h)
        if m:
            try:
                d = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
                return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)), True
            except ValueError:
                pass
        m = re.search(r'"(?:publishDate|dateText)":\{"simpleText":"(?:Streamed live on |Premiered )?([A-Z][a-z]{2} \d{1,2}, \d{4})"', h)
        if m:
            try:
                return datetime.strptime(m.group(1), "%b %d, %Y").replace(tzinfo=timezone.utc), False
            except ValueError:
                pass
        time.sleep(2)
    return None, False

def newest_known_published(meta):
    newest = None
    for v in meta.values():
        try:
            d = datetime.fromisoformat(str(v.get("published", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        if newest is None or d > newest:
            newest = d
    return newest

def ytdlp_tab(tab):
    import shutil, subprocess
    exe = YTDLP if os.path.exists(YTDLP) else shutil.which("yt-dlp")
    if not exe:
        raise RuntimeError("yt-dlp not found for the YouTube fallback")
    out = subprocess.run(
        [exe, "--flat-playlist", "--playlist-end", "30", "-J", f"https://www.youtube.com/@Youtube_ghost8/{tab}"],
        capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0 and not out.stdout.strip():
        raise RuntimeError(f"yt-dlp {tab} failed: {out.stderr.strip()[-200:]}")
    return json.loads(out.stdout).get("entries") or []

def tab_ages(tab):
    """Relative ages shown on a channel tab page, e.g. {'BoXzIf-9AnI': '1mo ago'}. Used only when a watch page gives no date."""
    import re
    try:
        r = urllib.request.Request(f"https://www.youtube.com/@Youtube_ghost8/{tab}", headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US"})
        h = urllib.request.urlopen(r, timeout=30).read().decode("utf-8", "ignore")
    except Exception:
        return {}
    out = {}
    pat = r'"content":"((?:Streamed |Premiered )?\d+\s*(?:s|sec|seconds?|m|min|minutes?|h|hr|hours?|d|days?|w|wk|weeks?|mo|months?|y|yr|years?) ago)"'
    for m in re.finditer(pat, h):
        ids = re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', h[max(0, m.start() - 8000):m.start()])
        if ids:
            out.setdefault(ids[-1], m.group(1))
    return out

def age_bounds(text, now):
    """(earliest, latest) possible publish time for a relative age like '3h ago' or '1mo ago'."""
    import re
    m = re.search(r'(\d+)\s*([a-z]+)', text or "")
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    unit = None
    for pre, secs in (("mo", 30 * 86400), ("s", 1), ("m", 60), ("h", 3600), ("d", 86400), ("w", 7 * 86400), ("y", 365 * 86400)):
        if u.startswith(pre):
            unit = secs
            break
    if unit is None:
        return None
    # YouTube truncates: 'N units ago' means between N and N+1 units ago
    return now - timedelta(seconds=(n + 1) * unit), now - timedelta(seconds=n * unit)

def load_uploads_ytdlp():
    """Fallback when the RSS feeds fail: list the /shorts, /videos and /streams tabs with yt-dlp --flat-playlist.
    Those listings have no dates, so each unseen short/video gets its publish date from its watch page.
    An unseen item counts as new only if it is proven newer than the newest published time already in
    youtube_posted.json meta: by its exact timestamp, by a calendar date wholly after that day (and not
    listed below an already-seen item on its tab), or, when no date can be read, by being listed above an
    already-seen item on its tab. Everything on /streams (and anything live/upcoming) is a live stream."""
    import time
    seen, meta = load_state()
    newest = newest_known_published(meta)
    classified = {}
    tab_age_cache = {}
    for tab, typ in (("shorts", "short"), ("videos", "video"), ("streams", "live")):
        entries = [e for e in ytdlp_tab(tab) if e.get("id")]
        anchor = next((i for i, e in enumerate(entries) if e["id"] in seen), None)
        for i, e in enumerate(entries):
            vid = e["id"]
            if vid in classified:
                continue
            item = {"id": vid, "title": e.get("title") or "", "type": typ, "fallback": True,
                    "newer_than_known": False, "published": UNKNOWN_DATE}
            if typ == "live" or e.get("live_status") in ("is_live", "is_upcoming", "was_live", "post_live"):
                item["type"] = "live"
            elif vid not in seen:
                above_anchor = anchor is not None and i < anchor
                below_anchor = anchor is not None and i > anchor
                pub, exact = page_published(vid)
                time.sleep(1)
                if pub is not None:
                    item["published"] = pub
                if newest is None:
                    item["newer_than_known"] = False
                elif pub is not None and exact:
                    item["newer_than_known"] = pub > newest
                elif pub is not None:
                    day_after = pub.date() > newest.date()
                    day_before = (pub.date() + timedelta(days=1)) < newest.date()
                    if day_after:
                        item["newer_than_known"] = not below_anchor
                        item["published"] = pub + timedelta(days=1)  # end of that day, for the 2-day window
                    elif day_before:
                        item["newer_than_known"] = False
                    else:
                        item["newer_than_known"] = above_anchor  # same day as newest known: trust tab order only
                else:
                    ages = tab_age_cache.setdefault(tab, tab_ages(tab))
                    bounds = age_bounds(ages.get(vid), datetime.now(timezone.utc))
                    if bounds and bounds[0] > newest:
                        item["newer_than_known"] = not below_anchor
                        item["published"] = bounds[1]
                    elif bounds and bounds[1] <= newest:
                        item["newer_than_known"] = False
                        item["published"] = bounds[1]
                    else:
                        item["newer_than_known"] = above_anchor  # no usable date: trust tab order only
                        if above_anchor:
                            item["published"] = datetime.now(timezone.utc)
            classified[vid] = item
    if not classified:
        raise RuntimeError("yt-dlp fallback found no uploads")
    return list(classified.values())

def load_uploads():
    try:
        return load_uploads_rss()
    except Exception as e:
        print(f"RSS feed failed ({e}); falling back to yt-dlp", file=sys.stderr)
        return load_uploads_ytdlp()

def load_uploads_rss():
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
            if item.get("fallback") and not item.get("newer_than_known"):
                continue  # yt-dlp fallback: never backfill anything not newer than the newest known upload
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
