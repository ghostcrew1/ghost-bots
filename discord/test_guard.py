"""Watch for suspicious activity by test-mode members and have Grok Enforcer act.

Test mode: anyone with the 🧪 Test Account role, or with Full Access / Admin View / unlocked buttons.
On a match: lock (strip Full Access and Admin View), permanently ban with
delete_message_seconds 0 and reason "Suspicious activity in test mode", log silently
in #🔨ban-kick-timeout-log, and DM the Owner from Update Grok.

Never deletes or reverts content (no message delete, no channel/role/invite restore).
The original test account is never banned: lock + DM only.
Owner, Grok, Update Grok, and Grok Enforcer are ignored.
"""
import json, os, time, urllib.error, urllib.request, urllib.parse

import bot_env; bot_env.inherit_discord_tokens()

D = "/data/discord"
G = "1465029066401779815"
OWNER = "1516119617980989466"
TEST = "1572421845968224266"          # original test account: never bannable
GROK = "1572385649699328010"
UPDATE_GROK = "1572668063776776193"
ENFORCER = "1572676660745084958"
IGNORE = {OWNER, GROK, UPDATE_GROK, ENFORCER}
TEST_ACCOUNT_ROLE = "1572425132310401125"
FULL_ACCESS = "1572431172133453844"
ADMIN_VIEW = "1572705372140212324"
BAN_REASON = "Suspicious activity in test mode"
DELETE_MESSAGE_SECONDS = 0
STATE = f"{D}/test_guard_state.json"
LOG_CHANNEL = "1577838386172002369"  # Ghost HQ #🔨ban-kick-timeout-log
API = "https://discord.com/api/v10"
SPAM_WINDOW = 5
SPAM_COUNT = 7

# Audit-log action types that count as suspicious when a test-mode member does them.
# https://discord.com/developers/docs/resources/audit-log#audit-log-entry-object-audit-log-events
ACTION_LABELS = {
    1: "edited server settings",
    10: "created a channel",
    12: "deleted a channel",
    20: "kicked a member",
    22: "banned a member",
    28: "added a bot",
    30: "created a role",
    31: "edited a role (permissions or settings)",
    32: "deleted a role",
    40: "created an invite",
    50: "created a webhook",
    73: "mass-deleted messages",
    143: "set off spam AutoMod",
    144: "set off spam AutoMod",
}

# AutoMod entries: the spammer is target_id, not user_id (user_id is often a bot).
AUTOMOD_ACTIONS = {143, 144, 145}
# 24 = MEMBER_UPDATE (timeout if communication_disabled_until is set)
# 25 = MEMBER_ROLE_UPDATE (only when the target is someone else)

_recent_messages = {}  # uid -> list of timestamps


def _load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"seen": []}


def _save_state(st):
    seen = list(st.get("seen") or [])[-200:]
    st["seen"] = seen
    json.dump(st, open(STATE, "w"), indent=2)


def _bot_token(kind="mod"):
    bot_env.inherit_discord_tokens()
    if kind == "mod":
        return os.environ.get("DISCORD_MOD_BOT_TOKEN") or ""
    if kind == "sys":
        return os.environ.get("DISCORD_SYSTEM_BOT_TOKEN") or ""
    return os.environ.get("DISCORD_BOT_TOKEN") or ""


def _api(method, path, body=None, *, token=None, reason=None, timeout=15):
    tok = token or _bot_token("mod")
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": f"Bot {tok}",
        "User-Agent": "DiscordBot (ghost-enforcer, 1.0)",
        "Content-Type": "application/json",
    }
    if reason:
        headers["X-Audit-Log-Reason"] = reason
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:400]
        return e.code, raw


def describe(entry):
    """Return a short label if this audit-log entry is suspicious, else None."""
    if not entry:
        return None
    typ = int(entry.get("action_type") or 0)
    actor = str(entry.get("user_id") or "")
    target = str(entry.get("target_id") or "")
    if typ in ACTION_LABELS and typ not in AUTOMOD_ACTIONS:
        return ACTION_LABELS[typ]
    if typ in AUTOMOD_ACTIONS:
        return ACTION_LABELS.get(typ) or "set off spam AutoMod"
    if typ == 24:  # MEMBER_UPDATE — timeout only
        for ch in entry.get("changes") or []:
            if ch.get("key") == "communication_disabled_until" and ch.get("new_value"):
                return "timed out a member"
        return None
    if typ == 25:  # MEMBER_ROLE_UPDATE — assigning or removing roles on others
        if target and actor and target != actor:
            return "assigned or removed roles on another member"
        return None
    return None


