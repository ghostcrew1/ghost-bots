"""Test-account full-access toggle. Only the test account's ✅/❌ reactions on the panel count."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, sys, time, urllib.parse
import maintenance as M
req = M.req
G = M.G
TEST = "1572421845968224266"
OWNER = "1516119617980989466"
ADMIN_CAT = "1577838637666664510"  # TGC 🔒 Bot System (home of #🧪test-control)
STAFF = ["1477990595736899634", "1572407906169782353", "1572407907427815599"]  # Admin, Moderator, Helper
VIEW_ROLE = "1572705372140212324"  # 🧪 Admin View: channel overwrites only, never Administrator
# Owner-only #🔨ban-kick-timeout-log — never grant Admin View (or any staff role) here.
BAN_KICK_TIMEOUT_LOG = "1577838386172002369"  # now in Ghost HQ
VC_MAKER = "1561921114371006528"  # ➕│VC Maker — Owner-only; do not grant Admin View
VC_MAKER_STATE = "/data/discord/vc_maker.json"
STATE = "/data/discord/test_access.json"
ON, OFF = "✅", "❌"
ASK = "🙋"
FINE = "👍"

def load():
    return json.load(open(STATE)) if os.path.exists(STATE) else {}

def save(st):
    json.dump(st, open(STATE, "w"), indent=2)

def ensure_role(st):
    roles = {r["id"]: r for r in req("GET", f"/guilds/{G}/roles")}
    if st.get("role") in roles:
        return st["role"]
    r = req("POST", f"/guilds/{G}/roles", {"name": "🧪 Full Access", "permissions": "8", "color": 0, "hoist": False, "mentionable": False})
    req("PATCH", f"/guilds/{G}/roles", [{"id": r["id"], "position": 9}])
    st["role"] = r["id"]
    return r["id"]

def has_role(role, who=None):
    try: return role in req("GET", f"/guilds/{G}/members/{who or TEST}").get("roles", [])
    except Exception: return False

def access_mode(st):
    """How the panels should look: locked, password, random, or owner."""
    if not isinstance(st, dict):
        return "locked"
    how = st.get("unlock_how")
    if how in ("password", "random", "owner"):
        return how
    if st.get("granted") or st.get("pw_users"):
        return "password"
    if st.get("view_users"):
        return "random"
    if st.get("unlocked"):
        return "owner"
    return "locked"


def panel_embed(on=None, unlocked=False, st=None):
    if st is not None:
        mode = access_mode(st)
    elif unlocked:
        mode = "owner"
    elif isinstance(on, str) and "Admin view" in on:
        mode = "random"
    elif on:
        mode = "password"
    else:
        mode = "locked"
    if mode == "password":
        status, buttons, color = "✅ Full Access (admin panel + server settings)", "✅ Unlocked (password)", 0x2ECC71
    elif mode == "random":
        status, buttons, color = "✅ Admin view (all channels, no server settings)", "✅ Unlocked (random code)", 0x2ECC71
    elif mode == "owner":
        fa = bool(st and (st.get("granted") or st.get("pw_users")))
        status = "✅ Full Access (admin panel + server settings)" if fa else "❌ Normal member view"
        buttons, color = "✅ Unlocked by the Owner", 0x2ECC71
    else:
        status, buttons, color = "❌ Normal member view", "❌ Locked", 0x99AAB5
    return {"title": "🧪 Test Account Full Access",
            "description": "Full access works anytime once the Owner unlocks it.\n\n"
                           "React ✅ to turn **full access** on: see every channel and do everything.\n"
                           "React ❌ to turn it off and go back to a normal member view.\n\n"
                           "The Owner unlocks these buttons from #server-control.\n"
                           "React 🙋 to ask the Owner to unlock them, or type the password in this channel.",
            "color": color,
            "fields": [{"name": "Status", "value": status, "inline": True},
                       {"name": "Buttons", "value": buttons, "inline": True}]}

KEY, LOCK = "✅", "❌"

def owner_embed(unlocked=False, st=None):
    if st is not None:
        mode = access_mode(st)
    else:
        mode = "owner" if unlocked else "locked"
    if mode == "password":
        value, color = "✅ Unlocked (password) — Full Access (admin panel + server settings)", 0x2ECC71
    elif mode == "random":
        value, color = "✅ Unlocked (random code) — Admin view (all channels, no server settings)", 0x2ECC71
    elif mode == "owner":
        value, color = "✅ Unlocked", 0x2ECC71
    else:
        value, color = "❌ Locked", 0xE74C3C
    return {"title": "🧪 Test Account Panel Access",
            "description": "React ✅ to let the test account use its ✅/❌ Full Access panel.\n"
                           "React ❌ to lock it again and put the test account back to a regular member.\n\nOnly the Owner's reactions count.",
            "color": color,
            "fields": [{"name": "Status", "value": value}]}

def ensure_owner_panel(st):
    if M.panels_removed():
        return
    if st.get("owner_panel") and M.message_exists(M.CONTROL_CH, st["owner_panel"]):
        return
    m = req("POST", f"/channels/{M.CONTROL_CH}/messages", {"embeds": [owner_embed(st=st)]})
    st["owner_panel"] = m["id"]
    M.add_reactions(M.CONTROL_CH, m["id"], [KEY, LOCK])
    save(st)

def ensure_channel(st):
    ids = {c["id"] for c in M.list_channels()}
    if st.get("channel") in ids:
        return st["channel"]
    # Locked testers can view, read history, and send (to type a password). They cannot add new reactions here.
    send_view = 1024 | 65536 | 2048
    ow = [{"id": G, "type": 0, "allow": "0", "deny": "1024"},
          {"id": TEST, "type": 1, "allow": str(send_view), "deny": "64"},
          {"id": OWNER, "type": 1, "allow": str(send_view | 64), "deny": "0"},
          {"id": view_role_of(st), "type": 0, "allow": str(send_view | 64), "deny": "0"}]
    ow += [{"id": r, "type": 0, "allow": "0", "deny": "1024"} for r in STAFF]
    c = req("POST", f"/guilds/{G}/channels", {"name": "🧪test-control", "type": 0, "parent_id": ADMIN_CAT,
                                               "topic": "Only the test account sees this.", "permission_overwrites": ow})
    st["channel"] = c["id"]; st["panel"] = None
    return c["id"]

def ensure_panel(st, role):
    ch = st["channel"]
    if st.get("panel") and M.message_exists(ch, st["panel"]):
        return
    m = req("POST", f"/channels/{ch}/messages", {"embeds": [panel_embed(st=st)]})
    st["panel"] = m["id"]
    M.add_reactions(ch, m["id"], [ON, OFF, ASK])

def set_visible(ch, visible, can_react=False):
    if M.is_frozen():
        return
    allow = (1024 | 65536 | 2048 | (64 if can_react else 0)) if visible else 0
    deny = (0 if can_react else 64) if visible else (1024 | 2048)
    req("PUT", f"/channels/{ch}/permissions/{TEST}", {"type": 1, "allow": str(allow), "deny": str(deny)})

TEST_ACCOUNT_ROLE = "1572425132310401125"  # 🧪 Test Account
GHOST_ROLE = "1572406494962516070"  # 👻 Ghost = verified

def ensure_testers_can_see(st):
    """Dec 18, 2026 panel fix: the verify lockdown denies View for the 🧪 Test Account role on
    #🧪test-control, and verified testers never got their member overwrite, so they could not open the
    channel to type a code. Give each verified 🧪 Test Account member a member overwrite that allows
    view, history and send (member overwrites survive the lockdown). Never touches the Owner, and never
    changes an overwrite that already lets the person view. Skipped while maintenance is on."""
    if st.get("disabled") or M.is_frozen():
        return []
    ch = st.get("channel")
    if not ch:
        return []
    c = req("GET", f"/channels/{ch}")
    ows = {str(o["id"]): o for o in c.get("permission_overwrites", []) if int(o.get("type", 0)) == 1}
    fixed = []
    for m in req("GET", f"/guilds/{G}/members?limit=1000") or []:
        u = m.get("user") or {}
        uid = str(u.get("id") or "")
        if not uid or u.get("bot") or uid == OWNER:
            continue
        roles = {str(r) for r in m.get("roles") or []}
        if TEST_ACCOUNT_ROLE not in roles or GHOST_ROLE not in roles:
            continue
        o = ows.get(uid)
        if o and int(o.get("allow") or 0) & 1024 and not int(o.get("deny") or 0) & 1024:
            continue
        allow = 1024 | 65536 | 2048
        deny = 64  # locked testers can type a code but cannot add new reactions
        if o:
            allow |= int(o.get("allow") or 0)
            deny |= int(o.get("deny") or 0) & ~1024
            allow &= ~deny
        req("PUT", f"/channels/{ch}/permissions/{uid}", {"type": 1, "allow": str(allow), "deny": str(deny)})
        fixed.append(uid)
    if fixed:
        print("test_access: let", len(fixed), "verified test account(s) see #test-control again", flush=True)
    return fixed

def members(ch):
    """People who were given access to this channel (member overwrites that allow View)."""
    c = req("GET", f"/channels/{ch}")
    bot = req("GET", "/users/@me")["id"]
    return [o["id"] for o in c["permission_overwrites"]
            if int(o["type"]) == 1 and int(o["allow"]) & 1024 and o["id"] not in (bot, OWNER)]


def view_role_of(st):
    return st.get("view_role") or VIEW_ROLE

def has_admin_view(st, who=None):
    uid = str(who or TEST)
    try:
        return view_role_of(st) in req("GET", f"/guilds/{G}/members/{uid}").get("roles", [])
    except Exception:
        return uid in (st.get("view_users") or [])

def grant_admin_view(st, uid, apply=True):
    """Admin category view only. Never grants Full Access or management perms."""
    uid = str(uid)
    if not uid or uid == OWNER:
        return st
    st["view_users"] = sorted(set(st.get("view_users") or []) | {uid})
    st["view_role"] = view_role_of(st)
    st["unlock_how"] = "random"
    st.setdefault("unlock_which", {})[uid] = "random"
    if apply:
        try:
            if not has_admin_view(st, uid):
                req("PUT", f"/guilds/{G}/members/{uid}/roles/{view_role_of(st)}")
        except Exception:
            pass
    return st

def revoke_admin_view(st, uid, apply=True):
    uid = str(uid)
    st["view_users"] = [u for u in (st.get("view_users") or []) if str(u) != uid]
    if apply:
        try:
            if has_admin_view(st, uid):
                req("DELETE", f"/guilds/{G}/members/{uid}/roles/{view_role_of(st)}")
        except Exception:
            pass
    return st

def revoke_full_access(st, uid, apply=True):
    uid = str(uid)
    st["granted"] = [u for u in (st.get("granted") or []) if str(u) != uid]
    if apply:
        role = st.get("role") or "1572431172133453844"
        try:
            if has_role(role, uid):
                req("DELETE", f"/guilds/{G}/members/{uid}/roles/{role}")
        except Exception:
            pass
    return st

def grant_full_access(st, uid, apply=True, which=None):
    """Server settings (Administrator). Only the fixed password should call this with which='fixed'."""
    uid = str(uid)
    if not uid or uid == OWNER:
        return st
    st["pw_users"] = sorted(set(st.get("pw_users") or []) | {uid})
    if uid == TEST:
        st["unlocked"] = True
    st["granted"] = sorted(set(st.get("granted") or []) | {uid})
    st["unlock_how"] = st.get("unlock_how") if st.get("unlock_how") == "owner" else "password"
    if which in ("fixed", "random"):
        st.setdefault("unlock_which", {})[uid] = which
    if apply:
        role = st.get("role") or "1572431172133453844"
        try:
            if not has_role(role, uid):
                req("PUT", f"/guilds/{G}/members/{uid}/roles/{role}")
        except Exception:
            pass
    return st

def lock_user(st, uid, role=None, apply=True):
    """Lock one person: buttons off, Full Access and Admin View removed."""
    uid = str(uid)
    st["pw_users"] = [u for u in (st.get("pw_users") or []) if str(u) != uid]
    (st.setdefault("unlock_which", {})).pop(uid, None)
    if uid == TEST:
        st["unlocked"] = False
    revoke_full_access(st, uid, apply=apply)
    revoke_admin_view(st, uid, apply=apply)
    if not st.get("granted") and not st.get("view_users") and not st.get("pw_users"):
        st["unlock_how"] = None
        st["unlocked"] = False
    if role and role not in (st.get("role"), "1572431172133453844", view_role_of(st)):
        if apply:
            try:
                if has_role(role, uid):
                    req("DELETE", f"/guilds/{G}/members/{uid}/roles/{role}")
            except Exception:
                pass
    return st

# Channel bits only. Never Administrator, Manage Server, Manage Roles/Channels/Webhooks, Ban, Kick, or audit log.
_AV_VIEW, _AV_SEND, _AV_REACT, _AV_HISTORY = 1 << 10, 1 << 11, 1 << 6, 1 << 16
_AV_CONNECT, _AV_SPEAK = 1 << 20, 1 << 21
_AV_TEXT = _AV_VIEW | _AV_SEND | _AV_REACT | _AV_HISTORY
_AV_VOICE = _AV_VIEW | _AV_CONNECT | _AV_SPEAK
_AV_CATEGORY = _AV_TEXT | _AV_VOICE


def admin_view_allow_bits(ch_or_type=0):
    typ = int((ch_or_type.get("type") if isinstance(ch_or_type, dict) else ch_or_type) or 0)
    if typ in (2, 13):
        return _AV_VOICE
    if typ == 4:
        return _AV_CATEGORY
    return _AV_TEXT


def admin_view_overwrite_entry(ch_or_type=0):
    return {"id": VIEW_ROLE, "type": 0, "allow": str(admin_view_allow_bits(ch_or_type)), "deny": "0"}


def vc_maker_private_ids():
    """➕│VC Maker and any tracked temp rooms: Owner-only, never grant Admin View."""
    ids = {VC_MAKER}
    try:
        st = json.load(open(VC_MAKER_STATE))
        ids.update(str(c) for c in (st.get("channels") or {}))
    except Exception:
        pass
    return ids


def ensure_admin_view_overwrites():
    """Give Admin View read+send (or connect+speak) on every category, text, voice and admin channel.
    Role permissions stay 0: no server settings. Idempotent."""
    view = VIEW_ROLE
    try:
        chans = req("GET", f"/guilds/{G}/channels")
    except Exception:
        return 0
    n = 0
    frozen = M.is_frozen()
    for c in chans or []:
        typ = int(c.get("type") or 0)
        if typ in (11, 12):  # threads inherit the parent
            continue
        cid = str(c["id"])
        # Do not clobber Owner-only (and Admin/Mod test-control view) overwrites during maintenance.
        if frozen and M.is_panel_channel_id(cid):
            continue
        # Owner-only moderation log: never grant 🧪 Admin View (or any non-Owner role) access.
        if cid == BAN_KICK_TIMEOUT_LOG:
            continue
        # Owner-only VC Maker and its temp rooms: do not re-open them to Admin View.
        if cid in vc_maker_private_ids():
            continue
        allow, deny = admin_view_allow_bits(c), 0
        # 🎵 Music VC: Admin View may join and listen, but only Owner + Music grok may speak.
        if cid == "1577539107737968670" and typ in (2, 13):
            allow, deny = _AV_VIEW | _AV_CONNECT, _AV_SPEAK
        cur = next((o for o in (c.get("permission_overwrites") or []) if str(o.get("id")) == view and int(o.get("type") or 0) == 0), None)
        if cur and int(cur.get("allow") or 0) == allow and int(cur.get("deny") or 0) == deny:
            continue
        try:
            req("PUT", f"/channels/{cid}/permissions/{view}", {"type": 0, "allow": str(allow), "deny": str(deny)})
            n += 1
        except Exception:
            pass
    return n


def start_locked(uid, apply=True):
    """New Test Control joins start locked: no Full Access, no Admin View."""
    uid = str(uid)
    st = load()
    if st.get("disabled"):
        return st
    lock_user(st, uid, apply=apply)
    ch = st.get("channel")
    if apply and ch:
        try:
            allow = 1024 | 65536 | 2048 | 64  # view, history, send, add reactions
            req("PUT", f"/channels/{ch}/permissions/{uid}", {"type": 1, "allow": str(allow), "deny": "0"})
        except Exception:
            pass
    save(st)
    return st

def recent_gateway_tap(uid, emo, action=None, window=15):
    """True if the gateway already applied this tap, so this backup pass must not do it again."""
    path = "/data/tmp/test_access.recent_taps.jsonl"
    try:
        lines = open(path).read().splitlines()
    except Exception:
        return False
    now = time.time()
    keep = []
    hit = False
    for ln in lines:
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        if now - float(rec.get("t") or 0) > 60:
            continue
        keep.append(ln)
        if str(rec.get("uid")) == str(uid) and rec.get("emo") == emo and now - float(rec.get("t") or 0) <= window:
            if action is None or rec.get("action") == action:
                hit = True
    try:
        open(path, "w").write("\n".join(keep) + ("\n" if keep else ""))
    except Exception:
        pass
    return hit

def sweep_typed_codes(ch, pm):
    """Delete leftover typed codes in #test-control. Never logs the content."""
    changed = False
    try:
        bot = req("GET", "/users/@me")["id"]
        msgs = req("GET", f"/channels/{ch}/messages?limit=50") or []
    except Exception:
        return False
    for m in msgs:
        if m["id"] == pm or (m.get("author") or {}).get("id") == bot:
            continue
        if (m.get("author") or {}).get("bot"):
            continue
        content = (m.get("content") or "").strip()
        if not content.isdigit() or len(content) < 4:
            continue
        try:
            req("DELETE", f"/channels/{ch}/messages/{m['id']}")
            changed = True
            print("test_access: swept typed code", m["id"], flush=True)
        except Exception:
            pass
    return changed

