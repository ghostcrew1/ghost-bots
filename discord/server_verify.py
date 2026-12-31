"""✅ Server verification: a picture code typed straight into #✅│verify (NO threads).

Only people who just joined can see/type in the channel: @everyone may view + send, every human role (Ghost and above, Restricted)
has VIEW denied, so the channel disappears the moment someone gets 👻 Ghost. The Owner, Grok and admin roles still see it.
  join (GUILD_MEMBER_ADD) / pending screening finished / 🔐 button -> Grok posts a distorted 5-character picture code mentioning them
  they type the code in the channel (case-insensitive)             -> 👻 Ghost via verify.grant_verified (same role + welcome as before);
                                                                      their message and the code picture are deleted
  wrong code (only 5-char guesses count)                           -> their message and the old picture are deleted, fresh picture; 3 misses
                                                                      -> 5 minute cooldown before the button gives another code
  anything else typed there by a not-yet-verified person           -> deleted (no penalty). Verified people / admins are ignored.
State: server_verify.json (panel id, active codes). verify.json "gate": true turns the gate on (verify.grant_on_join then waits for the code).
No tokens/secrets are stored, logged or printed.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import io, json, math, os, random, re, threading, time, urllib.error, urllib.request, uuid

import dapi
from dapi import G, OWNER

D = "/data/discord"
STATE_FILE = f"{D}/server_verify.json"
CHANNEL_NAME = "✅│verify"
BUTTON_ID = "svcode:get"                          # old button id: kept as an alias of the 13+ button
AGE_OK_ID = "svage:15plus"                      # old green id (15+), still handled
AGE_OK13_ID = "svage:13plus"                    # ✅ I'm 13 or older
UNDER_ID = "svage:under15"                      # old red id (under 15), still handled
UNDER13_ID = "svage:under13"                    # 🚫 I'm under 13
AGE_IDS = (BUTTON_ID, AGE_OK_ID, AGE_OK13_ID)
UNDER_IDS = (UNDER_ID, UNDER13_ID)
UNDER_TEXT = "Ghost Squad is a 13+ community. You're welcome to join once you turn 13!"
KICK_REASON = "Under 13 self-reported in #verify"
STAFF_ROLES = {"1577842508099100813", "1477990595736899634", "1572407906169782353", "1572407907427815599",
               "1572431172133453844", "1572705372140212324"}   # Owner, Admin, Moderator, Helper, Full Access, Admin View
STAFF_PERMS = 8 | (1 << 1) | (1 << 2) | (1 << 5) | (1 << 28)   # Administrator, Kick, Ban, Manage Server, Manage Roles
ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"      # lowercase letters + digits, minus look-alikes l / o / 0 / 1
CODE_LEN = 5
MAX_TRIES = 3
COOLDOWN = 5 * 60
CODE_FILE = "verify-code.png"
FONT_PATHS = ("/data/discord/fonts/dejavu/DejaVuSans-Bold.ttf", "/data/discord/fonts/dejavu/DejaVuSansMono-Bold.ttf")
COLOR = 0x9B59B6
VIEW, SEND, ADD_REACTIONS, ATTACH, EMBED, HISTORY, MANAGE_MESSAGES = 1 << 10, 1 << 11, 1 << 6, 1 << 15, 1 << 14, 1 << 16, 1 << 13
MENTION_EVERYONE, USE_COMMANDS = 1 << 17, 1 << 31
THREADS = (1 << 35) | (1 << 36) | (1 << 38)
GROK_ROLE = "1572387840774381639"
ADMIN_VIEW_ROLE = "1572705372140212324"
TEST_MODE = False                                  # tests: the role grant is skipped, everything else is real
_LOCK = threading.RLock()
api = lambda *a, **k: dapi.req(*a, **k)            # tests replace this
_cache = {"at": 0.0, "id": None}


# ---------------------------------------------------------------- state
def load():
    try:
        d = json.load(open(STATE_FILE))
    except Exception:
        d = {}
    d.setdefault("codes", {}); d.setdefault("panel_id", None)
    return d


def save(st):
    tmp = STATE_FILE + f".tmp{os.getpid()}"
    json.dump(st, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE_FILE)


def channel_id():
    """#✅│verify id (verify.json 'channel'); re-read at most once a minute so gateway messages stay cheap."""
    now = time.time()
    if now - _cache["at"] > 60 or _cache["id"] is None:
        try:
            _cache["id"] = str(json.load(open(f"{D}/verify.json")).get("channel") or "") or ""
        except Exception:
            _cache["id"] = ""
        _cache["at"] = now
    return _cache["id"]


