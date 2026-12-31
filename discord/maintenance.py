#!/usr/bin/env python3
"""Server-wide maintenance freeze/unfreeze.

Owner-only 🔒/🔓 reactions on the #server-control panel, plus
--freeze / --unfreeze / --status. Safe to run every 15 minutes.

Voice-channel freeze is refused while maintenance is on; this script
saves and restores every overwrite exactly so it cannot clobber a
pre-existing VC-freeze state.
"""
from __future__ import annotations
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter, ImageFont

G = "1465029066401779815"
A = "https://discord.com/api/v10"
MARK = "1516119617980989466"
BOT_USER = "1572385649699328010"
GROK_ROLE = "1572387840774381639"
ADMIN_ROLE = "1477990595736899634"
MOD_ROLE = "1572407906169782353"
ADMIN_CAT = "1577838637666664510"  # TGC 🔒 Bot System (admin channels moved to Ghost HQ)
CONTROL_CH = "1577838375782842378"
def TEST_CONTROL_CH():
    """Current #🧪test-control id; test-access owns its overwrites so maintenance never freezes it."""
    try:
        return str(json.load(open("/data/discord/test_access.json")).get("channel") or "") or None
    except Exception:
        return None

ASK_GROK_NAMES = ("🤖ask-grok", "🤖-ask-grok", "🤖│ask-grok")

def ASK_GROK_CH():
    """Ghost HQ #🤖ask-grok id. This script must never freeze, unfreeze, or rewrite its overwrites."""
    try:
        return str(json.load(open("/data/discord/askgrok_channel.json")).get("channel_id") or "") or None
    except Exception:
        return None

def is_askgrok_channel(ch):
    cid = str((ch.get("id") if isinstance(ch, dict) else ch) or "")
    aid = ASK_GROK_CH()
    if aid and cid == aid:
        return True
    if isinstance(ch, dict) and (ch.get("name") or "") in ASK_GROK_NAMES:
        return True
    return False

def is_verify_channel(ch):
    """#✅│verify was deleted; skip it if a leftover ever reappears, and never recreate it."""
    cid = str(ch.get("id") or "")
    if (ch.get("name") or "") in ("✅verify", "✅│verify") or str(ch.get("id") or "") == "1573607187044114573":
        return True
    try:
        vid = str(json.load(open("/data/discord/verify.json")).get("channel") or "") or ""
    except Exception:
        vid = ""
    return bool(vid) and cid == vid

STATE = "/data/discord/maintenance.json"
ICON_PATH = "/data/discord/art/server-icon.png"
BANNER_ART = "/data/discord/art/maintenance-banner.png"
BANNER_WORKSPACE = "/workspace/maintenance-banner.png"
POP = "/data/discord/fonts/Poppins"
TZ = ZoneInfo("America/New_York")
STAFF_ROLES = {ADMIN_ROLE, MOD_ROLE}
VIEW_ROLE = "1572705372140212324"  # 🧪 Admin View: channel access only, never server settings
HELPER_ROLE = "1572407907427815599"
TEST_USER = "1572421845968224266"
UPDATE_GROK_ROLE = "1572668405583057082"
ENFORCER_ROLE = "1572676899744915602"
FULL_ACCESS_ROLE = "1572431172133453844"
BOT_ROLES = {GROK_ROLE, UPDATE_GROK_ROLE, ENFORCER_ROLE}

ADD_REACTIONS = 1 << 6
VIEW = 1 << 10
SEND = 1 << 11
MANAGE_MESSAGES = 1 << 13
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ = 1 << 16
CONNECT = 1 << 20
SPEAK = 1 << 21
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
SEND_MESSAGES_IN_THREADS = 1 << 38

LOCK_BITS = (
    VIEW
    | SEND
    | ADD_REACTIONS
    | CONNECT
    | CREATE_PUBLIC_THREADS
    | CREATE_PRIVATE_THREADS
    | SEND_MESSAGES_IN_THREADS
)
# "Allow everything" on a member overwrite so the Owner can keep working.
MARK_ALLOW = (1 << 53) - 1
GROK_ALLOW = (
    VIEW
    | SEND
    | READ
    | ADD_REACTIONS
    | CONNECT
    | SPEAK
    | EMBED_LINKS
    | ATTACH_FILES
    | MANAGE_MESSAGES
    | CREATE_PUBLIC_THREADS
    | CREATE_PRIVATE_THREADS
    | SEND_MESSAGES_IN_THREADS
)
MAINT_EVERYONE_ALLOW = VIEW | READ
MAINT_EVERYONE_DENY = (
    SEND
    | ADD_REACTIONS
    | CREATE_PUBLIC_THREADS
    | CREATE_PRIVATE_THREADS
    | SEND_MESSAGES_IN_THREADS
    | CONNECT
)
GOLD = 0xF1C40F

H = {
    "Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": "GhostBot (local, 1.0)",
}



MAINT_NAMES = ("🚧-maintenance", "🚧│maintenance", "🚨-code-red", "🚨│code-red")
MAINT_IDS = {"1578560286703624373"}

PANELS_REMOVED_FLAG = "/data/discord/panels_removed.json"
def panels_removed():
    """True once the #server-control button/reaction panels were replaced by Owner-only slash commands."""
    try:
        return bool(json.load(open(PANELS_REMOVED_FLAG)).get("removed"))
    except Exception:
        return False


def code_red_active():
    try:
        return bool(json.load(open("/data/discord/code_red.json")).get("active"))
    except Exception:
        return False

def code_blue_active():
    try:
        return bool(json.load(open("/data/discord/code_blue.json")).get("active"))
    except Exception:
        return False


def is_frozen(st=None):
    """True while Server Maintenance is on. Safe to call from other scripts."""
    if st is not None:
        return bool(st.get("frozen"))
    try:
        return bool(json.load(open(STATE)).get("frozen"))
    except Exception:
        return False


def panel_action_allowed(uid):
    """During maintenance, only the Owner may use control panels (Administrator bypasses overwrites)."""
    if str(uid) == MARK:
        return True
    return not is_frozen()


def is_panel_channel_id(cid):
    cid = str(cid or "")
    return cid == CONTROL_CH or cid == (TEST_CONTROL_CH() or "")


def is_panel_channel(ch):
    return is_panel_channel_id(ch["id"] if isinstance(ch, dict) else ch)


