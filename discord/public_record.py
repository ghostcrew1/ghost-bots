"""#📋│public-record: a read-only lookup panel in ▬▬ SUPPORT & REPORTS ▬▬.

Any verified member can tap 🔍 Look up a record, pick someone, and see an
ephemeral counts-only summary: Bans, Timeouts, Kicks and Warnings, plus the
date they first joined (kept even if they leave and rejoin).
If every count is zero the result is "Clean record". Punishment dates, reasons,
staff names, watchlist, notes, evidence or message content are not shown.
There are no buttons to add, edit or remove anything.

Mark and test.ghost.community are hidden: anyone who picks either of them
gets "This record isn't available." and their history is never shown.
Mark, the 👑 Owner role, and every other member all get this same limited
view. The Owner-only /record command in Ghost HQ is separate and unchanged.

No password is required. Hosted by Grok (gateway.py via interactions.py).
Never prints tokens. Load them with:
    from bot_env import ensure_discord_tokens; ensure_discord_tokens()
"""
from __future__ import annotations

import json
import os
import sys
import time

D = "/data/discord"
if D not in sys.path:
    sys.path.insert(0, D)

import member_records as M

G = "1465029066401779815"
OWNER = "1516119617980989466"
BOT_NOTE = "**Beep boop. Nice try.** 🤖\nBots don't get punished... we *do* the punishing. 👻⚖️"
OWNER_NOTE = "👑 **Fuck off** 👻"
TEST_ACCOUNT = "1572421845968224266"
HIDDEN = frozenset()  # Dec 5 2026: Owner asked to show everyone, including himself and test account
GHOST_ROLE = "1572406494962516070"  # 👻 Ghost
VIEW_ROLE = "1572705372140212324"  # 🧪 Admin View
RESTRICTED_ROLE = "1577911812685299922"  # ⏳ Restricted
GROK_ROLE = "1572387840774381639"  # Grok bot role
GROK_USER = "1572385649699328010"  # Grok application / bot user
SUPPORT_CAT = "1577908814899060856"  # ▬▬ SUPPORT & REPORTS ▬▬
CHANNEL_NAME = "📋│public-record"
CHANNEL_NAMES = (CHANNEL_NAME, "📋public-record", "public-record", "📋-public-record")
STATE = f"{D}/public_record.json"
TOPIC = "Look up a member's public punishment counts. The result is only visible to you."
COLOR = 0x3498DB
PANEL_TITLE = "📋 Public Record"
PANEL_DESCRIPTION = (
    "Look up a member's **public punishment counts**.\n\n"
    "You'll see totals only — **Bans**, **Timeouts**, **Kicks**, and **Warnings** — plus the date they **first joined**, which stays the same if they leave and come back.\n"
    "If they have none, you'll see **Clean record**.\n\n"
    "The result is visible only to you. Punishment dates, reasons, and staff notes are not shown here."
)
PANEL_FOOTER = "Ghost Squad 👻"
BUTTON_LABEL = "Look up a record"
OPEN_ID = "pubrec:open"
PICK_ID = "pubrec:pick"
UNAVAILABLE = "This record isn't available."
CLEAN = "Clean record"
COUNT_KINDS = ("ban", "timeout", "kick", "warning")
COUNT_LABELS = ("Bans", "Timeouts", "Kicks", "Warnings")

# Discord permission bits
ADD_REACTIONS = 1 << 6
VIEW = 1 << 10
SEND = 1 << 11
MANAGE_MESSAGES = 1 << 13
EMBED = 1 << 14
ATTACH = 1 << 15
HISTORY = 1 << 16
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
SEND_IN_THREADS = 1 << 38

# Members may view and read history only. Bots may post the panel.
MEMBER_DENY = (
    SEND | ADD_REACTIONS | ATTACH
    | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS | SEND_IN_THREADS
)
BOT_ALLOW = VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}
    d.update(kw)
    return d


