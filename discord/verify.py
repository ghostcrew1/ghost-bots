"""Ghost role on join (the #✅verify button has been retired).

New members get the 👻 Ghost role automatically when they join, unless they
are a bot, still in Discord membership screening (`pending`), or hold
⏳ Restricted. gateway.py calls grant_on_join on GUILD_MEMBER_ADD and on
GUILD_MEMBER_UPDATE (so a pending member gets Ghost after they finish
screening). The old Verify button handler is kept as a safety net.
"""
import sys as _s; _s.path.insert(0, "/data/discord"); import quiet  # server-wide mute switch
import json, os, threading, time
from copy import deepcopy
import dapi
from dapi import G, OWNER, req

D = "/data/discord"
STATE = f"{D}/verify.json"
SAVE_DIR = f"{D}/saved_preverify_2026-11-21"
TEST = "1572421845968224266"
EXISTING_GHOST = "1572406494962516070"  # 👻 Ghost, used by welcome.py
CUSTOM_ID = "verify_member"
RESTRICTED_ROLE = "1577911812685299922"  # ⏳ Restricted; never auto-grant Ghost
VERIFY_CHANNEL_ID = "1573607187044114573"
VIEW = 1 << 10
SEND = 1 << 11
READ = 1 << 16
ADD_REACTIONS = 1 << 6
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
SEND_MESSAGES_IN_THREADS = 1 << 38
COLOR = 0x9B59B6
GROK_ROLE = "1572387840774381639"
GROK_ALLOW = VIEW | SEND | READ | ADD_REACTIONS


def load():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.replace(tmp, STATE)


def ghost_id(st=None):
    st = st if st is not None else load()
    return str(st.get("role") or EXISTING_GHOST)


def find_or_create_ghost_role():
    """Use the role named Ghost (including 👻 Ghost) if it exists; create only if missing."""
    guild = req("GET", f"/guilds/{G}?with_counts=false")
    found = None
    for role in guild.get("roles") or []:
        name = (role.get("name") or "").strip()
        key = name.lower().replace("👻", "").strip()
        if key == "ghost" or name.lower() == "ghost":
            found = str(role["id"])
            if str(role["id"]) == EXISTING_GHOST:
                break
    if found:
        return found
    created = req("POST", f"/guilds/{G}/roles", {
        "name": "Ghost", "permissions": "0", "mentionable": False, "hoist": False,
    }, reason="Verification gate: Ghost role")
    return str(created["id"])


def verify_overwrites():
    return [
        {"id": G, "type": 0, "allow": str(VIEW | READ),
         "deny": str(SEND | ADD_REACTIONS | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS | SEND_MESSAGES_IN_THREADS)},
        {"id": GROK_ROLE, "type": 0, "allow": str(GROK_ALLOW), "deny": "0"},
        {"id": OWNER, "type": 1, "allow": str((1 << 53) - 1), "deny": "0"},
    ]


def panel_message():
    emb = {"title": "Verify", "color": COLOR,
           "description": "Tap the button below to get the Ghost role and enter the server.",
           "footer": {"text": "Grok • Ghost Squad 👻"}}
    return {"embeds": [emb], "components": [{"type": 1, "components": [
        {"type": 2, "custom_id": CUSTOM_ID, "label": "✅ Verify", "style": 3}]}]}


def ensure_channel(st, role):
    """Retired. Never creates #✅│verify — the gate is gone and must not come back."""
    return None


def ensure_panel(st, channel_id):
    """Retired. Never posts the Verify button."""
    return None



def everyone_can_view(overwrites):
    ev = next((o for o in (overwrites or []) if str(o.get("id")) == G and int(o.get("type") or 0) == 0), None)
    if ev is None:
        return True
    if int(ev.get("deny") or 0) & VIEW:
        return False
    return True