# Owner-only panel buttons. The code buttons run exactly the same commands as typing the words
# in #server-control (gateway.py uses CODE_CMDS too).
PANEL_EMOJIS = ("🔒", "🔓", "🟢", "🔵")
CODE_EMOJIS = {"🟢": "codegreen", "🔵": "codeblue"}
CODE_CMDS = {
    "codered": ["flock", "/data/tmp/lock-code_red.py", "timeout", "600", "python3", "code_red.py", "--request"],
    "codegreen": ["flock", "/data/tmp/lock-code_red.py", "timeout", "600", "python3", "code_red.py", "--green"],
    "codeblue": ["flock", "/data/tmp/lock-code_blue.py", "timeout", "120", "python3", "code_blue.py"],
}


def launch_code(cmd):
    """Start code red / green / blue detached (it waits for this script's lock to be released)."""
    import subprocess
    subprocess.Popen(CODE_CMDS[cmd], cwd="/data/discord", stdin=subprocess.DEVNULL,
                     stdout=open("/data/tmp/gateway_runs.log", "a"), stderr=subprocess.STDOUT,
                     close_fds=True, start_new_session=True)


def maint_name():
    return "🚧│maintenance"  # layout rename; MAINT_NAMES still accepts the old name

def maint_topic():
    return "The Owner is updating Ghost Squad 👻. Please wait here."


