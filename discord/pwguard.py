"""Owner-password guard for every slash command that is not for regular members.

The Owner (Mark, user id 1516119617980989466) and anyone who holds the 👑 Owner role
in the server where they run the command never enter a password: guard() lets those
commands through immediately, and check() never counts lockout against them.

Everyone else gets a pop-up (modal) asking for the 4-digit Owner password. A correct
password resumes the original command (pending invocations expire after 5 minutes).
A missing or wrong password is denied and counts toward progressive lockout
(shared by Grok, Grok Enforcer and Apply grok through one locked JSON file).

The password is checked against the Owner's saved fixed password (stored only as a
salted hash, compared in constant time) and is never logged, echoed, or written to the
pending store.
"""
import copy
import time
import uuid

PW_NAME = "password"
PW_MODAL_PREFIX = "pwg:"
PENDING_TTL = 300  # 5 minutes
PENDING_FILE = "/data/discord/pw_pending.json"
OWNER_ID = "1516119617980989466"

# Grok commands for regular members (no password).
EXEMPT_GROK = {"avatar", "banner", "coinflip", "count", "faq", "level", "rank", "roll", "server", "tictactoe", "trivia", "userinfo"}
# Grok Enforcer commands (all admin/owner only).
MOD_NAMES = {"ban", "kick", "timeout", "untimeout", "warn", "warnings", "clearwarnings", "purge", "slowmode",
             "lock", "unlock", "massmove"}


def owner_id():
    try:
        from dapi import OWNER
        return str(OWNER)
    except Exception:
        return OWNER_ID


def is_owner_user(uid, inter=None):
    """True for Mark, or for anyone holding 👑 Owner in the guild where they ran the command."""
    if str(uid or "") == owner_id():
        return True
    if not inter:
        return False
    try:
        import ghost_hq
        return ghost_hq.has_owner_role(inter)
    except Exception:
        return False


def pw_option():
    """Deprecated: password is no longer a slash-command option. Kept so old callers don't break."""
    return {"type": 3, "name": PW_NAME, "description": "Owner password (not needed for the Owner)", "required": False}


def add_password(cmd):
    """Strip any leftover `password` option (commands use a pop-up instead). Idempotent."""
    return strip_password(cmd)


def strip_password(cmd):
    """Remove `password` from a command definition (and from each subcommand). Idempotent."""
    opts = cmd.get("options") or []
    if opts and all(o.get("type") in (1, 2) for o in opts):
        for o in opts:
            if o.get("type") == 2:
                strip_password(o)
            else:
                _strip_list(o)
    else:
        _strip_list(cmd)
    return cmd


def _strip_list(node):
    opts = [o for o in (node.get("options") or []) if not (o.get("name") == PW_NAME and o.get("type") == 3)]
    if opts:
        node["options"] = opts
    elif "options" in node:
        node.pop("options", None)


def apply(commands, skip=()):
    for c in commands:
        if c["name"] not in skip:
            strip_password(c)
    return commands


LOCKFILE = "/data/discord/cmd_lockout.json"
_now = time.time


def _fmt(sec):
    sec = int(max(1, round(sec)))
    m, r = divmod(sec, 60)
    return f"{m} min {r} s" if m and r else (f"{m} min" if m else f"{r} s")


def _hash_ok(pw):
    import json, test_password as P
    pw = str(pw or "").strip()
    if not pw:
        return False  # empty password never passes
    try:  # fail CLOSED when no saved password hash exists
        d = json.load(open(P.HASH))
        if not (d.get("hash") and d.get("salt")):
            return False
    except Exception:
        return False
    return bool(P._fixed_password_ok(pw))


def _lock_state():
    """Read the lockout file under the exclusive lock the caller already holds."""
    import json
    try:
        st = json.load(open(LOCKFILE))
        if not isinstance(st, dict):
            st = {}
    except Exception:
        st = {}
    return st


