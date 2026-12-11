"""Owner /askgrok command plus always-on chat in Ghost HQ #🤖│ask-grok.

In Ghost HQ's #🤖│ask-grok, every non-bot, non-system message from anyone in
Ghost HQ gets an instant AI reply with the same full powers as the Owner.
No slash command or password is required there. The /askgrok slash command
stays Owner-only + password-gated (Mark's account skips the password) and can
still unlock a 10-minute session and forward tool/action requests to the webhook.

Any invite given from this channel or by this agent is the Ghost Squad link
https://discord.gg/rVfzrECPM7. Ghost HQ invites are never created or revealed.

This module never logs or prints tokens, webhook secrets, or the Owner password.
It never toggles maintenance mode.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import dapi
from dapi import APP, G, OWNER, req

D = "/data/discord"
CHANNEL_FILE = f"{D}/askgrok_channel.json"
SESSION_FILE = f"{D}/askgrok_session.json"
CHANNEL_NAME = "🤖│ask-grok"
CHANNEL_NAMES = (CHANNEL_NAME, "🤖ask-grok", "🤖-ask-grok")
import ghost_hq as _HQ
ADMIN_CAT = str(_HQ.cat("🤖 AI & Control") or _HQ.cat("▬▬ AI & CONTROL ▬▬") or "1577838362990084228")  # Ghost HQ AI & Control (id fallback)
GROK = "1572385649699328010"
TEST = "1572421845968224266"
TIMEOUT_SECONDS = 600
DEFAULT_WEBHOOK_URL = "https://api2.cursor.sh/automations/webhook/eb530922-1e27-59a9-807f-5e0f9c003267"
SECRET_ENV = "ROUTINE_WEBHOOK_SECRET_EB5309221E27"
WEBHOOK_URL_ENV = "ASKGROK_WEBHOOK_URL"

# Permission bits
ADD_REACTIONS = 1 << 6
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
MANAGE_MESSAGES = 1 << 13
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ_MESSAGE_HISTORY = 1 << 16
USE_APPLICATION_COMMANDS = 1 << 31

OWNER_ALLOW = (
    VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY | ADD_REACTIONS
    | USE_APPLICATION_COMMANDS | EMBED_LINKS | ATTACH_FILES
)
MEMBER_ALLOW = OWNER_ALLOW
GROK_ALLOW = OWNER_ALLOW | MANAGE_MESSAGES

# Lives in Ghost HQ (private Admin server). Staff-only: @everyone is denied View,
# and every HQ role can view, send, and read history. Grok also gets Manage Messages.
# Being on the HQ approved list does not grant View.
ADMIN_GUILD = _HQ.ADMIN_GUILD
ENFORCER = "1572676660745084958"
UPDATE_GROK = "1572668063776776193"
SQUAD_INVITE_URL = "https://discord.gg/rVfzrECPM7"
INVITE_RULE = (
    "Any invite must be the Ghost Squad link https://discord.gg/rVfzrECPM7. "
    "Never create, list, or reveal Ghost HQ invites, and never POST "
    "/channels/<Ghost HQ channel>/invites."
)


def _hq_role_ids():
    ids = [ADMIN_GUILD]
    roles = (_HQ.cfg() or {}).get("roles") or {}
    for v in roles.values():
        if v and str(v) not in ids:
            ids.append(str(v))
    return tuple(ids)

WRONG_CHANNEL = "⛔ That command only works in your private owner channel."
NOT_OWNER = "Only the server Owner can use this command."
UNLOCK_WITH_REQUEST = (
    "🔓 Interactive Discord Grok session unlocked in this channel "
    "(auto-locks after 10 min of silence). Working on your request now!"
)
UNLOCK_ELSEWHERE = (
    "🔓 Unlocked your interactive Discord Grok session in <#{cid}> (auto-locks after 10 min of silence). "
    "Chat there anytime — this command also works right here."
)
UNLOCK_WITH_REQUEST_ELSEWHERE = (
    "🔓 Unlocked your session in <#{cid}> (auto-locks after 10 min of silence). Working on your request — "
    "I'll answer right here."
)
UNLOCK_BARE = (
    "🔓 Interactive Discord Grok session unlocked in this channel — just type your "
    "messages here and I'll react and reply. Auto-locks after 10 minutes of silence."
)
LOCK_NOTICE = (
    "🔒 Discord Grok session auto-locked after 10 minutes of silence. "
    "Run /askgrok with your password to unlock again."
)
EYES = "👀"
EYES_ENC = urllib.parse.quote(EYES)

# Owner commands (/code-*, /maintenance-*, /test-access-*, /vc-*, /askgrok) work in ANY channel now.
# They stay Owner-only + saved password + progressive lockout + ephemeral replies (pwguard / panel_cmds).
RESTRICTED_COMMANDS = set()

# Test hooks (never used in production).
_post_json = None
_react = None
_send_message = None
_reply_message = None
_react_check = None
_now = time.time

_watcher = None
_watcher_stop = threading.Event()

# Message ids already answered in this channel (askgrok or mention_chat).
# Prevents a double reply if both handlers see the same MESSAGE_CREATE.
_handled_mids = {}
_handled_lock = threading.Lock()
_HANDLED_TTL = 600.0
DISCORD_LIMIT = 2000


def _prune_handled(now=None):
    now = time.monotonic() if now is None else now
    cutoff = now - _HANDLED_TTL
    dead = [k for k, t in _handled_mids.items() if t < cutoff]
    for k in dead:
        _handled_mids.pop(k, None)


def mark_handled(mid):
    mid = str(mid or "")
    if not mid:
        return
    now = time.monotonic()
    with _handled_lock:
        _prune_handled(now)
        _handled_mids[mid] = now


def was_handled(mid):
    mid = str(mid or "")
    if not mid:
        return False
    now = time.monotonic()
    with _handled_lock:
        _prune_handled(now)
        return mid in _handled_mids


def split_message(text, limit=DISCORD_LIMIT):
    """Split a reply into Discord-safe chunks (at most `limit` characters)."""
    text = text or ""
    if not text:
        return []
    limit = int(limit) if limit else DISCORD_LIMIT
    parts = []
    while text:
        if len(text) <= limit:
            parts.append(text)
            break
        window = text[:limit]
        cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [p for p in parts if p]


def command():
    """Slash command definition (password is prepended by pwguard.apply)."""
    return {
        "name": "askgrok",
        "type": 1,
        "description": "Ask Discord Grok to do or fix something (Owner only)",
        "default_member_permissions": "0",
        "dm_permission": False,
        "options": [
            {
                "type": 3,
                "name": "request",
                "description": "What you want Discord Grok to do or fix",
                "required": False,
            }
        ],
    }


def _eph(text):
    return {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}


def _iso_utc(ts=None):
    if ts is None:
        ts = _now()
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _locked_load(path, default):
    try:
        with open(path + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                data = json.load(open(path))
                return data if isinstance(data, dict) else dict(default)
            except Exception:
                return dict(default)
    except Exception:
        return dict(default)


def _locked_save(path, data, mode=0o600):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        tmp = path + ".tmp"
        json.dump(data, open(tmp, "w"), indent=2)
        os.chmod(tmp, mode)
        os.replace(tmp, path)


def channel_id():
    try:
        return str(json.load(open(CHANNEL_FILE)).get("channel_id") or "") or ""
    except Exception:
        return ""


def is_owner_channel(cid):
    cid = str(cid or "")
    if not cid:
        return False
    saved = channel_id()
    return bool(saved) and cid == saved


def asked_by_label(uid, member=None, user=None):
    """Display name via names.who(); falls back to a mention."""
    uid = str(uid or "")
    try:
        import names
        return names.who(uid, member=member, user=user)
    except Exception:
        return f"<@{uid}>" if uid else "someone"


def _is_owner_asker(uid, member=None, inter=None, guild_id=None):
    if not uid:
        return False
    if str(uid) == OWNER:
        return True
    try:
        import ghost_hq
        payload = inter or {"guild_id": guild_id or ghost_hq.ADMIN_GUILD, "member": member or {}}
        return ghost_hq.is_hq_owner(uid, payload)
    except Exception:
        return False


def log_staff_request(uid, content, member=None, user=None, inter=None, guild_id=None):
    """Log each non-Owner #ask-grok request to Ghost HQ #📒activity-log."""
    if _is_owner_asker(uid, member=member, inter=inter, guild_id=guild_id):
        return
    label = asked_by_label(uid, member=member, user=user)
    text = " ".join((content or "").split())
    if len(text) > 300:
        text = text[:297] + "..."
    try:
        import admin_log
        admin_log.activity_bg(
            "#🤖│ask-grok request from " + label + ":\n" + (text or "(no text)"),
            color=getattr(admin_log, "BLUE", 0x3498DB),
        )
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "askgrok log failed", type(e).__name__, flush=True)