def gate_on():
    try:
        return bool(json.load(open(f"{D}/verify.json")).get("gate"))
    except Exception:
        return False


# ---------------------------------------------------------------- the picture
def new_code():
    return "".join(random.choice(ALPHABET) for _ in range(CODE_LEN))


def _font(sz):
    from PIL import ImageFont
    for p in FONT_PATHS:
        try:
            return ImageFont.truetype(p, sz)
        except Exception:
            continue
    return ImageFont.load_default()


def code_image(code):
    """PNG bytes: the code with slight captcha distortion (tilt, size/colour jitter, wave, arcs, speckle). No empty wave edges."""
    from PIL import Image, ImageDraw, ImageFilter
    W, H, PAD = 460, 150, 8
    img = Image.new("RGB", (W, H))
    px = ImageDraw.Draw(img)
    for y in range(H):                              # dark ghost-purple gradient
        k = y / H
        px.line([(0, y), (W, y)], fill=(int(30 + 22 * k), int(28 + 14 * k), int(52 + 34 * k)))
    for _ in range(420):                            # speckle
        x, y = random.randrange(W), random.randrange(H)
        c = random.randint(60, 130)
        px.point((x, y), fill=(c, c, min(255, c + 40)))
    step = (W - 60) / len(code)
    for i, ch in enumerate(code):
        sz = random.randint(66, 84)
        tile = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        col = random.choice([(120, 255, 214), (255, 214, 102), (170, 200, 255), (255, 150, 190), (200, 255, 130), (235, 235, 255)])
        f = _font(sz)
        bb = td.textbbox((0, 0), ch, font=f)
        td.text(((120 - (bb[2] - bb[0])) / 2 - bb[0], (120 - (bb[3] - bb[1])) / 2 - bb[1]), ch, font=f, fill=col + (255,))
        tile = tile.rotate(random.uniform(-24, 24), resample=Image.BICUBIC, expand=False)
        img.paste(tile, (int(30 + i * step - 60 + step / 2), random.randint(8, 22)), tile)
    for _ in range(5):                              # arcs through the text
        x0, y0 = random.randint(-40, 200), random.randint(10, 100)
        c = random.choice([(255, 255, 255), (150, 160, 255), (255, 180, 120), (120, 255, 200)])
        px.arc((x0, y0, x0 + random.randint(180, 420), y0 + random.randint(50, 130)), random.randint(0, 180), random.randint(181, 360), fill=c, width=2)
    big = Image.new("RGB", (W, H + 2 * PAD))        # mirror-padded so the wave never exposes empty (black) rows
    big.paste(img, (0, PAD))
    big.paste(img.crop((0, 0, W, PAD)).transpose(Image.FLIP_TOP_BOTTOM), (0, 0))
    big.paste(img.crop((0, H - PAD, W, H)).transpose(Image.FLIP_TOP_BOTTOM), (0, H + PAD))
    out = Image.new("RGB", (W, H))
    amp, ph, per = random.uniform(2.5, 4.5), random.uniform(0, 6.28), random.uniform(55, 90)
    for x in range(W):
        dy = int(round(amp * math.sin(2 * math.pi * x / per + ph)))
        out.paste(big.crop((x, PAD - dy, x + 1, PAD - dy + H)), (x, 0))
    out = out.filter(ImageFilter.GaussianBlur(0.55))
    buf = io.BytesIO(); out.save(buf, "PNG")
    return buf.getvalue()