def can_use(st, who):
    return who == OWNER or (who == TEST and st.get("unlocked")) or who in (st.get("pw_users") or [])

PASSWORD_STATE = "/data/discord/test_password.json"


def has_fixed_password_unlock(user_id, state=None, password_state=None):
    """True only for a currently active #🧪test-control unlock from the Owner's fixed password.

    Never inspects or logs the password itself — only the persisted which == "fixed"
    grant, and only while that grant is still active (not expired, denied, or revoked).
    """
    uid = str(user_id or "")
    if not uid:
        return False
    try:
        st = state if isinstance(state, dict) else load()
    except Exception:
        return False
    if not isinstance(st, dict) or st.get("disabled"):
        return False
    if (st.get("unlock_which") or {}).get(uid) != "fixed":
        return False
    if uid not in {str(u) for u in (st.get("pw_users") or [])}:
        return False
    try:
        if password_state is None:
            if os.path.exists(PASSWORD_STATE):
                password_state = json.load(open(PASSWORD_STATE))
            else:
                password_state = {}
        if not isinstance(password_state, dict):
            return False
        until = (password_state.get("locked_users") or {}).get(uid, 0)
        if time.time() < float(until or 0):
            return False
    except Exception:
        return False
    return True


def is_owner_or_fixed_unlock(user_id, state=None, password_state=None):
    """Owner, or a member with an active fixed-password #🧪test-control unlock."""
    uid = str(user_id or "")
    return uid == OWNER or has_fixed_password_unlock(uid, state=state, password_state=password_state)