def req(method, path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    url = A + path if path.startswith("/") else path
    for attempt in range(8):
        r = urllib.request.Request(url, method=method, headers=H, data=data)
        try:
            raw = urllib.request.urlopen(r, timeout=timeout).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            err_body = e.read()
            if e.code == 429 and attempt < 7:
                retry = e.headers.get("Retry-After") or e.headers.get("retry-after")
                try:
                    wait = float(retry)
                except (TypeError, ValueError):
                    try:
                        wait = float(json.loads(err_body.decode() or "{}").get("retry_after", 1))
                    except Exception:
                        wait = 1
                time.sleep(wait + 0.2)
                continue
            text = err_body.decode("utf-8", "replace") if err_body else ""
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {text[:800]}") from None
        except (TimeoutError, ConnectionError, urllib.error.URLError):
            # Transient network blip: retry repeatable calls; never repeat a POST (could double-post).
            if method == "POST" or attempt >= 3:
                raise
            time.sleep(1 + attempt)


def req_multipart(method, path, payload, filename, file_bytes, content_type="image/png"):
    boundary = "----GhostBotFormBoundary7MA4YWxkTrZu0gW"
    buf = bytearray()
    buf.extend(f"--{boundary}\r\n".encode())
    buf.extend(b'Content-Disposition: form-data; name="payload_json"\r\n\r\n')
    buf.extend(json.dumps(payload).encode())
    buf.extend(b"\r\n")
    buf.extend(f"--{boundary}\r\n".encode())
    buf.extend(
        f'Content-Disposition: form-data; name="files[0]"; filename="{filename}"\r\n'.encode()
    )
    buf.extend(f"Content-Type: {content_type}\r\n\r\n".encode())
    buf.extend(file_bytes)
    buf.extend(b"\r\n")
    buf.extend(f"--{boundary}--\r\n".encode())
    headers = {
        "Authorization": H["Authorization"],
        "User-Agent": H["User-Agent"],
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    url = A + path if path.startswith("/") else path
    for attempt in range(8):
        r = urllib.request.Request(url, method=method, headers=headers, data=bytes(buf))
        try:
            raw = urllib.request.urlopen(r, timeout=60).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            err_body = e.read()
            if e.code == 429 and attempt < 7:
                retry = e.headers.get("Retry-After") or e.headers.get("retry-after")
                try:
                    wait = float(retry)
                except (TypeError, ValueError):
                    try:
                        wait = float(json.loads(err_body.decode() or "{}").get("retry_after", 1))
                    except Exception:
                        wait = 1
                time.sleep(wait + 0.2)
                continue
            text = err_body.decode("utf-8", "replace") if err_body else ""
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {text[:800]}") from None


def load_state():
    st = {}
    if os.path.exists(STATE):
        try:
            raw = open(STATE).read().strip()
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    st = parsed
        except (json.JSONDecodeError, OSError):
            st = {}
    st.setdefault("frozen", False)
    st.setdefault("originals", {})
    st.setdefault("guild_settings", None)
    st.setdefault("panel_channel", CONTROL_CH)
    st.setdefault("panel_message", None)
    st.setdefault("maintenance_channel", None)
    st.setdefault("maintenance_message", None)
    st.setdefault("last_changed", None)
    return st


def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)
    os.chmod(STATE, 0o644)


def now_et():
    return datetime.now(TZ)


def now_et_label(dt=None):
    dt = dt or now_et()
    return dt.strftime("%a, %b %d, %Y, %I:%M %p ET").replace(" 0", " ")


def format_changed(value):
    if not value:
        return "Not yet"
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return now_et_label(dt.astimezone(TZ))
    except Exception:
        return str(value)


def norm_ow(ow):
    return {
        "id": str(ow["id"]),
        "type": int(ow["type"]),
        "allow": str(int(ow.get("allow") or 0)),
        "deny": str(int(ow.get("deny") or 0)),
    }


def ow_key(ow):
    return (int(ow["type"]), str(ow["id"]))


def ow_signature(overwrites):
    sig = []
    for ow in overwrites or []:
        n = norm_ow(ow)
        sig.append((n["type"], n["id"], int(n["allow"]), int(n["deny"])))
    return sorted(sig)


def list_channels():
    return req("GET", f"/guilds/{G}/channels") or []


def get_guild():
    return req("GET", f"/guilds/{G}")


def member_role_ids(guild=None):
    guild = guild or get_guild()
    ids = set()
    for role in guild.get("roles") or []:
        rid = str(role["id"])
        if rid in STAFF_ROLES or rid == GROK_ROLE or rid == VIEW_ROLE:
            continue
        ids.add(rid)
    ids.add(G)  # @everyone
    return ids


def is_admin_area(ch):
    if is_askgrok_channel(ch):
        return True
    if str(ch["id"]) in {ADMIN_CAT, CONTROL_CH, TEST_CONTROL_CH()}:
        return True
    if str(ch.get("parent_id") or "") == ADMIN_CAT:
        return True
    return False


def icon_url(guild=None):
    guild = guild or get_guild()
    icon = guild.get("icon")
    if not icon:
        return None
    ext = "gif" if str(icon).startswith("a_") else "png"
    return f"https://cdn.discordapp.com/icons/{G}/{icon}.{ext}?size=128"


# --- banner art ----------------------------------------------------------

def _font(name, size):
    return ImageFont.truetype(f"{POP}/{name}", size)


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _circle_icon(size, ring=8):
    raw = Image.open(ICON_PATH).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    canvas = Image.new("RGBA", (size + ring * 2, size + ring * 2), (0, 0, 0, 0))
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([ring - 10, ring - 10, ring + size + 9, ring + size + 9], fill=(155, 80, 255, 160))
    glow = glow.filter(ImageFilter.GaussianBlur(8))
    canvas = Image.alpha_composite(canvas, glow)
    ImageDraw.Draw(canvas).ellipse(
        [ring - 4, ring - 4, ring + size + 3, ring + size + 3],
        outline=(155, 80, 255, 230),
        width=4,
    )
    canvas.paste(raw, (ring, ring), mask)
    return canvas


def _draw_wrench(d, x, y, s, color=(241, 196, 15)):
    d.polygon(
        [
            (x + s * 0.20, y + s * 0.72),
            (x + s * 0.30, y + s * 0.82),
            (x + s * 0.78, y + s * 0.34),
            (x + s * 0.68, y + s * 0.24),
        ],
        fill=color,
    )
    d.polygon(
        [
            (x + s * 0.58, y + s * 0.10),
            (x + s * 0.90, y + s * 0.10),
            (x + s * 0.90, y + s * 0.28),
            (x + s * 0.78, y + s * 0.28),
            (x + s * 0.78, y + s * 0.20),
            (x + s * 0.70, y + s * 0.20),
            (x + s * 0.70, y + s * 0.32),
            (x + s * 0.52, y + s * 0.18),
        ],
        fill=color,
    )
    d.polygon(
        [
            (x + s * 0.62, y + s * 0.38),
            (x + s * 0.92, y + s * 0.42),
            (x + s * 0.88, y + s * 0.56),
            (x + s * 0.70, y + s * 0.52),
            (x + s * 0.66, y + s * 0.62),
            (x + s * 0.50, y + s * 0.46),
        ],
        fill=color,
    )


def _draw_controller(d, x, y, s, color=(241, 196, 15)):
    d.rounded_rectangle([x + s * 0.08, y + s * 0.30, x + s * 0.92, y + s * 0.72], radius=s * 0.22, fill=color)
    d.ellipse([x + s * 0.02, y + s * 0.48, x + s * 0.28, y + s * 0.88], fill=color)
    d.ellipse([x + s * 0.72, y + s * 0.48, x + s * 0.98, y + s * 0.88], fill=color)
    dark = (22, 10, 40)
    cx, cy = x + s * 0.30, y + s * 0.50
    w = s * 0.06
    d.rectangle([cx - w * 2.2, cy - w * 0.7, cx + w * 2.2, cy + w * 0.7], fill=dark)
    d.rectangle([cx - w * 0.7, cy - w * 2.2, cx + w * 0.7, cy + w * 2.2], fill=dark)
    bx, by = x + s * 0.70, y + s * 0.50
    r = s * 0.055
    for dx, dy in ((0, -1.3), (0, 1.3), (-1.3, 0), (1.3, 0)):
        d.ellipse(
            [bx + dx * r * 2 - r, by + dy * r * 2 - r, bx + dx * r * 2 + r, by + dy * r * 2 + r],
            fill=dark,
        )


def _draw_bell(d, x, y, s, color=(241, 196, 15)):
    d.pieslice([x + s * 0.22, y + s * 0.16, x + s * 0.78, y + s * 0.78], 180, 0, fill=color)
    d.rectangle([x + s * 0.22, y + s * 0.46, x + s * 0.78, y + s * 0.70], fill=color)
    d.rounded_rectangle([x + s * 0.16, y + s * 0.68, x + s * 0.84, y + s * 0.78], radius=s * 0.04, fill=color)
    d.ellipse([x + s * 0.44, y + s * 0.08, x + s * 0.56, y + s * 0.22], fill=color)
    d.ellipse([x + s * 0.44, y + s * 0.76, x + s * 0.56, y + s * 0.90], fill=color)


def render_banner(path=None):
    import math

    W, H = 1280, 720
    BG_TOP, BG_BOT = (12, 6, 22), (22, 10, 40)
    PURPLE = (155, 80, 255)
    PURPLE_DIM = (92, 48, 170)
    GOLD_RGB = (241, 196, 15)
    WHITE = (245, 242, 255)
    SUB = (214, 200, 245)
    FOOT = (180, 168, 210)

    im = Image.new("RGB", (W, H), BG_BOT)
    px = im.load()
    for y in range(H):
        col = _lerp(BG_TOP, BG_BOT, y / (H - 1))
        for x in range(W):
            nx = (x - W / 2) / (W / 2)
            ny = (y - H / 2) / (H / 2)
            r = math.sqrt(nx * nx + ny * ny * 0.7)
            px[x, y] = _lerp(col, (6, 3, 12), min(1.0, r * 0.55))

    def add_orb(base, cx, cy, radius, color, alpha=70):
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        for i, a in enumerate((alpha, alpha // 2, alpha // 5)):
            rr = radius + i * 40
            d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(*color, a))
        overlay = overlay.filter(ImageFilter.GaussianBlur(40))
        return Image.alpha_composite(base.convert("RGBA"), overlay)

    im = add_orb(im, W // 2, 110, 160, (120, 60, 230), 70)
    im = add_orb(im, 180, 500, 180, (80, 30, 160), 40)
    im = add_orb(im, 1100, 600, 160, (80, 30, 160), 40)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 6], fill=(*PURPLE, 255))
    d.rectangle([0, H - 6, W, H], fill=(*GOLD_RGB, 255))

    icon = _circle_icon(168, ring=12)
    im.alpha_composite(icon, ((W - icon.size[0]) // 2, 28))
    d = ImageDraw.Draw(im)

    f_title = _font("Poppins-Bold.ttf", 64)
    f_sub = _font("Poppins-SemiBold.ttf", 32)
    f_item = _font("Poppins-Medium.ttf", 30)
    f_foot = _font("Poppins-Regular.ttf", 22)
    f_brand = _font("Poppins-SemiBold.ttf", 18)

    brand = "GHOST SQUAD"
    bb = d.textbbox((0, 0), brand, font=f_brand)
    d.text(((W - (bb[2] - bb[0])) / 2, 218), brand, font=f_brand, fill=PURPLE)

    title = "Server Under Maintenance"
    bb = d.textbbox((0, 0), title, font=f_title)
    d.text(((W - (bb[2] - bb[0])) / 2, 242), title, font=f_title, fill=WHITE)

    sub = "Ghost Squad is getting an upgrade!"
    tiny = _circle_icon(40, ring=3)
    bb = d.textbbox((0, 0), sub, font=f_sub)
    tw = bb[2] - bb[0]
    total = tw + 14 + tiny.size[0]
    sx = int((W - total) / 2)
    sy = 326
    d.text((sx, sy), sub, font=f_sub, fill=SUB)
    im.alpha_composite(tiny, (sx + tw + 14, sy + 4))
    d = ImageDraw.Draw(im)

    items = [
        ("wrench", "New features and channels are being added"),
        ("controller", "Everything will be back shortly"),
        ("bell", "Stay tuned for the big reveal!"),
    ]
    card_w, card_h = 860, 196
    card_x, card_y = (W - card_w) // 2, 390
    card = Image.new("RGBA", (card_w, card_h), (28, 16, 52, 210))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle([0, 0, card_w - 1, card_h - 1], radius=22, outline=(*PURPLE_DIM, 220), width=2)
    cd.rectangle([0, 18, 6, card_h - 18], fill=(*GOLD_RGB, 255))
    im.alpha_composite(card, (card_x, card_y))
    d = ImageDraw.Draw(im)

    icon_box = 40
    for i, (kind, text) in enumerate(items):
        iy = card_y + 22 + i * 56
        ix = card_x + 36
        d.ellipse([ix, iy, ix + icon_box, iy + icon_box], fill=(48, 24, 84, 255), outline=(*GOLD_RGB, 255), width=2)
        if kind == "wrench":
            _draw_wrench(d, ix + 4, iy + 4, icon_box - 8, GOLD_RGB)
        elif kind == "controller":
            _draw_controller(d, ix + 4, iy + 4, icon_box - 8, GOLD_RGB)
        else:
            _draw_bell(d, ix + 4, iy + 4, icon_box - 8, GOLD_RGB)
        d.text((ix + icon_box + 16, iy + 2), text, font=f_item, fill=WHITE)

    footer = (
        "Thanks for your patience — check YouTube @Youtube_ghost8 "
        "and TikTok @tiktok_ghost28 while you wait"
    )
    bb = d.textbbox((0, 0), footer, font=f_foot)
    d.text(((W - (bb[2] - bb[0])) / 2, 610), footer, font=f_foot, fill=FOOT)

    out = im.convert("RGB")
    destinations = {BANNER_ART}
    if path:
        destinations.add(path)
    try:
        os.makedirs("/workspace", exist_ok=True)
        destinations.add(BANNER_WORKSPACE)
    except Exception:
        pass
    for dest in destinations:
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        out.save(dest, "PNG", optimize=True)
    return BANNER_ART if os.path.exists(BANNER_ART) else path or BANNER_WORKSPACE


# --- permissions ---------------------------------------------------------

def frozen_overwrites(originals, roles_to_hide):
    by = {ow_key(o): deepcopy(o) for o in originals}
    # @everyone and every non-staff / non-Grok role: hide and lock.
    for rid in roles_to_hide:
        key = (0, str(rid))
        if key in by:
            ow = by[key]
            allow = int(ow["allow"]) & ~LOCK_BITS
            deny = int(ow["deny"]) | LOCK_BITS
            ow["allow"] = str(allow)
            ow["deny"] = str(deny)
        else:
            by[key] = {"id": str(rid), "type": 0, "allow": "0", "deny": str(LOCK_BITS)}
    # Existing member overwrites: hide everyone but the Owner.
    for key, ow in list(by.items()):
        typ, oid = key
        if typ == 1 and oid != MARK:
            allow = int(ow["allow"]) & ~LOCK_BITS
            deny = int(ow["deny"]) | LOCK_BITS
            ow["allow"] = str(allow)
            ow["deny"] = str(deny)
    # Grok bot role stays allowed.
    if (0, GROK_ROLE) in by:
        ow = by[(0, GROK_ROLE)]
        allow = int(ow["allow"]) | GROK_ALLOW
        deny = int(ow["deny"]) & ~GROK_ALLOW
        ow["allow"] = str(allow)
        ow["deny"] = str(deny)
    else:
        by[(0, GROK_ROLE)] = {"id": GROK_ROLE, "type": 0, "allow": str(GROK_ALLOW), "deny": "0"}
    # Admin View keeps read+send (and voice connect) even while the server is frozen. No manage bits.
    av_allow = VIEW | SEND | READ | ADD_REACTIONS | CONNECT | SPEAK
    if (0, VIEW_ROLE) in by:
        ow = by[(0, VIEW_ROLE)]
        ow["allow"] = str(int(ow["allow"]) | av_allow)
        ow["deny"] = str(int(ow["deny"]) & ~av_allow)
    else:
        by[(0, VIEW_ROLE)] = {"id": VIEW_ROLE, "type": 0, "allow": str(av_allow), "deny": "0"}
    # Owner member overwrite: allow everything.
    if (1, MARK) in by:
        ow = by[(1, MARK)]
        ow["allow"] = str(int(ow["allow"]) | MARK_ALLOW)
        ow["deny"] = str(int(ow["deny"]) & ~MARK_ALLOW)
    else:
        by[(1, MARK)] = {"id": MARK, "type": 1, "allow": str(MARK_ALLOW), "deny": "0"}
    return [by[k] for k in sorted(by)]


def maintenance_channel_overwrites():
    return [
        {
            "id": G,
            "type": 0,
            "allow": str(MAINT_EVERYONE_ALLOW),
            "deny": str(MAINT_EVERYONE_DENY),
        },
        {"id": GROK_ROLE, "type": 0, "allow": str(GROK_ALLOW), "deny": "0"},
        {"id": ADMIN_ROLE, "type": 0, "allow": str(VIEW | READ | SEND), "deny": "0"},
        {"id": MOD_ROLE, "type": 0, "allow": str(VIEW | READ | SEND), "deny": "0"},
        {"id": VIEW_ROLE, "type": 0, "allow": str(VIEW | READ | SEND), "deny": "0"},
        {"id": MARK, "type": 1, "allow": str(MARK_ALLOW), "deny": "0"},
    ]


def panel_frozen_overwrites(originals, channel_id):
    """Owner-only access on control panels during maintenance.

    #server-control and other panel channels: only the Owner (and bots) can view/use them.
    #🧪test-control: Admin and Moderator may VIEW and read history, but cannot send or react.
    Originals are saved by do_freeze and restored exactly on unfreeze.
    """
    by = {ow_key(o): deepcopy(o) for o in originals}
    hide_bits = LOCK_BITS
    hide_roles = {G, ADMIN_ROLE, MOD_ROLE, HELPER_ROLE, VIEW_ROLE, FULL_ACCESS_ROLE}
    for rid in hide_roles:
        key = (0, str(rid))
        if key in by:
            ow = by[key]
            ow["allow"] = str(int(ow["allow"]) & ~hide_bits)
            ow["deny"] = str(int(ow["deny"]) | hide_bits)
        else:
            by[key] = {"id": str(rid), "type": 0, "allow": "0", "deny": str(hide_bits)}
    for key, ow in list(by.items()):
        typ, oid = key
        if typ == 1 and oid != MARK:
            ow["allow"] = str(int(ow["allow"]) & ~hide_bits)
            ow["deny"] = str(int(ow["deny"]) | hide_bits)
        elif typ == 0 and oid not in hide_roles | BOT_ROLES:
            ow["allow"] = str(int(ow["allow"]) & ~hide_bits)
            ow["deny"] = str(int(ow["deny"]) | hide_bits)
    for brid in BOT_ROLES:
        key = (0, brid)
        if key in by:
            ow = by[key]
            ow["allow"] = str(int(ow["allow"]) | GROK_ALLOW)
            ow["deny"] = str(int(ow["deny"]) & ~GROK_ALLOW)
        else:
            by[key] = {"id": brid, "type": 0, "allow": str(GROK_ALLOW), "deny": "0"}
    if (1, MARK) in by:
        ow = by[(1, MARK)]
        ow["allow"] = str(int(ow["allow"]) | MARK_ALLOW)
        ow["deny"] = str(int(ow["deny"]) & ~MARK_ALLOW)
    else:
        by[(1, MARK)] = {"id": MARK, "type": 1, "allow": str(MARK_ALLOW), "deny": "0"}
    if str(channel_id) == (TEST_CONTROL_CH() or ""):
        SEND = 1 << 11
        # Allow anyone who can view #🧪test-control to type in chat during maintenance
        for ow in by.values():
            ow["deny"] = str(int(ow["deny"]) & ~SEND)
        staff_see = VIEW | READ | SEND
        staff_deny = hide_bits & ~staff_see
        for rid in (ADMIN_ROLE, MOD_ROLE):
            key = (0, rid)
            if key in by:
                ow = by[key]
                ow["allow"] = str((int(ow["allow"]) | staff_see) & ~staff_deny)
                ow["deny"] = str((int(ow["deny"]) | staff_deny) & ~staff_see)
            else:
                by[key] = {"id": rid, "type": 0, "allow": str(staff_see), "deny": str(staff_deny)}
    return [by[k] for k in sorted(by)]


def apply_overwrites(channel_id, overwrites):
    try:
        req("PATCH", f"/channels/{channel_id}", {"permission_overwrites": overwrites})
    except RuntimeError as e:
        if "HTTP 404" not in str(e): raise  # a VC Maker channel deleted mid-run is fine


def apply_many(jobs, current=None):
    """jobs: list of (channel_id, overwrites). Skips ones already matching; runs in parallel."""
    from concurrent.futures import ThreadPoolExecutor
    todo = []
    for cid, ow in jobs:
        if current is not None and cid in current and ow_signature(current[cid].get("permission_overwrites")) == ow_signature(ow):
            continue
        todo.append((cid, ow))
    if todo:
        with ThreadPoolExecutor(max_workers=20) as ex:
            list(ex.map(lambda j: apply_overwrites(*j), todo))
    return len(todo)


def channel_exists(channel_id):
    if not channel_id:
        return False
    try:
        req("GET", f"/channels/{channel_id}")
        return True
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return False
        raise


def message_exists(channel_id, message_id):
    if not channel_id or not message_id:
        return False
    try:
        req("GET", f"/channels/{channel_id}/messages/{message_id}")
        return True
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return False
        raise


def get_message(channel_id, message_id):
    try:
        return req("GET", f"/channels/{channel_id}/messages/{message_id}")
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return None
        raise


# --- embeds --------------------------------------------------------------

def notice_description():
    return (
        "Ghost Squad 👻 is getting an upgrade! 👻\n\n"
        "🔧 New features and channels are being added\n"
        "🎮 Everything will be back shortly\n"
        "🔔 Stay tuned for the big reveal!\n\n"
        "Thanks for your patience — check YouTube @Youtube_ghost8 "
        "and TikTok @tiktok_ghost28 while you wait"
    )


def notice_embed(st, guild=None, image_url="attachment://maintenance-banner.png"):
    embed = {
        "title": "🚧 Server Under Maintenance",
        "description": notice_description(),
        "color": GOLD,
        "fields": [
            {"name": "Frozen since", "value": format_changed(st.get("last_changed")) if st.get("last_changed") else now_et_label(), "inline": False},
        ],
    }
    thumb = icon_url(guild)
    if thumb:
        embed["thumbnail"] = {"url": thumb}
    if image_url:
        embed["image"] = {"url": image_url}
    return embed


def panel_embed(st):
    frozen = bool(st.get("frozen"))
    status = "🔒 Frozen" if frozen else "🔓 Open"
    return {
        "title": "🔒 Server Maintenance",
        "description": (
            "🔒 Freeze the whole server for maintenance.\n"
            "🔓 Unfreeze the server.\n"
            "🟢 Code green: ends code blue (@everyone all-clear only if maintenance was on).\n"
            "🔵 Code blue: quietly turns off every #🧪test-control password, the Owner's too. Only the Owner is told.\n\n"
            "Only the Owner's reactions count. The Owner can also type code green or code blue here."
        ),
        "color": GOLD if frozen else 0x9B59B6,
        "fields": [
            {"name": "Status", "value": status, "inline": True},
            {"name": "Last changed", "value": format_changed(st.get("last_changed")), "inline": True},
            {"name": "Codes", "value": ("🔵 Code blue: **on**" if code_blue_active() else "🔵 Code blue: off"), "inline": False},
        ],
    }


# --- control channel / panel --------------------------------------------

def rename_control_channel(channel_id):
    try:
        ch = req("GET", f"/channels/{channel_id}")
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return False
        raise
    body = {}
    if ch.get("name") not in ("server-control", "🎛️│server-control", "🎛️server-control"):
        body["name"] = "🎛️│server-control"
    topic = (
        "Owner-only controls. 🧊/🔥 voice freeze. 🔒/🔓 server maintenance."
    )
    if ch.get("topic") != topic:
        body["topic"] = topic
    if body:
        req("PATCH", f"/channels/{channel_id}", body)
    return True


def add_reactions(channel_id, message_id, emojis):
    for emoji in emojis:
        enc = urllib.parse.quote(emoji)
        try:
            req("PUT", f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}/@me")
        except RuntimeError:
            pass


def post_and_pin_panel(st, channel_id):
    msg = req(
        "POST",
        f"/channels/{channel_id}/messages",
        {"embeds": [panel_embed(st)], "allowed_mentions": {"parse": []}},
    )
    try:
        req("PUT", f"/channels/{channel_id}/pins/{msg['id']}")
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, msg["id"])
    except RuntimeError:
        pass
    add_reactions(channel_id, msg["id"], PANEL_EMOJIS)
    st["panel_channel"] = channel_id
    st["panel_message"] = msg["id"]
    save_state(st)
    return msg


def ensure_panel(st):
    if panels_removed():
        return "removed"
    ch_id = st.get("panel_channel") or CONTROL_CH
    if not channel_exists(ch_id):
        # Fall back to any text channel in the Admin category named server-control or vc-control.
        found = None
        for ch in list_channels():
            if ch.get("parent_id") == ADMIN_CAT and ch["type"] == 0 and ch["name"] in (
                "server-control",
                "🎛️│server-control",
                "🎛️server-control",
                "vc-control",
            ):
                found = ch["id"]
                break
        if not found:
            raise RuntimeError("control channel is missing; not creating a second Admin channel automatically")
        ch_id = found
        st["panel_channel"] = ch_id
        st["panel_message"] = None
    rename_control_channel(ch_id)
    st["panel_channel"] = ch_id
    msg_id = st.get("panel_message")
    msg = get_message(ch_id, msg_id) if msg_id else None
    if not msg:
        post_and_pin_panel(st, ch_id)
        return "reposted"
    add_missing_reactions(ch_id, msg)
    return "ok"


def add_missing_reactions(ch_id, msg):
    """Add only the panel buttons the bot hasn't put on yet (one GET instead of a PUT per emoji)."""
    mine = {(r.get("emoji") or {}).get("name") for r in (msg.get("reactions") or []) if r.get("me")}
    add_reactions(ch_id, msg["id"], [e for e in PANEL_EMOJIS if e not in mine])


def update_panel(st):
    if panels_removed():
        return
    ch_id = st.get("panel_channel")
    msg_id = st.get("panel_message")
    if not ch_id or not msg_id:
        return
    try:
        req(
            "PATCH",
            f"/channels/{ch_id}/messages/{msg_id}",
            {"embeds": [panel_embed(st)], "allowed_mentions": {"parse": []}},
        )
        msg = get_message(ch_id, msg_id)
        if msg:
            add_missing_reactions(ch_id, msg)
    except RuntimeError:
        pass


def ack_panel(frozen, st=None):
    if panels_removed():
        return False
    """Instant status flip on the #server-control embed. Does not write state or repair reactions."""
    st = st or load_state()
    view = dict(st)
    view["frozen"] = bool(frozen)
    view["last_changed"] = now_et().isoformat()
    ch_id = view.get("panel_channel") or CONTROL_CH
    msg_id = view.get("panel_message")
    if not ch_id or not msg_id:
        return False
    try:
        req(
            "PATCH",
            f"/channels/{ch_id}/messages/{msg_id}",
            {"embeds": [panel_embed(view)], "allowed_mentions": {"parse": []}},
        )
        return True
    except RuntimeError:
        return False


def reaction_users(channel_id, message_id, emoji):
    enc = urllib.parse.quote(emoji)
    users, after = [], None
    while True:
        q = f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}?limit=100"
        if after:
            q += f"&after={after}"
        batch = req("GET", q) or []
        users.extend(batch)
        if len(batch) < 100:
            break
        after = batch[-1]["id"]
    return users


def delete_reaction(channel_id, message_id, emoji, user_id):
    enc = urllib.parse.quote(emoji)
    try:
        req("DELETE", f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}/{user_id}")
    except RuntimeError:
        pass


def check_panel(st):
    """Handle 🔒/🔓 and 🟢/🔵 on the control panel. Only the Owner's reactions trigger an action."""
    if panels_removed():
        return None
    ch_id = st.get("panel_channel")
    msg_id = st.get("panel_message")
    if not ch_id or not msg_id:
        return None
    mark_lock = False
    mark_unlock = False
    try:
        msg = get_message(ch_id, msg_id) or {}
        tapped = {(r.get("emoji") or {}).get("name") for r in (msg.get("reactions") or [])
                  if r.get("count", 0) > (1 if r.get("me") else 0)}
    except RuntimeError:
        tapped = set(PANEL_EMOJIS)
    for emoji, cmd in CODE_EMOJIS.items():
        # Backup for code green / code blue taps (gateway.py normally handles them instantly).
        if emoji not in tapped:
            continue
        try:
            users = reaction_users(ch_id, msg_id, emoji)
        except RuntimeError:
            continue
        for u in users:
            uid = u["id"]
            if uid == MARK:
                delete_reaction(ch_id, msg_id, emoji, MARK)
                print("panel tap", emoji, "->", cmd)
                launch_code(cmd)
            elif uid != BOT_USER:
                delete_reaction(ch_id, msg_id, emoji, uid)
    for emoji, flag in (("🔒", "lock"), ("🔓", "unlock")):
        if emoji not in tapped:
            continue
        try:
            users = reaction_users(ch_id, msg_id, emoji)
        except RuntimeError:
            continue
        ids = {u["id"] for u in users}
        if MARK in ids:
            if flag == "lock":
                mark_lock = True
            else:
                mark_unlock = True
            delete_reaction(ch_id, msg_id, emoji, MARK)
        for u in users:
            uid = u["id"]
            if uid not in (MARK, BOT_USER):
                delete_reaction(ch_id, msg_id, emoji, uid)
    if mark_unlock:
        return "unfreeze"
    if mark_lock:
        return "freeze"
    return None


# --- maintenance channel / guild landing --------------------------------

def banner_bytes():
    path = render_banner()
    with open(path, "rb") as f:
        return f.read()


def post_or_update_notice(st, channel_id, guild=None, force_upload=False):
    banner = banner_bytes()
    existing = None
    if st.get("maintenance_message") and not force_upload:
        existing = get_message(channel_id, st["maintenance_message"])
    image_url = "attachment://maintenance-banner.png"
    if existing:
        img = (existing.get("embeds") or [{}])[0].get("image") or {}
        if img.get("url") and not force_upload:
            # Reuse the already-hosted image; still allow field updates.
            embed = notice_embed(st, guild=guild, image_url=img["url"])
            try:
                req(
                    "PATCH",
                    f"/channels/{channel_id}/messages/{existing['id']}",
                    {"embeds": [embed], "allowed_mentions": {"parse": []}},
                )
                return existing
            except RuntimeError:
                pass
        embed = notice_embed(st, guild=guild, image_url=image_url)
        msg = req_multipart(
            "PATCH",
            f"/channels/{channel_id}/messages/{existing['id']}",
            {"embeds": [embed], "allowed_mentions": {"parse": []}},
            "maintenance-banner.png",
            banner,
        )
        st["maintenance_message"] = msg["id"]
        return msg
    embed = notice_embed(st, guild=guild, image_url=image_url)
    msg = req_multipart(
        "POST",
        f"/channels/{channel_id}/messages",
        {"embeds": [embed], "allowed_mentions": {"parse": []}},
        "maintenance-banner.png",
        banner,
    )
    try:
        req("PUT", f"/channels/{channel_id}/pins/{msg['id']}")
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, msg["id"])
    except RuntimeError:
        pass
    st["maintenance_message"] = msg["id"]
    return msg


