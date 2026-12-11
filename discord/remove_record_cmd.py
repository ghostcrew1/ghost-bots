"""/removerecord in Ghost HQ (Owner; others get a password pop-up): take entries off a permanent record.

Looks up Ghost Squad members and everyone in member_records.json by typed name (autocomplete),
username, mention, or user ID — the HQ user picker can't list people who aren't also in HQ,
and people who have left still have a record. Pick Ban, Kick, Timeout or Warning, or All types. Leave amount blank (or pick All types)
to clear every matching entry. Hosted by Grok (gateway.py via interactions.py).
Never logs passwords.
"""
import sys as _s; _s.path.insert(0, "/data/discord")
import time
import dapi, member_records as M
import names
import hq_members

TYPES = ("ban", "kick", "timeout", "warning")
TYPE_CHOICES = [
    {"name": "Ban", "value": "ban"},
    {"name": "Kick", "value": "kick"},
    {"name": "Timeout", "value": "timeout"},
    {"name": "Warning", "value": "warning"},
    {"name": "All types", "value": "all"},
]
NOUNS = {
    "ban": ("ban", "bans"),
    "kick": ("kick", "kicks"),
    "timeout": ("timeout", "timeouts"),
    "warning": ("warning", "warnings"),
}
CMD = {
    "name": "removerecord",
    "type": 1,
    "dm_permission": False,
    "default_member_permissions": "0",
    "description": "Owner only: take bans, kicks, timeouts or warnings off a person's record",
    "options": [
        {"type": 3, "name": "member", "description": "Name, @username, or user ID — works for people who left",
         "required": True, "autocomplete": True},
        {"type": 3, "name": "type", "description": "What to take off, or All types to clear the whole record",
         "required": True, "choices": TYPE_CHOICES},
        {"type": 4, "name": "amount",
         "description": "How many of the most recent to remove. Leave empty to remove all of this type",
         "required": False, "min_value": 1},
    ],
}
NAMES = {"removerecord"}


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": [], "users": []}}
    d.update(kw)
    return d


def noun(kind, n):
    one, many = NOUNS[kind]
    return one if int(n) == 1 else many


def join_and(parts):
    parts = [p for p in parts if p]
    if not parts:
        return "nothing"
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def by_kind_text(counts, include_zero=False):
    parts = []
    for k in TYPES:
        n = int((counts or {}).get(k) or 0)
        if n or include_zero:
            parts.append(f"{n} {noun(k, n)}")
    return join_and(parts)


def actor_label(uid):
    """Staff-facing name in #📒│activity-log: Mark is always 'the Owner'."""
    if str(uid) == dapi.OWNER:
        return "the Owner"
    try:
        return names.who(uid)
    except Exception:
        return f"<@{uid}>"


def target_label(uid):
    """Readable name for the confirmation (and the log). Falls back to a stored record name or the mention."""
    uid = str(uid)
    try:
        label = names.who(uid)
        if label and label != f"<@{uid}>":
            return label
    except Exception:
        pass
    try:
        stored = ((M.load().get("users") or {}).get(uid) or {}).get("names") or []
        if stored:
            return f"**{stored[-1]}** (`{uid}`)"
    except Exception:
        pass
    return f"<@{uid}>"


def _record_entries():
    """Synthetic member-shaped dicts from member_records.json (includes people who have left)."""
    try:
        users = (M.load().get("users") or {})
    except Exception:
        return []
    out = []
    for uid, u in users.items():
        stored = [n for n in (u or {}).get("names") or [] if n]
        display = stored[-1] if stored else str(uid)
        out.append({
            "nick": display if stored else "",
            "user": {"id": str(uid), "username": stored[0] if stored else "", "global_name": display},
            "_all_names": stored,
            "_from_record": True,
        })
    return out


def _choice_of_record(m):
    u = m.get("user") or {}
    uid = str(u.get("id") or "")
    display = (m.get("nick") or u.get("global_name") or u.get("username") or uid)
    uname = u.get("username") or ""
    suffix = " (left)"
    if uname:
        label = f"{display} (@{uname}){suffix} — {uid}"
    else:
        label = f"{display}{suffix} — {uid}"
    if len(label) > 100:
        keep = 100 - len(f"{suffix} — {uid}")
        label = (display[:max(1, keep - 1)] + "…")[:max(1, keep)] + f"{suffix} — {uid}"
        label = label[:100]
    return {"name": label, "value": uid}


def search(query, mems=None, limit=25):
    """Live Ghost Squad members first, then anyone in member_records.json not already listed."""
    import re
    q = str(query or "").strip().lower()
    q = re.sub(r"^<@!?(\d+)>$", r"\1", q).lstrip("@")
    try:
        live = hq_members.members() if mems is None else mems
    except Exception:
        live = []
    choices = hq_members.search(query, mems=live, limit=limit)
    if len(choices) >= limit:
        return choices
    have = {c["value"] for c in choices}
    live_ids = {(m.get("user") or {}).get("id") for m in live}
    extras = []
    for m in _record_entries():
        uid = (m.get("user") or {}).get("id")
        if not uid or uid in have or uid in live_ids:
            continue
        hay = [x.lower() for x in (m.get("_all_names") or []) if x] + [str(uid)]
        if not q or any(q in h for h in hay):
            extras.append(m)
    extras.sort(key=lambda m: ((m.get("nick") or m["user"].get("global_name") or "").lower(), m["user"]["id"]))
    for m in extras:
        if len(choices) >= limit:
            break
        choices.append(_choice_of_record(m))
        have.add(m["user"]["id"])
    return choices


