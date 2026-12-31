"""📊 Server stats channels (Dec 14, 2026): locked 📊 SERVER STATS category at the top of Ghost Squad with
voice channels nobody can join: 👥 Members (humans), 🟢 Online (approximate presence), 🤖 Bots.
Renames at most once every 10 minutes per channel and only when the number changed (Discord allows 2 renames
per 10 minutes per channel). Run by railway/supervisor.sh every 10 minutes; python3 server_stats.py --setup creates it.
State: server_stats.json. Never logs tokens.
"""
import sys; sys.path.insert(0, '/data/discord')
import json, os, time

D = "/data/discord"
G = "1465029066401779815"
STATE_FILE = f"{D}/server_stats.json"
MIN_INTERVAL = 600
CATEGORY_NAME = "📊 SERVER STATS"
VIEW, CONNECT, SPEAK = 1 << 10, 1 << 20, 1 << 21
GROK_ROLE = "1572387840774381639"
MANAGE_CHANNELS = 1 << 4
STATS = (("members", "👥 Members: {}"), ("online", "🟢 Online: {}"), ("bots", "🤖 Bots: {}"))
api = None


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
    d.setdefault("category", None); d.setdefault("channels", {}); d.setdefault("last", {}); d.setdefault("names", {})
    return d


def save(d):
    tmp = STATE_FILE + ".tmp"
    json.dump(d, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE_FILE)


def should_rename(current, new, last_ts, now=None, min_interval=MIN_INTERVAL):
    """Rename only when the text changed AND the last rename was at least min_interval ago."""
    now = time.time() if now is None else now
    if current == new:
        return False
    return (now - float(last_ts or 0)) >= min_interval


def overwrites():
    return [{"id": G, "type": 0, "allow": str(VIEW), "deny": str(CONNECT | SPEAK)},
            {"id": GROK_ROLE, "type": 0, "allow": str(VIEW | CONNECT | MANAGE_CHANNELS), "deny": "0"}]


def counts():
    g = _api("GET", f"/guilds/{G}?with_counts=true", max_wait=30)
    members = _api("GET", f"/guilds/{G}/members?limit=1000", max_wait=30) or []
    bots = sum(1 for m in members if (m.get("user") or {}).get("bot"))
    total = int(g.get("approximate_member_count") or len(members))
    return {"members": max(total - bots, 0), "online": int(g.get("approximate_presence_count") or 0), "bots": bots}


def setup():
    st = load()
    c = counts()
    if not st.get("category"):
        cat = _api("POST", f"/guilds/{G}/channels", {"name": CATEGORY_NAME, "type": 4, "position": 0,
                                                     "permission_overwrites": overwrites()}, reason="Server stats")
        st["category"] = str(cat["id"]); save(st)
        try:  # move to the very top
            _api("PATCH", f"/guilds/{G}/channels", [{"id": st["category"], "position": 0}])
        except Exception as e:
            print("stats: category move failed", type(e).__name__, flush=True)
    for i, (key, fmt) in enumerate(STATS):
        if st["channels"].get(key):
            continue
        name = fmt.format(c[key])
        ch = _api("POST", f"/guilds/{G}/channels", {"name": name, "type": 2, "parent_id": st["category"], "position": i,
                                                    "permission_overwrites": overwrites()}, reason="Server stats")
        st["channels"][key] = str(ch["id"]); st["names"][key] = name; st["last"][key] = time.time()
        save(st)
    return st


def update(now=None):
    st = load()
    if not st.get("channels"):
        return {"skipped": "not set up"}
    now = time.time() if now is None else now
    c = counts()
    out = {}
    for key, fmt in STATS:
        cid = st["channels"].get(key)
        if not cid:
            continue
        new = fmt.format(c[key])
        if should_rename(st["names"].get(key), new, st["last"].get(key), now):
            try:
                _api("PATCH", f"/channels/{cid}", {"name": new}, max_wait=10, reason="Server stats update")
                st["names"][key] = new; st["last"][key] = now
                out[key] = new
            except Exception as e:
                out[key] = "error " + type(e).__name__
    save(st)
    return out


if __name__ == "__main__":
    import bot_env; bot_env.inherit_discord_tokens()
    print(json.dumps(setup() if "--setup" in sys.argv else update(), ensure_ascii=False))
