"""Member lookup for Ghost HQ moderation commands (Grok Enforcer).

Ghost HQ's /ban, /kick, /timeout, /untimeout, /warn, /warnings and /clearwarnings take a STRING `user` option with
live autocomplete over The Ghost Community's members (a USER option could only list members of Ghost HQ itself).
Provides: a short-TTL member cache, autocomplete choices, and parsing of the typed/pasted value.
Never logs or stores tokens or typed values.
"""
import re, threading, time

import dapi

COMMUNITY_GUILD = "1465029066401779815"
HQ_MEMBER_COMMANDS = ("ban", "kick", "timeout", "untimeout", "warn", "warnings", "clearwarnings")
OPT = "user"
OPT_DESC = "Member in Ghost Squad 👻 (start typing name or paste user ID)"
TTL = 45  # seconds a member list stays fresh

_lock = threading.Lock()
_cache = {"at": 0.0, "members": [], "loading": False}


def hq_schema(cmd):
    """Copy of a command definition with its USER option turned into a STRING with autocomplete (Ghost HQ only)."""
    out = dict(cmd)
    opts = []
    for o in cmd.get("options") or []:
        if o.get("name") == OPT and o.get("type") == 6:
            o = {"type": 3, "name": OPT, "description": OPT_DESC, "required": bool(o.get("required")), "autocomplete": True}
        opts.append(o)
    out["options"] = opts
    return out


def _get(path):
    """Read-only GET with the main Grok bot's token: Grok Enforcer has no Server Members intent, so it cannot list members."""
    import json, os, urllib.request
    tok = os.environ.get("DISCORD_BOT_TOKEN") or dapi.TOKEN
    r = urllib.request.Request(dapi.API + path, headers={"Authorization": "Bot " + tok, "User-Agent": "GhostBot (local, 1.0)"})
    return json.loads(urllib.request.urlopen(r, timeout=8).read() or b"[]")


def _fetch():
    """All members of The Ghost Community (paged, 1000 per request)."""
    out, after = [], "0"
    while True:
        page = _get(f"/guilds/{COMMUNITY_GUILD}/members?limit=1000&after={after}")
        out.extend(page)
        if len(page) < 1000:
            return out
        after = page[-1]["user"]["id"]


def _refresh():
    try:
        members = _fetch()
        with _lock:
            _cache.update(at=time.time(), members=members)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "member cache refresh failed", type(e).__name__, flush=True)
    finally:
        with _lock:
            _cache["loading"] = False


def members(wait=True):
    """Cached member list. Fresh -> instant; stale -> instant stale copy + background refresh; empty -> blocking fetch."""
    with _lock:
        age = time.time() - _cache["at"]
        have = bool(_cache["members"])
        start = age > TTL and not _cache["loading"]
        if start:
            _cache["loading"] = True
        snap = _cache["members"]
    if start:
        if have or not wait:
            threading.Thread(target=_refresh, daemon=True).start()
        else:
            _refresh()
            with _lock:
                snap = _cache["members"]
    return snap


def prewarm():
    threading.Thread(target=members, kwargs={"wait": False}, daemon=True).start()


def names_of(m):
    u = m.get("user") or {}
    return (m.get("nick") or "", u.get("global_name") or "", u.get("username") or "")


def display_of(m):
    nick, gname, uname = names_of(m)
    return nick or gname or uname or str((m.get("user") or {}).get("id"))


def choice_of(m):
    u = m.get("user") or {}
    uname = u.get("username") or "?"
    label = f"{display_of(m)} (@{uname}) — {u.get('id')}"
    if len(label) > 100:  # keep the id visible: shorten the display name part
        keep = 100 - len(f" (@{uname}) — {u.get('id')}")
        label = (f"{display_of(m)[:max(1, keep - 1)]}…" if keep > 1 else "") + f" (@{uname}) — {u.get('id')}"
        label = label[:100]
    return {"name": label, "value": str(u.get("id"))}


def search(query, mems=None, limit=25):
    """Case-insensitive match on nick, display name, username or ID; ABC order; up to `limit` choices."""
    q = str(query or "").strip().lower()
    q = re.sub(r"^<@!?(\d+)>$", r"\1", q)
    q = q.lstrip("@")
    mems = members() if mems is None else mems
    hits = []
    for m in mems:
        u = m.get("user") or {}
        hay = [x.lower() for x in names_of(m) if x] + [str(u.get("id") or "")]
        if not q or any(q in h for h in hay):
            hits.append(m)
    hits.sort(key=lambda m: (display_of(m).lower(), (m["user"].get("username") or "").lower(), m["user"]["id"]))
    return [choice_of(m) for m in hits[:limit]]


def autocomplete(inter):
    """Respond to a type-4 interaction with up to 25 choices (fast: served from the cache)."""
    focused = ""
    for o in (inter.get("data") or {}).get("options") or []:
        if o.get("focused"):
            focused = str(o.get("value") or "")
    try:
        choices = search(focused)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "autocomplete failed", type(e).__name__, flush=True)
        choices = []
    dapi.req("POST", f"/interactions/{inter['id']}/{inter['token']}/callback",
             {"type": 8, "data": {"choices": choices}}, max_wait=1, timeout=5)
    return choices


_ID = re.compile(r"^\d{15,22}$")
_MENTION = re.compile(r"^<@!?(\d{15,22})>$")


def resolve(text, mems=None):
    """Parse the typed/picked value -> (user_id, None) or (None, error). Accepts an ID, <@id>/<@!id>, the
    autocomplete label ('Name (@user) — id'), or an exact username / display name / nick of a community member."""
    t = str(text or "").strip()
    if not t:
        return None, "Pick a member from the dropdown, or paste a user ID."
    m = _MENTION.match(t)
    if m:
        return m.group(1), None
    if _ID.match(t):
        return t, None
    m = re.search(r"—\s*(\d{15,22})\s*$", t)  # a whole autocomplete label pasted/typed back
    if m:
        return m.group(1), None
    q = t.lstrip("@").lower()
    try:
        mems = members() if mems is None else mems
    except Exception:
        mems = []
    exact = [x for x in mems if q in [n.lower() for n in names_of(x) if n]]
    by_user = [x for x in exact if (x["user"].get("username") or "").lower() == q]
    pick = by_user or exact
    ids = {x["user"]["id"] for x in pick}
    if len(ids) == 1:
        return next(iter(ids)), None
    if len(ids) > 1:
        return None, "More than one member matches that name. Pick one from the dropdown or paste the user ID."
    return None, "I couldn't find that member in Ghost Squad 👻. Pick someone from the dropdown or paste their user ID."
