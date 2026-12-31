"""⭐ Starboard (Dec 14, 2026): Ghost Squad #⭐│starboard (read-only for members; Grok posts).

When a message gets reactions from THRESHOLD (3) or more different people (ANY emoji/reaction counts, Dec 19 2026), Grok reposts it there once (author, text, first image,
jump link) and edits the star count when it changes. Bots' reactions, the author's own reactions (self-reactions),
bot-authored messages and private/staff channels (ones 👻 Ghost members can't see) are ignored.
Hooked from gateway.py (MESSAGE_REACTION_ADD / MESSAGE_REACTION_REMOVE). State: starboard.json. Never logs tokens.
"""
import sys; sys.path.insert(0, '/data/discord')
import json, os, threading, time, urllib.parse

D = "/data/discord"
G = "1465029066401779815"
STATE_FILE = f"{D}/starboard.json"
STAR = "⭐"
THRESHOLD = 3
CHANNEL_NAME = "⭐│starboard"
CHAT_CATEGORY = "1572395088573890670"      # ▬▬ CHAT ▬▬
GHOST_ROLE = "1572406494962516070"
RESTRICTED_ROLE = "1577911812685299922"
ADMIN_VIEW_ROLE = "1572705372140212324"
GROK_ROLE = "1572387840774381639"
VIEW, SEND, EMBED, ATTACH, HISTORY, ADD_REACTIONS = 1 << 10, 1 << 11, 1 << 14, 1 << 15, 1 << 16, 1 << 6
THREADS = (1 << 35) | (1 << 36) | (1 << 38)
ADMIN = 1 << 3
COLOR = 0xF1C40F
_LOCK = threading.Lock()
_chan_cache = {}
api = None   # tests replace


def _api(*a, **k):
    if api is not None:
        return api(*a, **k)
    import dapi
    return dapi.req(*a, **k)


def load():
    try:
        d = json.load(open(STATE_FILE))
    except Exception:
        d = {}
    d.setdefault("channel", None); d.setdefault("posts", {})
    return d


def save(d):
    tmp = STATE_FILE + ".tmp"
    json.dump(d, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE_FILE)


# ---------------------------------------------------------------- pure logic
def count_stars(users, author_id):
    """Count unique reactors (any emoji): no bots, no self-reactions."""
    return len({str(u.get("id")) for u in users if not u.get("bot") and str(u.get("id")) != str(author_id)})


def should_post(count, already_posted):
    return (not already_posted) and count >= THRESHOLD


def ghost_can_view(channel, roles):
    """Can a plain 👻 Ghost member see this channel? (@everyone + Ghost base perms, then overwrites)."""
    by_id = {str(r["id"]): r for r in roles}
    perms = int((by_id.get(G) or {}).get("permissions") or 0) | int((by_id.get(GHOST_ROLE) or {}).get("permissions") or 0)
    if perms & ADMIN:
        return True
    ows = {str(o["id"]): o for o in channel.get("permission_overwrites") or []}
    ev = ows.get(G)
    if ev:
        perms = (perms & ~int(ev["deny"])) | int(ev["allow"])
    gh = ows.get(GHOST_ROLE)
    if gh:
        perms = (perms & ~int(gh["deny"])) | int(gh["allow"])
    return bool(perms & VIEW)


def board_payload(msg, count, channel_id):
    a = msg.get("author") or {}
    name = a.get("global_name") or a.get("username") or "someone"
    emb = {"color": COLOR, "description": (msg.get("content") or "")[:4000],
           "author": {"name": name[:250]},
           "fields": [{"name": "Source", "value": f"[Jump to message](https://discord.com/channels/{G}/{channel_id}/{msg['id']})", "inline": False}],
           "footer": {"text": f"⭐ Ghost Squad starboard • #{channel_id}"}, "timestamp": msg.get("timestamp")}
    if a.get("avatar"):
        emb["author"]["icon_url"] = f"https://cdn.discordapp.com/avatars/{a['id']}/{a['avatar']}.png?size=64"
    img = None
    for at in msg.get("attachments") or []:
        if str(at.get("content_type") or "").startswith("image/") or str(at.get("filename", "")).lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
            img = at.get("url"); break
    if not img:
        for e in msg.get("embeds") or []:
            img = (e.get("image") or {}).get("url") or (e.get("thumbnail") or {}).get("url")
            if img: break
    if img:
        emb["image"] = {"url": img}
    emb["footer"]["text"] = "⭐ Ghost Squad starboard"
    return {"content": f"⭐ **{count}** | <#{channel_id}>", "embeds": [emb], "allowed_mentions": {"parse": []}}