def locked_message(uid, inter=None):
    """If this user is currently locked out, return the refusal text. Does not count a try."""
    uid = str(uid)
    if is_owner_user(uid, inter):
        return None
    import fcntl
    with open(LOCKFILE + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        rec = (_lock_state().get(uid) or {})
        now = _now()
        until = rec.get("locked_until", 0)
        if now < until:
            return f"🔒 Too many wrong passwords. Try again in {_fmt(until - now)}."
    return None


def check(uid, pw, inter=None):
    """Progressive lockout + password check, shared by Grok and the Enforcer through one locked JSON file.
    Returns (ok, refusal_message_or_None). The password is never logged or stored.
    Mark and 👑 Owner role holders always pass, ignore any given value, and are never lockout-counted."""
    uid = str(uid)
    if is_owner_user(uid, inter):
        return True, None
    import fcntl, json, os
    with open(LOCKFILE + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = _lock_state()
        rec = st.get(uid) or {"fails": 0, "lockout_level": 0, "locked_until": 0}
        now = _now()
        if now < rec.get("locked_until", 0):
            return False, f"🔒 Too many wrong passwords. Try again in {_fmt(rec['locked_until'] - now)}."
        ok = _hash_ok(pw)
        if ok:
            st.pop(uid, None)  # fails=0, lockout_level=0, locked_until=0
            msg = None
        else:
            if rec.get("lockout_level", 0) == 0:
                rec["fails"] = rec.get("fails", 0) + 1
                if rec["fails"] > 5:
                    rec.update(fails=0, lockout_level=1, locked_until=now + 600)
                    msg = "🔑 Wrong password. 🔒 Locked out for 10 min."
                else:
                    msg = f"🔑 Wrong password. {6 - rec['fails']} tries left before a 10 min lockout."
            else:
                rec["lockout_level"] += 1
                mins = rec["lockout_level"] * 10
                rec["locked_until"] = now + mins * 60
                msg = f"🔑 Wrong password. 🔒 Locked out for {mins} min."
            st[uid] = rec
        tmp = LOCKFILE + ".tmp"
        json.dump(st, open(tmp, "w")); os.chmod(tmp, 0o600); os.replace(tmp, LOCKFILE)
        return ok, msg


def _find_pw(options):
    for o in options or []:
        if o.get("name") == PW_NAME and o.get("type") == 3:
            return o.get("value")
        if o.get("type") in (1, 2):
            v = _find_pw(o.get("options"))
            if v is not None:
                return v
    return None


def _strip(options):
    out = []
    for o in options or []:
        if o.get("name") == PW_NAME and o.get("type") == 3:
            continue
        if o.get("type") in (1, 2):
            o = dict(o, options=_strip(o.get("options")))
        out.append(o)
    return out


def needs_password(name):
    import dapi
    try:
        import extras
        mod_app = getattr(extras, "MOD_APP", None) or "1572676660745084958"
    except Exception:
        mod_app = "1572676660745084958"
    if str(dapi.APP) == mod_app:
        return name in MOD_NAMES
    return name not in EXEMPT_GROK


def _clicker_id(inter):
    m = inter.get("member") or {}
    return str((m.get("user") or inter.get("user") or {}).get("id") or "unknown")


def will_open_modal(inter):
    """True when guard() would answer this slash command with a password pop-up (so the watchdog must not defer)."""
    if inter.get("_pw_ok") or inter.get("type") != 2:
        return False
    name = (inter.get("data") or {}).get("name")
    if not name or not needs_password(name):
        return False
    return not is_owner_user(_clicker_id(inter), inter)


def is_modal(inter):
    cid = str(((inter.get("data") or {}).get("custom_id") or ""))
    return inter.get("type") == 5 and cid.startswith(PW_MODAL_PREFIX)


def _pending_lock():
    return open(PENDING_FILE + ".lock", "w")


def _load_pending(now=None):
    import json
    now = _now() if now is None else now
    try:
        st = json.load(open(PENDING_FILE))
        if not isinstance(st, dict):
            st = {}
    except Exception:
        st = {}
    changed = False
    for k in list(st):
        rec = st.get(k) or {}
        if now >= rec.get("exp", 0):
            st.pop(k, None)
            changed = True
    return st, changed


def _save_pending(st):
    import json, os
    tmp = PENDING_FILE + ".tmp"
    json.dump(st, open(tmp, "w"))
    os.chmod(tmp, 0o600)
    os.replace(tmp, PENDING_FILE)


def _snapshot(inter):
    """Command context needed to resume after the pop-up. Never stores the password or a bot token."""
    keep = ("data", "guild_id", "channel_id", "member", "user", "app_permissions",
            "guild_locale", "locale", "entitlements", "authorizing_integration_owners",
            "context", "attachment_size_limit", "_origin_guild", "_from_hq", "channel")
    snap = {}
    for k in keep:
        if k in inter:
            snap[k] = copy.deepcopy(inter[k])
    data = dict(snap.get("data") or {})
    data["options"] = _strip(data.get("options"))
    snap["data"] = data
    snap["name"] = data.get("name")
    return snap


def _stash(inter, name):
    import fcntl
    pid = uuid.uuid4().hex[:16]
    uid = _clicker_id(inter)
    rec = {"exp": _now() + PENDING_TTL, "uid": uid, "name": str(name), "snapshot": _snapshot(inter)}
    with _pending_lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st, _ = _load_pending()
        st[pid] = rec
        _save_pending(st)
    return PW_MODAL_PREFIX + pid


def _pop_pending(pid, uid):
    import fcntl
    with _pending_lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st, _ = _load_pending()
        rec = st.get(pid)
        if not rec:
            return None, "expired"
        if _now() >= rec.get("exp", 0):
            st.pop(pid, None)
            _save_pending(st)
            return None, "expired"
        if str(rec.get("uid")) != str(uid):
            return None, "who"
        st.pop(pid, None)
        _save_pending(st)
        return rec, None


def password_modal(custom_id, title="🔑 Owner password"):
    field = {"type": 4, "custom_id": "pw", "label": "Owner password", "style": 1,
             "required": True, "min_length": 1, "max_length": 12,
             "placeholder": "Your 4-digit Owner password"}
    return {"custom_id": custom_id, "title": title[:45],
            "components": [{"type": 1, "components": [field]}]}


def modal_password(inter):
    """Read the password field from a pop-up submit. Never logs the value."""
    def walk(node):
        # Action Row submits nest inputs in "components"; Label (type 18) submits nest them in "component".
        if isinstance(node, list):
            for x in node:
                got = walk(x)
                if got is not None:
                    return got
            return None
        if isinstance(node, dict):
            if node.get("custom_id") in ("pw", PW_NAME) and "value" in node:
                return node.get("value") or ""
            for k in ("components", "component"):
                if node.get(k) is not None:
                    got = walk(node[k])
                    if got is not None:
                        return got
        return None
    return walk((inter.get("data") or {}).get("components") or []) or ""


def pw_rows(inter, *rows):
    """Prepend the password field for everyone except Mark. Empty means 'no pop-up, just do it'."""
    if is_owner_user(_clicker_id(inter), inter):
        return list(rows)
    pw = {"type": 4, "custom_id": "pw", "label": "Owner password", "style": 1,
          "required": True, "min_length": 1, "max_length": 12,
          "placeholder": "Your 4-digit Owner password"}
    return [{"type": 1, "components": [pw]}] + list(rows)


def guard(inter, reply, name):
    """True = go ahead (Owner, already verified, or a command that needs no password).
    False = refused, or a password pop-up was opened, and already replied."""
    if inter.get("_pw_ok") or not needs_password(name):
        return True
    uid = _clicker_id(inter)
    if is_owner_user(uid, inter):
        if inter.get("data"):
            inter["data"]["options"] = _strip((inter.get("data") or {}).get("options"))
        inter["_pw_ok"] = True
        return True
    # Already locked out? Tell them now instead of opening a pop-up they'll fail.
    msg = locked_message(uid, inter)
    if msg:
        print(time.strftime("%H:%M:%S"), "password refused for /" + str(name), flush=True)
        reply(inter, {"content": msg, "flags": 64, "allowed_mentions": {"parse": []}})
        return False
    cid = _stash(inter, name)
    reply(inter, password_modal(cid), typ=9)
    return False


def finish(inter, reply):
    """Handle a password pop-up submit. True = inter rewritten as the original command with _pw_ok; call handle() again.
    False = already replied with a refusal (wrong/expired/unknown)."""
    if not is_modal(inter):
        return False
    uid = _clicker_id(inter)
    cid = str((inter.get("data") or {}).get("custom_id") or "")
    pid = cid[len(PW_MODAL_PREFIX):]
    rec, why = _pop_pending(pid, uid)
    if why == "who":
        reply(inter, {"content": "🔑 That password prompt isn't yours. Run the command again.",
                      "flags": 64, "allowed_mentions": {"parse": []}})
        return False
    if not rec:
        reply(inter, {"content": "🔑 That password prompt expired. Run the command again.",
                      "flags": 64, "allowed_mentions": {"parse": []}})
        return False
    pw = modal_password(inter)
    ok, msg = check(uid, pw)
    pw = None
    if not ok:
        print(time.strftime("%H:%M:%S"), "password refused for /" + str(rec.get("name") or ""), flush=True)
        reply(inter, {"content": msg, "flags": 64, "allowed_mentions": {"parse": []}})
        return False
    snap = rec.get("snapshot") or {}
    for k, v in snap.items():
        if k != "name":
            inter[k] = v
    inter["type"] = 2
    inter["_pw_ok"] = True
    return True


def resume(inter, reply, handler):
    """If this is a password pop-up submit, verify and re-enter handler(). Returns True if it was ours."""
    if not is_modal(inter):
        return False
    if finish(inter, reply):
        handler(inter, reply)
    return True