def sync_perms(st, ch, people):
    if M.is_frozen():
        return
    want = {u: bool(can_use(st, u)) for u in people}
    if st.get("perm_map") != want:
        for u, ok in want.items():
            allow = 1024 | 65536 | 2048  # can tap existing reactions, never add new ones
            req("PUT", f"/channels/{ch}/permissions/{u}", {"type": 1, "allow": str(allow), "deny": str(64)})
        st["perm_map"] = want

def status_text(st, role, people):
    on = [u for u in people if has_role(role, u)]
    st["granted"] = sorted(set(st.get("granted") or []) | set(on))
    return "✅ Full access: " + ", ".join(f"<@{u}>" for u in on) if on else "❌ Normal member view"

def show_panels(st):
    """Edit both panel embeds immediately. Safe to call without the state lock."""
    try:
        ch, pm = st.get("channel"), st.get("panel")
        if ch and pm:
            req("PATCH", f"/channels/{ch}/messages/{pm}", {"embeds": [panel_embed(st=st)]})
        op = st.get("owner_panel")
        if op and not M.panels_removed():
            req("PATCH", f"/channels/{M.CONTROL_CH}/messages/{op}", {"embeds": [owner_embed(st=st)]})
    except Exception as e:
        print("test_access: panel update failed", type(e).__name__, flush=True)