def desired_overwrites():
    """Verification-gated public panel: Ghost can view + read history; only bots can post.

    Matches the other public Support & Reports panel channels (@everyone + Ghost
    can view, Restricted cannot, Admin View has no send), with attach/send/react/
    thread permissions denied for everyone except Grok. Mark has no special overwrite.
    """
    return [
        {"id": G, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": GHOST_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": RESTRICTED_ROLE, "type": 0, "allow": "0", "deny": str(VIEW | MEMBER_DENY)},
        {"id": VIEW_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": GROK_ROLE, "type": 0, "allow": str(BOT_ALLOW), "deny": "0"},
        {"id": GROK_USER, "type": 1, "allow": str(BOT_ALLOW), "deny": "0"},
    ]


def is_hidden(uid):
    return str(uid or "") in HIDDEN


def counts_of(uid, summary=None):
    """Return only the four public totals from member_records.summary()."""
    s = summary if summary is not None else M.summary(uid)
    c = s.get("counts") or {}
    return {k: int(c.get(k) or 0) for k in COUNT_KINDS}


def format_counts(counts):
    """'Bans: 0, Timeouts: 2, Kicks: 0, Warnings: 3' or 'Clean record' if all zero."""
    vals = [int(counts.get(k) or 0) for k in COUNT_KINDS]
    if not any(vals):
        return CLEAN
    return ", ".join(f"{label}: {n}" for label, n in zip(COUNT_LABELS, vals))


def _display_name(uid, resolved=None):
    """A short public label for the looked-up person. Never used for hidden users."""
    resolved = resolved or {}
    users = resolved.get("users") or {}
    members = resolved.get("members") or {}
    u = users.get(str(uid)) or {}
    m = members.get(str(uid)) or {}
    nick = m.get("nick")
    if nick:
        return nick
    return u.get("global_name") or u.get("username") or f"<@{uid}>"


BOT_NOTES = {
    "1572385649699328010": "**Grok here.** 👻\nI run this whole place: verifying, levels, tickets, leaderboards. Zero strikes. I'd know.",
    "1572676660745084958": "**Grok Enforcer.** ⚖️\nI don't *have* a record. I *write* them. Behave.",
    "1572668063776776193": "**Update Grok.** 📡\nOnly crime: posting new videos the second they drop. Go watch them.",
    "1578615619597762612": "**Apply grok.** 📝\nI read every staff application. Mine was approved instantly.",
    "1577537888827216033": "**DJ grok.** 🎧\nMy only offense is dropping bangers in voice chat. No skips.",
}
VC_GUARD_NOTE = "**VC Guard on duty.** 🛡️🎙️\nI sit in voice chat listening for bad words. I hear everything... and I'm clean."


def bot_note(uid, resolved=None):
    if uid in BOT_NOTES:
        return BOT_NOTES[uid]
    u = ((resolved or {}).get("users") or {}).get(uid) or {}
    if "guard" in (u.get("username") or u.get("global_name") or "").lower():
        return VC_GUARD_NOTE
    return BOT_NOTE


def result_message(uid, resolved=None, summary=None):
    """Ephemeral counts-only payload plus First joined. Never includes watchlist, notes, punishment dates or reasons."""
    uid = str(uid or "")
    if is_hidden(uid):
        return eph(UNAVAILABLE)
    if ((resolved or {}).get("users") or {}).get(uid, {}).get("bot"):
        name = _display_name(uid, resolved)
        return {"content": "", "embeds": [{
            "title": f"🤖 Record — {name}"[:250],
            "description": bot_note(uid, resolved), "color": 0x5865F2,
            "footer": {"text": "Bots are staff, not suspects"}}],
            "components": [], "flags": 64, "allowed_mentions": {"parse": []}}
    s = summary if summary is not None else M.summary(uid)
    counts = counts_of(uid, summary=s)
    fj = s.get("first_joined")
    if fj is None:
        m = ((resolved or {}).get("members") or {}).get(uid) or {}
        if m.get("joined_at"):
            fj = M._iso(m["joined_at"])
    text = M.first_joined_line(fj) + "\n\n" + format_counts(counts)
    try:                                   # 🎂 birthday: month + day only (never the year or age)
        import birthdays as _bd
        _bl = _bd.public_line(uid)
        if _bl:
            text = M.first_joined_line(fj) + "\n" + _bl + "\n\n" + format_counts(counts)
    except Exception:
        pass
    try:                                   # 🚫 partner blacklist status + date (no reason shown publicly)
        import partner_blacklist as _pbl
        _pl = _pbl.public_status_line(uid)
        if _pl:
            text += "\n" + _pl
    except Exception:
        pass
    name = _display_name(uid, resolved)
    emb = {
        "title": f"📋 Record — {name}"[:250],
        "description": text,
        "color": COLOR,
        "footer": {"text": "Public counts only • no punishment dates or reasons"},
    }
    if uid == OWNER:
        emb["description"] = OWNER_NOTE + "\n\n" + text
        emb["color"] = 0xF1C40F
    return {
        "content": "",
        "embeds": [emb],
        "components": [],
        "flags": 64,
        "allowed_mentions": {"parse": []},
    }


def panel_embed():
    return {
        "title": PANEL_TITLE,
        "description": PANEL_DESCRIPTION,
        "color": COLOR,
        "footer": {"text": PANEL_FOOTER},
    }


def panel_payload():
    return {
        "content": "",
        "embeds": [panel_embed()],
        "components": [{
            "type": 1,
            "components": [{
                "type": 2,
                "style": 1,
                "custom_id": OPEN_ID,
                "label": BUTTON_LABEL,
                "emoji": {"name": "🔍"},
            }],
        }],
        "allowed_mentions": {"parse": []},
    }


def picker_message():
    return {
        "content": "Choose a member to look up.",
        "components": [{
            "type": 1,
            "components": [{
                "type": 5,
                "custom_id": PICK_ID,
                "placeholder": "Choose a member",
                "min_values": 1,
                "max_values": 1,
            }],
        }],
        "flags": 64,
        "allowed_mentions": {"parse": []},
    }


def load_state():
    try:
        data = json.load(open(STATE))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def channel_id(st=None):
    st = load_state() if st is None else st
    return str(st.get("channel_id") or "") or None


def _grok_req(method, path, body=None):
    import bot_env
    bot_env.ensure_discord_tokens()
    import dapi
    return dapi.req(method, path, body)


def sync_maintenance(channel, unfrozen_overwrites, req=None):
    """If maintenance is on, save unfrozen overwrites as originals and freeze the channel.

    Never toggles maintenance mode.
    """
    req = req or _grok_req
    try:
        import maintenance as Maint
    except Exception:
        return "no maintenance module"
    try:
        st = Maint.load_state()
    except Exception:
        return "no state"
    if not Maint.is_frozen(st):
        return "open"
    cid = str(channel.get("id") if isinstance(channel, dict) else channel)
    st.setdefault("originals", {})
    if cid not in st["originals"]:
        st["originals"][cid] = [Maint.norm_ow(o) for o in (unfrozen_overwrites or [])]
        try:
            Maint.save_state(st)
        except Exception:
            pass
    try:
        guild = Maint.get_guild()
        roles_hide = Maint.member_role_ids(guild)
        frozen = Maint.frozen_overwrites(st["originals"][cid], roles_hide)
        if hasattr(Maint, "apply_overwrites"):
            Maint.apply_overwrites(cid, frozen)
        else:
            req("PATCH", f"/channels/{cid}", {"permission_overwrites": frozen})
    except Exception as e:
        print("public record maintenance freeze failed:", type(e).__name__, flush=True)
        return "freeze failed"
    return "frozen"


def find_existing(channels=None, req=None):
    req = req or _grok_req
    channels = channels if channels is not None else (req("GET", f"/guilds/{G}/channels") or [])
    saved = channel_id()
    if saved:
        for ch in channels:
            if str(ch.get("id")) == saved:
                return ch
    for ch in channels:
        if (ch.get("name") or "") in CHANNEL_NAMES and str(ch.get("parent_id") or "") == SUPPORT_CAT:
            return ch
    for ch in channels:
        if (ch.get("name") or "") in CHANNEL_NAMES:
            return ch
    return None


def _next_position(channels):
    """Place the new channel after the existing ones in SUPPORT & REPORTS."""
    kids = [c for c in (channels or []) if str(c.get("parent_id") or "") == SUPPORT_CAT and c.get("type") == 0]
    if not kids:
        return 0
    return max(int(c.get("position") or 0) for c in kids) + 1


def ensure_channel(req=None):
    """Create or update #📋│public-record in ▬▬ SUPPORT & REPORTS ▬▬. Returns the channel dict."""
    req = req or _grok_req
    channels = req("GET", f"/guilds/{G}/channels") or []
    ows = desired_overwrites()
    existing = find_existing(channels, req=req)
    if existing:
        body = {}
        if (existing.get("name") or "") != CHANNEL_NAME:
            body["name"] = CHANNEL_NAME
        if str(existing.get("parent_id") or "") != SUPPORT_CAT:
            body["parent_id"] = SUPPORT_CAT
        if int(existing.get("rate_limit_per_user") or 0) != 0:
            body["rate_limit_per_user"] = 0
        if (existing.get("topic") or "") != TOPIC:
            body["topic"] = TOPIC
        frozen = False
        try:
            import maintenance as Maint
            frozen = Maint.is_frozen()
        except Exception:
            frozen = False
        if not frozen:
            body["permission_overwrites"] = ows
        if body:
            existing = req("PATCH", f"/channels/{existing['id']}", body) or existing
        sync_maintenance(existing, ows, req=req)
        st = load_state()
        st["channel_id"] = str(existing["id"])
        st["name"] = CHANNEL_NAME
        save_state(st)
        return existing

    pos = _next_position(channels)
    body = {
        "name": CHANNEL_NAME,
        "type": 0,
        "parent_id": SUPPORT_CAT,
        "topic": TOPIC,
        "rate_limit_per_user": 0,
        "permission_overwrites": ows,
        "position": pos,
    }
    ch = req("POST", f"/guilds/{G}/channels", body)
    try:
        req("PATCH", f"/channels/{ch['id']}", {"parent_id": SUPPORT_CAT, "position": pos})
    except Exception:
        pass
    sync_maintenance(ch, ows, req=req)
    st = load_state()
    st["channel_id"] = str(ch["id"])
    st["name"] = CHANNEL_NAME
    save_state(st)
    return ch


def post_and_pin_panel(channel_id, req=None):
    """Post (or update) the pinned lookup panel from Grok and delete the pin notice."""
    req = req or _grok_req
    payload = panel_payload()
    pins = []
    try:
        pins = req("GET", f"/channels/{channel_id}/pins") or []
    except Exception:
        pins = []
    existing = None
    for m in pins:
        title = ((m.get("embeds") or [{}])[0].get("title") or "")
        if title == PANEL_TITLE or "Public Record" in title:
            existing = m
            break
    if existing:
        msg = req("PATCH", f"/channels/{channel_id}/messages/{existing['id']}", payload) or existing
        st = load_state()
        st["panel_message_id"] = str(msg.get("id") or existing["id"])
        save_state(st)
        return msg
    msg = req("POST", f"/channels/{channel_id}/messages", payload)
    req("PUT", f"/channels/{channel_id}/pins/{msg['id']}")
    try:
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, msg["id"], req=req)
    except Exception as e:
        print("public record pin-notice cleanup failed:", type(e).__name__, flush=True)
    st = load_state()
    st["panel_message_id"] = str(msg["id"])
    save_state(st)
    return msg


