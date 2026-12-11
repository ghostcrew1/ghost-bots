"""Ghost HQ join gate: unapproved humans are kicked on join.

Approved IDs (hq_approved.json) may stay in the server. Approval never grants
channel access — a role-less member still sees nothing. Bots are always allowed
so the Owner's bot invites don't break. Mark (the Owner) can never be kicked or
unapproved. Hosted by Grok (gateway.py + interactions.py). Never logs tokens.
"""
import fcntl, json, os, re, time

D = "/data/discord"
FILE = os.path.join(D, "hq_approved.json")
HQ = "1577836105427066923"
OWNER = "1516119617980989466"
TEST = "1572421845968224266"
# Always seed these, even if a live member fetch fails.
SEED = (OWNER, TEST)

DM_TEXT = (
    "Ghost HQ is private. You were removed because you don't have the Owner's "
    "approval to be there."
)
KICK_REASON = "Ghost HQ is private"

_ID = re.compile(r"^\d{15,22}$")
_MENTION = re.compile(r"^<@!?(\d{15,22})>$")

COMMANDS = [
    {
        "name": "hq-approve",
        "type": 1,
        "dm_permission": False,
        "default_member_permissions": "0",
        "description": "Owner only: pre-approve a person to join Ghost HQ (does not grant channel access)",
        "options": [
            {"type": 3, "name": "user", "description": "User ID or mention", "required": True},
        ],
    },
    {
        "name": "hq-unapprove",
        "type": 1,
        "dm_permission": False,
        "default_member_permissions": "0",
        "description": "Owner only: remove a person from the Ghost HQ approved list",
        "options": [
            {"type": 3, "name": "user", "description": "User ID or mention", "required": True},
        ],
    },
]
NAMES = {c["name"] for c in COMMANDS}


class _Lock:
    def __enter__(self):
        self.f = open(FILE + ".lock", "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def _empty():
    return {"version": 1, "approved": []}


def _save(d):
    ids = []
    seen = set()
    for uid in d.get("approved") or []:
        uid = str(uid)
        if _ID.match(uid) and uid not in seen:
            seen.add(uid)
            ids.append(uid)
    d = {"version": 1, "approved": ids}
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
        f.write("\n")
    os.replace(tmp, FILE)
    return d


def load():
    try:
        with open(FILE) as f:
            d = json.load(f)
        d.setdefault("version", 1)
        d.setdefault("approved", [])
        return d
    except FileNotFoundError:
        return _empty()


def approved_ids():
    return {str(u) for u in (load().get("approved") or [])}


def is_bot(member):
    u = (member or {}).get("user") or member or {}
    return bool(u.get("bot"))


def user_id(member):
    u = (member or {}).get("user") or member or {}
    return str(u.get("id") or "")


def is_allowed(member, approved=None):
    """True if this join should be kept. Never used to grant channel View."""
    uid = user_id(member)
    if not uid:
        return False
    if uid == OWNER:
        return True
    if is_bot(member):
        return True
    if approved is None:
        approved = approved_ids()
    return uid in approved


def parse_user(text):
    t = str(text or "").strip()
    if not t:
        return None, "Paste a user ID or mention, like 123… or <@123…>."
    m = _MENTION.match(t)
    if m:
        return m.group(1), None
    if _ID.match(t):
        return t, None
    return None, "Paste a user ID or mention, like 123… or <@123…>."


def approve(uid):
    uid = str(uid)
    with _Lock():
        d = load()
        if uid not in {str(x) for x in d["approved"]}:
            d["approved"].append(uid)
        _save(d)
    return uid


def unapprove(uid):
    """Remove uid from the list. Refuses to remove the Owner. Returns (ok, message)."""
    uid = str(uid)
    if uid == OWNER:
        return False, "The Owner is always allowed in Ghost HQ and can't be removed from the list."
    with _Lock():
        d = load()
        d["approved"] = [x for x in d["approved"] if str(x) != uid]
        _save(d)
    return True, uid


def seed(extra_ids=None):
    """Ensure Mark, the test account, and any extra IDs (current members) are on the list."""
    ids = list(SEED) + [str(x) for x in (extra_ids or []) if x]
    with _Lock():
        d = load()
        have = {str(x) for x in d["approved"]}
        for uid in ids:
            if _ID.match(str(uid)) and str(uid) not in have:
                d["approved"].append(str(uid))
                have.add(str(uid))
        _save(d)
        return list(d["approved"])


def seed_from_guild(api=None):
    """Merge every current Ghost HQ member into the approved list. Safe to call more than once."""
    api = api or _req
    extra = []
    try:
        after = "0"
        while True:
            page = api("GET", f"/guilds/{HQ}/members?limit=1000&after={after}")
            if not isinstance(page, list):
                break
            for m in page:
                uid = user_id(m)
                if uid:
                    extra.append(uid)
            if len(page) < 1000:
                break
            after = user_id(page[-1]) or after
            if not after or after == "0":
                break
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "hq_access seed fetch failed", type(e).__name__, flush=True)
    return seed(extra)


