"""Small Discord REST helper for the Grok features (VC Maker, levels, slash commands)."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, re, time, urllib.error, urllib.request

API = "https://discord.com/api/v10"
G = "1465029066401779815"
APP = "1572385649699328010"
OWNER = "1516119617980989466"
ADMIN_GUILD = "1577836105427066923"  # Ghost HQ (private Admin server); actions still target G
SQUAD_INVITE_URL = "https://discord.gg/rVfzrECPM7"  # permanent Ghost Squad invite; never give out HQ invites
TOKEN = os.environ["DISCORD_BOT_TOKEN"]

_INVITE_CREATE_RE = re.compile(r"^/channels/(\d+)/invites/?$")
_hq_channel_cache = {}  # channel id -> bool
_guild_id_for_channel = None  # test hook: callable(cid) -> guild_id or None


class HTTPErr(RuntimeError):
    def __init__(self, code, msg, retry_after=None):
        super().__init__(msg); self.code = code; self.retry_after = retry_after


def _hq_channel_ids_from_cfg():
    ids = set()
    try:
        import ghost_hq as hq
        cfg = hq.cfg() or {}
        for v in (cfg.get("channels") or {}).values():
            if v:
                ids.add(str(v))
        for v in (cfg.get("categories") or {}).values():
            if v:
                ids.add(str(v))
    except Exception:
        pass
    try:
        data = json.load(open("/data/discord/askgrok_channel.json"))
        cid = str((data or {}).get("channel_id") or "")
        if cid:
            ids.add(cid)
    except Exception:
        pass
    return ids


def channel_is_hq(cid):
    """True when this channel (or category) id belongs to Ghost HQ."""
    cid = str(cid or "")
    if not cid:
        return False
    if cid in _hq_channel_ids_from_cfg():
        return True
    if cid in _hq_channel_cache:
        return _hq_channel_cache[cid]
    gid = None
    hook = _guild_id_for_channel
    if hook is not None:
        try:
            gid = hook(cid)
        except Exception:
            gid = None
    elif hook is None:
        try:
            ch = req("GET", f"/channels/{cid}", skip_invite_guard=True)
            gid = (ch or {}).get("guild_id")
        except Exception:
            gid = None
    is_hq = str(gid or "") == ADMIN_GUILD
    if gid is not None:
        _hq_channel_cache[cid] = is_hq
    return is_hq


def guard_hq_invite(method, path):
    """Block POST /channels/<Ghost HQ channel>/invites. Other invite creates (Squad) are allowed."""
    if (method or "").upper() != "POST":
        return
    m = _INVITE_CREATE_RE.match(path or "")
    if not m:
        return
    cid = m.group(1)
    if channel_is_hq(cid):
        raise HTTPErr(403, "blocked Ghost HQ invite create; use the Ghost Squad invite " + SQUAD_INVITE_URL)


def req(method, path, body=None, max_wait=5.0, reason=None, timeout=15, skip_invite_guard=False):
    """Discord API call. Waits out short rate limits (<= max_wait s); longer ones raise HTTPErr(429)."""
    if not skip_invite_guard:
        guard_hq_invite(method, path)
    try:
        import names
        body = names.maybe_annotate_request(method, path, body)
    except Exception:
        pass
    data = json.dumps(body).encode() if body is not None else None
    h = {"Authorization": "Bot " + TOKEN, "Content-Type": "application/json",
         "User-Agent": "GhostBot (local, 1.0)"}
    if reason: h["X-Audit-Log-Reason"] = reason
    for attempt in range(5):
        r = urllib.request.Request(API + path, method=method, headers=h, data=data)
        try:
            raw = urllib.request.urlopen(r, timeout=timeout).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code == 429:
                try: wait = float(json.loads(raw.decode() or "{}").get("retry_after", 1))
                except Exception: wait = 1.0
                if wait <= max_wait and attempt < 4:
                    time.sleep(wait + 0.15); continue
                raise HTTPErr(429, f"HTTP 429 {method} {path}", wait)
            raise HTTPErr(e.code, f"HTTP {e.code} {method} {path}: {raw.decode('utf-8','replace')[:300]}")
        except (TimeoutError, ConnectionError, urllib.error.URLError):
            if method == "POST" or attempt >= 2: raise
            time.sleep(1)


def respond(inter, data, typ=4):
    """Interaction callback (type 4 = reply, 7 = update the clicked message, 9 = modal, 5/6 = defer)."""
    body = {"type": typ}
    if data is not None: body["data"] = data
    return req("POST", f"/interactions/{inter['id']}/{inter['token']}/callback", body)


def edit_original(inter, data):
    return req("PATCH", f"/webhooks/{APP}/{inter['token']}/messages/@original", data)


def clicker(inter):
    m = inter.get("member") or {}
    u = m.get("user") or inter.get("user") or {}
    return str(u.get("id")), m


def display(member):
    u = member.get("user") or {}
    return member.get("nick") or u.get("global_name") or u.get("username") or str(u.get("id"))
