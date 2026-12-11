"""Owner-only role give/remove via @Grok chat (used by mention_chat.py)."""
import re, time, unicodedata
import dapi

G = dapi.G
OWNER = dapi.OWNER
GROK_ID = dapi.APP
TEST = "1572421845968224266"
GET_ROLES = "1572406508082434078"


def _owner_ok(uid, inter=None):
    """Owner, a fixed-password #🧪test-control unlock, or test.ghost.community in Ghost HQ only."""
    try:
        import ghost_hq
        return ghost_hq.owner_ok(uid, inter)
    except Exception:
        return str(uid) == OWNER


# Known staff roles: 👑 Admin, 🛡️ Moderator, ⭐ Helper
STAFF_ROLE_IDS = {"1577842508099100813", "1477990595736899634", "1572407906169782353", "1572407907427815599"}  # Owner, Admin, Moderator, Helper
# Kick, Ban, Administrator, Manage Guild, Manage Roles
STAFF_PERMS = (1 << 1) | (1 << 2) | (1 << 3) | (1 << 5) | (1 << 28)
STAFF_NAME_RE = re.compile(r"\b(owners?|admins?|moderators?|mods?|helpers?)\b")

_USER_RE = re.compile(r"<@!?(\d+)>")
_ROLE_RE = re.compile(r"<@&(\d+)>")
_GROK_RE = re.compile(rf"<@!?{GROK_ID}>")
_SPACE = re.compile(r"\s+")
_PREFIX = re.compile(
    r"^(?:(?:hey|hi|hello|yo|please|pls)[,!]?\s+)*"
    r"(?:can you|could you|would you|will you|wanna|want to|"
    r"i want you to|i need you to|i'd like you to)\s+",
)
_PRONOUN_RE = re.compile(r"\b(them|him|her|they|their|theirs|that person|this person|that user|this user)\b")
_ME_RE = re.compile(r"\b(me|myself)\b")
_IDIOM_RE = re.compile(
    r"\bgive me a (?:tour|hand|minute|second|break|sec|moment|chance|look)\b"
    r"|\btake a look\b|\bgive me (?:that|this|it)\b"
)
# Casual chat that mentions "role" but is not a give/remove command.
_CASUAL = re.compile(r"\b(what|which|how|where|why|who|can i (?:get|have|pick)|grab|show me)\b")

_CHANGE = re.compile(
    r"\b(?:change|set|switch)\s+"
    r"(?:\{user\}|me|myself|them|him|her|they|their|that person|this person|that user|this user)"
    r"(?:'s)?\s+(?:the\s+)?roles?\s+to\s+(?:the\s+)?(.+?)$"
)
_REMOVE_FROM = re.compile(
    r"\b(?:take|remove|revoke|strip)\s+(?:the\s+)?(.+?)\s+from\s+"
    r"(?:\{user\}|me|myself|them|him|her|they|their|that person|this person|that user|this user)$"
)
_REMOVE_USER = re.compile(
    r"\b(?:take|remove|revoke|strip)\s+"
    r"(?:\{user\}|me|myself|them|him|her|they|their|that person|this person|that user|this user)"
    r"(?:'s)?\s+(?:the\s+)?(?:from\s+)?(.+?)$"
)
_GIVE_USER_TO = re.compile(
    r"\b(?:give|add|grant)\s+"
    r"(?:\{user\}|me|myself|them|him|her|they|their|that person|this person|that user|this user)"
    r"\s+to\s+(?:the\s+)?(.+?)$"
)
_GIVE_TO_USER = re.compile(
    r"\b(?:give|add|grant)\s+(?:the\s+)?(.+?)\s+to\s+"
    r"(?:\{user\}|me|myself|them|him|her|they|their|that person|this person|that user|this user)$"
)
_GIVE_USER = re.compile(
    r"\b(?:give|add|grant)\s+"
    r"(?:\{user\}|me|myself|them|him|her|they|their|that person|this person|that user|this user)"
    r"\s+(?:the\s+)?(.+?)$"
)

_PATTERNS = (
    ("give", _CHANGE),
    ("remove", _REMOVE_FROM),
    ("remove", _REMOVE_USER),
    ("give", _GIVE_USER_TO),
    ("give", _GIVE_TO_USER),
    ("give", _GIVE_USER),
)


