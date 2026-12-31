#!/usr/bin/env python3
"""Count human messages in public channels and keep a pinned leaderboard image in #public-leaderboard."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import io, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont

G = "1465029066401779815"
API = "https://discord.com/api/v10"
STATE = "/data/discord/msg_leaderboard.json"
MEMBER_NAMES = "/data/discord/member_names.json"
MEMBER_AVATARS = "/data/discord/member_avatars.json"
ICON_PATH = "/data/discord/art/server-icon.png"
FONT_DIR = "/data/discord/fonts/dejavu"
TZ = ZoneInfo("America/New_York")
MIN_INTERVAL = timedelta(minutes=2)
VIEW_CHANNEL = 1 << 10
ADMINISTRATOR = 1 << 3
TEXT_TYPES = {0, 5}  # GUILD_TEXT, GUILD_ANNOUNCEMENT
INCLUDE_CATS = ("info", "chat", "streaming", "leaderboard", "games", "levels")
EXCLUDE_CATS = ("admin",)  # APPLICATIONS_REMOVED: Applications category is deleted; id stays in EXCLUDE_CAT_IDS if present
INCLUDE_CAT_IDS = {
    "1465048492652363952",  # Info
    "1572395088573890670",  # Chat
    "1561918352014839829",  # Streaming
    "1477983328291524639",  # Games (was Leaderboard)
}
EXCLUDE_CAT_IDS = {
    "1465048789877391453",  # Applications (removed at layout apply)
}
LEVEL_UP_ID = "1477983522424885249"
LEVEL_UP_NAMES = ("⭐│public-leaderboard", "public-leaderboard", "⭐│level-up", "level-up")
COLOR = 0xF1C40F
FORTNITE_CHAT = "1572395092566741042"  # 🎮│fortnite-leaderboard: separate Fortnite leveling only
FORTNITE_ONLY = {FORTNITE_CHAT, "1585410465511510046"}  # + 🍎-fort-chat (counted by fortnite_levels.py since Dec 23, 2026)
EARLY_ACCESS = "1572636061778051082"
EARLY_ACCESS_MESSAGES = 25
GHOST_ROLE = "1572406494962516070"
H = {
    "Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": "GhostBot (local, 1.0)",
}

BG = (49, 51, 56)
CARD = (43, 45, 49)
GOLD_BAR = (241, 196, 15)
ROW_A = (54, 57, 63)
ROW_B = (47, 49, 54)
WHITE = (255, 255, 255)
GREEN = (87, 242, 135)
FOOT = (148, 155, 164)
NAME_COLOR = (201, 205, 251)
FONT_BOLD32 = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 32)
FONT_BOLD20 = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 20)
FONT_BOLD24 = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 24)
FONT_BOLD22 = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 22)
FONT_REG18 = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans.ttf", 18)


def req(method, path, body=None, params=None, retries=10):
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    last_err = None
    for _ in range(retries):
        r = urllib.request.Request(url, method=method, headers=H, data=data)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code == 429:
                wait = 1.0
                try:
                    info = json.loads(raw.decode() or "{}")
                    wait = float(info.get("retry_after") or 1)
                except Exception:
                    hdr = e.headers.get("Retry-After")
                    if hdr:
                        wait = float(hdr)
                time.sleep(max(wait, 0.1) + 0.1)
                last_err = e
                continue
            err = raw.decode() if raw else ""
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {err[:1000]}") from e
    raise RuntimeError(f"HTTP 429 {method} {path}: rate limited too many times") from last_err


def multipart_message(method, path, payload, filename, image_bytes, retries=10):
    url = API + path
    headers = {
        "Authorization": H["Authorization"],
        "User-Agent": H["User-Agent"],
    }
    last_err = None
    for _ in range(retries):
        files = {"files[0]": (filename, image_bytes, "image/png")}
        data = {"payload_json": json.dumps(payload)}
        try:
            resp = requests.request(
                method, url, headers=headers, data=data, files=files, timeout=60
            )
        except requests.RequestException as e:
            last_err = e
            time.sleep(1)
            continue
        if resp.status_code == 429:
            try:
                wait = float((resp.json() or {}).get("retry_after") or 1)
            except Exception:
                wait = float(resp.headers.get("Retry-After") or 1)
            time.sleep(max(wait, 0.1) + 0.1)
            last_err = RuntimeError(f"HTTP 429 {method} {path}")
            continue
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} {method} {path}: {resp.text[:1000]}")
        return resp.json() if resp.content else None
    raise RuntimeError(f"HTTP 429 {method} {path}: rate limited too many times") from last_err


def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f:
            return json.load(f)
    return {}


def save_state(st):
    with open(STATE, "w") as f:
        json.dump(st, f, indent=2, sort_keys=True)
        f.write("\n")


def save_member_names(names):
    tmp = MEMBER_NAMES + ".tmp"
    with open(tmp, "w") as f:
        json.dump(names, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, MEMBER_NAMES)


def member_avatar_url(member):
    u = member["user"]
    uid = u["id"]
    if member.get("avatar"):
        av = member["avatar"]
        ext = "gif" if str(av).startswith("a_") else "png"
        return f"https://cdn.discordapp.com/guilds/{G}/users/{uid}/avatars/{av}.{ext}?size=128"
    if u.get("avatar"):
        av = u["avatar"]
        ext = "gif" if str(av).startswith("a_") else "png"
        return f"https://cdn.discordapp.com/avatars/{uid}/{av}.{ext}?size=128"
    return f"https://cdn.discordapp.com/embed/avatars/{(int(uid) >> 22) % 6}.png"


def save_member_avatars(avatars):
    tmp = MEMBER_AVATARS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(avatars, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, MEMBER_AVATARS)


def fetch_members():
    out = []
    after = None
    while True:
        params = {"limit": 1000}
        if after:
            params["after"] = after
        batch = req("GET", f"/guilds/{G}/members", params=params) or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 1000:
            break
        after = batch[-1]["user"]["id"]
    return out


def everyone_base_perms(roles):
    for role in roles:
        if role["id"] == G:
            return int(role["permissions"])
    return 0


def overwrite_for(target, role_id):
    for ow in target.get("permission_overwrites") or []:
        if ow.get("id") == role_id:
            return int(ow.get("allow") or 0), int(ow.get("deny") or 0)
    return 0, 0


def can_ghost_view(channel, category, base_perms):
    """View permission for a member whose only roles are @everyone and 👻 Ghost."""
    if base_perms & ADMINISTRATOR:
        return True
    perms = base_perms
    if category:
        allow, deny = overwrite_for(category, G)
        perms = (perms & ~deny) | allow
        allow, deny = overwrite_for(category, GHOST_ROLE)
        perms = (perms & ~deny) | allow
    allow, deny = overwrite_for(channel, G)
    perms = (perms & ~deny) | allow
    allow, deny = overwrite_for(channel, GHOST_ROLE)
    perms = (perms & ~deny) | allow
    return bool(perms & VIEW_CHANNEL)


def category_key(name):
    return "".join(ch for ch in name.lower() if ch.isalpha() or ch.isspace()).strip()


def is_included_category(name, cat_id=None):
    if cat_id and str(cat_id) in EXCLUDE_CAT_IDS:
        return False
    if cat_id and str(cat_id) in INCLUDE_CAT_IDS:
        return True
    key = category_key(name)
    if any(word in key.split() or word == key for word in EXCLUDE_CATS):
        return False
    if any(word in key for word in EXCLUDE_CATS):
        return False
    return any(word in key for word in INCLUDE_CATS)


def public_text_channels():
    channels = req("GET", f"/guilds/{G}/channels") or []
    roles = req("GET", f"/guilds/{G}/roles") or []
    base = everyone_base_perms(roles)
    cats = {c["id"]: c for c in channels if c["type"] == 4}
    picked = []
    for ch in channels:
        if ch["type"] not in TEXT_TYPES:
            continue
        cat = cats.get(ch.get("parent_id") or "")
        if not cat or not is_included_category(cat.get("name") or "", cat.get("id")):
            continue
        if not can_ghost_view(ch, cat, base):
            continue
        picked.append(ch)
    picked.sort(key=lambda c: (c.get("position", 0), c["id"]))
    return picked


def all_text_channels(all_channels=None):
    """Every guild text/announcement channel (for per-role counters: messages anywhere)."""
    channels = all_channels if all_channels is not None else (req("GET", f"/guilds/{G}/channels") or [])
    picked = [c for c in channels if c.get("type") in TEXT_TYPES]
    picked.sort(key=lambda c: (c.get("position", 0), c["id"]))
    return picked


def seed_last_seen(channel_id, last_seen):
    """Record the newest message so we do not backfill history into new counters."""
    if channel_id in last_seen:
        return
    try:
        batch = req("GET", f"/channels/{channel_id}/messages", params={"limit": 1}) or []
    except RuntimeError as e:
        if "HTTP 403" in str(e) or "HTTP 404" in str(e):
            return
        raise
    last_seen[channel_id] = batch[0]["id"] if batch else snowflake_now()


def snowflake_now():
    return str((int(time.time() * 1000) - 1420070400000) << 22)


def fetch_messages_after(channel_id, after_id):
    """Yield messages with id > after_id, oldest to newest. after_id may be None for a full backfill."""
    after = after_id or "0"
    while True:
        batch = req(
            "GET",
            f"/channels/{channel_id}/messages",
            params={"limit": 100, "after": after},
        ) or []
        if not batch:
            break
        batch.sort(key=lambda m: int(m["id"]))
        for msg in batch:
            yield msg
        after = batch[-1]["id"]
        if len(batch) < 100:
            break
        time.sleep(0.25)


def is_human_message(msg):
    if msg.get("webhook_id"):
        return False
    author = msg.get("author") or {}
    if not author.get("id") or author.get("bot"):
        return False
    return True


def find_level_up(channels):
    def match(ch):
        if ch.get("type") not in TEXT_TYPES:
            return False
        if str(ch.get("id") or "") == LEVEL_UP_ID:
            return True
        n = (ch.get("name") or "")
        return n in LEVEL_UP_NAMES or n.endswith("level-up")
    for ch in channels:
        if match(ch):
            return ch
    for ch in req("GET", f"/guilds/{G}/channels") or []:
        if match(ch):
            return ch
    raise RuntimeError("could not find #public-leaderboard")


def display_name(member):
    user = member["user"]
    return member.get("nick") or user.get("global_name") or user.get("username") or user["id"]


def rank_color(place):
    if place == 1:
        return (255, 215, 0)
    if place == 2:
        return (200, 200, 210)
    if place == 3:
        return (205, 127, 50)
    if place in (4, 5):
        return (255, 99, 71)
    if place in (6, 7):
        return (255, 205, 86)
    return (186, 104, 200)


def rank_label(place):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(place, f"#{place}")


def load_server_icon():
    if os.path.exists(ICON_PATH):
        return Image.open(ICON_PATH).convert("RGB")
    guild = req("GET", f"/guilds/{G}") or {}
    icon = guild.get("icon")
    if not icon:
        return None
    ext = "gif" if str(icon).startswith("a_") else "png"
    url = f"https://cdn.discordapp.com/icons/{G}/{icon}.{ext}?size=256"
    r = urllib.request.Request(url, headers={"User-Agent": H["User-Agent"]})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return Image.open(io.BytesIO(resp.read())).convert("RGB")


def fit_text(draw, text, font, max_width):
    if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
        return text
    ell = "..."
    while text and draw.textbbox((0, 0), text + ell, font=font)[2] > max_width:
        text = text[:-1]
    return text + ell if text else ell


def render_leaderboard(rows, updated_at, title="Public Leaderboard", subtitle="Chat more to climb the ranks!"):
    """Render the live leaderboard image. rows is a list of (place, display_name, count)."""
    n = max(1, len(rows))
    row_start, row_step, row_y1_off = 149, 52, 46
    last_bottom = row_start + row_step * (n - 1) + row_y1_off
    footer_y = last_bottom + 25
    card_bottom = footer_y + 42
    img_h = card_bottom + 30

    im = Image.new("RGB", (900, img_h), BG)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([30, 30, 870, card_bottom], radius=10, fill=CARD)
    d.rectangle([30, 30, 38, card_bottom], fill=GOLD_BAR)
    d.text((60, 55), title, font=FONT_BOLD32, fill=WHITE)
    d.text((60, 105), subtitle, font=FONT_BOLD20, fill=GREEN)

    icon = load_server_icon()
    if icon is not None:
        icon = icon.resize((80, 80), Image.Resampling.BICUBIC).convert("RGBA")
        mask = Image.new("L", (80, 80), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, 79, 79), fill=255)
        im.paste(icon, (760, 50), mask)

    if rows:
        for place, name, count in rows:
            y = row_start + row_step * (place - 1)
            fill = ROW_A if place % 2 == 1 else ROW_B
            d.rounded_rectangle([55, y, 845, y + row_y1_off], radius=8, fill=fill)
            color = rank_color(place)
            d.ellipse([65, y + 10, 89, y + 34], fill=color)
            d.text((100, y + 6), rank_label(place), font=FONT_BOLD24, fill=color)
            ctext = f"{count} msgs"
            cbb = d.textbbox((0, 0), ctext, font=FONT_BOLD22)
            d.text((825 - cbb[2], y + 10), ctext, font=FONT_BOLD22, fill=GREEN)
            label = name if name.startswith("@") else f"@{name}"
            label = fit_text(d, label, FONT_BOLD24, 825 - cbb[2] - 16 - 170)
            d.text((170, y + 6), label, font=FONT_BOLD24, fill=NAME_COLOR)
    else:
        y = row_start
        d.rounded_rectangle([55, y, 845, y + row_y1_off], radius=8, fill=ROW_A)
        d.text((70, y + 6), "No messages yet. Chat to appear here!", font=FONT_BOLD24, fill=NAME_COLOR)

    stamp = updated_at.astimezone(TZ).strftime("%-I:%M %p")
    footer = f"Updates live  -  Last updated {stamp} ET"
    d.text((60, footer_y), footer, font=FONT_REG18, fill=FOOT)

    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def delete_pin_notice(channel_id, pinned_id):
    recent = req("GET", f"/channels/{channel_id}/messages", params={"limit": 20}) or []
    for msg in recent:
        if msg.get("type") != 6:
            continue
        ref = (msg.get("message_reference") or {}).get("message_id")
        if ref == pinned_id:
            req("DELETE", f"/channels/{channel_id}/messages/{msg['id']}")


def post_or_edit_image(channel_id, message_id, image_bytes):
    filename = "leaderboard.png"
    payload = {
        "embeds": [
            {
                "color": COLOR,
                "image": {"url": "attachment://leaderboard.png"},
            }
        ],
        "allowed_mentions": {"parse": []},
        "flags": 4096,  # silent: no push notifications
        "attachments": [{"id": 0, "filename": filename}],
    }
    if message_id:
        try:
            msg = multipart_message(
                "PATCH",
                f"/channels/{channel_id}/messages/{message_id}",
                payload,
                filename,
                image_bytes,
            )
            return message_id, False, msg
        except RuntimeError as e:
            if "HTTP 404" not in str(e):
                raise
            message_id = None
    msg = multipart_message(
        "POST",
        f"/channels/{channel_id}/messages",
        payload,
        filename,
        image_bytes,
    )
    message_id = msg["id"]
    req("PUT", f"/channels/{channel_id}/pins/{message_id}")
    try:
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, message_id)
    except Exception:
        delete_pin_notice(channel_id, message_id)
    return message_id, True, msg


def skipped_recently(st, force):
    if force:
        return False
    last = st.get("last_updated")
    if not last:
        return False
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return False
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - last_dt.astimezone(timezone.utc)
    if age < MIN_INTERVAL:
        remain = MIN_INTERVAL - age
        mins = int(remain.total_seconds() // 60) + (1 if remain.total_seconds() % 60 else 0)
        print(f"skip: last update {int(age.total_seconds() // 60)} min ago (next in ~{mins} min)")
        return True
    return False


def main():
    force = "--force" in sys.argv
    # 🎮 Fortnite leveling (separate data; runs even when the public board is throttled). Never breaks the public board.
    try:
        import fortnite_levels
        fortnite_levels.run(force=force, ml=sys.modules[__name__])
    except Exception as e:
        print(f"fortnite levels error: {type(e).__name__}: {e}")
    st = load_state()
    if skipped_recently(st, force):
        return

    counts = {k: int(v) for k, v in (st.get("counts") or {}).items()}
    last_seen = {k: str(v) for k, v in (st.get("last_seen") or {}).items() if v}
    lb_msg = st.get("leaderboard_message_id")

    members = fetch_members()
    people = [m for m in members if not m["user"].get("bot")]
    import role_boards
    role_boards.reconcile(people, st)
    save_state(st)

    public = public_text_channels()
    public_ids = {c["id"] for c in public}
    channels = all_text_channels()
    for ch in channels:
        seed_last_seen(ch["id"], last_seen)
        time.sleep(0.05)

    scanned = 0
    added = 0
    first_run = not last_seen
    for ch in channels:
        cid = ch["id"]
        after = last_seen.get(cid)
        newest = after
        try:
            for msg in fetch_messages_after(cid, after):
                scanned += 1
                mid = msg["id"]
                if newest is None or int(mid) > int(newest):
                    newest = mid
                if is_human_message(msg):
                    user_id = msg["author"]["id"]
                    if cid in public_ids and cid not in FORTNITE_ONLY:
                        # 🎮│fort-chat counts only toward the separate Fortnite leveling (fortnite_levels.py)
                        counts[user_id] = counts.get(user_id, 0) + 1
                        added += 1
                    role_boards.count_message(user_id, mid, st)
        except RuntimeError as e:
            if "HTTP 403" in str(e) or "HTTP 404" in str(e):
                print(f"warn: skip #{ch.get('name')} ({cid}): {e}")
                continue
            raise
        if newest:
            last_seen[cid] = newest
        time.sleep(0.15)
    member_ids = {m["user"]["id"] for m in people}
    names = {m["user"]["id"]: display_name(m) for m in people}
    save_member_names(names)
    member_avatars = {m["user"]["id"]: member_avatar_url(m) for m in people}
    save_member_avatars(member_avatars)

    early_granted = 0
    for member in people:
        user_id = member["user"]["id"]
        if counts.get(user_id, 0) < EARLY_ACCESS_MESSAGES:
            continue
        if EARLY_ACCESS not in (member.get("roles") or []):
            req("PUT", f"/guilds/{G}/members/{user_id}/roles/{EARLY_ACCESS}")
            member.setdefault("roles", []).append(EARLY_ACCESS)
            early_granted += 1
            print(f"early access: {names.get(user_id, user_id)} ({user_id}) at {counts[user_id]} messages")

    ranked = [
        (user_id, count)
        for user_id, count in counts.items()
        if user_id in member_ids and count > 0
    ]
    ranked.sort(key=lambda row: (-row[1], int(row[0])))
    top = ranked[:10]
    rows = [
        (i, names.get(user_id, user_id), count)
        for i, (user_id, count) in enumerate(top, start=1)
    ]

    now = datetime.now(timezone.utc)
    image_bytes = render_leaderboard(rows, now)
    level_up = find_level_up(channels)
    lb_msg, created, posted = post_or_edit_image(level_up["id"], lb_msg, image_bytes)

    st = {
        "counts": counts,
        "last_seen": last_seen,
        "last_updated": now.isoformat(),
        "leaderboard_message_id": lb_msg,
        "level_up_channel_id": level_up["id"],
        "role_boards": st.get("role_boards") or {},
        "role_xp": st.get("role_xp") or {},
        "role_since": st.get("role_since") or {},
    }
    save_state(st)

    # Per-role leaderboards (own counters from role grant onward); never breaks the public board.
    try:
        import role_boards
        st["role_boards"] = role_boards.refresh(sys.modules[__name__], counts, people, names, now, st)
        save_state(st)
    except Exception as e:
        print(f"role boards error: {type(e).__name__}: {e}")

    # Level-ups (replaces the Assistance bot's "Level Up!" posts); never breaks the leaderboard.
    try:
        import levels
        avatars = {}
        for m in people:
            u = m["user"]
            if u.get("avatar"):
                avatars[u["id"]] = f"https://cdn.discordapp.com/avatars/{u['id']}/{u['avatar']}.png?size=128"
        for uid, lv in levels.check(counts, names, avatars, member_ids):
            print(f"level-up: {names.get(uid, uid)} -> Level {lv}")
    except Exception as e:
        print(f"levels error: {type(e).__name__}: {e}")

    ch_names = {c["id"]: c.get("name") for c in channels}
    print(f"force={force} first_run={first_run} channels={len(public)} scanned={scanned} added={added} early_access={early_granted} text={len(channels)}")
    print("channels: " + ", ".join(f"#{ch_names.get(c['id'], c['id'])}" for c in public))
    print(f"leaderboard_message_id={lb_msg} created={created} #public-leaderboard={level_up['id']}")
    image_url = ""
    try:
        image_url = ((((posted or {}).get("embeds") or [{}])[0]).get("image") or {}).get("url") or ""
    except Exception:
        image_url = ""
    if image_url:
        print(f"image_url={image_url}")
    for place, name, count in rows:
        print(f"  {place}. {name} {count}")
    if not rows:
        print("  (no current members with counted messages)")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
