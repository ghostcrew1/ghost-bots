"""2-hour DISBOARD bump reminders for The Ghost Community.
DISBOARD (bot 302050872383242240) posts "Bump done!" after a successful /bump. We thank the bumper,
save next_bump_at = now + 2h in bump_reminder.json, and a ticker (started from gateway.py) posts ONE
reminder embed when it's due. State: /data/discord/bump_reminder.json (override: BUMP_STATE)."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, threading, time

STATE = os.environ.get("BUMP_STATE", "/data/discord/bump_reminder.json")
G = "1465029066401779815"
DISBOARD = "302050872383242240"
TEXT_CHAT = "1465047758410088701"   # main chat fallback
COOLDOWN = 7200
STALE_AFTER = 12 * 3600             # a reminder >12h overdue (bot was down) is dropped silently
TICK = 45
COLOR = 0x5865F2
FAIL_WORDS = ("wait", "until the server can be bumped", "cooldown", "too soon", "error", "failed", "try again")
_LOCK = threading.RLock()


def load(path=None):
    try: return json.load(open(path or STATE))
    except Exception: return {}


def save(st, path=None):
    p = path or STATE
    tmp = p + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2); os.replace(tmp, p)


def _text(msg):
    parts = []
    for e in msg.get("embeds") or []:
        parts += [e.get("title") or "", e.get("description") or ""]
    return "\n".join(parts).strip()


def _interaction(msg):
    """(command name, user id) from the slash-command info on a DISBOARD message."""
    i = msg.get("interaction") or {}
    md = msg.get("interaction_metadata") or {}
    name = (i.get("name") or md.get("name") or "").lower()
    user = (i.get("user") or md.get("user") or {}).get("id")
    return name, (str(user) if user else None)


def is_bump_success(msg):
    """True for DISBOARD's successful-bump embed in The Ghost Community. Cooldown/'please wait' replies don't count."""
    if not isinstance(msg, dict): return False
    if str((msg.get("author") or {}).get("id")) != DISBOARD: return False
    if msg.get("guild_id") is not None and str(msg.get("guild_id")) != G: return False
    txt = _text(msg).lower()
    if "bump done" in txt: return True
    name, _ = _interaction(msg)
    if name == "bump" and txt and not any(w in txt for w in FAIL_WORDS): return True  # other-language success text
    return False


def on_bump(msg, now=None, post=None, path=None):
    """Thank the bumper and arm the 2h timer. Returns True if this message started a new cycle."""
    now = time.time() if now is None else now
    mid = str(msg.get("id"))
    chan = str(msg.get("channel_id"))
    _, bumper = _interaction(msg)
    with _LOCK:
        st = load(path)
        if st.get("last_message_id") == mid: return False  # MESSAGE_CREATE + MESSAGE_UPDATE for the same bump
        st.update({"next_bump_at": now + COOLDOWN, "channel_id": chan, "last_bumper_id": bumper,
                   "reminded": False, "last_message_id": mid, "bumped_at": now})
        save(st, path)
    who = f"<@{bumper}> " if bumper else ""
    body = {"content": f"🚀 Thanks {who}for bumping the server! I'll remind everyone in 2 hours when `/bump` is ready again.",
            "allowed_mentions": {"users": [bumper] if bumper else []}}
    try:
        (post or _post)(chan, body)
    except Exception as e:
        print("bump thanks failed", type(e).__name__, str(e)[:200], flush=True)
    return True


def on_message(msg, now=None, post=None, path=None):
    try:
        if is_bump_success(msg): return on_bump(msg, now, post, path)
    except Exception as e:
        print("bump_reminder error", type(e).__name__, str(e)[:200], flush=True)
    return False


def _post(channel_id, body):
    import dapi
    return dapi.req("POST", f"/channels/{channel_id}/messages", body)


def reminder_body():
    return {"embeds": [{"title": "⏰ Bump time!", "color": COLOR,
                        "description": "⏰ Time to `/bump` Ghost Squad 👻 on DISBOARD! Anyone can run `/bump` right now to help grow the server.",
                        "footer": {"text": "Grok • Ghost Squad 👻 • DISBOARD bump reminder"}}],
            "allowed_mentions": {"parse": []}}


def _general_id():
    try:
        import dapi
        for c in dapi.req("GET", f"/guilds/{G}/channels") or []:
            if c.get("type") == 0 and "general" in (c.get("name") or "").lower(): return str(c["id"])
    except Exception: pass
    return None


def tick(now=None, post=None, path=None):
    """Post the reminder once when due. Returns True if one was sent."""
    now = time.time() if now is None else now
    with _LOCK:
        st = load(path)
        due = st.get("next_bump_at")
        if not due or st.get("reminded") or now < float(due): return False
        st["reminded"] = True   # set before sending: a crash/failed send never leads to repeat spam
        save(st, path)
        if now - float(due) > STALE_AFTER: return False
    post = post or _post
    for chan in (st.get("channel_id"), _general_id(), TEXT_CHAT):
        if not chan: continue
        try:
            post(str(chan), reminder_body()); return True
        except Exception as e:
            print("bump reminder post failed", chan, type(e).__name__, str(e)[:200], flush=True)
    return False


def _loop():
    while True:
        try: tick()
        except Exception as e: print("bump tick error", type(e).__name__, str(e)[:200], flush=True)
        time.sleep(TICK)


_started = False
def start():
    global _started
    if _started: return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="bump-reminder").start()