def ensure_maintenance_channel(st, guild=None, notice=True):
    ch_id = st.get("maintenance_channel")
    if ch_id and not channel_exists(ch_id):
        ch_id = None
        st["maintenance_channel"] = None
        st["maintenance_message"] = None
    if not ch_id:
        # Reuse a leftover channel with the same name if a previous run failed mid-way.
        for ch in list_channels():
            if (ch.get("name") in MAINT_NAMES or str(ch.get("id")) in MAINT_IDS) and not ch.get("parent_id") and ch["type"] == 0:
                ch_id = ch["id"]
                break
    if not ch_id:
        ch = req(
            "POST",
            f"/guilds/{G}/channels",
            {
                "name": maint_name(),
                "type": 0,
                "position": 0,
                "topic": maint_topic(),
                "permission_overwrites": maintenance_channel_overwrites(),
            },
        )
        ch_id = ch["id"]
        time.sleep(0.2)
    else:
        req(
            "PATCH",
            f"/channels/{ch_id}",
            {
                "name": maint_name(),
                "parent_id": None,
                "position": 0,
                "topic": maint_topic(),
                "permission_overwrites": maintenance_channel_overwrites(),
            },
        )
        time.sleep(0.15)
    # Force it to the very top in case Discord assigned a later position.
    try:
        req("PATCH", f"/channels/{ch_id}", {"position": 0, "parent_id": None})
    except RuntimeError:
        pass
    st["maintenance_channel"] = ch_id
    if notice:
        post_or_update_notice(st, ch_id, guild=guild)
    return ch_id


