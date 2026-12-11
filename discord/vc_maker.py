"""➕ VC Maker + ❇️dashboard control panel (replaces the Assistance bot's private voice channels).
Join ➕ VC Maker -> your own voice channel is made in 🔊 Voice and you're moved into it.
It's deleted as soon as it's empty. The dashboard buttons only ever act on the clicker's own VC."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, queue, threading, time
import dapi
from dapi import G, OWNER, req

D = "/data/discord"
STATE = os.environ.get("VC_MAKER_STATE", f"{D}/vc_maker.json")
MAKER = "1561921114371006528"       # ➕ VC Maker
CATEGORY = "1561921108066836522"    # 🔊 Voice
DASHBOARD = "1561921109606006866"   # ❇️dashboard
GROK_ROLE = "1572387840774381639"
VIEW_ROLE = "1572705372140212324"  # 🧪 Admin View: see private VCs, never Administrator
GHOST_ROLE = "1572406494962516070"  # 👻 Ghost: verified members
VIEW, CONNECT, SPEAK, STREAM, MOVE = 1 << 10, 1 << 20, 1 << 21, 1 << 9, 1 << 24
OWNER_ALLOW = VIEW | CONNECT | SPEAK | STREAM
BOT_ALLOW = VIEW | CONNECT | MOVE
COLOR = 0x9B59B6

# Owner-only access: Mark + the bots that need to see/join these VCs.
GROK_BOT = "1572385649699328010"        # Grok (runs vc_maker)
ENFORCER_BOT = "1572676660745084958"    # Grok Enforcer
# VC Guard 1–8, resolved from VOICE_LISTENER_TOKEN_1..8 via GET /users/@me
VC_GUARD_BOTS = (
    "1578647949037146252",
    "1578648449551699988",
    "1578648747007545354",
    "1578648976473727038",
    "1578649394612543508",
    "1578649666193465434",
    "1578650534011994272",
    "1578650781186396241",
)
ALLOWED_BOTS = (GROK_BOT, ENFORCER_BOT) + VC_GUARD_BOTS
_ROLES_CACHE = {"ids": None, "ts": 0}

LOCK = threading.RLock()
VOICE = {}          # user_id -> channel_id (live, from the gateway)
Q = queue.Queue()


def guild_role_ids():
    """Live guild role ids (includes @everyone). Cached briefly so creates aren't a role-list flood."""
    now = time.time()
    if _ROLES_CACHE["ids"] is not None and now - _ROLES_CACHE["ts"] < 60:
        return list(_ROLES_CACHE["ids"])
    try:
        roles = req("GET", f"/guilds/{G}/roles")
        ids = [str(r["id"]) for r in roles]
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "vc maker role list failed", type(e).__name__, str(e)[:200], flush=True)
        ids = [G, GHOST_ROLE, GROK_ROLE, VIEW_ROLE]
    _ROLES_CACHE["ids"] = ids
    _ROLES_CACHE["ts"] = now
    return list(ids)


def private_overwrites(*extra_users, role_ids=None, existing=None):
    """Deny View Channel + Connect for @everyone and every other role.

    Allow only the Owner (Mark) and the bots that need access (Grok, Grok Enforcer,
    VC Guard 1–8), plus any extra user ids (the temp-room owner). Member overwrites
    from Add User / Remove User are preserved when `existing` is passed.
    """
    role_ids = [str(r) for r in (role_ids if role_ids is not None else guild_role_ids())]
    ows = [{"id": rid, "type": 0, "allow": "0", "deny": str(VIEW | CONNECT)} for rid in role_ids]
    if G not in set(role_ids):
        ows.insert(0, {"id": G, "type": 0, "allow": "0", "deny": str(VIEW | CONNECT)})
    used = set()

    def add_user(uid, allow):
        uid = str(uid)
        if not uid or uid in used:
            return
        ows.append({"id": uid, "type": 1, "allow": str(allow), "deny": "0"})
        used.add(uid)

    add_user(OWNER, OWNER_ALLOW)
    for b in ALLOWED_BOTS:
        add_user(b, BOT_ALLOW)
    for u in extra_users:
        add_user(u, OWNER_ALLOW)
    if existing:
        for o in existing:
            if int(o.get("type") or 0) != 1:
                continue
            uid = str(o.get("id") or "")
            if not uid or uid in used:
                continue
            ows.append({"id": uid, "type": 1,
                        "allow": str(o.get("allow") or "0"), "deny": str(o.get("deny") or "0")})
    return ows