def with_ghost_view(overwrites, role):
    """Keep existing overwrites. On public channels: deny @everyone VIEW, allow Ghost VIEW.
    Private channels (already deny @everyone VIEW) are left private — no Ghost view added.
    🧪 role overwrites are kept as-is.
    """
    by = {}
    for ow in overwrites or []:
        n = {"id": str(ow["id"]), "type": int(ow["type"]),
             "allow": str(int(ow.get("allow") or 0)), "deny": str(int(ow.get("deny") or 0))}
        by[(n["type"], n["id"])] = n
    if not everyone_can_view(list(by.values())):
        return [by[k] for k in sorted(by)]
    if (0, G) in by:
        ow = by[(0, G)]
        ow["allow"] = str(int(ow["allow"]) & ~VIEW)
        ow["deny"] = str(int(ow["deny"]) | VIEW)
    else:
        by[(0, G)] = {"id": G, "type": 0, "allow": "0", "deny": str(VIEW)}
    if (0, role) in by:
        ow = by[(0, role)]
        ow["allow"] = str(int(ow["allow"]) | VIEW)
        ow["deny"] = str(int(ow["deny"]) & ~VIEW)
    else:
        by[(0, role)] = {"id": role, "type": 0, "allow": str(VIEW), "deny": "0"}
    return [by[k] for k in sorted(by)]


def list_members():
    out, after = [], None
    while True:
        path = f"/guilds/{G}/members?limit=1000"
        if after:
            path += f"&after={after}"
        batch = req("GET", path) or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 1000:
            break
        after = batch[-1]["user"]["id"]
    return out


def grant_ghost(role):
    """Give Ghost to every current member and bot who does not already have it."""
    granted = []
    already = []
    for m in list_members():
        user = m.get("user") or {}
        member_id = str(user.get("id") or "")
        if not member_id:
            continue
        roles = [str(r) for r in (m.get("roles") or [])]
        if role in roles:
            already.append(member_id)
            continue
        req("PUT", f"/guilds/{G}/members/{member_id}/roles/{role}", reason="Verification gate: existing member")
        granted.append(member_id)
    return granted, already


def _welcome_after_verify(member_id):
    """Post the usual welcome once the member can actually see #welcome-center."""
    path = f"{D}/welcomed.json"
    try:
        seen = set(json.load(open(path)))
    except Exception:
        seen = set()
    if member_id in seen:
        return
    try:
        import welcome as W
        import youtube_fam
        yt = " Welcome from YouTube!" if youtube_fam.is_pending(member_id) else ""
        W.req("POST", f"/channels/{W.WELCOME}/messages", {
            "content": (f"👻 Welcome to **Ghost Squad 👻**, <@{member_id}>! Glad you're here. "
                        f"Start in <#{W.START_HERE}>, read <#{W.RULES}>, then come say hi and keep an "
                        f"eye out for new uploads from @Youtube_ghost8.{yt}"),
            "allowed_mentions": {"users": [member_id]},
        })
        try:
            import personal_invites
            personal_invites.send_personal_invite_dm(member_id)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "personal invite failed", type(e).__name__, str(e)[:200], flush=True)
        if yt:
            youtube_fam.pop_pending(member_id)
        seen.add(member_id)
        json.dump(sorted(seen), open(path, "w"))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "verify welcome failed", type(e).__name__, str(e)[:200], flush=True)


def restricted_role():
    """⏳ Restricted role id. Prefer ban_appeals.json; fall back to the known id."""
    try:
        import ban_appeals
        return str(ban_appeals.restricted_role_id() or "") or RESTRICTED_ROLE
    except Exception:
        return RESTRICTED_ROLE


def grant_decision(member):
    """Decide whether this member should get Ghost.

    Returns one of: 'grant', 'already', 'skip_bot', 'skip_pending',
    'skip_restricted', 'skip_gate', 'skip_no_id'.
    """
    user = member.get("user") or {}
    mid = str(user.get("id") or member.get("id") or "")
    if not mid:
        return "skip_no_id"
    if user.get("bot") or member.get("bot"):
        return "skip_bot"
    if member.get("pending"):
        return "skip_pending"
    roles = [str(r) for r in (member.get("roles") or [])]
    rid = restricted_role()
    if rid and rid in roles:
        return "skip_restricted"
    if ghost_id() in roles:
        return "already"
    if load().get("gate"):          # ✅│verify picture-code gate is on: Ghost is given only by grant_verified (server_verify.py)
        return "skip_gate"
    return "grant"


