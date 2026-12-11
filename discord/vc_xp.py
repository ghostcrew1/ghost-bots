"""Voice Channel XP for The Ghost Community only (never Ghost HQ, never bots).
Levels here come from the message counts in msg_leaderboard.json (levels.py: level N needs 5*N*(N+1)/2),
so 1 count = 1 'XP'. Every 60 s each human in a voice channel who isn't self/server-deafened and isn't in
the AFK channel earns XP_PER_MIN (= 1 message's worth) which is added to msg_leaderboard.json counts
under the same flock the leaderboard uses, then levels.check() posts the normal level-up.
State: /data/discord/vc_xp.json (override VC_XP_STATE): total VC minutes per user + pending XP."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import fcntl, json, os, threading, time

D = "/data/discord"
STATE = os.environ.get("VC_XP_STATE", f"{D}/vc_xp.json")
LB_STATE = os.environ.get("VC_XP_LB_STATE", f"{D}/msg_leaderboard.json")
LB_LOCK = os.environ.get("VC_XP_LB_LOCK", "/data/tmp/lock-msg_leaderboard.py")  # same lock gateway/interactions use for msg_leaderboard.py
G = "1465029066401779815"
XP_PER_MIN = 1
TICK = 60
_LOCK = threading.RLock()
VOICE = {}      # uid -> {"ch","deaf","bot"}  (bot: True/False/None=unknown)
AFK = {"id": None, "checked": 0.0}


def _vs_update(uid, d, member=None):
    ch = d.get("channel_id")
    if not ch:
        VOICE.pop(uid, None); return
    prev = VOICE.get(uid) or {}
    bot = prev.get("bot")
    u = ((member or d.get("member") or {}).get("user") or {})
    if "bot" in u: bot = bool(u.get("bot"))
    VOICE[uid] = {"ch": str(ch), "deaf": bool(d.get("self_deaf") or d.get("deaf")), "bot": bot}


def on_voice_state(d):
    """VOICE_STATE_UPDATE. Ghost HQ (or any other guild) is ignored."""
    if str(d.get("guild_id")) != G: return
    with _LOCK: _vs_update(str(d["user_id"]), d)


def on_guild_create(d):
    """GUILD_CREATE for The Ghost Community: seed everyone already in VC (bot restart)."""
    if str(d.get("id")) != G: return
    members = {str((m.get("user") or {}).get("id")): m for m in d.get("members") or []}
    with _LOCK:
        VOICE.clear()
        for vs in d.get("voice_states") or []:
            uid = str(vs["user_id"]); _vs_update(uid, vs, members.get(uid))
        if d.get("afk_channel_id"): AFK["id"] = str(d["afk_channel_id"]); AFK["checked"] = time.time()


def eligible(snapshot=None, afk=None):
    """uids that earn XP right now: human, in a voice channel, not deafened, not in the AFK channel."""
    snap = VOICE if snapshot is None else snapshot
    afk = AFK["id"] if afk is None else afk
    return [u for u, v in snap.items()
            if v.get("bot") is False and not v.get("deaf") and v.get("ch") and str(v["ch"]) != str(afk or "")]


def _resolve_unknown():
    """Members whose bot flag we never saw (no member payload): look them up once."""
    with _LOCK: unk = [u for u, v in VOICE.items() if v.get("bot") is None]
    for u in unk[:20]:
        try:
            import dapi
            m = dapi.req("GET", f"/guilds/{G}/members/{u}")
            with _LOCK:
                if u in VOICE: VOICE[u]["bot"] = bool((m.get("user") or {}).get("bot"))
        except Exception: pass


def _refresh_afk():
    if time.time() - AFK["checked"] < 600: return
    AFK["checked"] = time.time()
    try:
        import dapi
        AFK["id"] = str((dapi.req("GET", f"/guilds/{G}") or {}).get("afk_channel_id") or "") or None
    except Exception: pass


def load(path=None):
    try: return json.load(open(path or STATE))
    except Exception: return {}


def save(st, path=None):
    p = path or STATE
    tmp = p + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2); os.replace(tmp, p)


class _LB:
    """Exclusive flock on the leaderboard lock (polls so a running leaderboard refresh can finish)."""
    def __init__(self, wait=150): self.wait = wait
    def __enter__(self):
        self.f = open(LB_LOCK, "a"); end = time.time() + self.wait
        while True:
            try: fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB); return self
            except OSError:
                if time.time() > end: self.f.close(); raise TimeoutError("leaderboard lock busy")
                time.sleep(0.5)
    def __exit__(self, *a): fcntl.flock(self.f, fcntl.LOCK_UN); self.f.close()


def _add_counts(gains, lb_path=None):
    p = lb_path or LB_STATE
    try: st = json.load(open(p))
    except Exception: st = {}
    counts = {k: int(v) for k, v in (st.get("counts") or {}).items()}
    for u, n in gains.items(): counts[u] = counts.get(u, 0) + int(n)
    st["counts"] = counts
    tmp = p + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2); os.replace(tmp, p)
    return counts


def _announce(counts, uids, check=None):
    import levels
    try: names = json.load(open(f"{D}/member_names.json"))
    except Exception: names = {}
    try: avatars = json.load(open(f"{D}/member_avatars.json"))
    except Exception: avatars = {}
    return (check or levels.check)(counts, names, avatars, set(uids))


def tick(snapshot=None, afk=None, path=None, lb_path=None, lock=True, check=None):
    """One 60 s award round. Returns list of uids awarded XP (pending XP from failed rounds is carried over)."""
    with _LOCK:
        snap = {u: dict(v) for u, v in (VOICE if snapshot is None else snapshot).items()}
    uids = eligible(snap, afk)
    st = load(path)
    mins = st.setdefault("minutes", {}); pend = st.setdefault("pending_xp", {})
    for u in uids:
        mins[u] = int(mins.get(u, 0)) + 1
        pend[u] = int(pend.get(u, 0)) + XP_PER_MIN
    st["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    save(st, path)
    if not pend: return uids
    try:
        if lock:
            with _LB(): counts = _add_counts(pend, lb_path); _announce(counts, list(pend), check)
        else:
            counts = _add_counts(pend, lb_path); _announce(counts, list(pend), check)
    except Exception as e:
        print("vc xp award failed (will retry)", type(e).__name__, str(e)[:200], flush=True)
        return uids
    st = load(path); st["pending_xp"] = {}; st["total_xp_awarded"] = int(st.get("total_xp_awarded", 0)) + sum(pend.values()); save(st, path)
    return uids


def _loop():
    time.sleep(10)
    while True:
        t0 = time.time()
        try:
            _refresh_afk(); _resolve_unknown(); tick()
        except Exception as e: print("vc xp tick error", type(e).__name__, str(e)[:200], flush=True)
        time.sleep(max(1, TICK - (time.time() - t0)))


_started = False
def start():
    global _started
    if _started: return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="vc-xp").start()
