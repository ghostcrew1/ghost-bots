"""Ghost HQ-only admin commands: member / channel / role pickers that search Ghost Squad 👻.

Every admin, owner and staff slash command lives ONLY in Ghost HQ. Ghost Squad keeps just the
member commands (MEMBER_COMMANDS) plus the Helper requests (HELPER_COMMANDS, role-gated in Squad).

HQ's own user / channel / role pickers only list HQ things, so in HQ every such option is a STRING option
with live autocomplete over Ghost Squad (members also include people from member_records.json who left).
It accepts a raw ID, a mention (<@id>, <#id>) or an exact name. The action still applies in Ghost Squad.
`/record`, `/removerecord`, `/hq-approve` and `/hq-unapprove` are handled by their own modules (SELF_HANDLED) and are left alone.
Never logs tokens or typed values.
"""
import re, threading, time

import dapi, ghost_hq, hq_members

SQUAD = "1465029066401779815"
HQ = "1577836105427066923"
MEMBER_COMMANDS = {"avatar", "banner", "coinflip", "level", "rank", "roll", "server", "tictactoe", "trivia", "userinfo"}
# These six also stay registered in Ghost HQ (Squad-member autocomplete) so staff can still run them there.
MEMBER_ALSO_IN_HQ = {"avatar", "banner", "level", "roll", "server", "userinfo"}
HELPER_COMMANDS = {"helper-ban", "helper-kick", "helper-timeout"}      # ⭐ Helper requests: Helper-role-gated in Squad
APPLY_COMMANDS = {"apply"}                                              # Apply grok member command
SQUAD_OK = MEMBER_COMMANDS | HELPER_COMMANDS | APPLY_COMMANDS
# Dec 10, 2026: Mark's explicit exception to the HQ-only rule. /edit-message also works in Ghost Squad 👻, but only for Mark and 👑 Owner
# (checked in edit_message_cmd.py, no password option there).
SQUAD_OWNER_EXCEPTIONS = {"edit-message"}
SELF_HANDLED = {"partner-blacklist", "record", "removerecord", "casefile", "hq-approve", "hq-unapprove"}  # own member option + own autocomplete

MEMBER_OPTS = {"user", "member"}
CHANNEL_OPTS = {"channel", "from", "to"}
ROLE_OPTS = {"role"}
VOICE_OPTS = {"from", "to"}
# People who left may still be targeted by these (the handler copes); everything else needs a current member.
LEFT_OK = {"ban", "warnings", "clearwarnings", "purge", "userinfo", "avatar", "banner", "leaderboard-remove", "xp"}
# Commands that quietly use the channel they were typed in when no channel is given. In HQ that would be an
# HQ channel, so HQ must name the Ghost Squad channel.
NEEDS_CHANNEL = {"purge", "slowmode", "say", "post-embed", "sticky-setup", "sticky-enable", "sticky-disable", "sticky-preview"}
ENFORCER_APP = "1572676660745084958"  # its /lock and /unlock take a channel (Grok's take a person)
NEEDS_CHANNEL_SUB = {"giveaway": "start", "poll": "create"}
CHANNEL_DESC = "Channel in Ghost Squad 👻 (start typing the name or paste the channel ID)"
ROLE_DESC = "Role in Ghost Squad 👻 (start typing the name or paste the role ID)"

_ID = re.compile(r"^\d{15,22}$")
_MENTION = re.compile(r"^<[@#&]!?(\d{15,22})>$")
_lock = threading.Lock()
_cache = {}  # "channels"/"roles" -> (expires, list)
TTL = 60


def kind_of(optname):
    if optname in MEMBER_OPTS: return "member"
    if optname in CHANNEL_OPTS: return "channel"
    if optname in ROLE_OPTS: return "role"
    return None


def from_hq(inter):
    return ghost_hq.from_hq(inter)


# ───────────────────────── Ghost Squad only gate ─────────────────────────
def squad_refusal(inter, extra_ok=()):
    """Text to reply when an admin slash command was run in Ghost Squad 👻 (or anywhere outside HQ); else None."""
    if inter.get("type") != 2: return None
    if from_hq(inter): return None
    name = (inter.get("data") or {}).get("name")
    if name in SQUAD_OK or name in extra_ok or name in SQUAD_OWNER_EXCEPTIONS: return None
    return "🔒 That's an admin command, so it only works in Ghost HQ. Use it there."


# ───────────────────────── schema (registration) ─────────────────────────
def _convert(opts):
    out = []
    for o in opts or []:
        o = dict(o)
        t = o.get("type")
        if t in (1, 2):
            o["options"] = _convert(o.get("options")); out.append(o); continue
        if o.get("name") in MEMBER_OPTS and t == 6:
            o.update(type=3, autocomplete=True, description=hq_members.OPT_DESC)
        elif o.get("name") in CHANNEL_OPTS and t == 7:
            o.update(type=3, autocomplete=True, description=CHANNEL_DESC); o.pop("channel_types", None)
        elif o.get("name") in ROLE_OPTS and t == 8:
            o.update(type=3, autocomplete=True, description=ROLE_DESC)
        out.append(o)
    return out


