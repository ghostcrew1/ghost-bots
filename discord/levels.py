"""Level-ups from the message counts in msg_leaderboard.json (replaces the Assistance bot's 'Level Up!').
Level N needs 5*N*(N+1)/2 messages: 5, 15, 30, 50, 75, 105, 140, 180, 225, 275, ...
Each level is announced once in #text-chat; levels.json remembers the last level announced per user."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, time

STATE = os.environ.get("LEVELS_STATE", "/data/discord/levels.json")
TEXT_CHAT = "1465047758410088701"
COLOR = 0xF1C40F


def need(level):
    return 5 * level * (level + 1) // 2


def level_for(count):
    lv = 0
    while count >= need(lv + 1): lv += 1
    return lv


def load(path=None):
    try: return json.load(open(path or STATE))
    except Exception: return None


def save(st, path=None):
    p = path or STATE
    tmp = p + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2); os.replace(tmp, p)


def embed(uid, name, lv, count, avatar=None):
    lo, hi = need(lv), need(lv + 1)
    pct = int(100 * (count - lo) / max(1, hi - lo))
    e = {"title": "⬆️ Level Up!", "color": COLOR,
         "description": f"Congrats <@{uid}>! You've reached **Level {lv}** 🎉",
         "fields": [{"name": "Progress to next level", "value": f"{count}/{hi} messages ({pct}%)", "inline": True}],
         "footer": {"text": "Grok • Ghost Squad 👻 • /rank to check yours"}}
    if avatar: e["thumbnail"] = {"url": avatar}
    return e


def _dm(uid, lv, count):
    """DM the member about their level-up, like the Assistance bot did."""
    import dapi
    ch = dapi.req("POST", "/users/@me/channels", {"recipient_id": str(uid)})
    hi = need(lv + 1)
    dapi.req("POST", f"/channels/{ch['id']}/messages", {"embeds": [{
        "title": "⬆️ Level Up!", "color": COLOR,
        "description": f"GG! You just reached **Level {lv}** in **Ghost Squad 👻** 🎉\n{count}/{hi} messages to Level {lv + 1}. Type /rank in the server to see your stats.",
        "footer": {"text": "Grok • Ghost Squad 👻"}}]})


def check(counts, names=None, avatars=None, member_ids=None, post=None, path=None, dm=None):
    """Announce anyone who crossed a level. First run seeds silently (no spam for old levels).
    Returns list of (uid, level) announced."""
    st = load(path)
    first = st is None
    st = st or {"levels": {}}
    lvls = st.setdefault("levels", {})
    out = []
    for uid, c in counts.items():
        if member_ids is not None and uid not in member_ids: continue
        lv = level_for(int(c)); old = int(lvls.get(uid, 0))
        if lv > old and not first:
            out.append((uid, lv))
        if lv > old or first: lvls[uid] = lv
    st["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if post is None:
        import dapi
        post = lambda uid, lv: dapi.req("POST", f"/channels/{TEXT_CHAT}/messages", {
            "embeds": [embed(uid, (names or {}).get(uid, uid), lv, int(counts[uid]), (avatars or {}).get(uid))],
            "allowed_mentions": {"users": [uid]}})
    done = []
    for uid, lv in out:
        try: post(uid, lv); done.append((uid, lv))
        except Exception as e: print("level-up post failed", uid, type(e).__name__, e, flush=True)
        if dm is not False:
            try: (dm or _dm)(uid, lv, int(counts[uid]))
            except Exception as e: print("level-up DM failed", uid, type(e).__name__, e, flush=True)
    save(st, path)
    return done


def reset_users(uids=None, path=None):
    """After a leaderboard reset/remove: level state back to 0 so nothing old gets re-announced
    and levels are earned again from the new counts. uids=None means everyone."""
    st = load(path) or {"levels": {}}
    if uids is None: st["levels"] = {}
    else:
        for u in uids: st.setdefault("levels", {}).pop(str(u), None)
    save(st, path)


def set_user(uid, lv, path=None):
    """Owner /xp change: store the new level silently so it isn't announced as a Level Up."""
    st = load(path) or {"levels": {}}
    st.setdefault("levels", {})[str(uid)] = int(lv)
    save(st, path)