def _req(*a, **k):
    import dapi
    return dapi.req(*a, **k)


def _label(uid, member=None):
    uid = str(uid)
    try:
        import names
        label = names.who(uid)
        if label and label != f"<@{uid}>":
            return label
    except Exception:
        pass
    u = (member or {}).get("user") or {}
    name = u.get("global_name") or u.get("username")
    if name:
        return f"**{name}** (`{uid}`)"
    return f"<@{uid}>"


def _dm(uid, text, api):
    try:
        ch = api("POST", "/users/@me/channels", {"recipient_id": str(uid)})
        cid = (ch or {}).get("id")
        if not cid:
            return False
        api("POST", f"/channels/{cid}/messages", {
            "content": text,
            "allowed_mentions": {"parse": []},
        })
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "hq_access DM failed", type(e).__name__, flush=True)
        return False


def _kick(uid, api, reason=KICK_REASON):
    api("DELETE", f"/guilds/{HQ}/members/{uid}", reason=reason)
    return True


def _log(text, log=None, color=None):
    if log is not None:
        log(text)
        return
    try:
        import admin_log
        admin_log.activity_bg(text, color if color is not None else admin_log.ORANGE)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "hq_access log failed", type(e).__name__, flush=True)


def on_member_add(member, api=None, log=None):
    """Gateway GUILD_MEMBER_ADD for Ghost HQ. Kick unapproved humans; leave everyone else alone.

    Returns a result dict. Does not change channel permissions — approval is not access.
    """
    gid = str((member or {}).get("guild_id") or "")
    if gid and gid != HQ:
        return {"action": "ignored", "reason": "not_hq"}
    uid = user_id(member)
    if not uid:
        return {"action": "ignored", "reason": "no_id"}
    # Keep the seed current so existing members (and bots) stay allowed if they rejoin.
    try:
        seed([uid] if is_allowed(member, approved=set(SEED) | approved_ids() | {OWNER}) else [])
    except Exception:
        pass
    if is_allowed(member):
        return {"action": "allowed", "user": uid, "bot": is_bot(member)}
    api = api or _req
    _dm(uid, DM_TEXT, api)
    kicked = False
    err = None
    try:
        _kick(uid, api)
        kicked = True
    except Exception as e:
        err = type(e).__name__
        print(time.strftime("%H:%M:%S"), "hq_access kick failed", err, flush=True)
    label = _label(uid, member)
    _log(f"Kicked {label} from Ghost HQ — they joined without the Owner's approval.", log=log)
    return {"action": "kicked" if kicked else "kick_failed", "user": uid, "error": err, "granted_access": False}


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": [], "users": []}}
    d.update(kw)
    return d


def _in_hq(api, uid):
    try:
        m = api("GET", f"/guilds/{HQ}/members/{uid}")
        return isinstance(m, dict) and bool((m.get("user") or m).get("id"))
    except Exception:
        return False


def handle_command(inter, reply, uid, api=None, log=None):
    """Owner-only (password already checked by pwguard). Approve or unapprove a user ID."""
    api = api or _req
    data = inter.get("data") or {}
    name = data.get("name")
    opts = {o["name"]: o.get("value") for o in data.get("options") or []}
    target, err = parse_user(opts.get("user"))
    if err:
        return reply(inter, eph("⚠️ " + err))
    label = _label(target)
    if name == "hq-approve":
        approve(target)
        return reply(inter, eph(
            f"✅ Approved {label} to join Ghost HQ. This does **not** give them access to any "
            f"channels — they still need a role."
        ))
    if name == "hq-unapprove":
        ok, msg = unapprove(target)
        if not ok:
            return reply(inter, eph("⚠️ " + msg))
        # If they're in HQ right now and not a bot / the Owner, remove them the same way a join would.
        member = None
        try:
            member = api("GET", f"/guilds/{HQ}/members/{target}")
        except Exception:
            member = None
        if member and not is_allowed(member):
            # is_allowed is False after unapprove (unless bot or Owner)
            _dm(target, DM_TEXT, api)
            try:
                _kick(target, api)
                _log(f"Kicked {label} from Ghost HQ — the Owner removed their approval.", log=log)
                return reply(inter, eph(f"✅ Removed {label} from the approved list and kicked them from Ghost HQ."))
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "hq_access unapprove kick failed", type(e).__name__, flush=True)
                return reply(inter, eph(
                    f"✅ Removed {label} from the approved list, but I couldn't kick them ({type(e).__name__})."
                ))
        return reply(inter, eph(
            f"✅ Removed {label} from the approved list. They'll be kicked if they try to join Ghost HQ."
        ))
    return reply(inter, eph("⚠️ Unknown command."))
