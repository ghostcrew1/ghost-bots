#!/usr/bin/env python3
"""Goodbye ("bye") message in Ghost Squad #welcome-center (Dec 12, 2026, Mark's request).

When a HUMAN member leaves Ghost Squad, Grok posts a friendly goodbye in #welcome-center, matching the style of the
welcome message there (plain text, 👻 emoji, bold server name). Names are shown in bold as plain text (no <@id> mention),
and allowed_mentions is empty, so nobody, @everyone or any role is ever pinged.

Skipped: bots, other guilds, and members removed by moderation (kick/ban in the audit log within the last 2 minutes,
e.g. under-13 kicks and bans) - detected with early_leave.removed_by_moderation (read-only). This runs on its own thread
next to early_leave.py and never touches early_leave state, so the 2-day early-leave alert in Ghost HQ is unaffected.
If the older /farewell goodbyes (extras.py, farewell.json) are ever turned on for #welcome-center, this message is
skipped so members never see two goodbyes. Duplicate GUILD_MEMBER_REMOVE events for the same user within 5 minutes are
ignored. Never prints tokens.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import json, os, threading, time, urllib.request

D = "/data/discord"
SQUAD = "1465029066401779815"
WELCOME = "1479803361657098280"   # Ghost Squad #welcome-center (same as welcome.py)
FAREWELL = f"{D}/farewell.json"
DEDUPE_SEC = 300

_lock = threading.Lock()
_recent = {}


def _esc(s):
    s = str(s or "")
    for ch in ("\\", "*", "_", "~", "`", "|", ">"):
        s = s.replace(ch, "\\" + ch)
    return s.replace("@", "@\u200b")


def goodbye_text(user):
    u = user or {}
    username = u.get("username") or ""
    display = u.get("global_name") or username or "friend"
    who = f"**{_esc(display)}**"
    if username:
        who += f" (`@\u200b{str(username).replace(chr(96), chr(39))}`)"
    return (f"👋 Goodbye {who}! Thanks for hanging out in **Ghost Squad 👻** — "
            "you're always welcome back anytime.")


def farewell_covers_welcome():
    """True if extras.py /farewell goodbyes are enabled and pointed at #welcome-center."""
    try:
        with open(FAREWELL) as f:
            st = json.load(f)
        return bool(st.get("enabled")) and str(st.get("channel") or "") == WELCOME
    except Exception:
        return False


def _post(channel, body):
    tok = os.environ.get("DISCORD_BOT_TOKEN")
    if not tok:
        raise RuntimeError("no token")
    r = urllib.request.Request("https://discord.com/api/v10" + f"/channels/{channel}/messages", method="POST",
                               data=json.dumps(body).encode(),
                               headers={"Authorization": "Bot " + tok, "Content-Type": "application/json",
                                        "User-Agent": "GhostBot (local, 1.0)"})
    urllib.request.urlopen(r, timeout=20).read()


def on_member_remove(d, *, post=None, mod_check=None, sleep=time.sleep, now=None):
    """GUILD_MEMBER_REMOVE: post a goodbye in #welcome-center if a human left Ghost Squad on their own."""
    res = {"posted": False, "reason": None}
    try:
        if str(d.get("guild_id") or "") != SQUAD:
            res["reason"] = "other guild"; return res
        u = d.get("user") or {}; uid = str(u.get("id") or "")
        if not uid:
            res["reason"] = "no user"; return res
        if u.get("bot"):
            res["reason"] = "bot"; return res
        if farewell_covers_welcome():
            res["reason"] = "/farewell already posts in #welcome-center"; return res
        now = now or time.time()
        with _lock:
            last = _recent.get(uid)
            if last is not None and abs(now - last) < DEDUPE_SEC:
                res["reason"] = "duplicate"; return res
            _recent[uid] = now
            for k in [k for k, v in _recent.items() if now - v > 86400]:
                _recent.pop(k, None)
        if mod_check is None:
            sleep(3)   # give Discord a moment to write the audit entry for kicks/bans
            import early_leave
            mod_check = early_leave.removed_by_moderation
        why = mod_check(uid)
        if why:
            res["reason"] = why; return res
        body = {"content": goodbye_text(u), "allowed_mentions": {"parse": []}}
        (post or _post)(WELCOME, body)
        res["posted"] = True; res["reason"] = "posted"
        print(time.strftime("%H:%M:%S"), "goodbye posted in #welcome-center for", uid, flush=True)
    except Exception as e:
        res["reason"] = f"error {type(e).__name__}"
        print(time.strftime("%H:%M:%S"), "goodbye error", type(e).__name__, str(e)[:200], flush=True)
    return res