def reply_with_asker(text, uid, member=None, user=None):
    """Append a subtext line identifying a non-Owner asker."""
    text = text or ""
    if _is_owner_asker(uid, member=member):
        return text
    label = asked_by_label(uid, member=member, user=user)
    return text + f"\n-# asked by {label}"


_INVITE_GIVE_RE = re.compile(
    r"\b((give|send|share|post|drop|get|need|want|got|have)|"
    r"can i (have|get)|what(?:'s|s| is)|where(?:'s| is))\b.{0,60}\b"
    r"(invite(?:\s+link)?|server link|join link|discord\.gg)\b|"
    r"\b(invite(?:\s+link)?|server link|join link)\b.{0,40}\b"
    r"(give|send|share|post|drop|please|pls|for (?:me|the server|hq|ghost hq|the squad))\b|"
    r"\binvite (?:to )?(?:the )?(?:server|squad|hq|ghost hq)\b",
    re.I,
)


def is_invite_request(text):
    """True when the message is asking for a server invite link (not a repair of invite systems)."""
    t = (text or "").strip()
    if not t:
        return False
    if not _INVITE_GIVE_RE.search(t) and "discord.gg" not in t.lower() and "discord.com/invite" not in t.lower():
        return False
    # System-repair wording should still go to tools, which are themselves invite-guarded.
    if needs_tools(t) and not re.search(r"\b(give|send|share|post|drop|need|want)\b", t, re.I):
        return False
    return True