def set_landing_channels(maintenance_id):
    req(
        "PATCH",
        f"/guilds/{G}",
        {"system_channel_id": maintenance_id, "rules_channel_id": maintenance_id},
    )


def restore_landing_channels(settings):
    if not settings:
        return
    body = {
        "system_channel_id": settings.get("system_channel_id"),
        "rules_channel_id": settings.get("rules_channel_id"),
    }
    req("PATCH", f"/guilds/{G}", body)


# --- freeze / unfreeze ---------------------------------------------------

def do_freeze(st):
    already = bool(st.get("frozen"))
    prev_ids = set(st.get("originals") or {})
    guild = get_guild()
    roles_hide = member_role_ids(guild)
    channels = list_channels()
    maint_id = st.get("maintenance_channel")

    # Save exact originals first, and never overwrite ones from a previous freeze.
    for ch in channels:
        cid = str(ch["id"])
        if maint_id and cid == str(maint_id):
            continue
        if (ch.get("name") in MAINT_NAMES or str(ch.get("id")) in MAINT_IDS) and not ch.get("parent_id"):
            continue
        if is_admin_area(ch) and not is_panel_channel(ch):
            continue
        if is_verify_channel(ch):
            continue
        if cid not in st["originals"]:
            st["originals"][cid] = [norm_ow(o) for o in ch.get("permission_overwrites") or []]

    if not st.get("guild_settings"):
        st["guild_settings"] = {
            "system_channel_id": guild.get("system_channel_id"),
            "rules_channel_id": guild.get("rules_channel_id"),
        }

    if not st.get("last_changed") or not already:
        st["last_changed"] = now_et().isoformat()

    # Create the public landing channel first (no banner yet) so members have
    # somewhere to go, then lock everything else immediately.
    need_notice = False
    if already and maint_id and any(str(c["id"]) == str(maint_id) for c in channels):
        pass
    else:
        maint_id = ensure_maintenance_channel(st, guild=guild, notice=False)
        need_notice = True

    applied = 0
    jobs = []
    new_locked = 0
    channels = list_channels()  # refresh after channel create
    for ch in channels:
        cid = str(ch["id"])
        if cid == str(maint_id):
            continue
        if is_admin_area(ch) and not is_panel_channel(ch):
            continue
        if is_verify_channel(ch):
            continue
        if cid not in st["originals"]:
            st["originals"][cid] = [norm_ow(o) for o in ch.get("permission_overwrites") or []]
            new_locked += 1
        if is_panel_channel(ch):
            jobs.append((cid, panel_frozen_overwrites(st["originals"][cid], cid)))
        else:
            jobs.append((cid, frozen_overwrites(st["originals"][cid], roles_hide)))
        applied += 1
    apply_many(jobs, {str(c["id"]): c for c in channels})

    if need_notice:
        try:
            post_or_update_notice(st, maint_id, guild=guild)
        except Exception as e:
            print("maintenance notice failed:", e, flush=True)

    if not already:
        set_landing_channels(maint_id)

    st["frozen"] = True
    added = len(set(st["originals"]) - prev_ids)
    if already and added and not (not already):
        st["last_changed"] = now_et().isoformat()
    elif already and added:
        st["last_changed"] = now_et().isoformat()
    return applied, already, added