def upload_message(cid, payload, filename, data):
    """POST a message with one attached picture (multipart). Replaced in tests. The token only goes in the header."""
    b = uuid.uuid4().hex
    body = io.BytesIO()
    body.write(f"--{b}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n".encode())
    body.write(json.dumps(payload).encode())
    body.write(f"\r\n--{b}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n".encode())
    body.write(data)
    body.write(f"\r\n--{b}--\r\n".encode())
    r = urllib.request.Request(dapi.API + f"/channels/{cid}/messages", method="POST", data=body.getvalue(),
                               headers={"Authorization": "Bot " + dapi.TOKEN, "Content-Type": f"multipart/form-data; boundary={b}",
                                        "User-Agent": "GhostBot (local, 1.0)"})
    try:
        return json.loads(urllib.request.urlopen(r, timeout=30).read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} upload")


# ---------------------------------------------------------------- channel + panel
# Extra (non-access) roles that do NOT hide #✅│verify: someone holding only these and no 👻 Ghost (e.g. after the
# Dec 14 2026 re-verify) must still see the channel to verify again.
# 🎮 Gamer, 🔴 Stream Pings, 🔔 YouTube Pings, ▶️ YouTube Fam, 🤝 Recruiter, 🎬 Early Access, Partners, 🎂 Birthday (by name)
OPEN_ROLES = {"1572406492890406932", "1572406494010286150", "1572397209700401267", "1572673992370683999",
              "1572411621983391764", "1572636061778051082", "1580169263401017395"}
OPEN_ROLE_NAMES = {"🎂 Birthday"}


def _human_roles(roles):
    """Dec 14, 2026 (Mark): EVERYONE except bots must verify, so #✅│verify hides only from 👻 Ghost (verified) and
    ⏳ Restricted. Staff, test and perk roles without 👻 Ghost still see it. (Old body kept below, unused.)"""
    return [r for r in roles if str(r["id"]) in ("1572406494962516070", "1577911812685299922")]


def _human_roles_old(roles):
    """Every human (not bot-managed, not @everyone, not Administrator) role: they're all 'already in', so the channel hides from them.
    Extra perk/ping roles (OPEN_ROLES) don't count: only 👻 Ghost, ⏳ Restricted, staff and test roles hide the channel."""
    return [r for r in roles if str(r["id"]) != G and not r.get("managed") and not (int(r.get("permissions") or 0) & 8)
            and str(r["id"]) != ADMIN_VIEW_ROLE     # 🧪 Admin View is the Owner's staff-viewer role, managed by the admin-view sync
            and str(r["id"]) not in OPEN_ROLES and r.get("name") not in OPEN_ROLE_NAMES]


def overwrites(roles):
    deny_roles = [{"id": str(r["id"]), "type": 0, "allow": "0", "deny": str(VIEW)} for r in _human_roles(roles)]
    ev_deny = SEND | ADD_REACTIONS | ATTACH | EMBED | MENTION_EVERYONE | USE_COMMANDS | THREADS   # read-only: buttons only
    bot = VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES | ADD_REACTIONS
    return ([{"id": G, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(ev_deny)}] + deny_roles +
            [{"id": GROK_ROLE, "type": 0, "allow": str(bot), "deny": "0"},
             {"id": dapi.APP, "type": 1, "allow": str(bot), "deny": "0"},
             {"id": OWNER, "type": 1, "allow": str(VIEW | SEND | HISTORY | MANAGE_MESSAGES), "deny": "0"}])


def panel_payload():
    return {"embeds": [{"title": "Welcome to Ghost Squad 👻 (13+ Only)", "color": COLOR,
                        "description": ("Ghost Squad is a **13+ community**. Tap **✅ I'm 13 or older** below to confirm your age and unlock the server right away."),
                        "fields": [{"name": "Under 13?", "value": "Tap **🚫 I'm under 13** — you'll receive a polite notice and be removed from the server.", "inline": False},
                                   {"name": "Age Policy", "value": "If we discover that you are under 13 after verifying, you will be permanently banned from the server.", "inline": False}],
                        "footer": {"text": "Grok • Ghost Squad 👻 • Verification"}}],
            "components": [{"type": 1, "components": [
                {"type": 2, "style": 3, "label": "✅ I'm 13 or older", "custom_id": AGE_OK13_ID},
                {"type": 2, "style": 4, "label": "🚫 I'm under 13", "custom_id": UNDER13_ID}]}],
            "allowed_mentions": {"parse": []}}