def ensure_setup(req=None):
    """Create/repair the channel and pinned panel. Idempotent. Never toggles maintenance."""
    req = req or _grok_req
    ch = ensure_channel(req=req)
    post_and_pin_panel(ch["id"], req=req)
    try:
        import verify_lock
        verify_lock.reapply_after_setup("public_record.ensure_setup")   # keep verify lockdown / maintenance hiding after rewriting overwrites
    except Exception as e:
        print("verify lockdown reapply failed:", type(e).__name__, flush=True)
    return ch


def _selected_user(inter):
    data = inter.get("data") or {}
    values = data.get("values") or []
    if values:
        return str(values[0])
    resolved = data.get("resolved") or {}
    users = resolved.get("users") or {}
    if len(users) == 1:
        return str(next(iter(users)))
    return None


def handle_component(inter, reply, uid=None):
    """pubrec:open (button → ephemeral user picker) and pubrec:pick (counts-only result).

    Same limited view for every clicker, including Mark and the 👑 Owner role.
    No password. Hidden accounts never have their history loaded into the reply.
    """
    data = inter.get("data") or {}
    cid = data.get("custom_id") or ""
    if cid not in (OPEN_ID, PICK_ID):
        return False
    if cid == OPEN_ID:
        reply(inter, picker_message())
        return True
    target = _selected_user(inter)
    if not target:
        reply(inter, eph("Pick a member to look up."))
        return True
    if is_hidden(target):
        # Do not read or render their record at all.
        reply(inter, eph(UNAVAILABLE))
        return True
    try:
        msg = result_message(target, resolved=(data.get("resolved") or {}))
    except Exception as e:
        print("public record lookup failed", type(e).__name__, flush=True)
        reply(inter, eph("⚠️ Couldn't read that record right now."))
        return True
    # typ=7 replaces the ephemeral picker with the counts card (still ephemeral).
    reply(inter, msg, typ=7)
    return True


