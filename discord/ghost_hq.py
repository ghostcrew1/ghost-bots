"""Ghost HQ (private Admin server) config + cross-server helpers.

Ghost HQ holds every former 🛡️ Admin channel. Server-management actions always run
against The Ghost Community (COMMUNITY_GUILD) even when invoked from Ghost HQ.
IDs live in ghost_hq.json (written by the migration). Never stores secrets.
"""
import json, os, time

D = "/data/discord"
CFG_FILE = f"{D}/ghost_hq.json"
COMMUNITY_GUILD = "1465029066401779815"
ADMIN_GUILD = "1577836105427066923"  # Ghost HQ


def cfg():
    try:
        with open(CFG_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def ch(key, default=None):
    return str((cfg().get("channels") or {}).get(key) or default or "") or None


def role(key, default=None):
    return str((cfg().get("roles") or {}).get(key) or default or "") or None


def category_core(name):
    """Normalize a category name: drop bars/emoji, keep letters, digits, spaces."""
    out = []
    for ch in name or "":
        if ch.isalnum() or ch.isspace():
            out.append(ch.upper())
    return " ".join("".join(out).split())


def channel_core(name):
    """Normalize a channel name: drop emoji, bars, and the divider."""
    return "".join(ch.lower() for ch in (name or "") if ch.isalnum())


def name_in(live, *names):
    c = channel_core(live)
    return bool(c) and any(channel_core(n) == c for n in names if n)


def cat(name):
    """Resolve a Ghost HQ category id by current, old, or bar-style display name."""
    cats = cfg().get("categories") or {}
    if name in cats:
        return cats[name]
    n = category_core(name)
    if not n:
        return None
    for k, v in cats.items():
        if category_core(k) == n:
            return v
    return None


def find_category(chans, *, id=None, name=None):
    """Find a type-4 channel by id first, then by normalized name (old or bar style)."""
    chans = chans or []
    if id:
        sid = str(id)
        for c in chans:
            if c.get("type") == 4 and str(c.get("id")) == sid:
                return c
    if name:
        n = category_core(name)
        for c in chans:
            if c.get("type") == 4 and category_core(c.get("name") or "") == n:
                return c
    return None


def find_channel(chans, *, id=None, names=(), types=(0, 2, 5, 13)):
    """Find a channel by id first, then by any accepted name (old or emoji-divider name)."""
    chans = chans or []
    if id:
        sid = str(id)
        for c in chans:
            if str(c.get("id")) == sid:
                return c
    accepted = tuple(names)
    for c in chans:
        if c.get("type") in types and name_in(c.get("name") or "", *accepted):
            return c
    return None


def is_admin_guild(gid):
    return str(gid or "") == ADMIN_GUILD


def hq_commands(app):
    """Command names registered in Ghost HQ for this application id."""
    return set((cfg().get("hq_commands") or {}).get(str(app)) or [])


def save_hq_commands(app, names, path=None):
    """Write (union) this app's HQ command names into ghost_hq.json so to_community() keeps allowing them.
    Idempotent. Never stores secrets. Returns the saved set."""
    import fcntl
    path = path or CFG_FILE
    app = str(app)
    want = {str(n) for n in names if n}
    with open(path, "a+"):
        pass
    with open(path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.seek(0)
            try:
                d = json.load(f) or {}
            except Exception:
                d = cfg() or {}
            d.setdefault("hq_commands", {})
            have = set(d["hq_commands"].get(app) or [])
            merged = sorted(have | want)
            d["hq_commands"][app] = merged
            tmp = path + ".tmp"
            with open(tmp, "w") as out:
                json.dump(d, out, indent=2, ensure_ascii=False)
                out.write("\n")
                out.flush(); os.fsync(out.fileno())
            os.replace(tmp, path)
            return set(merged)
        finally:
            try: fcntl.flock(f, fcntl.LOCK_UN)
            except Exception: pass


def to_community(inter, app):
    """If an interaction came from Ghost HQ and is allowed there, retarget it at The Ghost Community.

    Returns True when the interaction may proceed (it is from The Ghost Community, or is a
    Ghost HQ remote-control interaction that was retargeted). Owner/password checks still run after this.
    """
    gid = str(inter.get("guild_id") or "")
    if gid == COMMUNITY_GUILD:
        return True
    if gid != ADMIN_GUILD:
        return False
    t = inter.get("type")
    name = (inter.get("data") or {}).get("name")
    if t in (2, 4) and name not in hq_commands(app):
        return False
    inter["_origin_guild"] = ADMIN_GUILD
    inter["_from_hq"] = True
    inter["guild_id"] = COMMUNITY_GUILD
    if t == 2:
        try:
            import names; names.mark_hq_interaction(inter)  # replies show the Ghost Squad name next to each mention
        except Exception:
            pass
    return True



OWNER = "1516119617980989466"
TEST = "1572421845968224266"  # test.ghost.community — Owner commands in Ghost HQ only
# 👑 Owner role in each guild. Name fallback is "Owner" or "👑 Owner".
OWNER_ROLE_IDS = {
    COMMUNITY_GUILD: "1577842508099100813",
    ADMIN_GUILD: "1577838318484332544",
}
_ROLE_CACHE_TTL = 300
_role_name_cache = {}  # gid -> (expires, {role_id: name})


def origin_guild(inter):
    """Guild where the command or message was actually run (Ghost HQ after to_community())."""
    if not inter:
        return ""
    if inter.get("_from_hq") or str(inter.get("_origin_guild") or "") == ADMIN_GUILD:
        return ADMIN_GUILD
    return str(inter.get("guild_id") or "")


def _norm_role_name(name):
    return "".join(ch for ch in (name or "") if ch.isalnum() or ch.isspace()).strip().lower()


def is_owner_role_name(name):
    return _norm_role_name(name) == "owner"


def set_role_name_cache(gid, names, ttl=None):
    """Test helper: {role_id: name} for one guild. Does not call Discord."""
    ttl = _ROLE_CACHE_TTL if ttl is None else ttl
    _role_name_cache[str(gid)] = (time.time() + ttl, {str(k): v for k, v in dict(names or {}).items()})


def clear_role_name_cache():
    _role_name_cache.clear()


def _guild_role_names(gid):
    gid = str(gid or "")
    if not gid:
        return {}
    now = time.time()
    rec = _role_name_cache.get(gid)
    if rec and rec[0] > now:
        return rec[1]
    names = {}
    try:
        import dapi
        roles = dapi.req("GET", f"/guilds/{gid}/roles")
        names = {str(r["id"]): r.get("name") or "" for r in (roles or [])}
    except Exception:
        if rec:
            return rec[1]
        return {}
    _role_name_cache[gid] = (now + _ROLE_CACHE_TTL, names)
    return names


def has_owner_role(inter, role_names=None):
    """True if the clicker holds 👑 Owner in the guild where they ran the command.

    Matches the known role id for that guild first, then falls back to a role
    whose name is "Owner" or "👑 Owner". inter may be an interaction or a
    guild message/reaction event with member.roles and guild_id.
    """
    if not inter:
        return False
    member = inter.get("member") or {}
    roles = [str(r) for r in (member.get("roles") or [])]
    if not roles:
        return False
    gid = origin_guild(inter)
    rid = OWNER_ROLE_IDS.get(gid)
    if rid and rid in roles:
        return True
    names = role_names if role_names is not None else _guild_role_names(gid)
    for r in roles:
        if is_owner_role_name(names.get(str(r))):
            return True
    return False


def user_holds_owner_role(uid, guild_id=None):
    """Live lookup for DMs (no member payload): uid holds 👑 Owner in guild_id, or either guild."""
    uid = str(uid or "")
    if not uid:
        return False
    gids = [str(guild_id)] if guild_id else [COMMUNITY_GUILD, ADMIN_GUILD]
    for gid in gids:
        try:
            import dapi
            m = dapi.req("GET", f"/guilds/{gid}/members/{uid}")
        except Exception:
            continue
        if has_owner_role({"guild_id": gid, "member": m or {}}):
            return True
    return False


def from_hq(inter):
    """True when this interaction or message originated in Ghost HQ.

    After to_community() rewrites guild_id to The Ghost Community, `_from_hq` and
    `_origin_guild` still record that the command was run in Ghost HQ.
    """
    if not inter:
        return False
    if inter.get("_from_hq") or str(inter.get("_origin_guild") or "") == ADMIN_GUILD:
        return True
    return str(inter.get("guild_id") or "") == ADMIN_GUILD


def is_hq_owner(uid, inter=None):
    """Mark always; anyone with 👑 Owner in the guild where they ran the command;
    test.ghost.community when the command came from Ghost HQ (even without the role).

    Does not include the fixed-password #🧪test-control unlock (maintenance / code
    commands stay strict except for the HQ test account). Password checks still run separately.
    """
    uid = str(uid or "")
    if uid == OWNER:
        return True
    if has_owner_role(inter):
        return True
    return uid == TEST and from_hq(inter)


def owner_ok(uid, inter=None):
    """Owner-command gate: Mark, an active fixed-password unlock, or test.ghost.community in Ghost HQ."""
    if is_hq_owner(uid, inter):
        return True
    try:
        import test_access as T
        return T.is_owner_or_fixed_unlock(uid)
    except Exception:
        return str(uid) == OWNER


# Channel ids (resolved at import; ghost_hq.json is the source of truth)
ASKGROK = ch("askgrok")
SERVER_CONTROL = ch("server_control")
MUSIC_CONTROL = ch("music_control")
MAINT_LOG = ch("maint_log")
ACTIVITY_LOG = ch("activity_log")
HEALTH_CHECKS = ch("health_checks")
NEW_MEMBERS = ch("new_members")
BAN_LOG = ch("ban_log")
ADMIN_CHAT = ch("admin_chat")
MOD_REQUESTS = ch("mod_requests")
STAFF_RULES = ch("staff_rules")
ADMIN_VC = ch("admin_vc")


# ───────── Server Control panel (pinned in Ghost HQ #🎛️│server-control) ─────────
SERVER_CONTROL_PIN = str((cfg().get("pins") or {}).get("server_control") or "") or None
SERVER_CONTROL_COLOR = 15158332  # #E74C3C


def server_control_embed():
    """Canonical 🎛️ Server Control embed. Edit GROUPS in update_command_list.py, then run that script (do not edit the live message alone)."""
    import update_command_list as CL
    return CL.embed()


def ensure_server_control_panel(req=None):
    """Edit the pinned Server Control message in place to match server_control_embed()."""
    import dapi
    req = req or dapi.req
    cid = SERVER_CONTROL
    mid = SERVER_CONTROL_PIN
    if not cid or not mid:
        raise RuntimeError("Ghost HQ server-control channel or pin id is missing")
    return req("PATCH", f"/channels/{cid}/messages/{mid}", {
        "content": "",
        "embeds": [server_control_embed()],
        "allowed_mentions": {"parse": []},
    }, reason="Update Server Control panel")


# ───────── HQ channel privacy (role-less members see nothing) ─────────
VIEW = 1 << 10  # VIEW_CHANNEL


def everyone_hidden_overwrite():
    """@everyone cannot view this HQ channel. Being on the approved list does not grant View."""
    return {"id": ADMIN_GUILD, "type": 0, "allow": "0", "deny": str(VIEW)}


def with_everyone_hidden(overwrites):
    """Copy of overwrites with View denied (and not allowed) for @everyone.

    New Ghost HQ channels must go through this so a role-less member can never see them.
    """
    out = []
    seen = False
    for o in overwrites or []:
        o = dict(o)
        if str(o.get("id")) == str(ADMIN_GUILD) and int(o.get("type") or 0) == 0:
            allow = int(o.get("allow") or 0) & ~VIEW
            deny = int(o.get("deny") or 0) | VIEW
            o["allow"] = str(allow)
            o["deny"] = str(deny)
            seen = True
        out.append(o)
    if not seen:
        out.insert(0, everyone_hidden_overwrite())
    return out