def ensure_setup():
    """Create/repair #✅│verify (top of the server, no category), its permissions and the pinned panel. Never touches maintenance mode."""
    import verify as V
    roles = api("GET", f"/guilds/{G}/roles", max_wait=60)
    ows = overwrites(roles)
    vs = V.load()
    cid = str(vs.get("channel") or "")
    ch = None
    if cid:
        try:
            ch = api("GET", f"/channels/{cid}")
        except Exception:
            ch = None
    if ch is None:
        ch = api("POST", f"/guilds/{G}/channels", {"name": CHANNEL_NAME, "type": 0, "position": 0, "rate_limit_per_user": 3,
                                                   "topic": "Just joined? Tap ✅ I'm 13 or older to confirm your age and unlock Ghost Squad. 👻",
                                                   "permission_overwrites": ows}, reason="Server verification channel (picture code, in chat)")
    else:
        api("PATCH", f"/channels/{ch['id']}", {"permission_overwrites": ows, "rate_limit_per_user": 3,
                                               "topic": "Just joined? Tap ✅ I'm 13 or older to confirm your age and unlock Ghost Squad. 👻"},
            reason="Server verification channel permissions")
    cid = str(ch["id"])
    vs.update(channel=cid, disabled=False, deleted=False)
    vs.pop("deleted_channel_id", None)
    V.save(vs)
    _cache.update(at=0.0, id=None)
    pins = []
    try:
        pins = api("GET", f"/channels/{cid}/pins") or []
    except Exception:
        pass
    mine = [m for m in pins if any((c.get("custom_id") in AGE_IDS + UNDER_IDS) for r in (m.get("components") or []) for c in (r.get("components") or []))]
    if mine:
        msg = api("PATCH", f"/channels/{cid}/messages/{mine[0]['id']}", panel_payload()) or mine[0]
        created = False
    else:
        msg = api("POST", f"/channels/{cid}/messages", panel_payload())
        api("PUT", f"/channels/{cid}/pins/{msg['id']}")
        created = True
        try:
            import pin_clean
            pin_clean.delete_pin_notices(cid, msg["id"], req=lambda m, p, *a: api(m, p))
        except Exception as e:
            print("verify pin-notice cleanup failed:", type(e).__name__, flush=True)
    with _LOCK:
        st = load(); st["panel_id"] = str(msg["id"]); save(st)
    lock = None
    try:
        import verify_lock
        lock = verify_lock.ensure_lockdown()          # 🔒 unverified humans see only #✅│verify; announcements read-only
        verify_lock.sync_all()                        # verified members' role-only channel access
    except Exception as e:
        print("verify lockdown failed:", type(e).__name__, str(e)[:200], flush=True)
    return {"channel": cid, "panel": str(msg["id"]), "panel_created": created, "lockdown_changed": lock}


# ---------------------------------------------------------------- codes
def _delete(cid, mid):
    if not mid:
        return
    try:
        api("DELETE", f"/channels/{cid}/messages/{mid}")
    except Exception as e:
        if "404" not in str(e):
            print(time.strftime("%H:%M:%S"), "verify delete failed", type(e).__name__, flush=True)


def _later_delete(cid, mid, secs):
    t = threading.Timer(secs, _delete, args=(cid, mid)); t.daemon = True; t.start()


