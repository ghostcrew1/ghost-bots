"""🔒 Verify lockdown (Dec 14, 2026, Mark 5:11 AM): an unverified human sees ONLY #✅│verify.

Every channel/category except #✅│verify:
  - @everyone: View Channel denied
  - every human role except 👻 Ghost (perk roles, Partners, staff roles, Test Account, Admin View ...): View Channel denied
    (their other allow/deny bits are kept, so once the member also has 👻 Ghost the role works as before)
  - 👻 Ghost: View allowed where Ghost (or @everyone, for channels that were public) could see it before
  - bot roles / bot member overwrites untouched
Role-only channels that 👻 Ghost itself can't see (e.g. 🎮 Gamer, Partners chat, Helper channels) can't be opened by
"Ghost AND role" with role overwrites, so verified members get a member overwrite (View) there, synced on verify,
on role changes (GUILD_MEMBER_UPDATE) and by ensure_lockdown (gateway start / health check).
#✅│verify: visible to @everyone; only 👻 Ghost and ⏳ Restricted hide it.
announcements (read-only): Send Messages, threads, reactions denied for @everyone, 👻 Ghost, Partners and staff roles;
bots that post there and the Owner keep posting.
Called from server_verify.ensure_setup(). Never logs tokens.
"""
import sys; sys.path.insert(0, '/data/discord')
import json, os, threading, time

D = "/data/discord"
G = "1465029066401779815"
GHOST = "1572406494962516070"
RESTRICTED = "1577911812685299922"
VERIFY = "1580811426417606656"
ANNOUNCE = "1580435664892198972"
OWNER = "1516119617980989466"
FORTNITE_CH = "1585407008100847689"    # deleted by Mark Dec 23
FORTNITE_VC = "1585409370861211821"    # private Fortnite VC
FORTNITE_CAT = "1477983328291524639"   # Fortnite category (Dec 23, 2026: Fortnite role sees it + its channels)
FORTNITE_ROLE = "1585407006649614618"  # 🎮 Fortnite role
BASELINE = f"{D}/backups/reverify_roles_2026-12-14_all.json"
STATE = f"{D}/verify_lock_members.json"
VIEW = 1 << 10
ADMIN = 1 << 3
SEND, ADD_REACTIONS = 1 << 11, 1 << 6
THREADS = (1 << 35) | (1 << 36) | (1 << 38)
READ_ONLY_DENY = SEND | ADD_REACTIONS | THREADS
_LOCK = threading.RLock()
api = None


def _api(*a, **k):
    if api is not None:
        return api(*a, **k)
    import dapi
    return dapi.req(*a, **k)


def baseline():
    try:
        return json.load(open(BASELINE)).get("channel_overwrites") or {}
    except Exception:
        return {}


def human_roles(roles):
    return [str(r["id"]) for r in roles if str(r["id"]) != G and not r.get("managed")]


def _ow_map(ows):
    return {(str(o["id"]), int(o.get("type", 0))): {"id": str(o["id"]), "type": int(o.get("type", 0)),
                                                   "allow": int(o.get("allow") or 0), "deny": int(o.get("deny") or 0)} for o in ows or []}


def _get(m, oid, typ=0):
    return m.setdefault((oid, typ), {"id": oid, "type": typ, "allow": 0, "deny": 0})


def _sees_in(ows, rid, base_view, roles_by_id):
    """Could role rid view a channel with these overwrites (role-level computation)?"""
    m = _ow_map(ows)
    p = base_view
    ev = m.get((G, 0))
    if ev:
        p = (p & ~ev["deny"]) | ev["allow"]
    o = m.get((rid, 0))
    if o:
        p = (p & ~o["deny"]) | o["allow"]
    return bool(p & VIEW)