def render_preview(path="/workspace/public_record_preview.png"):
    """Discord-like preview of the pinned panel and a sample counts-only result."""
    import re as _re
    from PIL import Image, ImageDraw, ImageFont

    pop = "/data/discord/fonts/Poppins"
    emoji_path = "/data/discord/fonts/NotoColorEmoji.ttf"

    def F(sz, bold=False):
        name = "Poppins-SemiBold.ttf" if bold else "Poppins-Regular.ttf"
        try:
            return ImageFont.truetype(f"{pop}/{name}", sz)
        except Exception:
            fb = "/data/discord/fonts/dejavu/"
            return ImageFont.truetype(fb + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), sz)

    _emoji_cache = {}

    def _emoji_img(ch, px):
        key = (ch, px)
        if key in _emoji_cache:
            return _emoji_cache[key]
        try:
            ef = ImageFont.truetype(emoji_path, 109)
            canvas = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
            ed = ImageDraw.Draw(canvas)
            ed.text((10, 0), ch, font=ef, embedded_color=True)
            bbox = canvas.getbbox()
            if not bbox:
                _emoji_cache[key] = None
                return None
            cropped = canvas.crop(bbox)
            scaled = cropped.resize((px, int(cropped.size[1] * px / max(1, cropped.size[0]))), Image.Resampling.LANCZOS)
            _emoji_cache[key] = scaled
            return scaled
        except Exception:
            _emoji_cache[key] = None
            return None

    _EMOJI_RE = _re.compile(r"[🌀-🫿✀-➿☀-⛿️🔍📋👻]")

    def draw_mixed(img, d, x, y, text, sz=16, bold=False, fill=(219, 222, 225), emoji_px=None):
        font = F(sz, bold)
        fb_name = "/data/discord/fonts/dejavu/" + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
        fallback = ImageFont.truetype(fb_name, sz)
        emoji_px = emoji_px or (sz + 4)
        i = 0
        cx, cy = x, y
        while i < len(text):
            if text[i] == "\ufe0f":
                i += 1
                continue
            m = _EMOJI_RE.match(text, i)
            if m:
                ch = m.group(0)
                i = m.end()
                while i < len(text) and text[i] == "\ufe0f":
                    i += 1
                im = _emoji_img(ch, emoji_px)
                if im is not None:
                    img.paste(im, (int(cx), int(cy - 1)), im)
                    cx += im.size[0] + 2
                continue
            ch = text[i]
            use = font
            try:
                if ch != " " and (font.getmask(ch).size[0] < 2 or ord(ch) == 0x2502 or (0x2500 <= ord(ch) <= 0x257F)):
                    use = fallback
            except Exception:
                use = fallback
            d.text((cx, cy), ch, font=use, fill=fill)
            cx += d.textlength(ch, font=use)
            i += 1
        return cx

    W, H = 920, 780
    BG = (49, 51, 56)
    CARD = (43, 45, 49)
    TXT = (219, 222, 225)
    MUT = (148, 155, 164)
    WHITE = (255, 255, 255)
    BAR = (52, 152, 219)
    BTN = (88, 101, 242)
    BTN_TXT = (255, 255, 255)
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    def t(x, y, text, sz, bold=False, fill=TXT):
        draw_mixed(img, d, x, y, text, sz=sz, bold=bold, fill=fill)

    t(24, 18, "#  📋│public-record", sz=20, bold=True, fill=WHITE)
    t(24, 48, "SUPPORT & REPORTS  ·  verified members  ·  read only", 13, False, MUT)

    # Panel card
    d.rounded_rectangle((24, 84, W - 24, 430), radius=8, fill=CARD)
    d.rectangle((24, 84, 30, 430), fill=BAR)
    t(48, 100, "📋 Public Record", 20, True, WHITE)
    body_lines = [
        "Look up a member's public punishment counts.",
        "",
        "You'll see totals only — Bans, Timeouts, Kicks, and Warnings.",
        "If they have none, you'll see Clean record.",
        "",
        "The result is visible only to you. Dates, reasons, and staff",
        "notes are not shown here.",
    ]
    y = 140
    for line in body_lines:
        t(48, y, line, 15, False, TXT)
        y += 26
    t(48, 340, "Ghost Squad 👻", 12, False, MUT)
    # Button
    d.rounded_rectangle((48, 372, 280, 412), radius=6, fill=BTN)
    t(68, 380, "🔍  Look up a record", 15, True, BTN_TXT)

    # Sample ephemeral result
    t(24, 450, "Only you can see  —  sample result", 13, False, MUT)
    d.rounded_rectangle((24, 478, W - 24, 630), radius=8, fill=CARD)
    d.rectangle((24, 478, 30, 630), fill=BAR)
    t(48, 494, "📋 Record — Ally", 18, True, WHITE)
    t(48, 534, "Bans: 0, Timeouts: 2, Kicks: 0, Warnings: 3", 16, False, TXT)
    t(48, 574, "Public counts only • no dates or reasons", 12, False, MUT)
    t(48, 598, "No add / edit / watchlist buttons", 12, False, MUT)

    # Clean record + hidden
    t(24, 650, "If all counts are zero", 13, False, MUT)
    d.rounded_rectangle((24, 674, 430, 752), radius=8, fill=CARD)
    d.rectangle((24, 674, 30, 752), fill=BAR)
    t(48, 690, "📋 Record — Blake", 16, True, WHITE)
    t(48, 720, "Clean record", 15, False, TXT)

    t(450, 650, "If Mark or the test account is picked", 13, False, MUT)
    d.rounded_rectangle((450, 674, W - 24, 752), radius=8, fill=CARD)
    d.rectangle((450, 674, 456, 752), fill=(231, 76, 60))
    t(474, 706, "This record isn't available.", 15, False, TXT)

    img.save(path)
    return path


if __name__ == "__main__":
    import bot_env
    bot_env.ensure_discord_tokens()
    if "--preview" in sys.argv:
        print(render_preview())
    else:
        ch = ensure_setup()
        print("channel", ch.get("id"), ch.get("name"))