def hq_schema(cmd, app_name=None):
    """Ghost HQ copy of a command: Ghost Squad pickers (string + autocomplete), open permissions (the handler checks)."""
    if cmd.get("name") in SELF_HANDLED:
        return {**cmd, "default_member_permissions": None}
    out = dict(cmd)
    opts = list(cmd.get("options") or [])
    if cmd.get("name") == "purge" and not any(o.get("name") == "channel" for o in opts):
        opts.append({"type": 7, "name": "channel", "description": "Channel", "required": False})
    out["options"] = _convert(opts)
    if not out["options"]: out.pop("options")
    out["default_member_permissions"] = None
    return out


# ───────────────────────── Ghost Squad data ─────────────────────────
def _squad(kind):
    now = time.time()
    with _lock:
        hit = _cache.get(kind)
        if hit and hit[0] > now: return hit[1]
    try:
        data = hq_members._get(f"/guilds/{SQUAD}/{kind}")
    except Exception:
        data = None
    if isinstance(data, list):
        with _lock: _cache[kind] = (now + TTL, data)
        return data
    return hit[1] if hit else []


def _record_users():
    try:
        import member_records as M
        return (M.load().get("users") or {})
    except Exception:
        return {}


def _record_label(uid, names):
    names = [n for n in names or [] if n]
    display = names[-1] if names else str(uid)
    label = f"{display} (@{names[0]}) (left) — {uid}" if names else f"{display} (left) — {uid}"
    if len(label) > 100:
        keep = 100 - len(f" (left) — {uid}")
        label = (display[:max(1, keep - 1)] + "…") + f" (left) — {uid}"
    return {"name": label[:100], "value": str(uid)}


def member_choices(query, limit=25):
    """Live Ghost Squad members first, then people only in member_records.json (they left)."""
    q = re.sub(r"^<@!?(\d+)>$", r"\1", str(query or "").strip().lower()).lstrip("@")
    try: live = hq_members.members()
    except Exception: live = []
    choices = hq_members.search(query, mems=live, limit=limit)
    if len(choices) >= limit: return choices
    have = {c["value"] for c in choices}
    live_ids = {(m.get("user") or {}).get("id") for m in live}
    extra = []
    for uid, u in _record_users().items():
        if uid in have or uid in live_ids: continue
        names = [n for n in (u or {}).get("names") or [] if n]
        if not q or any(q in n.lower() for n in names) or q in str(uid):
            extra.append((names[-1].lower() if names else "", str(uid), names))
    extra.sort()
    for _s, uid, names in extra:
        if len(choices) >= limit: break
        choices.append(_record_label(uid, names))
    return choices


def channel_choices(query, voice=False, limit=25):
    q = str(query or "").strip().lower().lstrip("#")
    want = (2, 13) if voice else (0, 5)
    chans = [c for c in _squad("channels") if c.get("type") in want]
    chans.sort(key=lambda c: (c.get("position") or 0, c.get("name") or ""))
    out = []
    for c in chans:
        nm = c.get("name") or ""
        if q and q not in nm.lower() and q not in str(c["id"]): continue
        label = f"{'🔊 ' if voice else '#'}{nm} — {c['id']}"
        out.append({"name": label[:100], "value": str(c["id"])})
        if len(out) >= limit: break
    return out


def role_choices(query, limit=25):
    q = str(query or "").strip().lower().lstrip("@")
    roles = [r for r in _squad("roles") if r.get("name") != "@everyone"]
    roles.sort(key=lambda r: -(r.get("position") or 0))
    out = []
    for r in roles:
        nm = r.get("name") or ""
        if q and q not in nm.lower() and q not in str(r["id"]): continue
        out.append({"name": f"@{nm} — {r['id']}"[:100], "value": str(r["id"])})
        if len(out) >= limit: break
    return out


# ───────────────────────── autocomplete ─────────────────────────
def _focused(inter):
    def walk(opts):
        for o in opts or []:
            if o.get("type") in (1, 2):
                r = walk(o.get("options"))
                if r: return r
            elif o.get("focused"):
                return o
    return walk((inter.get("data") or {}).get("options"))


def is_pick_focus(inter):
    name = (inter.get("data") or {}).get("name")
    f = _focused(inter)
    return bool(f) and name not in SELF_HANDLED and kind_of(f.get("name")) is not None and from_hq(inter)


def choices_for(inter):
    f = _focused(inter) or {}
    k = kind_of(f.get("name")); v = str(f.get("value") or "")
    if k == "member": return member_choices(v)
    if k == "channel": return channel_choices(v, voice=f.get("name") in VOICE_OPTS)
    if k == "role": return role_choices(v)
    return []