def post_code(uid, tries_left=MAX_TRIES):
    """Delete this person's old picture, post a fresh one mentioning them, remember it. Returns the new code."""
    cid = channel_id()
    code = new_code()
    with _LOCK:
        old = (load()["codes"].get(uid) or {}).get("msg_id")
    _delete(cid, old)
    payload = {"content": f"<@{uid}> 👻 type the **5 characters** from the picture right here in chat to unlock the server. "
                          f"✍️ {tries_left} {'try' if tries_left == 1 else 'tries'} left.",
               "allowed_mentions": {"users": [str(uid)]},
               "embeds": [{"color": COLOR, "image": {"url": f"attachment://{CODE_FILE}"}, "footer": {"text": "Lowercase letters and numbers • Ghost Squad 👻"}}]}
    msg = upload_message(cid, payload, CODE_FILE, code_image(code))
    with _LOCK:
        st = load()
        c = st["codes"].setdefault(uid, {})
        c.update(code=code, msg_id=str(msg["id"]), tries=MAX_TRIES - tries_left, posted=int(time.time()))
        c.pop("cooldown_until", None) if tries_left == MAX_TRIES else None
        save(st)
    return code


def needs_code(member):
    """True for a real person who isn't verified yet (no bot, not restricted, not pending, no Ghost)."""
    import verify as V
    user = member.get("user") or {}
    if user.get("bot") or member.get("bot") or member.get("pending"):
        return False
    roles = [str(r) for r in (member.get("roles") or [])]
    return V.ghost_id() not in roles and V.restricted_role() not in roles


def on_join(member):
    """GUILD_MEMBER_ADD / finished screening: 13+ check. No picture code is posted on join; newcomers must first tap
    ✅ I'm 15 or older — Verify on the pinned panel in #✅│verify to get their code."""
    return None


def on_update(member):
    """GUILD_MEMBER_UPDATE: screening finished. Still no code until they tap ✅ I'm 15 or older — Verify."""
    return on_join(member)


def on_leave(d):
    uid = str(((d or {}).get("user") or {}).get("id") or "")
    with _LOCK:
        st = load(); c = st["codes"].pop(uid, None)
        if c: save(st)
    if c:
        _delete(channel_id(), c.get("msg_id"))


# ---------------------------------------------------------------- button
VERIFIED_TEXT = "✅ Welcome to Ghost Squad 👻! You're verified and the server is unlocked."
ALREADY_TEXT = "✅ You're already verified! For a new member, tapping this unlocks the server right away."


def _refusal(uid, member):
    """Already verified / Owner / bot -> ALREADY_TEXT; restricted -> refusal text; else None."""
    import verify as V
    roles = {str(r) for r in (member.get("roles") or [])}
    user = member.get("user") or {}
    if str(uid) == str(OWNER) or V.ghost_id() in roles or user.get("bot"):
        return ALREADY_TEXT
    if V.restricted_role() in roles:
        return "⛔ Your account is restricted, so it can't be verified here. Please contact the staff."
    return None


def handle_button(inter, reply, uid):
    """✅ I'm 13 or older (or the old button ids): shows the private 🎂 birthday step (Add my birthday / No thanks).
    Either choice then grants 👻 Ghost + the usual welcome (finish_verify). If the birthday step can't be shown,
    verification falls back to the old 1-tap grant so the 13+ flow never breaks.
    Already-verified members and the Owner just get an 'already verified' note."""
    uid = str(uid)
    member = inter.get("member") or {}
    msg = _refusal(uid, member)
    if msg:
        return reply(inter, {"flags": 64, "content": msg, "allowed_mentions": {"parse": []}})
    if BIRTHDAY_STEP:
        try:
            import birthdays
            return reply(inter, birthdays.step_payload("v", 1))
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "verify birthday step failed; 1-tap fallback", type(e).__name__, flush=True)
    return finish_verify(inter, reply, uid)


BIRTHDAY_STEP = True


def finish_verify(inter, reply, uid, note=None):
    """Grant 👻 Ghost + welcome and reply privately. Used by the 🎂 step (both buttons) and the 1-tap fallback."""
    import verify as V
    uid = str(uid)
    member = inter.get("member") or {}
    msg = _refusal(uid, member)
    if msg:
        return reply(inter, {"flags": 64, "content": ((note + "\n") if note else "") + msg, "components": [], "allowed_mentions": {"parse": []}})
    try:
        if TEST_MODE:
            print("verify (test): role grant skipped", flush=True)
        else:
            V.grant_verified(uid)
            try:
                import verify_lock; threading.Thread(target=verify_lock.on_verified, args=(uid,), daemon=True).start()
            except Exception:
                pass
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "verify grant failed", type(e).__name__, str(e)[:200], flush=True)
        return reply(inter, {"flags": 64, "content": "⚠️ I couldn't verify you right now. Please tap the button again in a minute.",
                             "components": [], "allowed_mentions": {"parse": []}})
    def _clear_code():
        with _LOCK:
            st = load()
            if st["codes"].pop(uid, None) is not None:
                save(st)
    threading.Thread(target=_clear_code, daemon=True).start()
    return reply(inter, {"flags": 64, "content": ((note + "\n") if note else "") + VERIFIED_TEXT, "components": [], "allowed_mentions": {"parse": []}})