def apply_private_overwrites(cid, extra_users=(), preserve_members=True):
    """Replace a channel's overwrites with the owner-only template."""
    existing = []
    if preserve_members:
        try:
            ch = req("GET", f"/channels/{cid}")
            existing = ch.get("permission_overwrites") or []
        except dapi.HTTPErr as e:
            if e.code == 404:
                return
            raise
    req("PATCH", f"/channels/{cid}",
        {"permission_overwrites": private_overwrites(*extra_users, existing=existing if preserve_members else None)},
        reason="VC Maker: owner-only access")


def lock_down_existing():
    """Apply owner-only permissions to ➕│VC Maker and any tracked temp rooms."""
    try:
        apply_private_overwrites(MAKER, preserve_members=False)
        print(time.strftime("%H:%M:%S"), "vc maker channel locked private", MAKER, flush=True)
        try:
            ensure_panel()
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "vc maker panel update failed", type(e).__name__, str(e)[:200], flush=True)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "vc maker lockdown failed", type(e).__name__, str(e)[:200], flush=True)
        return
    st = load()
    for cid, info in list((st.get("channels") or {}).items()):
        try:
            apply_private_overwrites(cid, extra_users=[(info or {}).get("owner")], preserve_members=True)
            print(time.strftime("%H:%M:%S"), "vc maker temp room locked private", cid, flush=True)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "vc maker temp lockdown failed", cid, type(e).__name__, str(e)[:200], flush=True)



def load():
    try: st = json.load(open(STATE))
    except Exception: st = {}
    st.setdefault("channels", {})  # channel_id -> {"owner": uid, "created": ts, "locked": bool}
    return st


def save(st):
    tmp = STATE + ".tmp"; json.dump(st, open(tmp, "w"), indent=2); os.replace(tmp, STATE)


def frozen():
    for f in ("maintenance.json", "vc_freeze.json"):
        try:
            if json.load(open(f"{D}/{f}")).get("frozen"): return True
        except Exception: pass
    return False


def members_in(cid):
    return [u for u, c in VOICE.items() if c == cid]


def owned_by(uid, st=None):
    st = st or load()
    for cid, info in st["channels"].items():
        if info.get("owner") == uid: return cid
    return None


# ---------- voice events (gateway thread -> one worker, so events stay in order) ----------

def on_guild_create(d):
    with LOCK:
        VOICE.clear()
        for vs in d.get("voice_states") or []:
            if vs.get("channel_id"): VOICE[str(vs["user_id"])] = str(vs["channel_id"])
    Q.put(("sweep", None))


def on_voice_state(d):
    if str(d.get("guild_id")) != G: return
    uid = str(d["user_id"]); new = str(d["channel_id"]) if d.get("channel_id") else None
    with LOCK:
        old = VOICE.get(uid)
        if new: VOICE[uid] = new
        else: VOICE.pop(uid, None)
    Q.put(("voice", (uid, old, new, d.get("member") or {})))


def on_channel_delete(d):
    Q.put(("gone", str(d.get("id"))))


def _worker():
    while True:
        kind, arg = Q.get()
        try:
            if kind == "voice": _handle_voice(*arg)
            elif kind == "sweep": sweep()
            elif kind == "gone":
                with LOCK:
                    st = load()
                    if st["channels"].pop(arg, None) is not None: save(st)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "vc_maker error", type(e).__name__, str(e)[:200], flush=True)


def start():
    threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=lock_down_existing, daemon=True).start()


def _handle_voice(uid, old, new, member):
    if old == new: return
    if old: _maybe_cleanup(old, uid)
    if new == MAKER: make_vc(uid, member)


def _maybe_cleanup(cid, left_uid=None):
    with LOCK:
        st = load(); info = st["channels"].get(cid)
        if not info: return
        left = members_in(cid)
        if not left:
            delete_vc(cid, st); return
        if left_uid and info.get("owner") == left_uid:
            # owner left but people are still talking: hand the VC to someone still in it
            heir = left[0]; info["owner"] = heir; save(st)
            try: req("PUT", f"/channels/{cid}/permissions/{heir}", {"type": 1, "allow": str(OWNER_ALLOW), "deny": "0"})
            except Exception: pass
            print(time.strftime("%H:%M:%S"), "vc owner", cid, "->", heir, flush=True)


def delete_vc(cid, st=None):
    st = st or load()
    try: req("DELETE", f"/channels/{cid}", reason="VC Maker: empty private VC")
    except dapi.HTTPErr as e:
        if e.code != 404: raise
    st["channels"].pop(cid, None); save(st)
    print(time.strftime("%H:%M:%S"), "vc deleted", cid, flush=True)