def refresh_panels(st, ch=None, pm=None, role=None, people=None):
    show_panels(st)

def lock_all(st, role, people):
    targets = set(people or []) | set(st.get("granted") or []) | set(st.get("view_users") or []) | {TEST}
    st["unlocked"] = False
    st["pw_users"] = []
    st["unlock_how"] = None
    for u in targets:
        if u == OWNER:
            continue
        lock_user(st, u, role=role, apply=True)
    st["granted"] = []
    st["view_users"] = []
    st["unlock_which"] = {}

def alog(text, color=None):
    """Routine entries -> #📒activity-log; denials/kicks stay in the problems channel."""
    try:
        import admin_log
        (admin_log.log if "**Password unlock denied**" in str(text) else admin_log.activity)(text, color)
    except Exception: pass

def _dm_result(pe, pid, st, payload):
    """Replace the Owner's ✅/❌ DM with a fresh result message so the buttons reset; the result deletes itself after 15 s."""
    try: req("DELETE", f"/channels/{pe['dm']}/messages/{pid}")
    except Exception: pass
    m = req("POST", f"/channels/{pe['dm']}/messages", dict(payload, flags=4096))
    if m and m.get("id"): note(st, pe["dm"], m["id"], 5)

def note(st, channel, mid, secs=10):
    """Delete a no-button status note a little later (handled by the 5-second watcher)."""
    st.setdefault("cleanup", []).append([channel, mid, time.time() + secs])