def squad_invite_text():
    return (
        f"Use this Ghost Squad invite (never a Ghost HQ invite):\n{SQUAD_INVITE_URL}"
    )


CHANNEL_TOPIC = (
    "Staff chat with Discord Grok here — same powers as the Owner. "
    "Invites given here are always the Ghost Squad link."
)


def desired_overwrites():
    """Staff roles can see #ask-grok; @everyone cannot. Approval to join HQ is not access."""
    import ghost_hq
    ow = [ghost_hq.everyone_hidden_overwrite()]
    for rid in _hq_role_ids():
        if str(rid) == str(ADMIN_GUILD):
            continue
        ow.append({"id": str(rid), "type": 0, "allow": str(MEMBER_ALLOW), "deny": "0"})
    ow.append({"id": OWNER, "type": 1, "allow": str(OWNER_ALLOW), "deny": "0"})
    ow.append({"id": GROK, "type": 1, "allow": str(GROK_ALLOW), "deny": "0"})
    return ow


def _ow_sig(overwrites):
    items = []
    for o in overwrites or []:
        items.append((str(o.get("id")), int(o.get("type") or 0), str(o.get("allow") or "0"), str(o.get("deny") or "0")))
    return tuple(sorted(items))


def _save_channel_id(cid, name=CHANNEL_NAME):
    _locked_save(CHANNEL_FILE, {"channel_id": str(cid), "name": name}, mode=0o644)