def make_vc(uid, member):
    """Create (or reuse) uid's private VC and move them into it."""
    if frozen() and uid != OWNER:
        print(time.strftime("%H:%M:%S"), "vc maker skipped (freeze/maintenance on)", uid, flush=True); return None
    with LOCK:
        st = load(); cid = owned_by(uid, st)
        if not cid:
            if not member.get("user"):
                try: member = req("GET", f"/guilds/{G}/members/{uid}")
                except Exception: member = {"user": {"id": uid}}
            name = f"{dapi.display(member)}'s VC"[:100]
            ch = req("POST", f"/guilds/{G}/channels", {
                "name": name, "type": 2, "parent_id": CATEGORY,
                "permission_overwrites": private_overwrites(uid)},
                reason=f"VC Maker: private VC for {uid}")
            cid = ch["id"]
            st["channels"][cid] = {"owner": uid, "created": time.time(), "locked": False}; save(st)
            print(time.strftime("%H:%M:%S"), "vc created", cid, name, flush=True)
    try:
        req("PATCH", f"/guilds/{G}/members/{uid}", {"channel_id": cid}, reason="VC Maker: move into private VC")
    except dapi.HTTPErr as e:
        # they left before we could move them (or aren't in voice): don't leave an empty VC behind
        print(time.strftime("%H:%M:%S"), "vc move failed", e.code, flush=True)
        with LOCK:
            if not members_in(cid): delete_vc(cid)
        return None
    return cid


def sweep(min_age=20):
    """After (re)connecting: forget VCs that no longer exist and delete empty ones."""
    with LOCK:
        st = load()
        if not st["channels"]: return
        live = {c["id"] for c in req("GET", f"/guilds/{G}/channels")}
        changed = False
        for cid, info in list(st["channels"].items()):
            if cid not in live:
                st["channels"].pop(cid); changed = True
            elif not members_in(cid) and time.time() - info.get("created", 0) > min_age:
                delete_vc(cid, st)
        if changed: save(st)


# ---------- ❇️dashboard panel ----------

BUTTONS = [  # ABC order
    ("gvc_add", "Add User", "👤", 2), ("gvc_delete", "Delete VC", "🗑️", 4), ("gvc_kick", "Kick User", "🚫", 2),
    ("gvc_lock", "Lock VC", "🔒", 2), ("gvc_remove", "Remove User", "➖", 2),
    ("gvc_rename", "Rename VC", "✏️", 1), ("gvc_unlock", "Unlock VC", "🔓", 2)]
HELP = {"gvc_add": "Let someone in, even when it's locked.", "gvc_delete": "Close and remove your VC.",
        "gvc_kick": "Disconnect someone from your VC.", "gvc_lock": "Stop new people from joining.",
        "gvc_remove": "Take back someone's access (and disconnect them).", "gvc_rename": "Give your VC a new name.",
        "gvc_unlock": "Your VC stays private to you unless you've added people."}


def panel_message():
    lines = "\n".join(f"{e} **{l}** — {HELP[c]}" for c, l, e, _ in BUTTONS)
    emb = {"title": "❇️ Private VC Control Panel", "color": COLOR,
           "description": f"Join <#{MAKER}> and your own voice channel is made for you. It's deleted when everyone leaves.\n"
                          f"This is private to the Owner — nobody else can see or join VC Maker.\n\n"
                          f"Use the buttons below to manage **your** VC:\n\n{lines}",
           "footer": {"text": "Grok • Ghost Squad 👻 • Buttons only work on your own VC"}}
    btn = lambda c, l, e, s: {"type": 2, "custom_id": c, "label": l, "emoji": {"name": e}, "style": s}
    return {"embeds": [emb], "components": [
        {"type": 1, "components": [btn(*b) for b in BUTTONS[:4]]},
        {"type": 1, "components": [btn(*b) for b in BUTTONS[4:]]}]}


def ensure_panel():
    st = load(); mid = st.get("panel")
    if mid:
        try:
            req("PATCH", f"/channels/{DASHBOARD}/messages/{mid}", panel_message()); return mid
        except dapi.HTTPErr as e:
            if e.code != 404: raise
    m = req("POST", f"/channels/{DASHBOARD}/messages", panel_message())
    st = load(); st["panel"] = m["id"]; save(st)
    return m["id"]


# ---------- button / select / modal handling (called from interactions.py) ----------