def grant_on_join(member, req_fn=None):
    """Give 👻 Ghost to a new (or updated) member. Safe to call on every join/update.

    Skips bots, pending members, and anyone with ⏳ Restricted.
    Mutates member['roles'] when a grant succeeds so welcome.py can see it.
    Returns the grant_decision() result, or 'granted'.
    """
    decision = grant_decision(member)
    if decision != "grant":
        return decision
    user = member.get("user") or {}
    mid = str(user.get("id") or member.get("id") or "")
    role = ghost_id()
    put = req_fn or req
    put("PUT", f"/guilds/{G}/members/{mid}/roles/{role}", reason="Auto Ghost on join")
    roles = [str(r) for r in (member.get("roles") or [])]
    if role not in roles:
        roles.append(role)
    member["roles"] = roles
    return "granted"


def grant_verified(member_id, req_fn=None):
    """They typed the picture code in #✅│verify: give 👻 Ghost (same role as before) and run the usual welcome. Returns 'granted'/'already'."""
    put = req_fn or req
    role = ghost_id()
    m = put("GET", f"/guilds/{G}/members/{member_id}")
    if role in [str(r) for r in (m.get("roles") or [])]:
        return "already"
    put("PUT", f"/guilds/{G}/members/{member_id}/roles/{role}", reason="Verified: typed the picture code")
    if req_fn is None:
        threading.Thread(target=_welcome_after_verify, args=(str(member_id),), daemon=True).start()   # welcome after the role, in background
    return "granted"


def grant_missing_ghost(req_fn=None):
    """Give Ghost to current human members who don't have it and aren't restricted."""
    granted, skipped = [], []
    put = req_fn or req
    for m in list_members():
        decision = grant_decision(m)
        user = m.get("user") or {}
        mid = str(user.get("id") or "")
        if decision == "grant":
            result = grant_on_join(m, req_fn=put)
            if result == "granted":
                granted.append(mid)
            else:
                skipped.append((mid, result))
        elif decision != "already":
            skipped.append((mid, decision))
    return granted, skipped


def hide_verify_channel(st=None):
    """Hide #✅│verify from @everyone and Ghost. Restricted stays hidden. Channel is kept."""
    st = st if st is not None else load()
    ch_id = str(st.get("channel") or VERIFY_CHANNEL_ID)
    ch = req("GET", f"/channels/{ch_id}")
    by = {}
    for ow in ch.get("permission_overwrites") or []:
        n = {"id": str(ow["id"]), "type": int(ow["type"]),
             "allow": str(int(ow.get("allow") or 0)), "deny": str(int(ow.get("deny") or 0))}
        by[(n["type"], n["id"])] = n
    ev = by.get((0, G), {"id": G, "type": 0, "allow": "0", "deny": "0"})
    ev["allow"] = str(int(ev["allow"]) & ~VIEW)
    ev["deny"] = str(int(ev["deny"]) | VIEW)
    by[(0, G)] = ev
    rid = restricted_role()
    if rid:
        ro = by.get((0, rid), {"id": rid, "type": 0, "allow": "0", "deny": "0"})
        ro["allow"] = str(int(ro["allow"]) & ~VIEW)
        ro["deny"] = str(int(ro["deny"]) | VIEW)
        by[(0, rid)] = ro
    # Do not grant Ghost view — members should not see the retired channel.
    if (0, ghost_id()) in by:
        gw = by[(0, ghost_id())]
        gw["allow"] = str(int(gw["allow"]) & ~VIEW)
        gw["deny"] = str(int(gw["deny"]) | VIEW)
    req("PATCH", f"/channels/{ch_id}", {
        "topic": "Retired. New members get the Ghost role automatically when they join.",
        "permission_overwrites": [by[k] for k in sorted(by)],
    }, reason="Retire verify gate: hide from @everyone")
    return ch_id