def desired(channel, roles, base_view):
    """Return the desired overwrite list for a non-verify channel."""
    m = _ow_map(channel.get("permission_overwrites"))
    humans = human_roles(roles)
    base_ows = (baseline().get(str(channel["id"])) or {}).get("permission_overwrites")
    if base_ows is None:
        base_ows = channel.get("permission_overwrites")
    ghost_before = _sees_in(base_ows, GHOST, base_view, None)
    everyone_before = _sees_in(base_ows, G, base_view, None)
    ev = _get(m, G)
    ev["allow"] &= ~VIEW; ev["deny"] |= VIEW
    for rid in humans:
        if rid == GHOST:
            continue
        o = _get(m, rid)
        o["allow"] &= ~VIEW; o["deny"] |= VIEW
    if ghost_before or everyone_before:
        g = _get(m, GHOST)
        g["deny"] &= ~VIEW; g["allow"] |= VIEW
    if str(channel["id"]) == ANNOUNCE:
        # bots that post announcements keep posting: give each bot role (and bot member overwrite) that can send now an explicit Send allow
        for (oid, typ), o in list(m.items()):
            if (typ == 0 and oid != G and oid not in humans) or (typ == 1 and oid != OWNER):
                if not (o["deny"] & SEND):
                    o["allow"] |= SEND
        for rid in [G] + humans:
            o = _get(m, rid)
            o["allow"] &= ~READ_ONLY_DENY; o["deny"] |= READ_ONLY_DENY
    if str(channel["id"]) in (FORTNITE_CH, FORTNITE_VC):
        # 🎮 Fortnite (Dec 23, 2026, Mark): private channel only the 🎮 Fortnite role can see.
        # The role keeps View; @everyone and 👻 Ghost stay denied.
        f = _get(m, FORTNITE_ROLE)
        f["deny"] &= ~VIEW; f["allow"] |= VIEW
        for rid in (G, GHOST):
            o = _get(m, rid)
            o["allow"] &= ~VIEW; o["deny"] |= VIEW
    else:
        # Fortnite role can see every channel/category Ghost can see (Dec 23, 2026, Mark).
        # Channels Ghost itself can't see (bot system, role-only perk channels ...) stay hidden.
        p = base_view
        ev2 = m.get((G, 0))
        if ev2:
            p = (p & ~ev2["deny"]) | ev2["allow"]
        g2 = m.get((GHOST, 0))
        if g2:
            p = (p & ~g2["deny"]) | g2["allow"]
        if (p & VIEW) or str(channel["id"]) == FORTNITE_CAT or str(channel.get("parent_id") or "") == FORTNITE_CAT:
            f = _get(m, FORTNITE_ROLE)
            f["deny"] &= ~VIEW; f["allow"] |= VIEW
    out = []
    for o in m.values():
        if o["allow"] == 0 and o["deny"] == 0:
            continue
        out.append({"id": o["id"], "type": o["type"], "allow": str(o["allow"]), "deny": str(o["deny"])})
    return out


def role_only_channels(channels, roles, base_view):
    """Channels (not verify) that some human role other than Ghost could see before, but Ghost itself can't see now."""
    out = {}
    humans = [r for r in human_roles(roles) if r != GHOST]
    bl = baseline()
    for c in channels:
        if str(c["id"]) == VERIFY:
            continue
        b = (bl.get(str(c["id"])) or {}).get("permission_overwrites")
        if b is None:
            continue
        if _sees_in(c.get("permission_overwrites"), GHOST, base_view, None):
            continue
        src = [r for r in humans if r != RESTRICTED and _sees_in(b, r, base_view, None)]
        if src:
            out[str(c["id"])] = src
    return out


def _norm(ows):
    return sorted((str(o["id"]), int(o.get("type", 0)), int(o.get("allow") or 0), int(o.get("deny") or 0)) for o in ows or [])


def gate_on():
    """verify.json gate: the verify lockdown is in force."""
    try:
        v = json.load(open(f"{D}/verify.json"))
        return bool(v.get("gate")) and not v.get("disabled")
    except Exception:
        return False


def maintenance_frozen():
    try:
        return bool(json.load(open(f"{D}/maintenance.json")).get("frozen"))
    except Exception:
        return False


def _maint_skip(ch, maint_id):
    """Channels maintenance.py never freezes (its own rules): the 🚧 maintenance channel, the admin area, #server-control panels, #verify."""
    import maintenance as M
    cid = str(ch["id"])
    if maint_id and cid == str(maint_id):
        return True
    if (ch.get("name") in M.MAINT_NAMES or cid in M.MAINT_IDS) and not ch.get("parent_id"):
        return True
    if M.is_admin_area(ch) and not M.is_panel_channel(ch):
        return True
    if M.is_verify_channel(ch):
        return True
    return False


def _frozen_form(M, st, ch, roles_hide):
    cid = str(ch["id"])
    orig = st["originals"][cid]
    return M.panel_frozen_overwrites(orig, cid) if M.is_panel_channel(ch) else M.frozen_overwrites(orig, roles_hide)


def lockdown_originals(channels=None, roles=None):
    """While maintenance is on: put the verify-lockdown form of every saved (unfrozen) original into
    maintenance.json originals, so maintenance-off restores the lockdown instead of the pre-lockdown layout.
    If a channel's live overwrites are still exactly its saved original (a setup script rewrote it while frozen),
    re-freeze it. Never unfreezes, never toggles maintenance."""
    import maintenance as M
    st = M.load_state()
    if not st.get("frozen"):
        return []
    roles = roles or _api("GET", f"/guilds/{G}/roles", max_wait=60)
    channels = channels or _api("GET", f"/guilds/{G}/channels", max_wait=60)
    base_view = VIEW if int({str(r['id']): r for r in roles}[G]["permissions"]) & VIEW else 0
    roles_hide = M.member_role_ids({"roles": roles})
    maint_id = st.get("maintenance_channel")
    st.setdefault("originals", {})
    changed = []
    for c in channels:
        cid = str(c["id"])
        if cid == VERIFY or _maint_skip(c, maint_id):
            continue
        live = c.get("permission_overwrites") or []
        orig = st["originals"].get(cid)
        if orig is None:
            orig = live                      # new channel: treat what it wears now as its unfrozen layout
        fake = dict(c, permission_overwrites=orig)
        want = desired(fake, roles, base_view)
        if _norm(want) != _norm(orig) or cid not in st["originals"]:
            st["originals"][cid] = [M.norm_ow(o) for o in want]
            changed.append(c["name"])
        if True:                             # keep the frozen form no matter what rewrote the channel
            frozen = _frozen_form(M, st, c, roles_hide)
            if M.ow_signature(frozen) != M.ow_signature(live):
                _api("PATCH", f"/channels/{cid}", {"permission_overwrites": frozen}, max_wait=60,
                     reason="Maintenance on: keep channel hidden")
                if c["name"] not in changed:
                    changed.append(c["name"])
    M.save_state(st)
    return changed