def ensure_channel():
    """Create or repair the Ghost HQ #ask-grok channel. Never touches maintenance state."""
    saved = channel_id()
    channels = req("GET", f"/guilds/{ADMIN_GUILD}/channels", max_wait=30) or []
    found = None
    if saved:
        found = next((c for c in channels if str(c.get("id")) == saved), None)
    if not found:
        found = next(
            (c for c in channels
             if (c.get("name") or "") in CHANNEL_NAMES and str(c.get("parent_id") or "") == ADMIN_CAT),
            None,
        )
    body_patch = {}
    if found:
        cid = str(found["id"])
        if (found.get("name") or "") not in CHANNEL_NAMES:
            body_patch["name"] = CHANNEL_NAME
        if str(found.get("parent_id") or "") != ADMIN_CAT:
            body_patch["parent_id"] = ADMIN_CAT
        if _ow_sig(found.get("permission_overwrites")) != _ow_sig(desired_overwrites()):
            body_patch["permission_overwrites"] = desired_overwrites()
        if (found.get("topic") or "") != CHANNEL_TOPIC:
            body_patch["topic"] = CHANNEL_TOPIC
        if body_patch:
            req("PATCH", f"/channels/{cid}", body_patch, max_wait=30)
        _save_channel_id(cid, CHANNEL_NAME)
        return cid
    ch = req(
        "POST",
        f"/guilds/{ADMIN_GUILD}/channels",
        {
            "name": CHANNEL_NAME,
            "type": 0,
            "parent_id": ADMIN_CAT,
            "topic": CHANNEL_TOPIC,
            "permission_overwrites": desired_overwrites(),
        },
        max_wait=20,
    )
    cid = str(ch["id"])
    _save_channel_id(cid, CHANNEL_NAME)
    print("created HQ ask-grok channel", CHANNEL_NAME, cid, flush=True)
    return cid


def load_session():
    return _locked_load(SESSION_FILE, {})


def save_session(st):
    _locked_save(SESSION_FILE, st or {}, mode=0o600)


def clear_session():
    save_session({})


def session_is_active(st=None, now=None):
    st = load_session() if st is None else st
    if not st or not st.get("channel_id"):
        return False
    last = float(st.get("last_activity") or st.get("unlocked_at") or 0)
    timeout = int(st.get("timeout_seconds") or TIMEOUT_SECONDS)
    return (now if now is not None else _now()) - last <= timeout


def unlock_session(cid, now=None):
    ts = now if now is not None else _now()
    st = {
        "channel_id": str(cid),
        "unlocked_at": ts,
        "last_activity": ts,
        "timeout_seconds": TIMEOUT_SECONDS,
    }
    save_session(st)
    return st


def touch_session(cid=None, now=None):
    st = load_session()
    if not st or not st.get("channel_id"):
        return st
    if cid and str(cid) != str(st.get("channel_id")):
        return st
    st["last_activity"] = now if now is not None else _now()
    save_session(st)
    return st


def webhook_url():
    return os.environ.get(WEBHOOK_URL_ENV) or DEFAULT_WEBHOOK_URL


