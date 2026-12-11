"""Plain-text names for Ghost Squad members mentioned in Ghost HQ posts.

Discord only resolves <@id> mentions for people in the same server. Ghost Squad
members are not in Ghost HQ, so iPhone (and other clients) show them as
unknown-user or a raw id. Use who(uid) whenever a bot post in HQ mentions someone.

Format: **DisplayName** (@username) <@id>
Display name = server nick, then global_name, then username.

Looks up the Ghost Squad member first, then falls back to GET /users/{id}.
Results are cached for about 10 minutes. Leave posts inside Ghost Squad as they are.

Never prints tokens. Load them with:
    from bot_env import ensure_discord_tokens; ensure_discord_tokens()
"""
import json, os, re, threading, time, urllib.error, urllib.request

COMMUNITY_GUILD = "1465029066401779815"
ADMIN_GUILD = "1577836105427066923"
API = "https://discord.com/api/v10"
TTL = 600          # successful lookups
NEG_TTL = 60       # failed lookups
ROLE_TTL = 600
CHAN_TTL = 600
CFG_FILE = "/data/discord/ghost_hq.json"

_MENTION = re.compile(r"<@!?(\d{15,22})>")
_ALREADY = re.compile(r"\*\*[^*]+\*\* \(@[^)]+\) $")
_CH_MSG = re.compile(r"^/channels/(\d+)/messages(?:/\d+)?$")

_lock = threading.Lock()
_cache = {}          # uid -> (expires, info_or_None)
_roles = {"at": 0.0, "by_id": {}}
_chan_guild = {}     # cid -> (expires, guild_id_or_None)
_hq_ids = {"at": 0.0, "ids": set()}


def reset():
    """Clear every cache. For tests."""
    with _lock:
        _cache.clear()
        _roles.update(at=0.0, by_id={})
        _chan_guild.clear()
        _hq_ids.update(at=0.0, ids=set())


def _clean(s):
    return (s or "").replace("*", "").replace("`", "").replace("\n", " ").strip()


def display_of(member=None, user=None):
    """Server nick, then global_name, then username (or the user id)."""
    member = member or {}
    user = user or member.get("user") or {}
    return _clean(member.get("nick") or user.get("global_name") or user.get("username") or str(user.get("id") or "")) or "unknown"


def format_who(uid, display, username):
    uid = str(uid)
    display = _clean(display) or uid
    username = _clean(username) or "unknown"
    return f"**{display}** (@{username}) <@{uid}>"


def _info_from_member(member):
    member = member or {}
    user = member.get("user") or {}
    uid = str(user.get("id") or "")
    if not uid:
        return None
    return {
        "id": uid,
        "username": user.get("username") or "",
        "global_name": user.get("global_name") or "",
        "nick": member.get("nick") or "",
        "display": display_of(member, user),
        "avatar": user.get("avatar"),
        "joined_at": member.get("joined_at"),
        "role_ids": [str(r) for r in (member.get("roles") or [])],
        "in_guild": True,
    }


def _info_from_user(user, uid=None):
    user = user or {}
    uid = str(user.get("id") or uid or "")
    if not uid:
        return None
    return {
        "id": uid,
        "username": user.get("username") or "",
        "global_name": user.get("global_name") or "",
        "nick": "",
        "display": display_of({}, user) or uid,
        "avatar": user.get("avatar"),
        "joined_at": None,
        "role_ids": [],
        "in_guild": False,
    }


def _token():
    from bot_env import ensure_discord_tokens
    ensure_discord_tokens()
    return os.environ.get("DISCORD_BOT_TOKEN") or ""


def _get(path, timeout=8):
    """GET a Discord API path. Never logs headers, bodies, or tokens."""
    tok = _token()
    if not tok:
        return None, 0
    r = urllib.request.Request(
        API + path,
        headers={"Authorization": "Bot " + tok, "User-Agent": "GhostBot (local, 1.0)"},
    )
    try:
        raw = urllib.request.urlopen(r, timeout=timeout).read()
        return (json.loads(raw) if raw else None), 200
    except urllib.error.HTTPError as e:
        try:
            e.read()
        except Exception:
            pass
        return None, e.code
    except Exception:
        return None, 0


def _store(uid, info, ttl):
    with _lock:
        _cache[str(uid)] = (time.time() + ttl, info)


def prime(uid, info=None, **fields):
    """Preload a cache entry (tests, or when a caller already has the member)."""
    uid = str(uid)
    data = dict(info or {})
    data.update(fields)
    data.setdefault("id", uid)
    data.setdefault("username", "")
    data.setdefault("global_name", "")
    data.setdefault("nick", "")
    data.setdefault("display", display_of({"nick": data.get("nick")}, {
        "id": uid, "username": data.get("username"), "global_name": data.get("global_name"),
    }) or uid)
    data.setdefault("avatar", None)
    data.setdefault("joined_at", None)
    data.setdefault("role_ids", [])
    data.setdefault("in_guild", bool(data.get("joined_at") or data.get("role_ids") or data.get("nick")))
    _store(uid, data, TTL)
    return data