def norm_role_name(name):
    """Lowercase role name without leading emoji/punctuation and trailing 'role'."""
    s = unicodedata.normalize("NFKC", name or "")
    chars = []
    started = False
    for ch in s:
        if not started and not ch.isalnum():
            continue
        started = True
        chars.append(ch)
    s = "".join(chars).strip().lower()
    s = re.sub(r"^(?:the|a|an)\s+", "", s)
    s = re.sub(r"\s+roles?$", "", s)
    s = re.sub(r"^(?:the|a|an)\s+", "", s)
    return _SPACE.sub(" ", s).strip()


def is_staff_role(role):
    rid = str(role.get("id") or "")
    if rid in STAFF_ROLE_IDS:
        return True
    try:
        perms = int(role.get("permissions") or 0)
    except (TypeError, ValueError):
        perms = 0
    if perms & STAFF_PERMS:
        return True
    return bool(STAFF_NAME_RE.search(norm_role_name(role.get("name") or "")))


def display_role(role):
    return (role.get("name") or "role").strip() or "role"


def parse_role_command(content):
    """Parse a natural role-management phrase. Return a dict or None."""
    raw = _GROK_RE.sub(" ", content or "")
    user_ids = [u for u in _USER_RE.findall(raw) if u != GROK_ID]
    role_ids = _ROLE_RE.findall(raw)
    work = _USER_RE.sub(" {user} ", raw)
    work = _ROLE_RE.sub(" {role} ", work)
    work = _SPACE.sub(" ", work).strip(" \t.,!?")
    low = work.lower()
    low = _PREFIX.sub("", low).strip(" \t.,!?")
    if not low or _IDIOM_RE.search(low):
        return None
    action, query = None, None
    for act, rx in _PATTERNS:
        m = rx.search(low)
        if m:
            action, query = act, (m.group(1) or "").strip()
            break
    if not action:
        return None
    query = _SPACE.sub(" ", (query or "").replace("{role}", " ").replace("{user}", " "))
    query = re.sub(r"\s+roles?$", "", query)
    query = re.sub(r"^(?:the|a|an)\s+", "", query)
    query = query.strip(" \t.,!?")
    # Need a role mention, a role-like query, or the word "role" in the original phrase.
    if not role_ids and not query:
        return None
    if not role_ids and query in ("it", "that", "this", "one", "some", "any"):
        return None
    return {
        "action": action,  # "give" or "remove"
        "user_ids": user_ids,
        "role_ids": role_ids,
        "role_query": query,
        "pronoun": bool(_PRONOUN_RE.search(low)),
        "me": bool(_ME_RE.search(low)),
    }


def is_role_command(d):
    return parse_role_command((d or {}).get("content") or "") is not None


def _resolve_target(d, parsed, author_id):
    if parsed.get("user_ids"):
        return parsed["user_ids"][0]
    if parsed.get("me"):
        return author_id
    if parsed.get("pronoun"):
        ref = (d or {}).get("referenced_message") or {}
        aid = str((ref.get("author") or {}).get("id") or "")
        if aid and aid != GROK_ID:
            return aid
    return None


def resolve_role(parsed, roles):
    """Return (role, error_text). Never guesses when the name is ambiguous or missing."""
    roles = list(roles or [])
    by_id = {str(r.get("id")): r for r in roles if r.get("id")}
    for rid in parsed.get("role_ids") or []:
        role = by_id.get(str(rid))
        if role:
            return role, None
        return None, "I can't find that role — it may have been deleted. Try naming it or mentioning it again."
    query = norm_role_name(parsed.get("role_query") or "")
    if not query:
        return None, "Which role should I change? Name it or mention it (@Role)."
    exact = [r for r in roles if norm_role_name(r.get("name") or "") == query]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, (
            f"There are multiple roles named **{query}**. "
            "Please mention the exact role (@Role) so I change the right one."
        )
    return None, _suggest(query, roles)


def _suggest(query, roles):
    import difflib
    scored = []
    for r in roles:
        if str(r.get("id")) == str(G) or r.get("managed"):
            continue
        nm = norm_role_name(r.get("name") or "")
        if not nm:
            continue
        if nm.startswith(query) or query in nm:
            scored.append(display_role(r))
            continue
        ratio = difflib.SequenceMatcher(None, query, nm).ratio()
        if ratio >= 0.55 or (len(query) >= 3 and query in nm):
            scored.append(display_role(r))
    # unique, alphabetical (ignore leading emoji/punct for sort)
    uniq, seen = [], set()
    for name in scored:
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            uniq.append(name)
    uniq.sort(key=lambda n: (norm_role_name(n), n.casefold()))
    if uniq:
        listed = ", ".join(f"**{n}**" for n in uniq[:8])
        return f"I couldn't find a role called **{query}**. Closest matches: {listed}."
    return f"I couldn't find a role called **{query}**. Try mentioning the role (@Role) or check the name."