def delete_panel_message(st=None):
    """Delete the Verify button message if it is still there."""
    st = st if st is not None else load()
    ch_id, mid = st.get("channel"), st.get("panel")
    if ch_id and mid:
        try:
            req("DELETE", f"/channels/{ch_id}/messages/{mid}")
        except dapi.HTTPErr as e:
            if e.code != 404:
                raise
    st["panel"] = None
    return st


def disable_gate():
    """Delete the Verify button and #✅│verify, and grant Ghost to stuck human members."""
    st = load()
    st["disabled"] = True
    try:
        delete_panel_message(st)
    except dapi.HTTPErr as e:
        if e.code != 404:
            raise
    st = delete_verify_channel(st)
    granted, skipped = grant_missing_ghost()
    return {"channel": st.get("channel"), "granted": granted, "skipped": skipped, "deleted": True}


def handle_component(inter, reply=dapi.respond):
    """Returns True if this interaction was the (retired) Verify button. Safety net only."""
    data = inter.get("data") or {}
    if data.get("custom_id") != CUSTOM_ID:
        return False
    member_id, member = dapi.clicker(inter)
    decision = grant_decision(member)
    if decision == "skip_restricted":
        reply(inter, {"content": "Your access is restricted, so I can't give you Ghost.", "flags": 64, "allowed_mentions": {"parse": []}})
        return True
    if decision == "grant":
        role = ghost_id()
        req("PUT", f"/guilds/{G}/members/{member_id}/roles/{role}", reason="Verified")
        roles = [str(r) for r in (member.get("roles") or [])]
        if role not in roles:
            roles.append(role)
        member["roles"] = roles
        # Reply first so Discord never shows "didn't respond in time", then welcome.
        reply(inter, {"content": "✅ You already have access — welcome!", "flags": 64, "allowed_mentions": {"parse": []}})
        _welcome_after_verify(member_id)
        return True
    reply(inter, {"content": "✅ You already have access — welcome!", "flags": 64, "allowed_mentions": {"parse": []}})
    return True


def _write_restore_md(path, role, channel_id=None, panel_id=None):
    text = f"""# Restore pre-verification channel overwrites

Saved: 2026-11-21, America/New_York.

This folder is a snapshot taken **before** the member verification gate was applied.

## What was saved

- `channels_live.json` — every channel as it was on Discord at save time. The server was in maintenance (frozen), so these live overwrites are the **frozen** ones.
- `maintenance.json` — full copy of the maintenance state file at save time, including `originals` (the **unfrozen** overwrites that unfreeze would have restored).
- `maintenance_originals.json` — just the `originals` map from that file.
- `roles.json` — guild roles at save time.
- `members.json` — members and their roles at save time.

The verification gate:

- Uses the Ghost role id `{role}` (name 👻 Ghost).
- Hides every previously public channel from @everyone and grants VIEW to Ghost instead.
- Leaves already-private channels (sneak-peeks and staff/system channels) private — Ghost does **not** get view there. APPLICATIONS_REMOVED: the old Applications category (#pending, #accepted, #denied) was deleted; do not recreate it.
- Creates #✅verify (channel id may be listed in `/data/discord/verify.json`).

## How to restore

The server may still be frozen. Restore the **unfrozen originals**, not the live frozen overwrites, unless you also want to undo the freeze.

1. Stop or be aware of the 15-minute maintenance routine so it does not re-apply freeze mid-restore.
2. If maintenance is still on (`maintenance.json` has `"frozen": true`):
   - Copy `maintenance_originals.json` back over the `originals` key in `/data/discord/maintenance.json` (or restore the whole `maintenance.json` from this folder).
   - Then either leave it frozen (the next freeze sync will hide channels from the restored originals) or run `python3 /data/discord/maintenance.py --unfreeze` to restore those originals live.
3. If maintenance is off:
   - For each channel in `maintenance_originals.json`, PATCH `/channels/{{id}}` with `permission_overwrites` set to the saved list.
   - Admin channels were not in originals and were not changed; `channels_live.json` has their overwrites if you need them.
4. #✅verify can be deleted after overwrites are restored if you no longer want the gate.
5. Do not print bot tokens. Do not give the original test account (1572421845968224266) any staff or 🧪 roles.

Channel `{channel_id or "(created after this file was first written)"}` and panel message `{panel_id or "(n/a)"}` refer to #✅verify once it exists.
"""
    open(path, "w").write(text)