def lookup(uid):
    """Cached profile dict, or None if the user could not be resolved."""
    uid = str(uid or "")
    if not uid.isdigit():
        return None
    now = time.time()
    with _lock:
        hit = _cache.get(uid)
    if hit and hit[0] > now:
        return hit[1]
    info = None
    data, code = _get(f"/guilds/{COMMUNITY_GUILD}/members/{uid}")
    if data:
        info = _info_from_member(data)
    elif code in (0, 404, 400):
        data, code = _get(f"/users/{uid}")
        if data:
            info = _info_from_user(data, uid)
    _store(uid, info, TTL if info else NEG_TTL)
    return info


def format_departed(uid, display, username):
    """Someone who left Ghost Squad: a mention would show as a bare number in HQ, so show their name and the id as plain text."""
    uid = str(uid)
    display = _clean(display) or uid
    username = _clean(username) or "unknown"
    return f"**{display}** (@{username}) (ID {uid})"


def _departed(uid, info):
    """True for a person with a permanent record (member_records.json) who is not in Ghost Squad right now."""
    if not info or info.get("in_guild"):
        return False
    try:
        import member_records as M
        if str(uid) in (M.load().get("users") or {}):
            return True
    except Exception:
        pass
    try:  # people who only have a case file (never got a record entry)
        return any(str(t.get("uid") or k) == str(uid) for k, t in (json.load(open("/data/discord/purge_cases.json")).get("threads") or {}).items())
    except Exception:
        return False


def _fmt(uid, info):
    return format_departed(uid, info["display"], info["username"]) if _departed(uid, info) else format_who(uid, info["display"], info["username"])


def who(uid, member=None, user=None, fallback=None):
    """Return '**DisplayName** (@username) <@id>'. fallback (default: bare mention) if unknown."""
    uid = str(uid or "")
    if member or user:
        info = _info_from_member(member) if member and (member.get("user") or member.get("nick")) else _info_from_user(user, uid)
        if info:
            prime(uid, info)
            return _fmt(uid, info)
    try:
        info = lookup(uid)
    except Exception:
        info = None
    if not info:
        return fallback if fallback is not None else f"<@{uid}>"
    return _fmt(uid, info)


def avatar_url(info_or_user, size=256):
    user = info_or_user or {}
    uid = str(user.get("id") or "")
    avatar = user.get("avatar")
    if uid and avatar:
        ext = "gif" if str(avatar).startswith("a_") else "png"
        return f"https://cdn.discordapp.com/avatars/{uid}/{avatar}.{ext}?size={size}"
    if uid:
        try:
            idx = (int(uid) >> 22) % 6
        except ValueError:
            idx = 0
        return f"https://cdn.discordapp.com/embed/avatars/{idx}.png"
    return None


def squad_roles():
    """Map of role id -> role object for Ghost Squad, cached ~10 minutes."""
    now = time.time()
    with _lock:
        if _roles["by_id"] and now - _roles["at"] < ROLE_TTL:
            return _roles["by_id"]
    data, code = _get(f"/guilds/{COMMUNITY_GUILD}/roles")
    by = {}
    if data and isinstance(data, list):
        by = {str(r.get("id")): r for r in data if r.get("id")}
        with _lock:
            _roles.update(at=now, by_id=by)
    return by or (_roles["by_id"] if code else {})


def role_labels(role_ids):
    """Plain-text role names, highest position first. Skips @everyone."""
    by = squad_roles()
    rows = []
    for rid in role_ids or []:
        r = by.get(str(rid))
        if not r:
            continue
        name = r.get("name") or ""
        if name in ("", "@everyone"):
            continue
        rows.append((int(r.get("position") or 0), name))
    rows.sort(key=lambda x: -x[0])
    return [n for _p, n in rows]


def annotate(text):
    """Replace bare <@id> mentions with who(id), without double-wrapping."""
    if not text or not isinstance(text, str) or "<@" not in text:
        return text

    def repl(m):
        start = m.start()
        prefix = text[max(0, start - 120):start]
        if _ALREADY.search(prefix):
            return m.group(0)
        return who(m.group(1), fallback=m.group(0))

    return _MENTION.sub(repl, text)


def _annotate_embed(emb):
    if not isinstance(emb, dict):
        return emb
    e = dict(emb)
    for k in ("title", "description"):
        if e.get(k):
            e[k] = annotate(e[k])
    if isinstance(e.get("footer"), dict) and e["footer"].get("text"):
        e["footer"] = dict(e["footer"], text=annotate(e["footer"]["text"]))
    if isinstance(e.get("author"), dict) and e["author"].get("name"):
        e["author"] = dict(e["author"], name=annotate(e["author"]["name"]))
    if e.get("fields"):
        fields = []
        for f in e["fields"]:
            if isinstance(f, dict):
                f = dict(f)
                if f.get("name"):
                    f["name"] = annotate(f["name"])
                if f.get("value"):
                    f["value"] = annotate(f["value"])
            fields.append(f)
        e["fields"] = fields
    return e