def do_unfreeze(st):
    if not st.get("frozen") and not st.get("originals") and not st.get("maintenance_channel"):
        return 0, 0, False

    # Restore landing channels first so Discord will let us delete 🚧-maintenance
    # (it cannot be deleted while it is the rules/system channel).
    restore_landing_channels(st.get("guild_settings"))

    current = {str(c["id"]): c for c in list_channels()}
    restored = 0
    missing = 0
    maint_id = str(st.get("maintenance_channel") or "")
    jobs = []
    for cid, original in list(st["originals"].items()):
        if cid == maint_id:
            continue
        if is_askgrok_channel(current.get(cid) or {"id": cid}):
            continue
        if cid not in current:
            missing += 1
            continue
        jobs.append((cid, original))
        restored += 1
    apply_many(jobs, current)

    # Delete the maintenance channel (and any leftover with the same name).
    to_delete = set()
    if maint_id:
        to_delete.add(maint_id)
    for ch in current.values():
        if (ch.get("name") in MAINT_NAMES or str(ch["id"]) in MAINT_IDS) and not ch.get("parent_id") and ch["type"] == 0:
            to_delete.add(str(ch["id"]))
    import case_guard
    to_delete = {c for c in to_delete if not case_guard.is_protected(c, (current.get(c) or {}).get("name"), (current.get(c) or {}).get("parent_id"))}
    for cid in to_delete:
        try:
            req("DELETE", f"/channels/{cid}")
            time.sleep(0.15)
        except RuntimeError as e:
            if "HTTP 404" not in str(e):
                # Try once more after a short wait in case of a slow guild patch.
                time.sleep(1)
                try:
                    req("DELETE", f"/channels/{cid}")
                except RuntimeError as e2:
                    if "HTTP 404" not in str(e2):
                        raise

    st["originals"] = {}
    st["guild_settings"] = None
    st["maintenance_channel"] = None
    st["maintenance_message"] = None
    st["frozen"] = False
    st["last_changed"] = now_et().isoformat()
    save_state(st)   # write "frozen": false first, so the lockdown check below sees maintenance is off
    try:
        # Member/test-account access paused during maintenance is synced again now that the server is open.
        import verify_lock
        if verify_lock.gate_on():
            verify_lock.ensure_lockdown()
            verify_lock.sync_all()
    except Exception as e:
        print("verify lockdown after unfreeze failed:", type(e).__name__, str(e)[:150], flush=True)
    return restored, missing, True