def post_webhook(payload):
    """POST JSON to the webhook. Returns (ok, status_or_reason). Never returns the secret."""
    if _post_json is not None:
        return _post_json(payload)
    secret = os.environ.get(SECRET_ENV)
    if not secret:
        return False, "missing"
    data = json.dumps(payload).encode()
    headers = {
        "Authorization": "Bearer " + secret,
        "Content-Type": "application/json",
        "User-Agent": "GhostBot (local, 1.0)",
    }
    request = urllib.request.Request(webhook_url(), method="POST", data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:
            return True, getattr(resp, "status", 200) or 200
    except urllib.error.HTTPError as e:
        return False, e.code
    except Exception as e:
        return False, type(e).__name__


def followup(inter, data):
    return req("POST", f"/webhooks/{APP}/{inter['token']}", data)


def send_channel_message(cid, text):
    if _send_message is not None:
        return _send_message(cid, text)
    return req("POST", f"/channels/{cid}/messages", {"content": text, "allowed_mentions": {"parse": []}})


def react_eyes(cid, mid):
    if _react is not None:
        return _react(cid, mid)
    return req("PUT", f"/channels/{cid}/messages/{mid}/reactions/{EYES_ENC}/@me", max_wait=5)


def _error_text(reason):
    if reason == "missing":
        return "⚠️ Couldn't send that to Discord Grok (missing webhook configuration). Try again in a moment."
    if isinstance(reason, int):
        return f"⚠️ Couldn't send that to Discord Grok (HTTP {reason}). Try again in a moment."
    return "⚠️ Couldn't send that to Discord Grok. Try again in a moment."


def dispatch_webhook(payload, inter=None, channel_id=None):
    ok, reason = post_webhook(payload)
    if ok:
        return True
    print(time.strftime("%H:%M:%S"), "askgrok webhook failed", reason, flush=True)
    msg = _error_text(reason)
    try:
        if inter is not None:
            followup(inter, _eph(msg))
        elif channel_id:
            send_channel_message(channel_id, msg)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "askgrok error follow-up failed", type(e).__name__, flush=True)
    return False



# ---------- smart routing: tools (webhook routine) vs instant AI ----------
_TOPICS = (r"health|logs?|bots?|channels?|roles?|commands?|permissions?|overwrites?|railway|youtube|dj grok|music|"
           r"maintenance|code (?:red|blue|green)|scripts?|files?|folders?|computer|box|server|gateway|webhook|routine|"
           r"slash|leaderboard|enforcer|update grok|vc|voice|category|categories|deploy(?:ment)?|cron|env|password")
_VERBS = (r"fix|change|create|delete|restart|reboot|redeploy|rename|move|ban|kick|mute|unmute|lock|unlock|freeze|"
          r"unfreeze|install|edit|configure|enable|disable|generate|sync|restore|backup|kill|build|add|remove|update|"
          r"upgrade|check|test|look at|read|open|show|list|run|post|send|set up|setup|turn on|turn off|make|stop|start|"
          r"deploy|clean|clear|reset|repair|debug|investigate|monitor|schedule")
_STRONG = (r"run (?:a |the )?tests?|test (?:everything|it|all)|health ?check|check (?:my|the|on|if|that|whether)|"
           r"look at (?:my|the)|turn (?:on|off)|restart|reboot|redeploy|\bfix\b|\bdebug\b|what(?:'s| is) (?:wrong|broken)|"
           r"(?:is|are) (?:the |my )?(?:bot|bots|server|music|dj grok|gateway|railway) (?:up|down|working|online|running|broken)|"
           r"(?:make|add|create|build|set ?up)\s+(?:me\s+)?(?:a|an|the|new)\b(?!\s+(?:joke|list|plan|poem|story|song|name|idea|"
           r"schedule|recipe|summary|caption|title|description|email|message|pun|riddle|bio|slogan))")
_STRONG_RE = re.compile(_STRONG, re.I)
_VERB_TOPIC_RE = re.compile(rf"\b(?:{_VERBS})\b.*\b(?:{_TOPICS})\b|\b(?:{_TOPICS})\b.*\b(?:{_VERBS})\b", re.I | re.S)


def needs_tools(text, has_non_image_file=False):
    """True when the Owner's message is an action / server / bot / computer / live-check request."""
    t = (text or "").strip()
    if has_non_image_file:
        return True
    if not t:
        return False
    if t.startswith("/"):
        return True
    return bool(_STRONG_RE.search(t) or _VERB_TOPIC_RE.search(t))