def run_cleanup(st):
    keep = []
    for c, m, at in st.get("cleanup") or []:
        if time.time() >= at:
            try: req("DELETE", f"/channels/{c}/messages/{m}")
            except Exception: pass
        else: keep.append([c, m, at])
    st["cleanup"] = keep

def main():
    st = load()
    role = ensure_role(st); ensure_channel(st); ensure_panel(st, role); save(st)
    try:
        ensure_admin_view_overwrites()
    except Exception:
        pass
    ch, pm = st["channel"], st["panel"]
    ensure_owner_panel(st)
    try:
        ensure_testers_can_see(st)
    except Exception as e:
        print("test_access: tester channel access check failed", type(e).__name__, flush=True)
    people = members(ch)
    changed = False
    mode_at_start = access_mode(st)
    try:
        if sweep_typed_codes(ch, pm):
            changed = True
    except Exception:
        pass
    PEND = "/data/discord/ta_pending.jsonl"
    if os.path.exists(PEND):
        ops = [json.loads(l) for l in open(PEND) if l.strip()]; os.remove(PEND)
        for op in ops:
            if op["type"] == "approve":
                u = op["user"]
                if u == TEST: st["unlocked"] = True
                else: st["pw_users"] = sorted(set(st.get("pw_users") or []) | {u})
                (st.get("requests") or {}).pop(op["mid"], None)
                alog(f"✅ **Request approved** — the Owner approved <@{u}>'s 🙋 request. Buttons unlocked and full access ON.", 0x2ECC71)
                print("test_access: request approved for", u)
            elif op["type"] == "lock":
                lock_all(st, role, people); st["reminder"] = None
                alog("🔒 **Everything locked** — the Owner tapped ❌ on the ⏰ reminder. All panel access and full access removed.", 0x99AAB5)
                print("test_access: locked from reminder")
            elif op["type"] == "fine":
                st["last_remind"] = time.time(); st["reminder"] = None
                print("test_access: reminder dismissed (fine)")
            elif op["type"] == "ask":
                # 🙋 already applied/queued by the gateway; the loop below still posts if needed
                pass
            elif op["type"] == "owner_unlock":
                st["unlocked"] = True
                st["unlock_how"] = "owner"
                print("test_access: owner panel unlocked (gateway)")
            changed = True
    for emo, val in (() if M.panels_removed() else ((KEY, True), (LOCK, False))):
        if OWNER in [str(u["id"]) for u in M.reaction_users(M.CONTROL_CH, st["owner_panel"], emo)]:
            M.delete_reaction(M.CONTROL_CH, st["owner_panel"], emo, OWNER)
            if recent_gateway_tap(OWNER, emo, "owner_on" if val else "owner_off"):
                if val:
                    st["unlocked"] = True
                    st["unlock_how"] = "owner"
                else:
                    lock_all(st, role, people)
                changed = True
                continue
            if val:
                st["unlocked"] = True
                st["unlock_how"] = "owner"
            else: lock_all(st, role, people)  # owner lock = everyone back to regular member
            alog("🔓 **Test account panel unlocked** by the Owner (owner panel ✅)." if val else
                 "🔒 **Panel access locked** by the Owner (owner panel ❌). Everyone's full access removed.", 0x2ECC71 if val else 0x99AAB5)
            changed = True
    for rid, u in list(st.get("requests", {}).items()):
        try: who = [str(x["id"]) for x in M.reaction_users(M.CONTROL_CH, rid, ON)]
        except Exception: st["requests"].pop(rid); continue
        if OWNER in who:
            if u == TEST: st["unlocked"] = True
            else: st["pw_users"] = sorted(set(st.get("pw_users") or []) | {u})
            req("PUT", f"/guilds/{G}/members/{u}/roles/{role}")  # approval = straight into full access
            st["requests"].pop(rid)
            try:
                req("PATCH", f"/channels/{M.CONTROL_CH}/messages/{rid}",
                    {"content": f"✅ Approved: <@{u}> is in full access mode now.", "allowed_mentions": {"parse": []}})
                req("DELETE", f"/channels/{M.CONTROL_CH}/messages/{rid}/reactions")
                note(st, M.CONTROL_CH, rid)
            except Exception: pass
            changed = True
            alog(f"✅ **Request approved** — the Owner approved <@{u}>'s 🙋 request. Buttons unlocked and full access ON.", 0x2ECC71)
            print("test_access: request approved for", u)
    # only the Owner's taps count in #server-control; clear anyone else's right away
    bot_id = req("GET", "/users/@me")["id"]
    for mid in [st.get("owner_panel"), st.get("reminder")] + list((st.get("requests") or {}).keys()):
        if not mid: continue
        for e in (ON, OFF, FINE):
            try: us = [str(x["id"]) for x in M.reaction_users(M.CONTROL_CH, mid, e)]
            except Exception: continue
            for x in us:
                if x not in (bot_id, OWNER): M.delete_reaction(M.CONTROL_CH, mid, e, x)
    # random-password approvals waiting on the Owner's DM reply
    for pid, pe in list((st.get("pw_pending") or {}).items()):
        try: fastd = json.load(open("/data/discord/pw_decisions.json"))
        except Exception: fastd = {}
        if pid in fastd:
            yes, no = fastd[pid] == "yes", fastd[pid] == "no"
        else:
          try:
            yes = OWNER in [str(x["id"]) for x in M.reaction_users(pe["dm"], pid, ON)]
            no = OWNER in [str(x["id"]) for x in M.reaction_users(pe["dm"], pid, OFF)]
          except Exception:
            yes = no = False
        expired = time.time() > pe["expires"]
        if not (yes or no or expired): continue
        u = pe["user"]; st["pw_pending"].pop(pid)
        if pid in fastd:
            fastd.pop(pid)
            try: json.dump(fastd, open("/data/discord/pw_decisions.json", "w"))
            except Exception: pass
        if pe.get("test"):
            _dm_result(pe, pid, st, {"content": "🧪 TEST — you tapped " + ("✅ (keep them in)" if yes else "❌ (kick them out)" if no else "nothing for 10 minutes (would kick them out)") + ". The buttons reset, and nobody was changed.", "allowed_mentions": {"parse": []}})
            continue
        import test_password as P
        if yes:
            _dm_result(pe, pid, st, {"content": f"✅ Approved: <@{u}> stays unlocked.", "allowed_mentions": {"parse": []}})
            alog(f"✅ **Password unlock approved** — the Owner tapped ✅ in DMs. <@{u}> stays unlocked.", 0x2ECC71)
            print("test_access: pw approved for", u)
        else:
            d = json.load(open(P.HASH)); d.setdefault("locked_users", {})[u] = time.time() + 3600; json.dump(d, open(P.HASH, "w"))
            st["pw_users"] = [x for x in (st.get("pw_users") or []) if x != u]
            if u == TEST: st["unlocked"] = False
            lock_user(st, u, role=role, apply=True)
            why = "you said no" if no else "no answer in time"
            _dm_result(pe, pid, st, {"content": f"⛔ <@{u}> locked out for an hour ({why})." + ("" if pe.get("which") == "fixed" else " A new random password is coming next."), "allowed_mentions": {"parse": []}})
            _m = req("POST", f"/channels/{ch}/messages", {"content": f"⛔ <@{u}> the Owner didn't approve. You're locked out for now.", "allowed_mentions": {"parse": []}})
            note(st, ch, _m["id"], 10)
            if pe.get("which") != "fixed": P.rotate_random()
            P.email_owner("Ghost Squad: test panel access denied", f"{P.uname(u)} was locked out of #🧪test-control ({why}) and a new random password was sent to your Discord DMs.")
            alog(f"⛔ **Password unlock denied** — <@{u}> was kicked out and locked out for an hour ({'the Owner tapped ❌' if no else 'no answer in 10 minutes'})." + ("" if pe.get("which") == "fixed" else " New random password DM'd to the Owner."), 0xE74C3C)
            print("test_access: pw denied for", u, why)
        changed = True
    # 30-minute DM check-ins for everyone unlocked by password: ✅ keep, ❌ lock out
    now = time.time(); pw = [u for u in (st.get("pw_users") or []) if u != OWNER]
    nxt = st.setdefault("remind_next", {}); dmr = st.setdefault("dm_remind", {})
    for mid, r in list(dmr.items()):
        u = r["user"]
        if u not in pw:
            dmr.pop(mid)
            try: req("DELETE", f"/channels/{r['dm']}/messages/{mid}")
            except Exception: pass
            continue
        try:
            keep = OWNER in [str(x["id"]) for x in M.reaction_users(r["dm"], mid, ON)]
            kick = OWNER in [str(x["id"]) for x in M.reaction_users(r["dm"], mid, OFF)]
        except Exception:
            keep = kick = False
        if not (keep or kick): continue
        dmr.pop(mid)
        try: req("DELETE", f"/channels/{r['dm']}/messages/{mid}")
        except Exception: pass
        if keep:
            nxt[u] = now + 1800; print("test_access: dm check-in keep", u)
            alog(f"✅ **30-min check-in: kept** — the Owner chose to keep <@{u}> unlocked.", 0x2ECC71)
        else:
            st["pw_users"] = [x for x in st["pw_users"] if x != u]; pw.remove(u)
            st["granted"] = [x for x in (st.get("granted") or []) if str(x) != str(u)]
            (st.setdefault("unlock_which", {})).pop(str(u), None)
            if u == TEST: st["unlocked"] = False
            if has_role(role, u): req("DELETE", f"/guilds/{G}/members/{u}/roles/{role}")
            print("test_access: dm check-in lock", u)
            alog(f"🔒 **30-min check-in: locked out** — the Owner tapped ❌; <@{u}>'s access and full access removed.", 0x99AAB5)
        changed = True
    for u in list(nxt):
        if u not in pw: nxt.pop(u)
    waiting = {r["user"] for r in dmr.values()} | {p["user"] for p in (st.get("pw_pending") or {}).values()}
    for u in pw:
        nxt.setdefault(u, now + 1800)
        if now >= nxt[u] and u not in waiting:
            import test_password as P
            dmc, dm = P.dm_owner({"content": f"⏰ <@{u}> ({P.uname(u)}) is still unlocked in #🧪test-control.\nTap ✅ to keep them in (I'll check again in 30 minutes) or ❌ to lock them out now.",
                                  "allowed_mentions": {"parse": []}})
            for e in (ON, OFF):
                req("PUT", f"/channels/{dmc}/messages/{dm['id']}/reactions/{urllib.parse.quote(e)}/@me")
            dmr[dm["id"]] = {"user": u, "dm": dmc}; nxt[u] = now + 1800; changed = True
            print("test_access: dm check-in sent", u)
    sync_perms(st, ch, people); save(st)
    bot = req("GET", "/users/@me")["id"]
    for u in [str(x["id"]) for x in M.reaction_users(ch, pm, ASK)]:
        if u == bot: continue
        M.delete_reaction(ch, pm, ASK, u)
        if recent_gateway_tap(u, ASK, "ask"):
            # Still honor the ask (gateway only queued it); skip only the leftover reaction work if already posted
            asks = st.setdefault("asks", {})
            if time.time() - asks.get(u, 0) <= 60:
                continue
        asks = st.setdefault("asks", {})
        if can_use(st, u):
            nm = req("POST", f"/channels/{ch}/messages", {"content": f"🔓 <@{u}> your buttons are already unlocked, no request needed. Tap ✅ for full access.", "allowed_mentions": {"parse": []}})
            time.sleep(5); req("DELETE", f"/channels/{ch}/messages/{nm['id']}")
            continue
        if time.time() - asks.get(u, 0) <= 60:
            nm = req("POST", f"/channels/{ch}/messages", {"content": f"⏳ <@{u}> request already sent, give it a minute.", "allowed_mentions": {"parse": []}})
            time.sleep(4); req("DELETE", f"/channels/{ch}/messages/{nm['id']}")
            continue
        if True:
            asks[u] = time.time(); save(st)
            rm = req("POST", f"/channels/{M.CONTROL_CH}/messages",
                {"content": f"<@{OWNER}> 🙋 <@{u}> is asking to unlock the Full Access buttons. Tap ✅ here to unlock them and turn on full access for that person.",
                 "allowed_mentions": {"users": [OWNER]}})
            M.add_reactions(M.CONTROL_CH, rm["id"], [ON])
            st.setdefault("requests", {})[rm["id"]] = u; save(st)
            print("test_access: unlock requested by", u)
            alog(f"🙋 **Access requested** — <@{u}> asked the Owner to unlock their Full Access buttons.", 0x3498DB)
            nm = req("POST", f"/channels/{ch}/messages", {"content": f"🙋 <@{u}> request sent to the Owner.", "allowed_mentions": {"parse": []}})
            time.sleep(4); req("DELETE", f"/channels/{ch}/messages/{nm['id']}")
    for emo, act in ((ON, "on"), (OFF, "off")):
        for u in [str(x["id"]) for x in M.reaction_users(ch, pm, emo)]:
            if u == bot: continue
            M.delete_reaction(ch, pm, emo, u)
            if recent_gateway_tap(u, emo, "off" if act == "off" else "on"):
                continue  # gateway already applied this tap
            target = TEST if u == OWNER else u
            if act == "off":
                # ❌ always removes Full Access AND Admin View
                lock_user(st, target, role=role)
                changed = True
                alog(f"🔒 **Access removed** for <@{target}> (Full Access and admin view off)" + (" (tapped by the Owner)." if u == OWNER else " (tapped themselves)."), 0x99AAB5)
                print(f"test_access: off (fa+view) for {target}")
                continue
            if not can_use(st, u):
                continue  # locked: ✅ ignored
            grant_full_access(st, target)
            changed = True
            alog(f"🧪 **Full access ON** for <@{target}>" + (" (tapped by the Owner)." if u == OWNER else " (tapped themselves)."), 0x2ECC71)
            print(f"test_access: on for {target}")
    # reminder ping: tap ❌ on the reminder itself to lock everything
    rem = st.get("reminder")
    if rem:
        try: who = [str(x["id"]) for x in M.reaction_users(M.CONTROL_CH, rem, OFF)]
        except Exception: who = []
        try: ok = [str(x["id"]) for x in M.reaction_users(M.CONTROL_CH, rem, FINE)]
        except Exception: ok = []
        if OWNER in who or OWNER in ok:
            try: req("DELETE", f"/channels/{M.CONTROL_CH}/messages/{rem}")
            except Exception: pass
            st["reminder"] = rem = None
            if OWNER in who:
                lock_all(st, role, people); sync_perms(st, ch, people); changed = True
                alog("🔒 **Everything locked** — the Owner tapped ❌ on the ⏰ reminder. All panel access and full access removed.", 0x99AAB5)
                print("test_access: locked from reminder")
            else:
                st["last_remind"] = time.time()
                print("test_access: reminder dismissed (fine)")
    active = bool(st.get("unlocked") or st.get("pw_users") or any(has_role(role, u) for u in set(people) | {TEST}))
    if active:
        st.setdefault("active_since", time.time())
        last = st.get("last_remind") or st["active_since"]
        if time.time() - last >= 1800:
            if rem:
                try: req("DELETE", f"/channels/{M.CONTROL_CH}/messages/{rem}")
                except Exception: pass
            mins = int((time.time() - st["active_since"]) // 60)
            rm = req("POST", f"/channels/{M.CONTROL_CH}/messages",
                     {"content": f"<@{OWNER}> ⏰ Reminder: the test account panel has been unlocked for {mins} minutes. Tap ❌ to lock it and take full access away, or 👍 if it's fine to stay unlocked.",
                      "allowed_mentions": {"users": [OWNER]}})
            M.add_reactions(M.CONTROL_CH, rm["id"], [OFF, FINE])
            st["reminder"] = rm["id"]; st["last_remind"] = time.time()
            print("test_access: reminder sent")
    else:
        st.pop("active_since", None); st.pop("last_remind", None)
        if st.get("reminder"):
            try: req("DELETE", f"/channels/{M.CONTROL_CH}/messages/{st['reminder']}")
            except Exception: pass
            st["reminder"] = None
    try:
        live = load()
        for k in ("unlock_how", "view_users", "granted", "pw_users", "unlocked", "unlock_which"):
            if k in live:
                st[k] = live[k]
    except Exception:
        pass
    if changed or access_mode(st) != mode_at_start:
        refresh_panels(st, ch, pm, role, people)
    run_cleanup(st)
    save(st)
    print("test_access: done")

if __name__ == "__main__":
    if "--status" in sys.argv:
        print(json.dumps(load())); raise SystemExit(0)
    if load().get("disabled"):
        print("test_access: disabled (test panel retired)", flush=True)
        raise SystemExit(0)
    import fcntl
    _lk = open("/data/tmp/test_access.state.lock", "w"); fcntl.flock(_lk, fcntl.LOCK_EX)
    main()
