"""Auto-delete unpinned messages from the hosted music bot in #🎵music after 60s.

Runs inside Grok Enforcer (mod_gateway.py). A MESSAGE_CREATE handler schedules
each qualifying delete, and a 30-second sweep catches anything missed after a
restart or idle pause.

Never deletes pinned messages (including the music guide), Mark's messages, or
any human's messages. Only the hosted bot's exact user ID is targeted, and only
in #🎵music.
"""
import datetime
import json
import os
import threading
import time
import urllib.error
import urllib.request

import bot_env; bot_env.inherit_discord_tokens()

G = "1465029066401779815"
MUSIC_TXT = "1577539106160775188"
HOSTED_BOT = "235088799074484224"  # Rythm
OWNER = "1516119617980989466"
GUIDE = "1577540759437975733"
DELAY = 60
SWEEP_EVERY = 30
REASON = "Auto cleanup: hosted music bot messages in #music after 60s"
API = "https://discord.com/api/v10"

_lock = threading.Lock()
_scheduled = set()
_inflight = set()
_started = False
_deleted_total = 0


def _token():
    bot_env.inherit_discord_tokens()
    t = os.environ.get("DISCORD_MOD_BOT_TOKEN")
    if not t:
        raise RuntimeError(
            "DISCORD_MOD_BOT_TOKEN is not set and could not be inherited from a live bot process"
        )
    return t


def _api(method, path, body=None, retries=5):
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": "Bot " + _token(),
        "Content-Type": "application/json",
        "User-Agent": "GhostBot (local, 1.0)",
        "X-Audit-Log-Reason": REASON,
    }
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(API + path, method=method, headers=headers, data=data)
        try:
            raw = urllib.request.urlopen(req, timeout=15).read()
            if raw:
                return json.loads(raw)
            return True if method == "DELETE" else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code in (404, 10008):
                return False if method == "DELETE" else None
            if e.code == 429:
                try:
                    wait = float(json.loads(raw.decode() or "{}").get("retry_after", 1))
                except Exception:
                    wait = 1.0
                time.sleep(wait + 0.15)
                last = e
                continue
            raise
        except (TimeoutError, ConnectionError, urllib.error.URLError) as e:
            last = e
            if method == "DELETE" or attempt >= 2:
                raise
            time.sleep(1)
    if last:
        raise last
    return None


def _age_seconds(msg):
    t = msg.get("timestamp") or ""
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    ts = datetime.datetime.fromisoformat(t)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()


def _eligible(msg):
    """True only for an unpinned #🎵music message authored by the hosted bot."""
    if not msg:
        return False
    mid = str(msg.get("id") or "")
    if not mid or mid == GUIDE:
        return False
    if msg.get("pinned") is True:
        return False
    author = msg.get("author") or {}
    aid = str(author.get("id") or "")
    if aid != HOSTED_BOT:
        return False
    if aid == OWNER or not author.get("bot"):
        return False
    return True


def _delete_if_eligible(mid, already_fetched=None):
    global _deleted_total
    mid = str(mid)
    with _lock:
        if mid in _inflight:
            return False
        _inflight.add(mid)
    try:
        msg = already_fetched
        if msg is None:
            try:
                msg = _api("GET", f"/channels/{MUSIC_TXT}/messages/{mid}")
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "hosted music cleanup fetch error", mid, type(e).__name__, str(e)[:160], flush=True)
                return False
        if not _eligible(msg):
            return False
        try:
            ok = _api("DELETE", f"/channels/{MUSIC_TXT}/messages/{mid}")
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "hosted music cleanup delete error", mid, type(e).__name__, str(e)[:160], flush=True)
            return False
        if not ok:
            return False
        with _lock:
            _deleted_total += 1
        print(time.strftime("%H:%M:%S"), "hosted music cleanup deleted", mid, flush=True)
        return True
    finally:
        with _lock:
            _inflight.discard(mid)
            _scheduled.discard(mid)


def _schedule(mid, wait):
    mid = str(mid)
    with _lock:
        if mid in _scheduled:
            return
        _scheduled.add(mid)

    def later():
        try:
            if wait > 0:
                time.sleep(wait)
            _delete_if_eligible(mid)
        finally:
            with _lock:
                _scheduled.discard(mid)

    threading.Thread(target=later, daemon=True, name=f"music-cleanup-{mid}").start()


def on_message(msg):
    """Gateway MESSAGE_CREATE hook. Schedules a 60s delete when eligible."""
    if str(msg.get("channel_id") or "") != MUSIC_TXT:
        return
    if not _eligible(msg):
        return
    mid = str(msg.get("id"))
    _schedule(mid, DELAY)


def sweep():
    """Delete eligible hosted-bot messages already older than 60s. Returns deleted count."""
    deleted = 0
    before = None
    # Bound pagination so a huge channel cannot loop forever.
    for _ in range(10):
        path = f"/channels/{MUSIC_TXT}/messages?limit=100"
        if before:
            path += f"&before={before}"
        try:
            msgs = _api("GET", path) or []
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "hosted music cleanup sweep fetch error", type(e).__name__, str(e)[:160], flush=True)
            break
        if not msgs:
            break
        oldest_age = 0
        for m in msgs:
            try:
                oldest_age = max(oldest_age, _age_seconds(m))
            except Exception:
                pass
            if not _eligible(m):
                continue
            try:
                age = _age_seconds(m)
            except Exception:
                continue
            if age < DELAY:
                remain = DELAY - age
                _schedule(m["id"], remain)
                continue
            if _delete_if_eligible(m["id"], already_fetched=m):
                deleted += 1
                time.sleep(0.35)
        before = msgs[-1]["id"]
        if len(msgs) < 100:
            break
        # No more hosted-bot traffic expected once we have walked past recent history.
        if oldest_age > 24 * 3600:
            break
        time.sleep(0.25)
    return deleted


def _loop():
    while True:
        time.sleep(SWEEP_EVERY)
        try:
            sweep()
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "hosted music cleanup sweep error", type(e).__name__, str(e)[:200], flush=True)


def start():
    """Start the 30s sweeper once. Runs an immediate sweep on a background thread."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    print("hosted music cleanup started: bot=%s channel=%s delay=%ss sweep=%ss" % (
        HOSTED_BOT, MUSIC_TXT, DELAY, SWEEP_EVERY), flush=True)

    def first():
        n = sweep()
        print(time.strftime("%H:%M:%S"), "hosted music cleanup initial sweep deleted", n, flush=True)

    threading.Thread(target=first, daemon=True, name="music-cleanup-initial").start()
    threading.Thread(target=_loop, daemon=True, name="music-cleanup-sweep").start()