def _ai_on():
    try:
        import ai_chat
        return ai_chat.available()
    except Exception:
        return False


WEBHOOK_ACK = "On it — passing that over now."


def send_reply(cid, text, mid=None):
    chunks = split_message(text, DISCORD_LIMIT) or ([""] if text == "" else [])
    last = None
    for i, chunk in enumerate(chunks):
        ref = mid if i == 0 else None
        if _reply_message is not None:
            last = _reply_message(cid, chunk, ref)
            continue
        body = {"content": chunk, "allowed_mentions": {"parse": []}}
        if ref:
            body["message_reference"] = {"message_id": str(ref), "fail_if_not_exists": False}
        last = req("POST", f"/channels/{cid}/messages", body)
    return last


def react_check(cid, mid):
    if _react_check is not None:
        return _react_check(cid, mid)
    return req("PUT", f"/channels/{cid}/messages/{mid}/reactions/%E2%9C%85/@me", max_wait=5)


def ai_answer(text, atts=None, key=None, uid=OWNER, owner_mode=True):
    """Instant AI answer. Returns text, ai_chat.NEEDS_TOOLS, or None (unreachable)."""
    import ai_chat
    images = ai_chat.images_from_attachments(atts) if atts else None
    return ai_chat.ask(key or ("askgrok", "default"), text, system=ai_chat.owner_system(uid, content=text),
                       images=images, owner_mode=owner_mode)


def handle(inter, reply, uid):
    """After password checks. Owner-only; works from ANY channel and unlocks the #🤖ask-grok session."""
    try:
        import ghost_hq
        allowed = ghost_hq.is_hq_owner(uid, inter)
    except Exception:
        allowed = str(uid) == OWNER
    if not allowed:
        return reply(inter, _eph(NOT_OWNER))
    here = str(inter.get("channel_id") or "")
    home = channel_id() or here
    data = inter.get("data") or {}
    opts = {o["name"]: o.get("value") for o in data.get("options") or []}
    request_text = opts.get("request")
    if request_text is not None:
        request_text = str(request_text)
    unlock_session(home)
    elsewhere = here != home
    if not (request_text and request_text.strip()):
        return reply(inter, _eph(UNLOCK_ELSEWHERE.format(cid=home) if elsewhere else UNLOCK_BARE))
    reply(inter, _eph(UNLOCK_WITH_REQUEST_ELSEWHERE.format(cid=home) if elsewhere else UNLOCK_WITH_REQUEST))

    def forward():
        payload = {
            "source": "discord_askgrok",
            "user_id": str(uid),
            "asked_by": asked_by_label(uid),
            "guild_id": str(inter.get("_origin_guild") or inter.get("guild_id") or G),
            "channel_id": here,
            "app_id": str(inter.get("application_id") or APP),
            "interaction_token": inter.get("token") or "",
            "request": request_text,
            "requested_at": _iso_utc(),
            "invite_rule": INVITE_RULE,
        }
        dispatch_webhook(payload, inter=inter)

    def run():
        if needs_tools(request_text) or not _ai_on():
            return forward()
        try:
            ans = ai_answer(request_text, key=("askgrok", home), uid=uid)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "askgrok ai error", type(e).__name__, flush=True)
            ans = None
        if not ans or ans == "NEEDS_TOOLS":
            return forward()
        try:
            if elsewhere:
                followup(inter, _eph(ans))  # ephemeral, right where he ran it
            else:
                send_reply(here, ans)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "askgrok ai send failed", type(e).__name__, flush=True)
            forward()

    threading.Thread(target=run, daemon=True).start()