TEXT_CHAT = "1465047758410088701"


def announce(channel_id, title, desc, color, icon=None):
    try:
        m = req("POST", f"/channels/{channel_id}/messages", {
            "content": "@everyone",
            "embeds": [{"title": title, "description": desc, "color": color}],
            "allowed_mentions": {"parse": ["everyone"]},
        })
        try:
            add_reactions(channel_id, m["id"], ["✅"])
        except Exception as e:
            print("reaction failed:", e, file=sys.stderr)
        return m
    except RuntimeError as e:
        print("announce failed:", e, file=sys.stderr)
        return None


def run_action(st, action):
    if action == "freeze":
        n, already, added = do_freeze(st)
        save_state(st)
        update_panel(st)
        if already and not added:
            return f"already frozen ({n} channels locked)"
        if already and added:
            return f"already frozen, locked {added} new channel(s)"
        a = announce(st["maintenance_channel"], "🚧 The server is down for maintenance",
                     "The Owner is upgrading Ghost Squad 👻 right now. 🔧\n\n"
                     "All channels are hidden for a little while. Hang tight here and you'll get a ping the moment we're back online! 👻",
                     GOLD, "check-gold.png")
        try:
            import test_password
            dm = test_password.rotate_random()
        except Exception as e:
            dm = False
        try:
            import admin_log
            admin_log.activity(f"🔒 **Server maintenance turned ON** — {n} channels frozen. A new random test-panel password was " + ("DM'd to the Owner." if dm else "NOT DM'd (DM failed)."), admin_log.GOLD)
        except Exception: pass
        return f"froze {n} channels, " + ("announced" if a else "announce failed") + (", new password DM'd" if dm else ", password DM failed")
    if action == "unfreeze":
        n, missing, changed = do_unfreeze(st)
        save_state(st)
        update_panel(st)
        if not changed:
            return "already open"
        extra = f", skipped {missing} deleted" if missing else ""
        try:
            import admin_log
            admin_log.activity(f"🔓 **Server maintenance turned OFF** — {n} channels restored{extra}.", admin_log.GREEN)
        except Exception: pass
        a = announce(TEXT_CHAT, "✅ The server is back online!",
                     "Maintenance is finished and every channel is open again. 🎉\n\n"
                     "Go check out what's new and jump back in! 👻",
                     0x2ECC71)
        if a:
            st["online_notice"] = {"channel": TEXT_CHAT, "id": a["id"], "delete_at": time.time() + 12 * 3600}
            save_state(st)
        return f"unfroze {n} channels{extra}, " + ("announced" if a else "announce failed")
    return "no action"