# ---------------------------------------------------------------- typed messages
def is_verify_message(d):
    cid = channel_id()
    return bool(cid) and str(d.get("channel_id")) == cid and not (d.get("author") or {}).get("bot") and int(d.get("type") or 0) in (0, 19)


def on_message(d):
    """Someone typed in #✅│verify. The channel is read-only now (1-tap buttons only): anything an unverified
    person manages to type is deleted; no picture code is ever posted. Verified people, admins and the Owner are ignored."""
    import verify as V
    cid, mid = str(d.get("channel_id")), d.get("id")
    uid = str((d.get("author") or {}).get("id") or "")
    roles = [str(r) for r in ((d.get("member") or {}).get("roles") or [])]
    if V.ghost_id() in roles or V.restricted_role() in roles or str(d.get("webhook_id") or "") or uid == OWNER:
        return "ignored"
    _delete(cid, mid)
    return "cleaned"


# ---------------------------------------------------------------- 13+ age buttons
def is_protected(uid, member):
    """Owner, staff (staff roles or mod permissions) and bots are never kicked by the under-13 button."""
    member = member or {}
    user = member.get("user") or {}
    if str(uid) == str(OWNER) or user.get("bot") or member.get("bot"):
        return True
    if {str(r) for r in (member.get("roles") or [])} & STAFF_ROLES:
        return True
    try:
        return bool(int(member.get("permissions") or 0) & STAFF_PERMS)
    except Exception:
        return False


def handle_under15(inter, reply, uid):
    """🚫 I'm under 15: polite ephemeral notice (+ DM), then kick — unless the clicker is the Owner, staff or a bot."""
    import verify as V
    member = inter.get("member") or {}
    if is_protected(uid, member):
        return reply(inter, {"flags": 64, "content": "🛡️ Staff check: you're the Owner or staff, so nothing happens to you. "
                                                     "A normal member who taps **🚫 I'm under 13** gets a polite notice and is removed (kicked) from the server.",
                             "allowed_mentions": {"parse": []}})
    if V.ghost_id() in {str(r) for r in (member.get("roles") or [])}:     # already a verified member: never kicked here
        return reply(inter, {"flags": 64, "content": "You're already verified, so nothing happens. " + UNDER_TEXT, "allowed_mentions": {"parse": []}})
    reply(inter, {"flags": 64, "content": UNDER_TEXT, "allowed_mentions": {"parse": []}})
    threading.Thread(target=_under15_bg, args=(str(uid),), daemon=True).start()


def _under15_bg(uid):
    import verify as V
    if str(uid) == str(OWNER):
        return
    try:                                               # re-check the live member before kicking
        m = api("GET", f"/guilds/{G}/members/{uid}") or {}
        if is_protected(uid, m) or V.ghost_id() in {str(r) for r in (m.get("roles") or [])}:
            return
    except Exception:
        pass
    try:
        ch = api("POST", "/users/@me/channels", {"recipient_id": uid})
        api("POST", f"/channels/{ch['id']}/messages", {"content": UNDER_TEXT, "allowed_mentions": {"parse": []}})
    except Exception:
        pass                                           # DMs closed
    try:
        api("DELETE", f"/guilds/{G}/members/{uid}", reason=KICK_REASON)
        print(time.strftime("%H:%M:%S"), "verify: under-13 self-report removed", uid, flush=True)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "verify under-13 kick failed", type(e).__name__, flush=True)