def save_preverify_snapshot():
    os.makedirs(SAVE_DIR, exist_ok=True)
    chans = req("GET", f"/guilds/{G}/channels") or []
    json.dump(chans, open(f"{SAVE_DIR}/channels_live.json", "w"), indent=2)
    maint_path = f"{D}/maintenance.json"
    if os.path.exists(maint_path):
        raw = open(maint_path).read()
        open(f"{SAVE_DIR}/maintenance.json", "w").write(raw)
        try:
            st = json.loads(raw)
            json.dump(st.get("originals") or {}, open(f"{SAVE_DIR}/maintenance_originals.json", "w"), indent=2)
        except Exception:
            pass
    guild = req("GET", f"/guilds/{G}")
    json.dump(guild.get("roles") or [], open(f"{SAVE_DIR}/roles.json", "w"), indent=2)
    slim = []
    for m in list_members():
        u = m.get("user") or {}
        slim.append({"id": u.get("id"), "username": u.get("username"), "bot": bool(u.get("bot")),
                     "roles": m.get("roles") or []})
    json.dump(slim, open(f"{SAVE_DIR}/members.json", "w"), indent=2)
    _write_restore_md(f"{SAVE_DIR}/RESTORE.md", EXISTING_GHOST)


def update_maintenance_originals(role):
    """Rewrite saved unfrozen overwrites so unfreeze restores Ghost-based view."""
    path = f"{D}/maintenance.json"
    st = json.load(open(path))
    orig = st.get("originals") or {}
    changed = 0
    for cid, ows in list(orig.items()):
        new = with_ghost_view(ows, role)
        if json.dumps(new, sort_keys=True) != json.dumps(
            [{"id": str(o["id"]), "type": int(o["type"]),
              "allow": str(int(o.get("allow") or 0)), "deny": str(int(o.get("deny") or 0))}
             for o in ows],
            sort_keys=True,
        ):
            orig[cid] = new
            changed += 1
    st["originals"] = orig
    tmp = path + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.replace(tmp, path)
    return changed, st.get("frozen")


def setup():
    """Retired. Refuses to recreate #✅│verify or the Verify button."""
    raise RuntimeError(
        "The verify gate is retired. New members get the Ghost role automatically "
        "when they join. Do not recreate #✅│verify."
    )


def delete_verify_channel(st=None):
    """Delete #✅│verify if it still exists. 404 is fine. Marks state deleted."""
    st = st if st is not None else load()
    ch_id = str(st.get("channel") or st.get("deleted_channel_id") or VERIFY_CHANNEL_ID or "")
    if ch_id:
        try:
            req("DELETE", f"/channels/{ch_id}", reason="Retire verify gate: delete channel")
        except dapi.HTTPErr as e:
            if e.code != 404:
                raise
    st["channel"] = None
    st["panel"] = None
    st["disabled"] = True
    st["deleted"] = True
    st["deleted_channel_id"] = ch_id or st.get("deleted_channel_id") or VERIFY_CHANNEL_ID
    save(st)
    return st


if __name__ == "__main__":
    import sys
    if "--disable" in sys.argv or "--delete-channel" in sys.argv:
        r = disable_gate()
        # Do not print tokens. IDs and counts only.
        print("disabled", True)
        print("deleted", True)
        print("channel", r.get("channel"))
        print("granted", len(r["granted"]), "ids", ",".join(r["granted"]) or "-")
        print("skipped", len(r["skipped"]))
        for mid, why in r["skipped"]:
            print("  skip", mid, why)
    elif "--setup" in sys.argv:
        print("refused: the verify gate is retired; not recreating #verify")
        raise SystemExit(2)
    else:
        print("usage: python3 verify.py --disable")