def status_text(st):
    n = len(st.get("originals") or {})
    flag = "🔒 Frozen" if st.get("frozen") else "🔓 Open"
    return f"{flag} (saved originals: {n}; last changed: {format_changed(st.get('last_changed'))})"


def main():
    st = load_state()
    args = [a for a in sys.argv[1:] if a.startswith("--")]
    if "--banner" in args:
        path = render_banner()
        print("banner", path)
        return
    if "--status" in args:
        ensure_panel(st)
        save_state(st)
        update_panel(st)
        print(status_text(st))
        return
    if "--freeze" in args:
        print(run_action(st, "freeze"))
        print(status_text(st))
        return
    if "--unfreeze" in args:
        print(run_action(st, "unfreeze"))
        print(status_text(st))
        return

    # Default / watch mode (used by the 15-minute routine).
    panel = ensure_panel(st)
    results = [f"panel {panel}"]
    note = st.get("online_notice")
    if note and time.time() >= note.get("delete_at", 0):
        try:
            import case_guard; case_guard.check_message_delete(note['channel'])
            req("DELETE", f"/channels/{note['channel']}/messages/{note['id']}")
        except RuntimeError as e:
            if "HTTP 404" not in str(e):
                raise
        st["online_notice"] = None
        results.append("deleted back-online notice")
    action = check_panel(st)
    if action:
        results.append("panel " + run_action(st, action))
    elif st.get("frozen"):
        # Only do a full resync when a new lockable channel has appeared, so the
        # watch loop does not hold the panel lock for a 45-channel pass every cycle.
        known = set(st.get("originals") or {})
        maint_id = str(st.get("maintenance_channel") or "")
        new_ch = False
        try:
            for ch in list_channels():
                cid = str(ch["id"])
                if cid == maint_id or ((ch.get("name") in MAINT_NAMES or str(cid) in MAINT_IDS) and not ch.get("parent_id")):
                    continue
                if is_admin_area(ch) and not is_panel_channel(ch):
                    continue
                if is_verify_channel(ch):
                    continue
                if cid not in known:
                    new_ch = True
                    break
        except Exception:
            new_ch = True
        if new_ch:
            n, already, added = do_freeze(st)
            update_panel(st)
            results.append(f"synced freeze on {n} channels" + (f" ({added} new)" if added else ""))
        else:
            results.append("no commands")
    else:
        results.append("no commands")
    save_state(st)
    print("; ".join(results) + "; " + status_text(st))


if __name__ == "__main__":
    main()