def _hierarchy_blocked(role, grok_top):
    try:
        pos = int(role.get("position") or 0)
    except (TypeError, ValueError):
        pos = 0
    return grok_top is not None and pos >= grok_top


def can_change(action, role, *, target_id, grok_top, member_role_ids=None):
    """Safety checks. Return an error string or None if the change is allowed."""
    rid = str(role.get("id") or "")
    name = display_role(role)
    if rid == str(G) or (role.get("name") or "") == "@everyone":
        return "I can't change **@everyone**."
    if role.get("managed"):
        return f"I can't change **{name}** — that role is managed by a bot or integration."
    if _hierarchy_blocked(role, grok_top):
        return f"I can't change **{name}** because it's at or above my highest role."
    if action == "give" and str(target_id) == TEST and is_staff_role(role):
        return (f"I can't give **{name}** to that account — "
                "the test account is never allowed to have staff roles.")
    if action == "give" and member_role_ids is not None and rid in member_role_ids:
        return f"<@{target_id}> already has **{name}**."
    if action == "remove" and member_role_ids is not None and rid not in member_role_ids:
        return f"<@{target_id}> doesn't have **{name}**."
    return None


def _grok_top(roles):
    me = dapi.req("GET", f"/guilds/{G}/members/{GROK_ID}") or {}
    ids = {str(x) for x in (me.get("roles") or [])}
    pos = [int(r.get("position") or 0) for r in roles if str(r.get("id")) in ids]
    return max(pos) if pos else 0


def _apply(action, target_id, role_id):
    path = f"/guilds/{G}/members/{target_id}/roles/{role_id}"
    method = "PUT" if action == "give" else "DELETE"
    dapi.req(method, path, reason="Owner role command")


def run(d):
    """Apply an owner role command or return a reply. Never mutates when not allowed."""
    parsed = parse_role_command((d or {}).get("content") or "")
    if not parsed:
        return None
    author = str(((d or {}).get("author") or {}).get("id") or "")
    if not _owner_ok(author, d):
        return (f"Only the Owner can change roles. If you want a ping or lounge role, "
                f"grab it in <#{GET_ROLES}>.")
    target = _resolve_target(d, parsed, author)
    if not target:
        return ("Tell me who should get the role — mention them, or reply to their message "
                "and say to give or remove the role.")
    try:
        roles = dapi.req("GET", f"/guilds/{G}/roles") or []
    except Exception:
        return "I couldn't load the server roles right now. Please try again in a moment."
    role, err = resolve_role(parsed, roles)
    if err:
        return err
    try:
        member = dapi.req("GET", f"/guilds/{G}/members/{target}") or {}
    except dapi.HTTPErr as e:
        if e.code == 404:
            return "I can't find that member in the server."
        return "I couldn't look up that member right now. Please try again in a moment."
    except Exception:
        return "I couldn't look up that member right now. Please try again in a moment."
    member_roles = {str(x) for x in (member.get("roles") or [])}
    try:
        grok_top = _grok_top(roles)
    except Exception:
        grok_top = None
    why = can_change(parsed["action"], role, target_id=target, grok_top=grok_top,
                     member_role_ids=member_roles)
    if why:
        return why
    try:
        _apply(parsed["action"], target, str(role["id"]))
    except dapi.HTTPErr as e:
        if e.code == 403:
            return (f"I can't change **{display_role(role)}** — Discord blocked it "
                    "(role hierarchy or missing permissions).")
        if e.code == 404:
            return "I can't find that member or role anymore."
        return "Something went wrong changing that role. Please try again."
    except Exception:
        return "Something went wrong changing that role. Please try again."
    verb = "Gave" if parsed["action"] == "give" else "Removed"
    prep = "to" if parsed["action"] == "give" else "from"
    print(time.strftime("%H:%M:%S"), "role cmd", parsed["action"], target, role.get("id"), flush=True)
    return f"✅ {verb} **{display_role(role)}** {prep} <@{target}>."