def suspect_id(entry):
    """Who should be held responsible for this entry."""
    typ = int((entry or {}).get("action_type") or 0)
    if typ in AUTOMOD_ACTIONS:
        return str((entry or {}).get("target_id") or "")
    return str((entry or {}).get("user_id") or "")


def is_ignored(uid):
    return str(uid) in IGNORE


def in_test_mode(uid, roles=None, st=None):
    """True if this person is a test-mode member (Test Account role and/or unlocked / FA / admin view)."""
    uid = str(uid)
    if not uid or is_ignored(uid):
        return False
    roles = {str(r) for r in (roles or [])}
    if TEST_ACCOUNT_ROLE in roles or FULL_ACCESS in roles or ADMIN_VIEW in roles:
        return True
    try:
        import test_access as T
        st = st if st is not None else T.load()
        if uid in T.unlocked_users(st) or T.has_admin_view(st, uid):
            return True
        if uid in {str(u) for u in (st.get("granted") or [])}:
            return True
    except Exception:
        pass
    return False


def fetch_roles(uid):
    """Live role list. Prefer the main bot, fall back to Enforcer. Never raises."""
    for kind in ("main", "mod"):
        code, data = _api("GET", f"/guilds/{G}/members/{uid}", token=_bot_token(kind))
        if code == 200 and isinstance(data, dict):
            return [str(r) for r in (data.get("roles") or [])]
    return []


def unban_instructions(uid):
    return (
        f"To unban them: Discord → Server Settings → Bans → revoke the ban for <@{uid}>. "
        "They stay banned until you unban them. Grok Enforcer has no /unban command, "
        "so ask me if you want that done for you."
    )


def plan_for(uid, what, roles=None, st=None):
    """What we would do. Does not touch Discord."""
    uid = str(uid)
    out = {
        "uid": uid,
        "what": what,
        "ignored": False,
        "test_mode": False,
        "lock": False,
        "ban": False,
        "delete_message_seconds": DELETE_MESSAGE_SECONDS,
        "reason": BAN_REASON,
        "log": False,
        "dm": False,
        "protected_test_account": uid == TEST,
        "applied": False,
    }
    if not uid or is_ignored(uid):
        out["ignored"] = True
        return out
    if not in_test_mode(uid, roles=roles, st=st):
        return out
    out["test_mode"] = True
    out["lock"] = True
    out["log"] = True
    out["dm"] = True
    out["ban"] = uid != TEST  # original test account is never banned
    return out


def _lock(uid):
    try:
        import test_access as T
        import fcntl
        with open("/data/tmp/test_access.state.lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            st = T.load()
            T.lock_user(st, uid)
            T.save(st)
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "test_guard lock failed", type(e).__name__, flush=True)
        return False


def _ban(uid):
    """Permanent ban. delete_message_seconds 0 — never deletes their messages."""
    if str(uid) == TEST or is_ignored(uid):
        return False, "refused"
    code, data = _api(
        "PUT",
        f"/guilds/{G}/bans/{uid}",
        {"delete_message_seconds": DELETE_MESSAGE_SECONDS},
        token=_bot_token("mod"),
        reason=BAN_REASON,
    )
    ok = code in (200, 201, 204)
    if not ok:
        print(time.strftime("%H:%M:%S"), "test_guard ban failed", code, flush=True)
    return ok, code


def _silent_log(text):
    try:
        import admin_log
        admin_log.log_ban(text, admin_log.RED)
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "test_guard log failed", type(e).__name__, flush=True)
        return False


def _dm_owner(text):
    try:
        import system_alert
        system_alert.dm(text)
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "test_guard dm failed", type(e).__name__, flush=True)
        return False


def _username(uid):
    code, data = _api("GET", f"/users/{uid}", token=_bot_token("main") or _bot_token("mod"))
    if code == 200 and isinstance(data, dict):
        return data.get("username") or uid
    return uid


