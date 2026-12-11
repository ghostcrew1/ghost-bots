"""Per-role leaderboards.

Each role has its own message counter per member. The counter starts at 0 when
the member receives the role (current holders start at 0 from the moment this
system is enabled). Every human message they send afterwards, in any server
text channel, counts. Losing the role drops them from that board; getting it
again starts fresh at 0.

The public board keeps using the separate total-message counts in
msg_leaderboard.json ("counts") and is not filtered by role.

Config: role_boards.json (role -> channel id). Message ids, role_xp, and
role_since live in msg_leaderboard.json.
"""
import sys as _s; _s.path.insert(0, "/data/discord"); import quiet  # server-wide mute switch
import fcntl, json, os, sys, time

D = "/data/discord"
CFG = f"{D}/role_boards.json"
STATE = f"{D}/msg_leaderboard.json"
LOCK = "/data/tmp/lock-msg_leaderboard.py"
G = "1465029066401779815"
OWNER_ROLE = "1577842508099100813"
VIEW, SEND, READ_HIST = 1 << 10, 1 << 11, 1 << 16
NO_SEND = SEND | (1 << 35) | (1 << 36) | (1 << 38)  # send, create threads, send in threads
DISCORD_EPOCH = 1420070400000

# role id, plain name, category id (the role's own area), channel slug
ROLES = [
    {"role": "1572406494962516070", "name": "Ghost", "slug": "ghost", "category": "1575702114292727891"},
    {"role": "1572673992370683999", "name": "YouTube Fam", "slug": "youtube-fam", "category": "1575702099998806140"},
    {"role": "1572406492890406932", "name": "Gamer", "slug": "gamer", "category": "1575702105661116426"},
    {"role": "1572411621983391764", "name": "Recruiter", "slug": "recruiter", "category": "1575702095301181480"},
]
ROLE_IDS = [s["role"] for s in ROLES]
ROLE_NAMES = {s["role"]: s["name"] for s in ROLES}


def snowflake_now():
    return str((int(time.time() * 1000) - DISCORD_EPOCH) << 22)


def load_cfg():
    try:
        return json.load(open(CFG))
    except Exception:
        return {}


def _xp(st):
    return st.setdefault("role_xp", {})


def _since(st):
    return st.setdefault("role_since", {})


def grant(st, role_id, uid, now_sf=None):
    """Start (or restart) this member's counter for the role at 0, from now."""
    uid, role_id = str(uid), str(role_id)
    now_sf = str(now_sf or snowflake_now())
    _xp(st).setdefault(role_id, {})[uid] = 0
    _since(st).setdefault(role_id, {})[uid] = now_sf


def revoke(st, role_id, uid):
    uid, role_id = str(uid), str(role_id)
    (_xp(st).get(role_id) or {}).pop(uid, None)
    (_since(st).get(role_id) or {}).pop(uid, None)


def reconcile(people, st):
    """Sync holders from the current member list. New holders start at 0 from now;
    members who lost the role are dropped. Idempotent for existing holders."""
    now_sf = snowflake_now()
    added, dropped = 0, 0
    for spec in ROLES:
        rid = spec["role"]
        holders = {m["user"]["id"] for m in people if rid in (m.get("roles") or [])}
        known = set((_since(st).get(rid) or {}))
        for uid in holders - known:
            grant(st, rid, uid, now_sf)
            added += 1
        for uid in known - holders:
            revoke(st, rid, uid)
            dropped += 1
    if added or dropped:
        print(f"role boards reconcile: +{added} started at 0, -{dropped} dropped")
    return st


def count_message(uid, msg_id, st):
    """Increment every role counter this member is currently tracking, if the
    message is newer than when they received that role."""
    uid, msg_id = str(uid), str(msg_id)
    try:
        mid = int(msg_id)
    except (TypeError, ValueError):
        return
    xp, since = _xp(st), _since(st)
    for rid in ROLE_IDS:
        start = (since.get(rid) or {}).get(uid)
        if not start:
            continue
        try:
            if mid > int(start):
                bucket = xp.setdefault(rid, {})
                bucket[uid] = int(bucket.get(uid) or 0) + 1
        except (TypeError, ValueError):
            continue