def expire_session(st=None, now=None, notify=True):
    """Clear an expired (or just-ending) session and optionally post the lock notice once."""
    st = load_session() if st is None else st
    cid = str((st or {}).get("channel_id") or "")
    # Re-check under the file lock by clearing only if still the same expired session.
    current = load_session()
    if not current or str(current.get("channel_id") or "") != cid:
        return False
    if session_is_active(current, now=now):
        return False
    clear_session()
    if notify and cid:
        try:
            send_channel_message(cid, LOCK_NOTICE)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "askgrok lock notice failed", type(e).__name__, flush=True)
    print(time.strftime("%H:%M:%S"), "askgrok session auto-locked", cid, flush=True)
    return True


def check_expiry(now=None):
    st = load_session()
    if not st or not st.get("channel_id"):
        return False
    if session_is_active(st, now=now):
        return False
    # Silent: chat in #ask-grok no longer needs the session, so a lock notice
    # would be misleading. The /askgrok command can still unlock a fresh session.
    return expire_session(st, now=now, notify=False)


def on_message(d):
    """MESSAGE_CREATE hook. True if this event was handled in #🤖│ask-grok.

    Every non-bot, non-system message in that channel is answered instantly
    with the same full powers as the Owner. No /askgrok unlock or password is
    required. Returns True so gateway.py does not also run mention_chat.handle
    (no double reply).
    """
    if not d:
        return False
    author = d.get("author") or {}
    if author.get("bot") or d.get("webhook_id"):
        return False
    # Default (0) and reply (19) only; skip pins, joins, and other system types.
    if int(d.get("type") or 0) not in (0, 19):
        return False
    cid = str(d.get("channel_id") or "")
    if not is_owner_channel(cid):
        return False
    mid = str(d.get("id") or "")
    if was_handled(mid):
        return True
    mark_handled(mid)
    now = _now()
    st = load_session()
    if st and str(st.get("channel_id") or "") == cid and session_is_active(st, now=now):
        touch_session(cid, now=now)
    uid = str(author.get("id") or "")
    member = d.get("member")
    content = d.get("content") or ""
    norm = " ".join(content.strip().lower().rstrip(".!?, ").split())
    if norm in {"k", "kk", "ok", "okay", "alright", "aight", "cool", "bet", "nice", "thanks", "thank you", "ty", "thx", "got it", "sounds good"} and not d.get("attachments"):
        if mid:
            def _ack():
                try:
                    dapi.req("PUT", f"/channels/{cid}/messages/{mid}/reactions/%F0%9F%91%8D/@me")
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "askgrok ack react failed", type(e).__name__, flush=True)
            threading.Thread(target=_ack, daemon=True).start()
        return True
    log_staff_request(uid, content, member=member, user=author)
    if is_invite_request(content):
        def _inv():
            try:
                dapi.req("POST", f"/channels/{cid}/typing")
            except Exception:
                pass
            try:
                send_reply(cid, reply_with_asker(squad_invite_text(), uid, member=member, user=author), mid)
                if mid:
                    react_check(cid, mid)
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "askgrok invite reply failed", type(e).__name__, flush=True)
        threading.Thread(target=_inv, daemon=True).start()
        return True
    atts = d.get("attachments") or []
    non_img = any(not _is_image_att(x) for x in atts)
    want_tools = needs_tools(content, has_non_image_file=non_img)
    if not want_tools and _ai_on():
        threading.Thread(target=_ai_message, args=(d, cid, mid, content, atts, now),
                         kwargs={"uid": uid or OWNER, "owner_mode": True, "member": member}, daemon=True).start()
        return True
    _forward_message(d, cid, mid, content, atts, now, uid=uid or OWNER, member=member)
    return True


def _is_image_att(a):
    ct = (a.get("content_type") or "").lower()
    name = (a.get("filename") or "").lower()
    return ct.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))


def _member_fallback(cid, mid, uid=None, member=None, user=None):
    try:
        dapi.req("POST", f"/channels/{cid}/typing")
    except Exception:
        pass
    try:
        send_reply(cid, reply_with_asker("I couldn't reach the AI just now. Try again in a moment.", uid, member=member, user=user), mid)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "askgrok fallback send failed", type(e).__name__, flush=True)


