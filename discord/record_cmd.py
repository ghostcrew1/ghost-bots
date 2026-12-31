"""/record in Ghost HQ (Owner; others get a password pop-up): a person's permanent history from member_records.json.

Looks up Ghost Squad members by picker, typed name (autocomplete), username, or user ID —
the HQ user picker can't list people who aren't also in HQ.
The card shows display name, @username, id, avatar, the permanent First joined date and current Ghost Squad roles
at the top, plus 📝 Add Staff Note and 👀 Watchlist buttons (password-gated pop-ups, skipped for the Owner).
Hosted by Grok (gateway.py via interactions.py). Never logs passwords.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import time
import dapi, member_records as M
import names

COLOR = 0x95A5A6
WATCH_COLOR = 0xE67E22
CMD = {"name": "record", "type": 1, "dm_permission": False, "default_member_permissions": "0",
       "description": "Owner only: see a person's full history — type a Ghost Squad name or paste an ID",
       "options": [
           {"type": 3, "name": "member", "description": "Name, @username, or user ID in Ghost Squad 👻",
            "required": False, "autocomplete": True},
           {"type": 6, "name": "user", "description": "Or pick someone who is also in Ghost HQ", "required": False},
       ]}
NAMES = {"record"}


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}; d.update(kw); return d


def _row(*c): return {"type": 1, "components": list(c)}


def _iso_ts(iso):
    import datetime
    try:
        return int(datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp())
    except Exception:
        return None


def _squad_member(uid):
    """Live Ghost Squad member object, or None if they are not in the server / the call fails."""
    try:
        return dapi.req("GET", f"/guilds/{M.MAIN}/members/{uid}")
    except Exception:
        return None


def _user(uid):
    try:
        return dapi.req("GET", f"/users/{uid}")
    except Exception:
        return None


def profile(uid, member=None, user=None):
    """Display name, username, avatar, join date and current Ghost Squad roles for the record header."""
    uid = str(uid)
    member = member if member is not None else _squad_member(uid)
    user = user or (member or {}).get("user") or _user(uid) or {}
    if not user.get("id"):
        n = (M.load()["users"].get(uid) or {}).get("names") or []
        user = {"id": uid, "username": n[-1] if n else "", "global_name": "", "avatar": None}
    if member:
        info = names._info_from_member(member)
    else:
        info = names._info_from_user(user, uid)
    if info:
        names.prime(uid, info)
    display = (info or {}).get("display") or names.display_of(member or {}, user) or uid
    username = (info or {}).get("username") or user.get("username") or "unknown"
    joined = None
    if member and member.get("joined_at"):
        joined = _iso_ts(member["joined_at"])
    role_ids = (member or {}).get("roles") or []
    try:
        roles = names.role_labels(role_ids) if member else []
    except Exception:
        roles = []
    return {
        "id": uid,
        "display": display,
        "username": username,
        "who": names.format_who(uid, display, username) if member else names.format_departed(uid, display, username),  # left: no mention (it would show as a number)
        "avatar": names.avatar_url(user) or names.avatar_url(info or {"id": uid}),
        "joined_ts": joined,
        "roles": roles,
        "in_guild": bool(member),
    }


def _birthday_line(uid):
    """🎂 staff view: full date + current age (computed from the date, so it goes up every year)."""
    try:
        import birthdays
        return birthdays.staff_line(uid)
    except Exception:
        return "🎂 Birthday: unavailable"


def record_message(uid, name=None, note=None, member=None, user=None):
    uid = str(uid)
    s = M.summary(uid); c = s["counts"]; w = s["watch"]
    p = profile(uid, member=member, user=user)
    if name:
        p["display"] = name
        p["who"] = names.format_who(uid, name, p["username"]) if p["in_guild"] else names.format_departed(uid, name, p["username"])
    fj = s.get("first_joined")
    if fj is None and p.get("joined_ts"):
        fj = p["joined_ts"]
    join_line = M.first_joined_line(fj)
    if p["in_guild"]:
        role_line = ", ".join(p["roles"]) if p["roles"] else "None besides @everyone"
    else:
        role_line = "Not in the server right now"
    head = (
        f"{p['who']}\n"
        f"ID `{uid}`\n"
        f"{join_line}\n"
        f"{_birthday_line(uid)}\n"
        f"**Roles:** {role_line}\n"
        f"Account created <t:{int(M.snow_ts(uid))}:D>\n"
        f"Joins **{c['join']}** • Leaves **{c['leave']}**" + (" • 🔁 has rejoined" if s["rejoiner"] else "")
    )
    fields = []
    if w["on"]:
        by = names.who(w["by"]) if w.get("by") else "staff"
        fields.append({"name": "👀 WATCHLIST", "value": f"On since <t:{int(w['ts'])}:d> by {by}" + (f"\n**Why:** {w['reason']}" if w.get("reason") else ""), "inline": False})
    fields.append({"name": "Totals", "value": (f"Kicks **{c['kick']}** • Bans **{c['ban']}** • Unbans **{c['unban']}** • Timeouts **{c['timeout']}**\n"
                                               f"Warnings **{c['warning']}** • Strikes **{c['strike']}** • Auto-mod **{c['automod']}** • Applications **{c['application']}**"), "inline": False})
    mod = [e for e in s["events"] if e["kind"] not in ("join", "leave", "note", "watch", "unwatch")]
    body = "\n".join(_record_line(e) for e in mod[-12:]) or "Clean: nothing on record. 👍"
    if len(mod) > 12: body = f"*({len(mod) - 12} older entries not shown)*\n" + body
    fields.append({"name": "Moderation history (oldest → newest)", "value": body[:1020], "inline": False})
    ns = s["notes"]
    nbody = "\n".join(f"<t:{int(e['ts'])}:d> {names.who(e['by']) if e.get('by') else 'staff'}: {e['reason']}" for e in ns[-6:]) or "No staff notes yet."
    if len(ns) > 6: nbody = f"*({len(ns) - 6} older notes not shown)*\n" + nbody
    fields.append({"name": f"📝 Staff notes ({len(ns)})", "value": nbody[:1020], "inline": False})
    jl = [e for e in s["events"] if e["kind"] in ("join", "leave")][-6:]
    if jl:
        fields.append({"name": "Recent joins / leaves", "value": "\n".join(f"<t:{int(e['ts'])}:d> {e['kind']}" for e in jl), "inline": False})
    emb = {"title": f"📒 Record — {p['display']}"[:250], "description": head, "color": WATCH_COLOR if w["on"] else COLOR, "fields": fields,
           "footer": {"text": "Permanent record • never deleted • Owner only"}}
    if p.get("avatar"):
        emb["thumbnail"] = {"url": p["avatar"]}
    comps = [_row({"type": 2, "custom_id": f"rec:note:{uid}", "label": "Add Staff Note", "style": 1, "emoji": {"name": "📝"}},
                  {"type": 2, "custom_id": f"rec:watch:{uid}", "label": "Remove from Watchlist" if w["on"] else "Add to Watchlist",
                   "style": 4 if w["on"] else 2, "emoji": {"name": "👀"}})]
    return {"embeds": [emb], "components": comps, "allowed_mentions": {"parse": []}, **({"content": note} if note else {"content": ""})}


def _record_line(e):
    """Same as member_records.line, but staff mentions include a readable name for HQ."""
    by = e.get("by")
    who = f" by {names.who(by)}" if by and str(by).isdigit() else (f" by {by}" if by else "")
    extra = ""
    if e.get("duration"): extra += f" ({e['duration']})"
    if e.get("form"): extra += f" [{e['form']}]"
    return f"{M.ts_text(e['ts'])} **{e['kind']}**{extra}{who}" + (f": {e['reason']}" if e.get("reason") else "") + \
           (f" _{e.get('source')}_" if e.get("source") and e.get("source") != "bot" else "")


def M_in_hq(inter):
    return str(inter.get("_origin_guild") or inter.get("guild_id")) == M.HQ


def resolve_target(opts):
    """Pick a user id from the `member` string (name / username / id) or the `user` picker.

    Returns (uid, None) or (None, error). Prefers the typed member value when both are set.
    """
    import hq_members
    typed = str(opts.get("member") or opts.get("user_id") or "").strip()
    picker = str(opts.get("user") or "").strip().strip("<@!>")
    if typed:
        tid, err = hq_members.resolve(typed)
        if tid:
            return tid, None
        # People who left won't be in the live member list; a pasted id still works.
        if hq_members._ID.match(typed.strip().strip("<@!>")):
            return typed.strip().strip("<@!>"), None
        return None, err or "I couldn't find that member in Ghost Squad 👻. Pick someone from the list or paste their user ID."
    if picker.isdigit():
        return picker, None
    return None, "Type a name, pick someone, or paste a user ID."


def handle_command(inter, reply, uid):
    """pwguard already verified the password (or skipped it for the Owner). Defer first: the name lookup can be slow."""
    import interactions
    if not interactions._owner_ok(uid, inter):
        return reply(inter, eph("Only the Owner can use this command."))
    reply(inter, {"flags": 64}, typ=5)
    opts = {o["name"]: o.get("value") for o in (inter.get("data") or {}).get("options") or []}
    if not M_in_hq(inter):
        return reply(inter, eph("This lives in Ghost HQ only. Run it there."))
    target, err = resolve_target(opts)
    if err:
        return reply(inter, eph("⚠️ " + err))
    try:
        msg = record_message(target)
    except Exception as e:
        print("record lookup failed", type(e).__name__, flush=True)
        return reply(inter, eph("⚠️ Couldn't read the member record right now."))
    return reply(inter, {**msg, "flags": 64})


def handle_component(inter, reply, uid):
    """rec:note:<uid> / rec:watch:<uid> (buttons → pop-up) and recs:note|watch:<uid> (pop-up submit)."""
    data = inter.get("data") or {}; cid = data.get("custom_id") or ""
    if not cid.startswith(("rec:", "recs:")): return False
    import interactions, pwguard
    parts = cid.split(":"); head, kind, target = parts[0], parts[1], parts[2]
    if not interactions._owner_ok(uid, inter):
        reply(inter, eph("Only the Owner can do that.")); return True
    if not M_in_hq(inter):
        reply(inter, eph("This lives in Ghost HQ only.")); return True
    if head == "rec":                                   # button → modal (must answer at once)
        def rows(*r):
            return pwguard.pw_rows(inter, *r)
        if kind == "note":
            reply(inter, {"custom_id": f"recs:note:{target}", "title": "📝 Add staff note",
                          "components": rows(_ti("text", "What did they do?", 2, True, "Write the note staff will see in /record", 900))}, typ=9)
        else:
            on = M.is_watched(target)
            reply(inter, {"custom_id": f"recs:watch:{target}", "title": "👀 Remove from watchlist" if on else "👀 Add to watchlist",
                          "components": rows(_ti("reason", "Reason (optional)", 2, False, "Why are they being watched?", 400))}, typ=9)
        return True
    vals = {}
    for r in data.get("components") or []:
        for c in r.get("components") or []:
            vals[c.get("custom_id")] = c.get("value") or ""
    reply(inter, None, typ=6)                           # quiet ACK, then edit the result message
    if not pwguard.is_owner_user(uid, inter):
        ok, why = pwguard.check(uid, vals.pop("pw", ""), inter=inter)  # others are lockout-counted
        if not ok:
            reply(inter, eph(why or "🔑 Wrong password.")); return True
    else:
        vals.pop("pw", None)
    try:
        if kind == "note":
            text = vals.get("text", "").strip()
            if not text:
                reply(inter, eph("The note was empty, so nothing was saved.")); return True
            M.add_note(target, text, uid); done = "📝 Staff note saved."
        else:
            on = not M.is_watched(target)
            M.set_watch(target, on, uid, vals.get("reason", "").strip() or None)
            done = "👀 Added to the watchlist. You'll get an alert in HQ if they rejoin or apply." if on else "👀 Removed from the watchlist."
        try:
            import admin_log
            admin_log.activity(f"{'📝 Staff note added to' if kind == 'note' else ('👀 Watchlist ON for' if M.is_watched(target) else '👀 Watchlist OFF for')} {names.who(target)} by {names.who(uid)}.", admin_log.BLUE if hasattr(admin_log, 'BLUE') else None)
        except Exception: pass
        reply(inter, record_message(target, note=done), typ=7)
    except Exception as e:
        print("record update failed", type(e).__name__, flush=True)
        reply(inter, eph("⚠️ Couldn't save that. Try again."))
    return True


def _ti(cid, label, style=1, required=True, ph=None, mx=None):
    t = {"type": 4, "custom_id": cid, "label": label[:45], "style": style, "required": required}
    if ph: t["placeholder"] = ph[:100]
    if mx: t["max_length"] = mx
    return {"type": 1, "components": [t]}


def register(app_id=None):
    """HQ only (never Ghost Squad 👻). Everyone in HQ sees it; the Owner check + password pop-up gate it."""
    app_id = app_id or dapi.APP
    return dapi.req("POST", f"/applications/{app_id}/guilds/{M.HQ}/commands", {**CMD, "default_member_permissions": None}, max_wait=10)