def on_member_update(d):
    """Gateway hook: GUILD_MEMBER_UPDATE. Starts or drops a role counter immediately."""
    if str(d.get("guild_id") or "") != G:
        return
    uid = str((d.get("user") or {}).get("id") or "")
    if not uid:
        return
    roles = {str(r) for r in (d.get("roles") or [])}
    with open(LOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            st = json.load(open(STATE))
        except Exception:
            st = {}
        changed = []
        for rid in ROLE_IDS:
            has, had = rid in roles, uid in (_since(st).get(rid) or {})
            if has and not had:
                grant(st, rid, uid)
                changed.append("+" + ROLE_NAMES[rid])
            elif had and not has:
                revoke(st, rid, uid)
                changed.append("-" + ROLE_NAMES[rid])
        if changed:
            tmp = STATE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(st, f, indent=2, sort_keys=True)
                f.write("\n")
            os.replace(tmp, STATE)
            print("role board roles", uid, " ".join(changed), flush=True)


def overwrites_for(category, role_id):
    """Category overwrites (so admins/bots keep access), with the role made read-only and the Owner added."""
    out = {o["id"]: {"id": o["id"], "type": o["type"], "allow": str(o["allow"]), "deny": str(o["deny"])}
           for o in category.get("permission_overwrites") or []}
    out[role_id] = {"id": role_id, "type": 0, "allow": str(VIEW | READ_HIST), "deny": str(NO_SEND)}
    out[OWNER_ROLE] = {"id": OWNER_ROLE, "type": 0, "allow": str(VIEW | SEND | READ_HIST), "deny": "0"}
    return list(out.values())


def setup(dapi):
    """Create any missing board channels (never touches existing channels' permissions). Returns the config."""
    roles = {r["id"]: r for r in dapi.req("GET", f"/guilds/{G}/roles")}
    chans = dapi.req("GET", f"/guilds/{G}/channels")
    cats = {c["id"]: c for c in chans if c["type"] == 4}
    cfg = load_cfg()
    for spec in ROLES:
        rid = spec["role"]
        emoji = roles[rid]["name"].split(" ")[0]
        name = f"{emoji}│{spec['slug']}-leaderboard"
        have = next((c for c in chans if str(c["id"]) == str(cfg.get(rid, {}).get("channel_id"))), None) or \
            next((c for c in chans if c["type"] == 0 and c.get("parent_id") == spec["category"] and c["name"] == name), None)
        if not have:
            cat = cats[spec["category"]]
            have = dapi.req("POST", f"/guilds/{G}/channels", {
                "name": name, "type": 0, "parent_id": spec["category"],
                "topic": f"{spec['name']} Leaderboard - top chatters among {roles[rid]['name']} members only. Updates live.",
                "permission_overwrites": overwrites_for(cat, rid)}, reason="Per-role leaderboard")
            print(f"created #{have['name']} ({have['id']})")
        else:
            print(f"exists #{have['name']} ({have['id']})")
        cfg[rid] = {"channel_id": have["id"], "name": spec["name"], "channel_name": have["name"]}
    tmp = CFG + ".tmp"; json.dump(cfg, open(tmp, "w"), indent=2); os.replace(tmp, CFG)
    return cfg


def refresh(ml, counts, people, names, now, state):
    """Redraw every role board from role_xp (not the public totals).
    One failing board never stops the others or the public board."""
    del counts  # public totals are not used; role boards have their own counters
    cfg = load_cfg()
    ids = dict(state.get("role_boards") or {})
    xp_all = state.get("role_xp") or {}
    since_all = state.get("role_since") or {}
    for spec in ROLES:
        rid = spec["role"]
        c = cfg.get(rid) or {}
        if not c.get("channel_id"):
            print(f"role board {spec['name']}: no channel configured, skipped")
            continue
        try:
            holders = set(since_all.get(rid) or {})
            xp = xp_all.get(rid) or {}
            ranked = sorted(
                ((u, int(n)) for u, n in xp.items() if u in holders and int(n) > 0),
                key=lambda r: (-r[1], int(r[0])),
            )[:10]
            rows = [(i, names.get(u, u), n) for i, (u, n) in enumerate(ranked, 1)]
            img = ml.render_leaderboard(
                rows, now,
                title=f"{spec['name']} Leaderboard",
                subtitle=f"{spec['name']} members only - chat more to climb!",
            )
            mid, created, _ = ml.post_or_edit_image(c["channel_id"], ids.get(rid), img)
            ids[rid] = mid
            print(
                f"role board {spec['name']}: {len(holders)} members, {len(rows)} ranked, "
                f"message={mid}{' (new, pinned)' if created else ''}"
            )
        except Exception as e:
            print(f"role board {spec['name']} error: {type(e).__name__}: {e}")
    return ids


if __name__ == "__main__":
    import bot_env; bot_env.ensure_discord_tokens()
    import dapi
    if "--setup" in sys.argv:
        setup(dapi)