def _ai_message(d, cid, mid, content, atts, now, uid=OWNER, owner_mode=True, allow_webhook=True, member=None):
    """Instant path: typing, AI answer (with photo vision + memory) as a reply, then ✅. Falls back to the webhook."""
    author = (d or {}).get("author")
    try:
        dapi.req("POST", f"/channels/{cid}/typing")
    except Exception:
        pass
    try:
        ans = ai_answer(content, atts=atts, key=("askgrok", cid), uid=uid, owner_mode=owner_mode)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "askgrok ai error", type(e).__name__, flush=True)
        ans = None
    if ans and ans != "NEEDS_TOOLS":
        try:
            send_reply(cid, reply_with_asker(ans, uid, member=member, user=author), mid)
            if mid:
                react_check(cid, mid)
            return
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "askgrok ai send failed", type(e).__name__, flush=True)
    if allow_webhook and owner_mode:
        _forward_message(d, cid, mid, content, atts, now, uid=uid, member=member)  # needs tools, or OpenRouter unreachable
        return
    if not ans or ans == "NEEDS_TOOLS":
        try:
            send_reply(cid, reply_with_asker("I can chat here, but I can't take that kind of action in this channel.", uid, member=member, user=author), mid)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "askgrok fallback send failed", type(e).__name__, flush=True)


def _forward_message(d, cid, mid, content, atts, now, uid=OWNER, member=None):
    # Instant ack in this channel (<1s) so the asker is never left waiting 30–40s for the routine to wake.
    try:
        pass  # ack removed per Owner; 👀 reaction only
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "askgrok webhook ack failed", type(e).__name__, flush=True)
    author = (d or {}).get("author")
    def _prep_and_dispatch():
        att_paths = []
        if atts:
            att_dir = "/data/tmp/askgrok_attachments"
            os.makedirs(att_dir, exist_ok=True)
            for idx, a in enumerate(atts[:5]):
                url = a.get("url") or ""
                fname = os.path.basename(a.get("filename") or f"file_{idx}")
                safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in fname) or f"file_{idx}"
                dest = os.path.join(att_dir, f"{mid}_{idx}_{safe}")
                if url:
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "GhostBot (local, 1.0)"})
                        with urllib.request.urlopen(req, timeout=15) as r:
                            with open(dest, "wb") as f:
                                f.write(r.read())
                        att_paths.append(dest)
                    except Exception as e:
                        print(time.strftime("%H:%M:%S"), "askgrok att download failed", type(e).__name__, flush=True)
        payload = {
            "source": "discord_askgrok_message",
            "user_id": str(uid or OWNER),
            "asked_by": asked_by_label(uid, member=member, user=author),
            "guild_id": str(d.get("guild_id") or G),
            "channel_id": cid,
            "message_id": mid,
            "request": content,
            "attachment_paths": att_paths,
            "requested_at": _iso_utc(now),
            "invite_rule": INVITE_RULE,
        }
        dispatch_webhook(payload, channel_id=cid)
    threading.Thread(target=_prep_and_dispatch, daemon=True).start()
    def _signal():
        if mid:
            try:
                react_eyes(cid, mid)
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "askgrok react failed", type(e).__name__, flush=True)
        try:
            dapi.req("POST", f"/channels/{cid}/typing")
        except Exception:
            pass
    threading.Thread(target=_signal, daemon=True).start()



def start_watcher():
    global _watcher
    if _watcher is not None and _watcher.is_alive():
        return
    _watcher_stop.clear()

    def loop():
        while not _watcher_stop.wait(5):
            try:
                check_expiry()
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "askgrok watcher error", type(e).__name__, flush=True)

    _watcher = threading.Thread(target=loop, daemon=True, name="askgrok-expiry")
    _watcher.start()


def start():
    try:
        ensure_channel()
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "askgrok ensure_channel failed", type(e).__name__, flush=True)
    start_watcher()