def apply_action(plan):
    """Lock, maybe ban, silent log, DM. Never deletes or reverts content."""
    uid, what = plan["uid"], plan["what"]
    if plan.get("ignored") or not plan.get("test_mode"):
        return plan
    if plan.get("lock"):
        _lock(uid)
    banned = False
    if plan.get("ban"):
        banned, _ = _ban(uid)
        plan["ban_applied"] = banned
    name = _username(uid)
    if plan.get("protected_test_account"):
        action = (
            f"The original test account was **not banned**. "
            f"It was locked (🧪 Full Access and 🧪 Admin View removed)."
        )
    elif banned:
        action = (
            f"Grok Enforcer **permanently banned** them (reason: {BAN_REASON}; "
            f"no messages were deleted)."
        )
    else:
        action = "Tried to ban them, but the ban call did not succeed. They were still locked."
    log_text = (
        f"🚨 **Test-mode suspicious activity** — <@{uid}> ({name}) {what}. {action}"
    )
    dm_text = (
        f"🚨 Test-mode suspicious activity\n\n"
        f"Who: <@{uid}> ({name} · `{uid}`)\n"
        f"What they did: {what}\n"
        f"{action}\n\n"
        + (unban_instructions(uid) if plan.get("ban") else "No ban was applied.")
    )
    if plan.get("log"):
        _silent_log(log_text)
    if plan.get("dm"):
        _dm_owner(dm_text)
    plan["applied"] = True
    print(time.strftime("%H:%M:%S"), "test_guard", uid, what, "ban" if plan.get("ban") else "lock-only", flush=True)
    return plan


def handle_audit_entry(entry, *, apply=True, roles=None, st=None):
    """Process one GUILD_AUDIT_LOG_ENTRY_CREATE payload. apply=False is a dry run (tests)."""
    what = describe(entry)
    if not what:
        return {"skipped": "not_suspicious", "applied": False}
    uid = suspect_id(entry)
    if not uid:
        return {"skipped": "no_actor", "applied": False}
    if is_ignored(uid):
        return {"skipped": "ignored", "uid": uid, "applied": False}

    aid = str((entry or {}).get("id") or "")
    if apply and aid:
        state = _load_state()
        if aid in (state.get("seen") or []):
            return {"skipped": "already_seen", "uid": uid, "applied": False}

    if roles is None and apply:
        roles = fetch_roles(uid)
    plan = plan_for(uid, what, roles=roles, st=st)
    plan["audit_id"] = aid
    if not plan["test_mode"]:
        plan["skipped"] = "not_test_mode"
        return plan
    if not apply:
        return plan
    plan = apply_action(plan)
    if aid:
        state = _load_state()
        seen = state.setdefault("seen", [])
        if aid not in seen:
            seen.append(aid)
        _save_state(state)
    return plan


def on_message_create(msg, *, apply=True, roles=None, st=None, now=None):
    """Rate-based spam watch. Never deletes the messages."""
    if not msg or str(msg.get("guild_id") or "") != G:
        return {"skipped": "not_guild", "applied": False}
    author = (msg.get("author") or {})
    uid = str(author.get("id") or "")
    if not uid or author.get("bot") or is_ignored(uid):
        return {"skipped": "ignored", "applied": False}
    t = now if now is not None else time.time()
    bucket = _recent_messages.setdefault(uid, [])
    bucket.append(t)
    cutoff = t - SPAM_WINDOW
    _recent_messages[uid] = [x for x in bucket if x >= cutoff]
    if len(_recent_messages[uid]) < SPAM_COUNT:
        return {"skipped": "below_threshold", "count": len(_recent_messages[uid]), "applied": False}
    member_roles = roles
    if member_roles is None:
        member_roles = (msg.get("member") or {}).get("roles")
        if member_roles is None and apply:
            member_roles = fetch_roles(uid)
    plan = plan_for(uid, f"spammed messages ({len(_recent_messages[uid])} in {SPAM_WINDOW}s)", roles=member_roles, st=st)
    if not plan["test_mode"]:
        plan["skipped"] = "not_test_mode"
        return plan
    # Reset the bucket so we don't re-trigger every extra message in the same burst.
    _recent_messages[uid] = []
    if not apply:
        return plan
    return apply_action(plan)


def on_gateway_event(t, d):
    """Entry point from mod_gateway. Never raises."""
    try:
        if t == "GUILD_AUDIT_LOG_ENTRY_CREATE":
            gid = str((d or {}).get("guild_id") or G)
            if gid != G:
                return
            handle_audit_entry(d, apply=True)
        elif t == "MESSAGE_CREATE":
            on_message_create(d, apply=True)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "test_guard event error", type(e).__name__, str(e)[:200], flush=True)