def _eph(text): return {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}


def _picker(cid, action, prompt):
    return {"content": prompt, "flags": 64, "components": [{"type": 1, "components": [{
        "type": 5, "custom_id": f"gvcsel_{action}", "placeholder": "Pick people", "min_values": 1, "max_values": 5}]}]}


def do_action(action, uid, cid, targets=(), name=None):
    """The actual channel changes. Returns the text to show the clicker."""
    st = load(); info = st["channels"].get(cid) or {}
    targets = [t for t in targets if t != uid]
    if action == "lock":
        apply_private_overwrites(cid, extra_users=[uid], preserve_members=True)
        info["locked"] = True; save(st); return "🔒 Your VC is locked. Only you and people you added can join."
    if action == "unlock":
        apply_private_overwrites(cid, extra_users=[uid], preserve_members=True)
        info["locked"] = False; save(st); return "🔓 Your VC is unlocked. It stays private to you unless you've added people."
    if action == "delete":
        for u in members_in(cid):
            try: req("PATCH", f"/guilds/{G}/members/{u}", {"channel_id": None})
            except Exception: pass
        with LOCK: delete_vc(cid)
        return "🗑️ Your VC was deleted."
    if action == "rename":
        name = (name or "").strip()[:100]
        if not name: return "That name was empty."
        try: req("PATCH", f"/channels/{cid}", {"name": name}, max_wait=3)
        except dapi.HTTPErr as e:
            if e.code == 429:
                return f"⏳ Discord only allows 2 renames every 10 minutes. Try again in about {int((e.retry_after or 60) // 60) + 1} min."
            raise
        return f"✏️ Renamed to **{name}**."
    if not targets: return "You can't pick yourself."
    names = ", ".join(f"<@{t}>" for t in targets)
    if action == "add":
        for t in targets: req("PUT", f"/channels/{cid}/permissions/{t}", {"type": 1, "allow": str(VIEW | CONNECT | SPEAK | STREAM), "deny": "0"})
        return f"👤 Added {names}. They can join even when it's locked."
    if action == "remove":
        for t in targets:
            # explicit deny so they can't rejoin even while the VC is unlocked (Add User clears it)
            req("PUT", f"/channels/{cid}/permissions/{t}", {"type": 1, "allow": "0", "deny": str(CONNECT)})
            if VOICE.get(t) == cid:
                try: req("PATCH", f"/guilds/{G}/members/{t}", {"channel_id": None})
                except Exception: pass
        return f"➖ Removed {names}'s access. They can't rejoin unless you add them again."
    if action == "kick":
        hit = [t for t in targets if VOICE.get(t) == cid]
        for t in hit: req("PATCH", f"/guilds/{G}/members/{t}", {"channel_id": None})
        return f"🚫 Disconnected {', '.join(f'<@{t}>' for t in hit)}." if hit else "None of them are in your VC right now."
    return "Unknown action."


def handle_component(inter, reply=dapi.respond):
    """Returns True if this interaction was ours."""
    data = inter.get("data") or {}; cid_ = data.get("custom_id", "")
    if not (cid_.startswith("gvc_") or cid_.startswith("gvcsel_") or cid_ == "gvcmodal_rename"): return False
    uid, _ = clicker(inter)
    vc = owned_by(uid)
    if not vc:
        reply(inter, _eph(f"You don't have a private VC right now. Join <#{MAKER}> to make one."))
        return True
    if cid_.startswith("gvcsel_"):
        action = cid_[len("gvcsel_"):]
        reply(inter, {"content": do_action(action, uid, vc, data.get("values") or []), "components": [],
                      "allowed_mentions": {"parse": []}}, typ=7)
        return True
    if cid_ == "gvcmodal_rename":
        val = data["components"][0]["components"][0]["value"]
        reply(inter, _eph(do_action("rename", uid, vc, name=val)))
        return True
    action = cid_[len("gvc_"):]
    if action in ("add", "remove", "kick"):
        reply(inter, _picker(vc, action, {"add": "Who should be able to join your VC?",
                                          "remove": "Whose access should be removed?",
                                          "kick": "Who should be disconnected?"}[action]))
    elif action == "rename":
        reply(inter, {"custom_id": "gvcmodal_rename", "title": "Rename your VC", "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": "name", "label": "New name", "style": 1, "min_length": 1, "max_length": 100,
            "required": True}]}]}, typ=9)
    else:
        reply(inter, _eph(do_action(action, uid, vc)))
    return True


def clicker(inter): return dapi.clicker(inter)