def reapply_after_setup(why=""):
    """Call after any setup/repair that rewrites Ghost Squad channel overwrites (startup, health check, timers).
    Maintenance on  -> keep channels hidden and store the lockdown in the saved originals.
    Maintenance off -> re-apply the verify lockdown if the gate is on. Never raises."""
    try:
        if maintenance_frozen():
            if not gate_on():
                return None
            return lockdown_originals()
        if gate_on():
            return ensure_lockdown()
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "verify_lock reapply_after_setup failed", why, type(e).__name__, str(e)[:150], flush=True)
    return None


def ensure_lockdown(channels=None, roles=None):
    if maintenance_frozen():
        # Never write the unfrozen lockdown layout over a frozen server (that un-hid channels during maintenance).
        return lockdown_originals(channels, roles) if gate_on() else []
    roles = roles or _api("GET", f"/guilds/{G}/roles", max_wait=60)
    channels = channels or _api("GET", f"/guilds/{G}/channels", max_wait=60)
    base_view = VIEW if int({str(r['id']): r for r in roles}[G]["permissions"]) & VIEW else 0
    changed = []
    for c in channels:
        if str(c["id"]) == VERIFY:
            continue
        want = desired(c, roles, base_view)
        if _norm(want) != _norm(c.get("permission_overwrites")):
            _api("PATCH", f"/channels/{c['id']}", {"permission_overwrites": want}, max_wait=60, reason="Verify lockdown")
            changed.append(c["name"])
            pass  # no delay beyond rate limits
    return changed


def _load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"granted": {}}


def _save_state(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE)


def sync_member(member, channels=None, roles=None):
    """Give/remove member View overwrites on role-only channels for one member."""
    user = member.get("user") or {}
    uid = str(user.get("id") or "")
    if not uid or user.get("bot") or uid == OWNER:
        return []
    if maintenance_frozen():
        return []                                  # channels are hidden during maintenance; synced again after unfreeze
    roles = roles or _api("GET", f"/guilds/{G}/roles", max_wait=60)
    channels = channels or _api("GET", f"/guilds/{G}/channels", max_wait=60)
    base_view = VIEW if int({str(r['id']): r for r in roles}[G]["permissions"]) & VIEW else 0
    rc = role_only_channels(channels, roles, base_view)
    mroles = {str(r) for r in member.get("roles") or []}
    verified = GHOST in mroles
    by_id = {str(c["id"]): c for c in channels}
    changes = []
    with _LOCK:
        st = _load_state()
        mine = set(st["granted"].get(uid, []))
        for cid, src in rc.items():
            want = verified and bool(mroles & set(src))
            if want and cid not in mine:
                _api("PUT", f"/channels/{cid}/permissions/{uid}", {"type": 1, "allow": str(VIEW), "deny": "0"}, max_wait=60, reason="Verified member: role channel access")
                mine.add(cid); changes.append(("allow", by_id[cid]["name"]))
            elif not want and cid in mine:
                try:
                    _api("DELETE", f"/channels/{cid}/permissions/{uid}", max_wait=60, reason="Not verified / role removed")
                except Exception:
                    pass
                mine.discard(cid); changes.append(("remove", by_id[cid]["name"]))
        if mine:
            st["granted"][uid] = sorted(mine)
        else:
            st["granted"].pop(uid, None)
        _save_state(st)
    return changes


def sync_all():
    roles = _api("GET", f"/guilds/{G}/roles", max_wait=60)
    channels = _api("GET", f"/guilds/{G}/channels", max_wait=60)
    out = {}
    for m in _api("GET", f"/guilds/{G}/members?limit=1000", max_wait=60) or []:
        ch = sync_member(m, channels, roles)
        if ch:
            out[str(m["user"]["id"])] = ch
    return out


def on_member_update(d):
    try:
        if str(d.get("guild_id") or G) != G:
            return
        sync_member(d)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "verify_lock member update error", type(e).__name__, str(e)[:150], flush=True)


def on_verified(uid):
    try:
        m = _api("GET", f"/guilds/{G}/members/{uid}", max_wait=60)
        sync_member(m)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "verify_lock on_verified error", type(e).__name__, str(e)[:150], flush=True)