def annotate_payload(data):
    """Copy of a message/interaction body with mentions annotated in content and embeds."""
    if not data:
        return data
    if isinstance(data, str):
        return annotate(data)
    if not isinstance(data, dict):
        return data
    out = dict(data)
    if out.get("content"):
        out["content"] = annotate(out["content"])
    if out.get("embeds"):
        out["embeds"] = [_annotate_embed(e) for e in out["embeds"]]
    return out


def _config_hq_ids():
    now = time.time()
    with _lock:
        if _hq_ids["ids"] and now - _hq_ids["at"] < CHAN_TTL:
            return _hq_ids["ids"]
    ids = set()
    try:
        with open(CFG_FILE) as f:
            cfg = json.load(f)
        ids.update(str(v) for v in (cfg.get("channels") or {}).values() if v)
        ids.update(str(v) for v in (cfg.get("categories") or {}).values() if v)
    except Exception:
        pass
    # well-known fallbacks (same ids as ghost_hq.json) in case the file is unreadable
    ids.update({
        "1577838366546993213", "1577838370690699304", "1577838375782842378",
        "1577838383386853426", "1578559195521749162", "1578562041373925558",
        "1577838386172002369", "1577838392714993757", "1577838395546140856",
        "1577838398796988597", "1577901946172481647", "1577906413890441387",
        "1577908705184317490", "1578588713997307977", "1578617152230137966",
        "1578617153597341789", "1577838404727738388", "1577840210606301255",
    })
    with _lock:
        _hq_ids.update(at=now, ids=ids)
    return ids


def remember_hq_channel(cid):
    cid = str(cid or "")
    if not cid:
        return
    with _lock:
        _chan_guild[cid] = (time.time() + CHAN_TTL, ADMIN_GUILD)
        _hq_ids.setdefault("ids", set()).add(cid)


def is_hq_guild(gid):
    return str(gid or "") == ADMIN_GUILD


def is_hq_channel(cid):
    """True when cid is a Ghost HQ channel (config, memory, or a cached /channels lookup)."""
    cid = str(cid or "")
    if not cid:
        return False
    if cid in _config_hq_ids():
        return True
    now = time.time()
    with _lock:
        hit = _chan_guild.get(cid)
    if hit and hit[0] > now:
        return hit[1] == ADMIN_GUILD
    data, _code = _get(f"/channels/{cid}")
    gid = str((data or {}).get("guild_id") or "") or None
    with _lock:
        _chan_guild[cid] = (now + CHAN_TTL, gid)
    return gid == ADMIN_GUILD


_hq_tokens = {}  # interaction token -> expiry: Ghost HQ slash commands whose replies show Ghost Squad names
_IX_CALLBACK = re.compile(r"^/interactions/\d+/([^/]+)/callback$")
_IX_WEBHOOK = re.compile(r"^/webhooks/\d+/([^/]+)(?:/messages/[^/]+)?$")
HQ_TOKEN_TTL = 900


def mark_hq_interaction(inter):
    """Remember a Ghost HQ slash command so its replies (callback, @original edit, follow-ups) show Squad names."""
    tok = str((inter or {}).get("token") or "")
    if not tok:
        return
    now = time.time()
    with _lock:
        for k in [k for k, v in _hq_tokens.items() if v < now]:
            _hq_tokens.pop(k, None)
        _hq_tokens[tok] = now + HQ_TOKEN_TTL


def _is_hq_token(tok):
    with _lock:
        return _hq_tokens.get(tok, 0) > time.time()


def _maybe_annotate_interaction(method, path, body):
    """Annotate replies to Ghost HQ slash commands: <@id> becomes **Name** (@user) <@id>. Returns body unchanged otherwise."""
    m = _IX_CALLBACK.match(path or "")
    if m and _is_hq_token(m.group(1)):
        if isinstance(body, dict) and body.get("type") in (4, 7) and isinstance(body.get("data"), dict):
            return dict(body, data=annotate_payload(body["data"]))
        return body
    m = _IX_WEBHOOK.match(path or "")
    if m and _is_hq_token(m.group(1)) and isinstance(body, dict):
        return annotate_payload(body)
    return body


def maybe_annotate_request(method, path, body):
    """Annotate a Discord message body when the request posts or edits an HQ channel message.

    Returns the original body when the destination is not HQ, the method is not
    a message write, or annotation fails. Never raises.
    """
    try:
        if not body or str(method or "").upper() not in ("POST", "PATCH"):
            return body
        if _hq_tokens and (path or "").startswith(("/interactions/", "/webhooks/")):
            return _maybe_annotate_interaction(method, path, body)
        m = _CH_MSG.match(path or "")
        if not m or not is_hq_channel(m.group(1)):
            return body
        return annotate_payload(body)
    except Exception:
        return body