def autocomplete(inter, allowed=True):
    try:
        choices = choices_for(inter) if allowed else []
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "hq pick autocomplete failed", type(e).__name__, flush=True)
        choices = []
    dapi.req("POST", f"/interactions/{inter['id']}/{inter['token']}/callback",
             {"type": 8, "data": {"choices": choices}}, max_wait=1, timeout=5)
    return choices


# ───────────────────────── resolving typed values ─────────────────────────
def resolve_member(text):
    """-> (user_id, None) or (None, error). ID / mention / pasted label / exact name; also names from member_records.json."""
    tid, err = hq_members.resolve(text)
    if tid: return tid, None
    q = str(text or "").strip().lstrip("@").lower()
    if q:
        ids = list(dict.fromkeys(uid for uid, u in _record_users().items()
                                 if q in [n.lower() for n in (u or {}).get("names") or [] if n]))
        if len(ids) == 1: return ids[0], None
        if len(ids) > 1: return None, "More than one person matches that name. Pick one from the list or paste the user ID."
    return None, err


def _resolve_in(kind, text):
    """Channel / role by ID, mention or exact name in Ghost Squad. -> (obj, error)."""
    t = str(text or "").strip()
    items = _squad(kind)
    m = _MENTION.match(t)
    if m: t = m.group(1)
    mm = re.search(r"—\s*(\d{15,22})\s*$", t)
    if mm: t = mm.group(1)
    if _ID.match(t):
        hit = next((x for x in items if str(x["id"]) == t), None)
        return (hit, None) if hit else (None, f"I can't find that {kind[:-1]} in Ghost Squad 👻.")
    q = t.lstrip("#@").lower()
    if kind == "channels":
        hits = [x for x in items if ghost_hq.channel_core(x.get("name")) == ghost_hq.channel_core(q) and ghost_hq.channel_core(q)]
    else:
        hits = [x for x in items if (x.get("name") or "").lower() == q]
    if len(hits) == 1: return hits[0], None
    if len(hits) > 1: return None, f"More than one {kind[:-1]} has that name. Pick one from the list or paste the ID."
    return None, f"I can't find that {kind[:-1]} in Ghost Squad 👻. Pick one from the list or paste the ID."


def _fill_resolved(data, uid, member, user):
    r = data.setdefault("resolved", {})
    if user: r.setdefault("users", {})[uid] = user
    if member: r.setdefault("members", {})[uid] = {k: v for k, v in member.items() if k != "user"}


def normalize(inter):
    """Ghost HQ command run: turn every picker string into a real Ghost Squad ID (and fill `resolved`).
    Returns an error text to show the user, or None."""
    data = inter.get("data") or {}
    name = data.get("name")
    if inter.get("type") != 2 or name in SELF_HANDLED or not from_hq(inter): return None
    problems = []
    seen_channel = [False]

    def walk(opts):
        for o in opts or []:
            if o.get("type") in (1, 2): walk(o.get("options")); continue
            k = kind_of(o.get("name"))
            v = o.get("value")
            if k is None or not isinstance(v, str) or not v.strip(): continue
            if k == "channel": seen_channel[0] = True
            if k == "member":
                if _ID.match(v) and str(v) in ((data.get("resolved") or {}).get("users") or {}): continue  # already done (password resume)
                tid, err = resolve_member(v)
                if err: problems.append(err); continue
                member = user = None
                try:
                    member = dapi.req("GET", f"/guilds/{SQUAD}/members/{tid}")
                    user = (member or {}).get("user")
                except dapi.HTTPErr as e:
                    if e.code not in (400, 404): problems.append(f"Discord said no ({e.code}). Try again."); continue
                    if name not in LEFT_OK:
                        problems.append("That person isn't in Ghost Squad 👻." if e.code == 404 else "That isn't a valid user ID."); continue
                    try: user = dapi.req("GET", f"/users/{tid}")
                    except dapi.HTTPErr as e2:
                        problems.append("That isn't a valid user ID." if e2.code in (400, 404) else f"Discord said no ({e2.code}). Try again."); continue
                o["value"] = tid
                _fill_resolved(data, tid, member, user)
                try:  # prime the name cache so replies can show the Squad name instantly
                    import names; names.who(tid, member=member, user=user)
                except Exception: pass
            else:
                kind = "channels" if k == "channel" else "roles"
                hit, err = _resolve_in(kind, v)
                if err: problems.append(err); continue
                o["value"] = str(hit["id"])
    walk(data.get("options"))
    if problems: return problems[0]
    sub = (data.get("options") or [{}])[0]
    sub = sub.get("name") if sub.get("type") in (1, 2) else None
    need = (name in NEEDS_CHANNEL or (name in NEEDS_CHANNEL_SUB and NEEDS_CHANNEL_SUB[name] == sub) or
            (name in ("lock", "unlock") and str(inter.get("application_id")) == ENFORCER_APP))
    if need and not seen_channel[0]:
        return "Pick the Ghost Squad 👻 channel for this (start typing its name or paste the channel ID)."
    return None