def autocomplete(inter):
    """Respond to a type-4 interaction with up to 25 choices (cache + record names)."""
    focused = ""
    for o in (inter.get("data") or {}).get("options") or []:
        if o.get("focused"):
            focused = str(o.get("value") or "")
    try:
        choices = search(focused)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "removerecord autocomplete failed", type(e).__name__, flush=True)
        choices = []
    dapi.req("POST", f"/interactions/{inter['id']}/{inter['token']}/callback",
             {"type": 8, "data": {"choices": choices}}, max_wait=1, timeout=5)
    return choices


def resolve_target(opts):
    """Pick a user id from the `member` string (name / username / mention / id / record name).

    Returns (uid, None) or (None, error). Accepts people who have left the server.
    """
    typed = str(opts.get("member") or "").strip()
    if not typed:
        return None, "Type a name, pick someone, or paste a user ID."
    tid, err = hq_members.resolve(typed)
    if tid:
        return tid, None
    raw = typed.strip().strip("<>@!")
    if hq_members._ID.match(raw):
        return raw, None
    q = typed.lstrip("@").lower()
    try:
        users = (M.load().get("users") or {})
    except Exception:
        users = {}
    exact = [uid for uid, u in users.items()
             if q == str(uid) or q in [n.lower() for n in (u or {}).get("names") or [] if n]]
    ids = list(dict.fromkeys(exact))
    if len(ids) == 1:
        return ids[0], None
    if len(ids) > 1:
        return None, "More than one person matches that name. Pick one from the list or paste their user ID."
    return None, err or "I couldn't find that person. Pick someone from the list or paste a user ID."


def confirm_text(who, kind, result):
    """Ephemeral confirmation. Says so when the amount was more than they had, or when all were cleared."""
    n = len(result["removed"])
    remaining = result["remaining"]
    requested = result["requested"]
    if kind == "all":
        if n == 0:
            return f"{who} already has a clean record."
        listed = by_kind_text(result.get("removed_by_kind") or {})
        return f"Cleared {who}'s record: removed {listed}. They now have 0 of each."
    word = noun(kind, n if n else (requested if requested != "all" else 2))
    if n == 0:
        return f"{who} has no {noun(kind, 2)} on record."
    if requested == "all":
        return f"Removed all {n} {word} from {who}. They now have {remaining}."
    if isinstance(requested, int) and n < requested:
        return (f"Removed all {n} {word} from {who} (they only had {n}). "
                f"They now have {remaining}.")
    return f"Removed {n} {word} from {who}. They now have {remaining}."


def log_text(actor, who, kind, result):
    """#📒│activity-log line. Same facts as the confirmation; Mark is 'the Owner' via actor_label."""
    n = len(result["removed"])
    if kind == "all":
        listed = by_kind_text(result.get("removed_by_kind") or {})
        return f"{actor} cleared {who}'s record: removed {listed}. They now have 0 of each."
    return (f"{actor} removed {'all ' if result.get('requested') == 'all' else ''}"
            f"{n} {noun(kind, n)} from {who}. They now have {result['remaining']}.")


def M_in_hq(inter):
    return str(inter.get("_origin_guild") or inter.get("guild_id")) == M.HQ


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
    kind = str(opts.get("type") or "").strip().lower()
    if kind not in TYPES and kind != "all":
        return reply(inter, eph("⚠️ Pick Ban, Kick, Timeout, Warning, or All types."))
    raw_amount = opts.get("amount")
    if raw_amount is None or raw_amount == "":
        amount = None  # leave amount blank = remove all of this type (or everything, if All types)
    else:
        try:
            amount = int(raw_amount)
        except (TypeError, ValueError):
            return reply(inter, eph("⚠️ Amount has to be a whole number of at least 1, or left blank to remove all."))
        if amount < 1:
            return reply(inter, eph("⚠️ Amount has to be at least 1, or left blank to remove all."))
    if kind == "all":
        amount = None
    try:
        result = M.remove_many(target, kind, amount)
    except Exception as e:
        print("removerecord failed", type(e).__name__, flush=True)
        return reply(inter, eph("⚠️ Couldn't update the member record right now."))
    who = target_label(target)
    text = confirm_text(who, kind, result)
    if result["removed"]:
        try:
            import admin_log
            admin_log.activity(log_text(actor_label(uid), who, kind, result), admin_log.ORANGE)
        except Exception:
            pass
    return reply(inter, eph(text))


def register(app_id=None):
    """HQ only (never Ghost Squad 👻). Everyone in HQ sees it; the Owner check + password pop-up gate it."""
    app_id = app_id or dapi.APP
    return dapi.req("POST", f"/applications/{app_id}/guilds/{M.HQ}/commands",
                    {**CMD, "default_member_permissions": None}, max_wait=10)