# ---------------------------------------------------------------- live
def ensure_channel():
    st = load()
    cid = st.get("channel")
    if cid:
        try:
            _api("GET", f"/channels/{cid}")
            return cid
        except Exception:
            pass
    ows = [{"id": G, "type": 0, "allow": "0", "deny": str(VIEW | SEND)},
           {"id": GHOST_ROLE, "type": 0, "allow": str(VIEW | HISTORY | ADD_REACTIONS), "deny": str(SEND | THREADS)},
           {"id": RESTRICTED_ROLE, "type": 0, "allow": "0", "deny": str(VIEW)},
           {"id": ADMIN_VIEW_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": "0"},
           {"id": GROK_ROLE, "type": 0, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY), "deny": "0"}]
    ch = _api("POST", f"/guilds/{G}/channels", {"name": CHANNEL_NAME, "type": 0, "parent_id": CHAT_CATEGORY,
                                               "topic": "⭐ Messages that got reactions from 3+ people. React with anything on a message to nominate it!",
                                               "permission_overwrites": ows}, reason="Starboard")
    st = load(); st["channel"] = str(ch["id"]); save(st)
    return str(ch["id"])


def _channel(cid):
    c = _chan_cache.get(cid)
    if c and time.time() - c[0] < 300:
        return c[1]
    ch = _api("GET", f"/channels/{cid}")
    if ch.get("type") in (10, 11, 12) and ch.get("parent_id"):   # threads: permissions come from the parent
        ch = dict(_api("GET", f"/channels/{ch['parent_id']}"), id=ch["id"])
    _chan_cache[cid] = (time.time(), ch)
    return ch


def _roles():
    c = _chan_cache.get("roles")
    if c and time.time() - c[0] < 600:
        return c[1]
    r = _api("GET", f"/guilds/{G}/roles", max_wait=30)
    _chan_cache["roles"] = (time.time(), r)
    return r


def on_reaction(d):
    try:
        if str(d.get("guild_id") or "") != G:   # any emoji counts (Dec 19, 2026)
            return None
        return _process(str(d["channel_id"]), str(d["message_id"]))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "starboard error", type(e).__name__, str(e)[:160], flush=True)
        return None


def emoji_key(e):
    return f"{e.get('name')}:{e['id']}" if e.get("id") else (e.get("name") or "")


def reaction_users(cid, mid, msg):
    """All users who reacted to msg with any emoji (one entry per emoji a user used)."""
    users = []
    for rx in msg.get("reactions") or []:
        key = emoji_key(rx.get("emoji") or {})
        if not key:
            continue
        users += _api("GET", f"/channels/{cid}/messages/{mid}/reactions/{urllib.parse.quote(key)}?limit=100") or []
    return users


def _process(cid, mid):
    st = load()
    board = st.get("channel")
    if not board or cid == str(board):
        return "skip-board"
    try:
        import server_verify
        if cid == str(server_verify.channel_id() or ""):
            return "skip-verify"
    except Exception:
        pass
    if not ghost_can_view(_channel(cid), _roles()):
        return "skip-private"
    msg = _api("GET", f"/channels/{cid}/messages/{mid}")
    if (msg.get("author") or {}).get("bot") or msg.get("webhook_id"):
        return "skip-bot"
    users = reaction_users(cid, mid, msg)
    n = count_stars(users, (msg.get("author") or {}).get("id"))
    with _LOCK:
        st = load()
        post = st["posts"].get(mid)
        if post:
            if post.get("count") != n:
                try:
                    _api("PATCH", f"/channels/{board}/messages/{post['board']}", {"content": f"⭐ **{n}** | <#{cid}>"})
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "starboard edit failed", type(e).__name__, flush=True)
                post["count"] = n; save(st)
            return "updated"
        if not should_post(n, False):
            return "below"
        m = _api("POST", f"/channels/{board}/messages", board_payload(msg, n, cid))
        st["posts"][mid] = {"board": str(m["id"]), "count": n, "channel": cid, "ts": time.time()}
        save(st)
        print(time.strftime("%H:%M:%S"), "starboard posted", mid, n, flush=True)
        return "posted"


if __name__ == "__main__":
    import bot_env; bot_env.inherit_discord_tokens()
    if "--setup" in sys.argv:
        print("starboard channel", ensure_channel())
