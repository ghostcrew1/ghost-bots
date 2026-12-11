"""Extra slash commands for the Grok bot (replaces the Assistance bot's commands).
interactions.py routes commands / buttons / autocomplete here; gateway.py calls the on_* hooks.
Fun, giveaways, info, moderation, polls, server tools (say/embeds/sticky/FAQ/farewell/boost/join roles) and XP."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import datetime, json, os, random, re, subprocess, threading, time, unicodedata, urllib.parse, uuid
import dapi, levels, role_invites
from dapi import APP, G, OWNER, req

D = "/data/discord"


def _owner_ok(uid, inter=None):
    """Owner, a fixed-password #🧪test-control unlock, or test.ghost.community in Ghost HQ only."""
    try:
        import ghost_hq
        return ghost_hq.owner_ok(uid, inter)
    except Exception:
        return str(uid) == OWNER

BOT_ID = APP
ADMIN_CHAT = "1577838392714993757"  # Ghost HQ #admin-chat
TEST = "1572421845968224266"          # test account: never bannable/kickable, never staff
MOD_ROLE = "1572407906169782353"        # 🛡️ Moderator
# Grok, Update Grok, Grok Enforcer — never ban/kick/timeout/warn these
BOTS = {"1572385649699328010", "1572668063776776193", "1572676660745084958"}
ADMIN_PERM = "0"  # hidden from everyone except the Server Owner
PUBLIC_SLASH_COMMANDS = {"avatar", "banner", "coinflip", "rank", "roll", "server", "userinfo"}
FOOT = {"text": "Grok • Ghost Squad 👻"}
PURPLE = 0x9B59B6
NOPING = {"parse": []}
# roles join-roles may never hand out (Grok, Assistance, Test Account, Full Access, Admin, Moderator, Helper)
BLOCKED_ROLES = {"1572387840774381639", "1465053759557210279", "1572425132310401125", "1572431172133453844",
                 "1477990595736899634", "1572407906169782353", "1572407907427815599", "1572705372140212324",
                 "1577842508099100813"}  # 👑 Owner (never a join-role)
DANGEROUS = (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5) | (1 << 7) | (1 << 13) | (1 << 22) | (1 << 23) \
    | (1 << 24) | (1 << 27) | (1 << 28) | (1 << 29) | (1 << 30) | (1 << 33) | (1 << 40)
_lock = threading.RLock()


# ---------- small helpers ----------
def load(name, default):
    try: return json.load(open(f"{D}/{name}"))
    except Exception: return default


def save(name, data):
    p = f"{D}/{name}"; tmp = p + ".tmp"
    json.dump(data, open(tmp, "w"), indent=2); os.replace(tmp, p)


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": NOPING}; d.update(kw); return d


def pub(**kw):
    d = {"allowed_mentions": NOPING}; d.update(kw); return d


def emb(title=None, desc=None, color=PURPLE, **kw):
    e = {"color": color, "footer": FOOT}
    if title: e["title"] = title
    if desc: e["description"] = desc
    e.update(kw); return e


def is_admin(uid, member):
    try: return uid == OWNER or int((member or {}).get("permissions") or 0) & 8 == 8
    except Exception: return False


def followup(inter, data):
    return req("POST", f"/webhooks/{APP}/{inter['token']}", data)


def defer(inter, reply, ephemeral=True):
    reply(inter, {"flags": 64} if ephemeral else {}, typ=5)


def bg(fn):
    threading.Thread(target=fn, daemon=True).start()


def snow_ts(sid):
    return int(((int(sid) >> 22) + 1420070400000) / 1000)


def parse_duration(s):
    s = (s or "").strip().lower().replace(" ", "")
    if s.isdigit(): return int(s) * 60  # bare number = minutes
    parts = re.findall(r"(\d+)(w|d|h|m|s)", s)
    if not parts or "".join(a + b for a, b in parts) != s: return None
    mult = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(a) * mult[b] for a, b in parts)


def fmt_dur(sec):
    out = []
    for n, u in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
        if sec >= n: out.append(f"{sec // n}{u}"); sec %= n
    return " ".join(out) or "0s"


def opts_of(data):
    """Returns (subcommand or None, {name: value})."""
    o = data.get("options") or []
    if o and o[0].get("type") in (1, 2):
        sub = o[0]["name"]; inner = o[0].get("options") or []
        return sub, {x["name"]: x.get("value") for x in inner}
    return None, {x["name"]: x.get("value") for x in o}


def resolved_user(data, uid):
    r = data.get("resolved") or {}
    u = (r.get("users") or {}).get(str(uid)) or {"id": str(uid)}
    m = (r.get("members") or {}).get(str(uid))
    return u, (dict(m, user=u) if m is not None else None)


def avatar_url(u, member=None, size=512):
    if member and member.get("avatar"):
        return f"https://cdn.discordapp.com/guilds/{G}/users/{u['id']}/avatars/{member['avatar']}.png?size={size}"
    if u.get("avatar"):
        ext = "gif" if u["avatar"].startswith("a_") else "png"
        return f"https://cdn.discordapp.com/avatars/{u['id']}/{u['avatar']}.{ext}?size={size}"
    idx = (int(u["id"]) >> 22) % 6
    return f"https://cdn.discordapp.com/embed/avatars/{idx}.png"


def uname(u):
    return u.get("global_name") or u.get("username") or str(u.get("id"))


def protected(target, action="do that to"):
    """Message if target may not be acted on, else None."""
    t = str(target)
    if t == OWNER: return f"🛡️ You can't {action} the server Owner."
    if t == BOT_ID: return f"🛡️ I can't {action} myself."
    if t in BOTS: return f"🛡️ I can't {action} a bot."
    if t == TEST: return f"🛡️ The test account is protected, so I can't {action} it."
    return None


def audit(reason):
    return urllib.parse.quote((reason or "")[:400], safe=" ") if reason else None


def post(channel, body):
    body.setdefault("allowed_mentions", NOPING)
    return req("POST", f"/channels/{channel}/messages", body)


def fill(template, u, count=None):
    return (template.replace("{user}", f"<@{u.get('id')}>").replace("{username}", uname(u))
            .replace("{server}", "Ghost Squad 👻").replace("{count}", str(count if count is not None else "")))


def member_count():
    try: return req("GET", f"/guilds/{G}?with_counts=true").get("approximate_member_count")
    except Exception: return None


# ---------- command definitions (ABC order) ----------
def _o(t, name, desc, req_=False, **kw):
    d = {"type": t, "name": name, "description": desc, "required": req_}; d.update(kw); return d

STR, INT, BOOL, USER, CHAN, ROLE = 3, 4, 5, 6, 7, 8
TEXT_CH = [0, 5]
VOICE_CH = [2, 13]
ADM = {"default_member_permissions": ADMIN_PERM, "dm_permission": False}


def _admin(name, desc, options=None):
    d = {"name": name, "type": 1, "description": desc}; d.update(ADM)
    if options: d["options"] = options
    return d


def _public(name, desc, options=None):
    d = {"name": name, "type": 1, "description": desc, "dm_permission": False}
    if name not in PUBLIC_SLASH_COMMANDS:
        d["default_member_permissions"] = ADMIN_PERM
    if options: d["options"] = options
    return d

CH_OPT = lambda req_=False, d="Channel (default: this one)": _o(CHAN, "channel", d, req_, channel_types=TEXT_CH)
SUB = lambda name, desc, options=None: dict({"type": 1, "name": name, "description": desc}, **({"options": options} if options else {}))
GW_OPT = _o(STR, "giveaway", "Which giveaway", True, autocomplete=True)

# Per-role /add-<slug> commands for every assignable role (non-@everyone,
# non-managed, strictly below Grok). /add-moderator keeps its original
# definition and handler; the rest share cmd_add's safety checks.
# (command name, role id, display name) — ABC by command name.
ADD_ROLE_ROLES = [
    ("add-admin", "1477990595736899634", "👑 Admin"),
    ("add-admin-view", "1572705372140212324", "🧪 Admin View"),
    ("add-early-access", "1572636061778051082", "🎬 Early Access"),
    ("add-full-access", "1572431172133453844", "🧪 Full Access"),
    ("add-gamer", "1572406492890406932", "🎮 Gamer"),
    ("add-ghost", "1572406494962516070", "👻 Ghost"),
    ("add-helper", "1572407907427815599", "⭐ Helper"),
    ("add-moderator", "1572407906169782353", "🛡️ Moderator"),
    ("add-owner", "1577842508099100813", "👑 Owner"),
    ("add-recruiter", "1572411621983391764", "🤝 Recruiter"),
    ("add-stream-pings", "1572406494010286150", "🔴 Stream Pings"),
    ("add-test-account", "1572425132310401125", "🧪 Test Account"),
    ("add-youtube-fam", "1572673992370683999", "▶️ YouTube Fam"),
    ("add-youtube-pings", "1572397209700401267", "🔔 YouTube Pings"),
]
ADD_ROLE_COMMANDS = {name: rid for name, rid, _disp in ADD_ROLE_ROLES}
ADD_ROLE_DISPLAY = {name: disp for name, _rid, disp in ADD_ROLE_ROLES}

# Per-role /invite-<slug> commands for every assignable role except 🤝 Recruiter
# (which stays on /generate-recruiter). Owner-only, password-guarded, ephemeral,
# one permanent never-expiring link per role.
INVITE_ROLE_ROLES = list(role_invites.INVITE_ROLES)
INVITE_ROLE_COMMANDS = dict(role_invites.INVITE_COMMANDS)
INVITE_ROLE_DISPLAY = dict(role_invites.INVITE_DISPLAY)


def _invite_role_command_defs():
    defs = []
    for name, _rid, display in INVITE_ROLE_ROLES:
        defs.append(_admin(name, f"Get the permanent invite link for {display}"))
    return defs



def add_command_name(role_name, used=None):
    """Discord-valid /add-<slug> name: ascii [a-z0-9-], collapsed, max 32, unique."""
    used = set(used or [])
    s = unicodedata.normalize("NFKD", role_name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    base = f"add-{s}" if s else "add-role"
    if len(base) > 32:
        base = base[:32].rstrip("-")
    name = base
    n = 2
    while name in used:
        suffix = f"-{n}"
        name = (base[: 32 - len(suffix)].rstrip("-") + suffix)
        n += 1
    return name


def _add_role_command_defs():
    defs = []
    for name, _rid, display in ADD_ROLE_ROLES:
        if name == "add-moderator":
            defs.append(_admin("add-moderator", "Give a member the 🛡️ Moderator role",
                               [_o(USER, "member", "Member to make a Moderator", True)]))
        else:
            defs.append(_admin(name, f"Give a member the {display} role",
                               [_o(USER, "member", f"Member to give the {display} role to", True)]))
    return defs


COMMANDS = [
    _admin("add", "Give a member any role",
           [_o(USER, "member", "Member to give the role to", True),
            _o(ROLE, "role", "Role to give", True)]),
    *_add_role_command_defs(),
    _public("analytics", "Server stats: members, messages and top chatters"),
    _public("avatar", "Show someone's avatar", [_o(USER, "user", "Whose avatar (default: you)")]),
    _admin("ban", "Admin: ban a member", [_o(USER, "user", "Who to ban", True), _o(STR, "reason", "Reason"),
                                          _o(INT, "delete_days", "Delete their messages from the last N days (0-7)", min_value=0, max_value=7)]),
    _public("banner", "Show someone's profile banner", [_o(USER, "user", "Whose banner (default: you)")]),
    _admin("boost-disable", "Admin: turn boost alerts off"),
    _admin("boost-enable", "Admin: turn boost alerts on"),
    _admin("boost-preview", "Admin: preview the boost alert (only you see it)"),
    _admin("boost-setup", "Admin: set the boost alert channel and message", [CH_OPT(True, "Where boost alerts go"),
           _o(STR, "message", "Message. {user} {username} {server} work (optional)")]),
    _admin("clearwarnings", "Admin: clear all warnings for a member", [_o(USER, "user", "Whose warnings", True)]),
    _public("coinflip", "Flip a coin"),
    _public("count", "Show the current count in the counting game"),
    _admin("counting-disable", "Admin: pause the counting game"),
    _admin("counting-enable", "Admin: turn the counting game on"),
    _public("counting-help", "How the counting game works, and the current count"),
    _admin("counting-reset", "Admin: reset the count to 0"),
    _admin("counting-setup", "Admin: choose the counting channel", [CH_OPT(True, "Counting channel")]),
    # /edit-message now lives in edit_message_cmd.py (Owner-only pop-up editor, HQ only); the old admin version was retired Dec 10, 2026.
    _public("faq", "Look up an answer from the server FAQ", [_o(STR, "question", "Pick a question", True, autocomplete=True)]),
    _admin("faq-add", "Admin: add or update an FAQ entry", [_o(STR, "question", "Question", True, max_length=100),
           _o(STR, "answer", "Answer", True, max_length=1800)]),
    _admin("faq-list", "Admin: list the FAQ entries"),
    _admin("faq-remove", "Admin: remove an FAQ entry", [_o(STR, "question", "Which question", True, autocomplete=True)]),
    _admin("farewell-disable", "Admin: turn goodbye messages off"),
    _admin("farewell-enable", "Admin: turn goodbye messages on"),
    _admin("farewell-preview", "Admin: preview the goodbye message (only you see it)"),
    _admin("farewell-setup", "Admin: set the goodbye channel and message", [CH_OPT(True, "Where goodbyes go"),
           _o(STR, "message", "Message. {user} {username} {server} {count} work (optional)")]),
    _admin("generate-recruiter", "Generate a fresh 14-day personal recruiter invite link",
           [_o(USER, "member", "Member to generate and DM the link to (leave blank for yourself)")]),
    dict({"name": "giveaway", "type": 1, "description": "Admin: run giveaways", "options": [
        SUB("cancel", "Cancel a giveaway without picking winners", [GW_OPT]),
        SUB("end", "End a giveaway now and pick winners", [GW_OPT]),
        SUB("list", "List giveaways, or see one giveaway's entrants", [_o(STR, "giveaway", "Show entrants for this one", autocomplete=True)]),
        SUB("reroll", "Pick new winner(s) for an ended giveaway", [GW_OPT, _o(INT, "winners", "How many (default 1)", min_value=1, max_value=20)]),
        SUB("start", "Start a giveaway", [_o(STR, "prize", "Prize", True, max_length=200),
            _o(STR, "duration", "How long, e.g. 30m, 2h, 1d", True),
            _o(INT, "winners", "Number of winners (default 1)", min_value=1, max_value=20), CH_OPT()]),
    ]}, **ADM),
    *_invite_role_command_defs(),
    _admin("join-roles-add", "Admin: give a role to everyone who joins", [_o(ROLE, "role", "Role", True)]),
    _admin("join-roles-disable", "Admin: stop giving join roles"),
    _admin("join-roles-enable", "Admin: start giving join roles"),
    _admin("join-roles-list", "Admin: list join roles"),
    _admin("join-roles-remove", "Admin: stop giving a role on join", [_o(ROLE, "role", "Role", True)]),
    _admin("kick", "Admin: kick a member", [_o(USER, "user", "Who to kick", True), _o(STR, "reason", "Reason")]),
    _admin("lock", "Admin: stop @everyone from sending messages in a channel", [CH_OPT(), _o(STR, "reason", "Reason")]),
    _admin("massmove", "Admin: move everyone from one voice channel to another", [
        _o(CHAN, "from", "Move everyone out of", True, channel_types=VOICE_CH), _o(CHAN, "to", "Into", True, channel_types=VOICE_CH)]),
    dict({"name": "poll", "type": 1, "description": "Admin: polls with buttons", "options": [
        SUB("create", "Post a poll (2-5 options)", [_o(STR, "question", "Question", True, max_length=250),
            _o(STR, "option1", "Option 1", True, max_length=75), _o(STR, "option2", "Option 2", True, max_length=75),
            _o(STR, "option3", "Option 3", max_length=75), _o(STR, "option4", "Option 4", max_length=75),
            _o(STR, "option5", "Option 5", max_length=75), CH_OPT()]),
        SUB("end", "Close a poll and show the results", [_o(STR, "poll", "Which poll", True, autocomplete=True)]),
    ]}, **ADM),
    _admin("post-embed", "Admin: post an embed", [_o(STR, "title", "Title", True, max_length=256),
           _o(STR, "description", "Text (use \\n for new lines)", True, max_length=4000),
           _o(STR, "color", "Hex color like #9b59b6, or purple/red/green/blue/gold"), CH_OPT()]),
    _admin("purge", "Admin: delete recent messages in this channel", [_o(INT, "amount", "How many (1-100)", True, min_value=1, max_value=100),
           _o(USER, "user", "Only messages from this person")]),
    _public("roll", "Roll a die", [_o(INT, "sides", "Number of sides (default 6)", min_value=2, max_value=1000)]),
    _admin("say", "Admin: make the bot say something", [_o(STR, "message", "What to say (use \\n for new lines)", True, max_length=2000), CH_OPT()]),
    _public("server", "Info about Ghost Squad 👻"),
    _admin("slowmode", "Admin: set slowmode for a channel", [_o(INT, "seconds", "Seconds between messages (0 = off, max 21600)", True,
           min_value=0, max_value=21600), CH_OPT()]),
    _admin("sticky-disable", "Admin: turn off a channel's sticky message", [CH_OPT()]),
    _admin("sticky-enable", "Admin: turn a channel's sticky message back on", [CH_OPT()]),
    _admin("sticky-preview", "Admin: preview a channel's sticky message (only you see it)", [CH_OPT()]),
    _admin("sticky-setup", "Admin: set a message that stays at the bottom of a channel", [CH_OPT(True, "Channel"),
           _o(STR, "text", "Sticky text (use \\n for new lines)", True, max_length=2000)]),
    _admin("timeout", "Admin: time out a member", [_o(USER, "user", "Who", True), _o(STR, "duration", "e.g. 10m, 1h, 1d (max 28d)", True),
           _o(STR, "reason", "Reason")]),
    _admin("unlock", "Admin: let @everyone send messages in a channel again", [CH_OPT()]),
    _admin("untimeout", "Admin: remove a member's timeout", [_o(USER, "user", "Who", True)]),
    _public("userinfo", "Info about a member", [_o(USER, "user", "Who (default: you)")]),
    _admin("warn", "Admin: warn a member (they get a DM)", [_o(USER, "user", "Who", True), _o(STR, "reason", "Reason", True, max_length=500)]),
    _admin("warnings", "Admin: see a member's warnings", [_o(USER, "user", "Who", True)]),
    dict({"name": "xp", "type": 1, "description": "Owner only: change message counts / levels", "options": [
        SUB("remove", "Take messages away from someone", [_o(USER, "user", "Who", True), _o(INT, "amount", "How many", True, min_value=1)]),
        SUB("reset-all", "Reset everyone's messages and levels to zero (asks to confirm)"),
        SUB("set", "Set someone's message count", [_o(USER, "user", "Who", True), _o(INT, "amount", "New message count", True, min_value=0)]),
        SUB("set-level", "Set someone's level", [_o(USER, "user", "Who", True), _o(INT, "level", "Level", True, min_value=0, max_value=200)]),
    ]}, **ADM),
]
import pwguard
pwguard.apply(COMMANDS, skip=pwguard.EXEMPT_GROK - {"unlock"})  # Enforcer's /unlock (channel) gets one too
NAMES = {c["name"] for c in COMMANDS}


ENFORCER_APP = "1572676660745084958"


def register(names=None):
    """HQ-ONLY: every admin/owner/staff command is registered in Ghost HQ only (never in Ghost Squad 👻).
    Ghost Squad only ever gets the member commands (hq_pick.MEMBER_COMMANDS). In HQ the user / channel / role
    pickers become string options with autocomplete over Ghost Squad (hq_pick.hq_schema).
    Grok Enforcer (dapi.APP == ENFORCER_APP) registers only the MOD commands; Grok registers the rest."""
    import hq_pick
    is_enf = str(APP) == ENFORCER_APP
    out = []
    for c in COMMANDS:
        if names and c["name"] not in names: continue
        if c["name"] in hq_pick.MEMBER_COMMANDS:
            if is_enf: continue
            r = req("POST", f"/applications/{APP}/guilds/{G}/commands", c, max_wait=30)
            out.append((r["name"], r["id"])); time.sleep(0.6)
            if c["name"] in hq_pick.MEMBER_ALSO_IN_HQ:  # keep a copy in Ghost HQ
                r = req("POST", f"/applications/{APP}/guilds/{dapi.ADMIN_GUILD}/commands", hq_pick.hq_schema(c), max_wait=30)
                out.append((r["name"], r["id"])); time.sleep(0.6)
            continue
        else:
            if (c["name"] in MOD) != is_enf: continue
            r = req("POST", f"/applications/{APP}/guilds/{dapi.ADMIN_GUILD}/commands", hq_pick.hq_schema(c), max_wait=30)
        out.append((r["name"], r["id"])); time.sleep(0.6)
    return out


# ---------- fun ----------
def cmd_coinflip(ctx):
    side = random.choice(["Heads", "Tails"])
    return ctx.reply(pub(embeds=[emb(f"🪙 {side}!", f"<@{ctx.uid}> flipped a coin.")]))


def cmd_roll(ctx):
    n = int(ctx.o.get("sides") or 6)
    return ctx.reply(pub(embeds=[emb(f"🎲 {random.randint(1, n)}", f"<@{ctx.uid}> rolled a d{n}.")]))


# ---------- counting ----------
CNT = "counting.json"


def _cnt():
    return load(CNT, {"channel": None, "enabled": False, "count": 0, "last_user": None, "best": 0})


def counting_text(st):
    ch = f"<#{st['channel']}>" if st.get("channel") else "not set yet"
    on = "on" if st.get("enabled") and st.get("channel") else "off"
    return (f"**Channel:** {ch} ({on})\n**Current count:** {st.get('count', 0)}, so the next number is **{st.get('count', 0) + 1}**\n"
            f"**Best:** {st.get('best', 0)}")


def cmd_counting(ctx, name):
    with _lock:
        st = _cnt()
        if name == "count":
            return ctx.reply(pub(embeds=[emb("🔢 Counting", counting_text(st))]))
        if name == "counting-help":
            return ctx.reply(eph("", embeds=[emb("🔢 How counting works",
                "Count up one number at a time in the counting channel: 1, 2, 3…\n"
                "• Each message must be the next number.\n• You can't count twice in a row.\n"
                "• A right number gets ✅. A wrong one gets ❌ and the count goes back to 0.\n\n" + counting_text(st))]))
        if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
        if name == "counting-setup":
            st.update(channel=str(ctx.o["channel"]), enabled=True, count=0, last_user=None); save(CNT, st)
            return ctx.reply(eph(f"✅ Counting is on in <#{st['channel']}>. The next number is **1**."))
        if name == "counting-enable":
            if not st.get("channel"): return ctx.reply(eph("Set a channel first with /counting-setup."))
            st["enabled"] = True; save(CNT, st); return ctx.reply(eph(f"✅ Counting is on in <#{st['channel']}>."))
        if name == "counting-disable":
            st["enabled"] = False; save(CNT, st); return ctx.reply(eph("⏸️ Counting is paused."))
        if name == "counting-reset":
            st.update(count=0, last_user=None); save(CNT, st); return ctx.reply(eph("🔄 The count is back to 0. Next number is **1**."))


def _react(ch, mid, emoji):
    try: req("PUT", f"/channels/{ch}/messages/{mid}/reactions/{urllib.parse.quote(emoji)}/@me", max_wait=10)
    except Exception as e: print("react failed", type(e).__name__, flush=True)


def counting_message(d):
    author = d.get("author") or {}
    if author.get("bot") or d.get("webhook_id"): return
    m = re.match(r"^\s*(\d{1,9})(?:\s|$)", d.get("content") or "")
    if not m: return
    with _lock:
        st = _cnt()
        if not st.get("enabled") or str(d.get("channel_id")) != str(st.get("channel")): return
        n = int(m.group(1)); u = author.get("id"); nxt = st.get("count", 0) + 1
        ok = n == nxt and u != st.get("last_user")
        if ok:
            st["count"] = n; st["last_user"] = u; st["best"] = max(st.get("best", 0), n)
        else:
            why = "counted twice in a row" if u == st.get("last_user") and n == nxt else f"said {n}, but the next number was {nxt}"
            ruined = st.get("count", 0); st["count"] = 0; st["last_user"] = None
        save(CNT, st)
    ch, mid = d["channel_id"], d["id"]
    if ok: bg(lambda: _react(ch, mid, "✅"))
    else:
        def go():
            _react(ch, mid, "❌")
            try: post(ch, {"content": f"❌ <@{u}> {why}. The count was {ruined}. Start again from **1**!"})
            except Exception as e: print("counting post failed", type(e).__name__, flush=True)
        bg(go)


# ---------- giveaways ----------
GW = "giveaways.json"


def _gw_embed(g):
    if g.get("cancelled"):
        return emb(f"🎉 {g['prize']}", "This giveaway was cancelled.", color=0x95A5A6)
    if g.get("ended"):
        w = ", ".join(f"<@{x}>" for x in g.get("winners_picked") or []) or "No valid entries"
        return emb(f"🎉 {g['prize']}", f"Ended <t:{int(g['ends'])}:R>\n**Winner(s):** {w}\n**Entries:** {len(g.get('entrants') or [])}", color=0x95A5A6)
    return emb(f"🎉 GIVEAWAY: {g['prize']}",
               f"Tap 🎉 below to enter!\n**Ends:** <t:{int(g['ends'])}:R> (<t:{int(g['ends'])}:f>)\n**Winners:** {g['winners']}\n"
               f"**Entries:** {len(g.get('entrants') or [])}\n**Hosted by:** <@{g['host']}>", color=0xE91E63)


def _gw_components(gid, g):
    if g.get("ended") or g.get("cancelled"): return []
    return [{"type": 1, "components": [{"type": 2, "style": 1, "emoji": {"name": "🎉"}, "label": "Enter", "custom_id": f"gw:{gid}"}]}]


def _gw_edit(gid, g):
    try: req("PATCH", f"/channels/{g['channel']}/messages/{g['message']}", {"embeds": [_gw_embed(g)], "components": _gw_components(gid, g)})
    except Exception as e: print("giveaway edit failed", gid, type(e).__name__, str(e)[:120], flush=True)


def _gw_pick(g, n, exclude=()):
    pool = [u for u in g.get("entrants") or [] if u not in exclude]
    return random.sample(pool, min(n, len(pool)))


def gw_finish(gid):
    with _lock:
        all_ = load(GW, {}); g = all_.get(gid)
        if not g or g.get("ended") or g.get("cancelled"): return None
        g["ended"] = True; g["ends"] = min(g["ends"], time.time())
        g["winners_picked"] = _gw_pick(g, int(g["winners"]))
        save(GW, all_)
    _gw_edit(gid, g)
    w = g["winners_picked"]
    ref = {"message_id": g["message"], "fail_if_not_exists": False}
    try:
        if w:
            post(g["channel"], {"content": f"🎉 Congratulations {', '.join(f'<@{x}>' for x in w)}! You won **{g['prize']}**!",
                                "allowed_mentions": {"users": w}, "message_reference": ref})
        else:
            post(g["channel"], {"content": f"🎉 The giveaway for **{g['prize']}** ended with no entries.", "message_reference": ref})
    except Exception as e: print("giveaway announce failed", type(e).__name__, flush=True)
    return w


def gw_loop():
    while True:
        try:
            now = time.time()
            for gid, g in list(load(GW, {}).items()):
                if not g.get("ended") and not g.get("cancelled") and g.get("message") and g["ends"] <= now:
                    print(time.strftime("%H:%M:%S"), "giveaway ended", gid, flush=True); gw_finish(gid)
        except Exception as e: print("giveaway loop error", type(e).__name__, flush=True)
        time.sleep(10)


def gw_find(key):
    all_ = load(GW, {})
    key = str(key or "").strip()
    if key in all_: return key, all_[key]
    for gid, g in all_.items():
        if str(g.get("message")) == key: return gid, g
    return None, None


def cmd_giveaway(ctx):
    if not ctx.admin: return ctx.reply(eph("Only admins can run giveaways."))
    sub, o = ctx.sub, ctx.o
    if sub == "start":
        sec = parse_duration(o.get("duration"))
        if not sec or sec < 30 or sec > 60 * 86400: return ctx.reply(eph("Use a duration like `30m`, `2h`, `1d` (30 seconds to 60 days)."))
        ch = str(o.get("channel") or ctx.channel); gid = uuid.uuid4().hex[:8]
        g = {"prize": o["prize"], "ends": time.time() + sec, "winners": int(o.get("winners") or 1), "host": ctx.uid,
             "channel": ch, "message": None, "entrants": [], "ended": False, "cancelled": False, "created": time.time()}
        try: m = post(ch, {"embeds": [_gw_embed(g)], "components": _gw_components(gid, g)})
        except Exception as e: return ctx.reply(eph(f"⚠️ I couldn't post in <#{ch}> ({str(e)[:80]})."))
        g["message"] = m["id"]
        with _lock:
            all_ = load(GW, {}); all_[gid] = g; save(GW, all_)
        return ctx.reply(eph(f"✅ Giveaway for **{g['prize']}** started in <#{ch}>. It ends <t:{int(g['ends'])}:R>. ID: `{gid}`"))
    if sub == "list":
        all_ = load(GW, {})
        if o.get("giveaway"):
            gid, g = gw_find(o["giveaway"])
            if not g: return ctx.reply(eph("I couldn't find that giveaway."))
            ents = g.get("entrants") or []
            body = "\n".join(f"{i}. <@{u}>" for i, u in enumerate(ents[:80], 1)) or "No entries yet."
            if len(ents) > 80: body += f"\n…and {len(ents) - 80} more"
            return ctx.reply(eph("", embeds=[emb(f"🎉 {g['prize']}: {len(ents)} entries", body)]))
        rows = []
        for gid, g in sorted(all_.items(), key=lambda kv: -kv[1].get("created", 0))[:20]:
            state = "cancelled" if g.get("cancelled") else ("ended" if g.get("ended") else f"ends <t:{int(g['ends'])}:R>")
            rows.append(f"`{gid}` **{g['prize']}** in <#{g['channel']}>: {len(g.get('entrants') or [])} entries, {state}")
        return ctx.reply(eph("", embeds=[emb("🎉 Giveaways", "\n".join(rows) or "No giveaways yet.")]))
    gid, g = gw_find(o.get("giveaway"))
    if not g: return ctx.reply(eph("I couldn't find that giveaway. Pick one from the list."))
    if sub == "end":
        if g.get("ended") or g.get("cancelled"): return ctx.reply(eph("That giveaway is already over."))
        defer(ctx.inter, ctx.reply_raw)
        def go():
            w = gw_finish(gid)
            dapi.edit_original(ctx.inter, {"content": f"✅ Ended **{g['prize']}**. Winner(s): " + (", ".join(f"<@{x}>" for x in w) if w else "none (no entries)"),
                                           "allowed_mentions": NOPING})
        return bg(go)
    if sub == "cancel":
        if g.get("ended") or g.get("cancelled"): return ctx.reply(eph("That giveaway is already over."))
        with _lock:
            all_ = load(GW, {}); all_[gid]["cancelled"] = True; save(GW, all_); g = all_[gid]
        bg(lambda: _gw_edit(gid, g))
        return ctx.reply(eph(f"🛑 Cancelled the giveaway for **{g['prize']}**. No winners were picked."))
    if sub == "reroll":
        if not g.get("ended") or g.get("cancelled"): return ctx.reply(eph("You can only reroll a giveaway that has ended."))
        n = int(o.get("winners") or 1)
        new = _gw_pick(g, n, exclude=set(g.get("winners_picked") or [])) or _gw_pick(g, n)
        if not new: return ctx.reply(eph("There's nobody to pick from."))
        with _lock:
            all_ = load(GW, {}); all_[gid].setdefault("rerolls", []).append(new); all_[gid]["winners_picked"] = new; save(GW, all_); g = all_[gid]
        def go():
            _gw_edit(gid, g)
            try: post(g["channel"], {"content": f"🎉 Reroll! Congratulations {', '.join(f'<@{x}>' for x in new)}! You won **{g['prize']}**!",
                                     "allowed_mentions": {"users": new}, "message_reference": {"message_id": g["message"], "fail_if_not_exists": False}})
            except Exception as e: print("reroll post failed", type(e).__name__, flush=True)
        bg(go)
        return ctx.reply(eph(f"🔁 New winner(s) for **{g['prize']}**: {', '.join(f'<@{x}>' for x in new)}"))


def gw_button(inter, reply, uid, gid):
    with _lock:
        all_ = load(GW, {}); g = all_.get(gid)
        if not g or g.get("ended") or g.get("cancelled"):
            return reply(inter, eph("This giveaway is over."))
        ents = g.setdefault("entrants", [])
        if uid in ents: ents.remove(uid); joined = False
        else: ents.append(uid); joined = True
        save(GW, all_)
    reply(inter, {"embeds": [_gw_embed(g)], "components": _gw_components(gid, g), "allowed_mentions": NOPING}, typ=7)
    try: followup(inter, eph(f"🎉 You're entered for **{g['prize']}**! Good luck. Tap again to leave." if joined
                             else f"You left the giveaway for **{g['prize']}**."))
    except Exception: pass


# ---------- info ----------
def cmd_avatar(ctx):
    t = str(ctx.o.get("user") or ctx.uid)
    u, m = resolved_user(ctx.data, t) if ctx.o.get("user") else ((ctx.member or {}).get("user") or {"id": t}, ctx.member)
    url = avatar_url(u, m, 1024)
    return ctx.reply(pub(embeds=[emb(f"🖼️ {uname(u)}'s avatar", f"[Open full size]({url})", image={"url": url})]))


def cmd_banner(ctx):
    t = str(ctx.o.get("user") or ctx.uid)
    u = req("GET", f"/users/{t}")
    if not u.get("banner"):
        c = u.get("accent_color")
        txt = f"{uname(u)} doesn't have a profile banner." + (f" Their accent color is `#{c:06x}`." if c else "")
        return ctx.reply(pub(embeds=[emb(f"🎨 {uname(u)}'s banner", txt, color=c or PURPLE)]))
    ext = "gif" if u["banner"].startswith("a_") else "png"
    url = f"https://cdn.discordapp.com/banners/{t}/{u['banner']}.{ext}?size=1024"
    return ctx.reply(pub(embeds=[emb(f"🎨 {uname(u)}'s banner", f"[Open full size]({url})", image={"url": url})]))


def cmd_server(ctx):
    g = req("GET", f"/guilds/{G}?with_counts=true")
    chans = req("GET", f"/guilds/{G}/channels")
    text = sum(1 for c in chans if c["type"] in (0, 5, 15)); voice = sum(1 for c in chans if c["type"] in (2, 13))
    e = emb(f"👻 {g['name']}", g.get("description") or None, fields=[
        {"name": "Owner", "value": f"<@{g['owner_id']}>", "inline": True},
        {"name": "Created", "value": f"<t:{snow_ts(g['id'])}:D>", "inline": True},
        {"name": "Members", "value": str(g.get("approximate_member_count")), "inline": True},
        {"name": "Online", "value": str(g.get("approximate_presence_count")), "inline": True},
        {"name": "Channels", "value": f"{text} text • {voice} voice", "inline": True},
        {"name": "Roles", "value": str(len(g.get("roles") or []) - 1), "inline": True},
        {"name": "Boosts", "value": f"{g.get('premium_subscription_count') or 0} (Level {g.get('premium_tier', 0)})", "inline": True},
        {"name": "Emojis", "value": str(len(g.get("emojis") or [])), "inline": True}])
    if g.get("icon"): e["thumbnail"] = {"url": f"https://cdn.discordapp.com/icons/{G}/{g['icon']}.png?size=256"}
    return ctx.reply(pub(embeds=[e]))


def _counts():
    try: return {k: int(v) for k, v in (load("msg_leaderboard.json", {}).get("counts") or {}).items()}
    except Exception: return {}


def _ts(iso):
    return int(datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def cmd_userinfo(ctx):
    t = str(ctx.o.get("user") or ctx.uid)
    try: m = req("GET", f"/guilds/{G}/members/{t}")
    except Exception: m = None
    u = (m or {}).get("user") or req("GET", f"/users/{t}")
    c = _counts().get(t, 0); warns = len(load("warnings.json", {}).get(t) or [])
    f = [{"name": "User", "value": f"<@{t}> (`{u.get('username')}`)", "inline": False},
         {"name": "Account created", "value": f"<t:{snow_ts(t)}:D> (<t:{snow_ts(t)}:R>)", "inline": True}]
    if m:
        j = _ts(m["joined_at"])
        f.append({"name": "Joined server", "value": f"<t:{j}:D> (<t:{j}:R>)", "inline": True})
        roles = " ".join(f"<@&{r}>" for r in m.get("roles") or []) or "None"
        f.append({"name": f"Roles ({len(m.get('roles') or [])})", "value": roles[:1000], "inline": False})
        if m.get("premium_since"): f.append({"name": "Boosting since", "value": f"<t:{_ts(m['premium_since'])}:D>", "inline": True})
        if m.get("communication_disabled_until") and _ts(m["communication_disabled_until"]) > time.time():
            f.append({"name": "Timed out until", "value": f"<t:{_ts(m['communication_disabled_until'])}:f>", "inline": True})
    else:
        f.append({"name": "Server", "value": "Not in the server", "inline": True})
    f.append({"name": "Level", "value": f"{levels.level_for(c)} ({c} messages)", "inline": True})
    if ctx.admin: f.append({"name": "Warnings", "value": str(warns), "inline": True})
    if u.get("bot"): f.append({"name": "Bot", "value": "Yes", "inline": True})
    e = emb(f"👤 {(m or {}).get('nick') or uname(u)}", None, fields=f, thumbnail={"url": avatar_url(u, m, 256)})
    return ctx.reply(pub(embeds=[e]))


def cmd_analytics(ctx):
    g = req("GET", f"/guilds/{G}?with_counts=true")
    mem = req("GET", f"/guilds/{G}/members?limit=1000")
    humans = {m["user"]["id"]: m for m in mem if not m["user"].get("bot")}; bots = len(mem) - len(humans)
    counts = {u: c for u, c in _counts().items() if u in humans and c > 0}
    total = sum(counts.values()); top = sorted(counts.items(), key=lambda r: -r[1])[:5]
    week = sum(1 for m in humans.values() if time.time() - _ts(m["joined_at"]) < 7 * 86400)
    lv = {}
    for c in counts.values(): lv[levels.level_for(c)] = lv.get(levels.level_for(c), 0) + 1
    medals = ["🥇", "🥈", "🥉", "4.", "5."]
    tops = "\n".join(f"{medals[i]} {dapi.display(humans[u])}: {c}" for i, (u, c) in enumerate(top)) or "No messages counted yet."
    e = emb("📈 Server analytics", None, fields=[
        {"name": "Members", "value": f"{len(humans)} people • {bots} bots", "inline": True},
        {"name": "Online now", "value": str(g.get("approximate_presence_count")), "inline": True},
        {"name": "New this week", "value": str(week), "inline": True},
        {"name": "Messages counted", "value": str(total), "inline": True},
        {"name": "Active chatters", "value": str(len(counts)), "inline": True},
        {"name": "Boosts", "value": str(g.get("premium_subscription_count") or 0), "inline": True},
        {"name": "Top chatters", "value": tops, "inline": False},
        {"name": "Levels", "value": ", ".join(f"Lv {k}: {v}" for k, v in sorted(lv.items())) or "None yet", "inline": False}])
    return ctx.reply(eph("", embeds=[e]))


# ---------- moderation ----------
WARN = "warnings.json"


def _mrec(uid, kind, reason, by, **extra):
    """📒 Append to the permanent member record (never blocks or breaks the mod action)."""
    try:
        import member_records; member_records.add(uid, kind, reason, by, source="bot", **extra)
    except Exception as e:
        print("member record write failed", type(e).__name__, flush=True)


def cmd_mod(ctx, name):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    o = ctx.o
    if name in ("ban", "kick", "timeout", "untimeout", "warn"):
        t = str(o["user"]); verb = {"ban": "ban", "kick": "kick", "timeout": "time out", "untimeout": "change", "warn": "warn"}[name]
        p = protected(t, verb)
        if p: return ctx.reply(eph(p))
        reason = o.get("reason"); ar = audit(f"{reason or 'No reason'} (by {ctx.uid} via /{name})")
        ban_rec = None
        try:
            if name in ("ban", "kick", "timeout"):
                # ⏳ Appeal hold: a member who is IN the server is locked inside #⚖️appeal (every other channel hidden)
                # until Grok Enforcer's AI judge or the staff team decides in Ghost HQ. No timer. Falls back to the
                # immediate action below when the hold isn't set up or they aren't in the server.
                dur_sec = None
                if name == "timeout":
                    dur_sec = parse_duration(o.get("duration"))
                    if not dur_sec or dur_sec > 28 * 86400: return ctx.reply(eph("Use a duration like `10m`, `1h`, `1d` (up to 28d)."))
                try:
                    import ban_appeals
                    handled, txt = ban_appeals.start_hold(t, name, reason, ctx.uid, delete_days=int(o.get("delete_days") or 0),
                                                          duration=fmt_dur(dur_sec) if dur_sec else None)
                except dapi.HTTPErr:
                    raise
                except Exception as e:
                    print("appeal hold failed", type(e).__name__, flush=True); handled = False
                if handled: return ctx.reply(eph(txt))
            if name == "untimeout":
                try:
                    import ban_appeals
                    handled, txt = ban_appeals.untimeout_hold(t, ctx.uid)
                except Exception as e:
                    print("appeal hold untimeout failed", type(e).__name__, flush=True); handled = False
                if handled: return ctx.reply(eph(txt))
            if name == "ban":
                try:  # ⚖️ DM the member their reason + 📝 Appeal button BEFORE the ban (they still share a server with us); never blocks the ban
                    import ban_appeals
                    ban_rec = ban_appeals.before_ban(t, reason, ctx.uid)
                except Exception: pass
                req("PUT", f"/guilds/{G}/bans/{t}", {"delete_message_seconds": int(o.get("delete_days") or 0) * 86400}, reason=ar)
                _mrec(t, "ban", reason, ctx.uid)
                return ctx.reply(eph(f"🔨 Banned <@{t}>." + (f" Reason: {reason}" if reason else "")))
            if name == "kick":
                req("DELETE", f"/guilds/{G}/members/{t}", reason=ar)
                _mrec(t, "kick", reason, ctx.uid)
                return ctx.reply(eph(f"👢 Kicked <@{t}>." + (f" Reason: {reason}" if reason else "")))
            if name == "timeout":
                sec = parse_duration(o.get("duration"))
                if not sec or sec > 28 * 86400: return ctx.reply(eph("Use a duration like `10m`, `1h`, `1d` (up to 28d)."))
                until = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=sec)).isoformat()
                req("PATCH", f"/guilds/{G}/members/{t}", {"communication_disabled_until": until}, reason=ar)
                _mrec(t, "timeout", reason, ctx.uid, duration=fmt_dur(sec))
                return ctx.reply(eph(f"⏱️ Timed out <@{t}> for {fmt_dur(sec)} (until <t:{int(time.time() + sec)}:f>)."))
            if name == "untimeout":
                req("PATCH", f"/guilds/{G}/members/{t}", {"communication_disabled_until": None}, reason=ar)
                _mrec(t, "untimeout", reason, ctx.uid)
                return ctx.reply(eph(f"✅ Removed <@{t}>'s timeout."))
        except dapi.HTTPErr as e:
            if name == "ban" and ban_rec:
                try:
                    import ban_appeals; ban_appeals.cancel_ban(t, ban_rec)  # the ban failed: forget the appeal record
                except Exception: pass
            msg = "I don't have permission to do that (their role may be higher than mine)." if e.code == 403 else \
                  "They aren't in the server." if e.code == 404 else f"Discord said no ({e.code})."
            return ctx.reply(eph(f"⚠️ {msg}"))
        if name == "warn":
            with _lock:
                w = load(WARN, {}); lst = w.setdefault(t, [])
                lst.append({"reason": reason, "by": ctx.uid, "at": int(time.time())}); save(WARN, w); n = len(lst)
            _mrec(t, "warning", reason, ctx.uid)
            def dm():
                try:
                    ch = req("POST", "/users/@me/channels", {"recipient_id": t})
                    req("POST", f"/channels/{ch['id']}/messages", {"embeds": [emb("⚠️ You received a warning",
                        f"in **Ghost Squad 👻**\n**Reason:** {reason}\nThis is warning #{n}.", color=0xE67E22)]})
                except Exception: pass
                try:
                    import admin_log
                    admin_log.log_ban(f"⚠️ **Warning** — <@{t}> was warned by <@{ctx.uid}> (#{n}).\nReason: {reason}", admin_log.ORANGE)
                except Exception: pass
            bg(dm)
            return ctx.reply(eph(f"⚠️ Warned <@{t}> (warning #{n}). Reason: {reason}"))
    if name == "warnings":
        t = str(o["user"]); lst = load(WARN, {}).get(t) or []
        body = "\n".join(f"**{i}.** <t:{x['at']}:d> by <@{x['by']}>: {x.get('reason') or 'No reason'}" for i, x in enumerate(lst[-25:], 1)) or "No warnings. 👍"
        return ctx.reply(eph("", embeds=[emb(f"⚠️ Warnings ({len(lst)})", f"<@{t}>\n\n{body}", color=0xE67E22)]))
    if name == "clearwarnings":
        t = str(o["user"])
        with _lock:
            w = load(WARN, {}); n = len(w.pop(t, None) or []); save(WARN, w)
        return ctx.reply(eph(f"🧹 Cleared {n} warning(s) for <@{t}>."))
    if name == "purge":
        ch = str(o.get("channel") or ctx.channel); amount = int(o["amount"]); only = str(o["user"]) if o.get("user") else None
        import case_guard
        if case_guard.is_protected(ch):
            return ctx.reply(eph("🗂️ Case Files are never purged. Only the Owner deletes things there by hand."))
        defer(ctx.inter, ctx.reply_raw)
        def go():
            try:
                msgs = req("GET", f"/channels/{ch}/messages?limit={100 if only else amount}")
                cutoff = time.time() - 14 * 86400 + 60
                pick = [m for m in msgs if not m.get("pinned") and (not only or m["author"]["id"] == only)][:amount]
                ids = [m["id"] for m in pick if snow_ts(m["id"]) > cutoff]; old = len(pick) - len(ids)
                if len(ids) >= 2: req("POST", f"/channels/{ch}/messages/bulk-delete", {"messages": ids}, max_wait=15, reason=audit(f"/purge by {ctx.uid}"))
                elif ids: req("DELETE", f"/channels/{ch}/messages/{ids[0]}", max_wait=15)
                txt = f"🧹 Deleted {len(ids)} message(s)." + (f" Skipped {old} older than 14 days (Discord doesn't allow bulk-deleting those)." if old else "")
            except Exception as e:
                txt = f"⚠️ Purge failed: {str(e)[:150]}"
            dapi.edit_original(ctx.inter, {"content": txt})
        return bg(go)
    if name == "slowmode":
        ch = str(o.get("channel") or ctx.channel); s = int(o["seconds"])
        req("PATCH", f"/channels/{ch}", {"rate_limit_per_user": s}, reason=audit(f"/slowmode by {ctx.uid}"))
        return ctx.reply(eph(f"🐢 Slowmode in <#{ch}> is now {fmt_dur(s) if s else 'off'}."))
    if name in ("lock", "unlock"):
        ch = str(o.get("channel") or ctx.channel); SEND = 1 << 11; VIEW = 1 << 10
        c = req("GET", f"/channels/{ch}")
        ow = next((x for x in c.get("permission_overwrites") or [] if str(x["id"]) == G), {"allow": "0", "deny": "0"})
        allow, deny = int(ow["allow"]), int(ow["deny"])
        if name == "lock": allow &= ~SEND; deny |= SEND
        else: deny &= ~SEND
        # Verification gate: do not give @everyone VIEW back, except on #✅verify itself.
        try:
            vch = str(json.load(open(f"{D}/verify.json")).get("channel") or "")
        except Exception:
            vch = ""
        if ch != vch:
            allow &= ~VIEW
            deny |= VIEW
        ar = audit(f"/{name} by {ctx.uid}" + (f": {o['reason']}" if o.get("reason") else ""))
        if allow == 0 and deny == 0: req("DELETE", f"/channels/{ch}/permissions/{G}", reason=ar)
        else: req("PUT", f"/channels/{ch}/permissions/{G}", {"type": 0, "allow": str(allow), "deny": str(deny)}, reason=ar)
        return ctx.reply(eph(f"🔒 Locked <#{ch}>. @everyone can't send messages there now." if name == "lock" else f"🔓 Unlocked <#{ch}>."))
    if name == "massmove":
        import vc_maker
        src, dst = str(o["from"]), str(o["to"])
        if src == dst: return ctx.reply(eph("Pick two different voice channels."))
        who = vc_maker.members_in(src)
        if not who: return ctx.reply(eph(f"Nobody is in <#{src}> right now."))
        defer(ctx.inter, ctx.reply_raw)
        def go():
            ok = 0
            for u in who:
                try: req("PATCH", f"/guilds/{G}/members/{u}", {"channel_id": dst}, max_wait=10, reason=audit(f"/massmove by {ctx.uid}")); ok += 1
                except Exception: pass
            dapi.edit_original(ctx.inter, {"content": f"🔀 Moved {ok} of {len(who)} from <#{src}> to <#{dst}>."})
        return bg(go)


# ---------- polls ----------
POLLS = "polls.json"
NUM = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]


def _poll_embed(p):
    tally = [0] * len(p["options"])
    for v in (p.get("votes") or {}).values():
        if 0 <= v < len(tally): tally[v] += 1
    total = sum(tally); lines = []
    for i, (opt, n) in enumerate(zip(p["options"], tally)):
        pct = round(100 * n / total) if total else 0
        bar = "█" * (pct // 10) + "░" * (10 - pct // 10)
        lines.append(f"{NUM[i]} **{opt}**\n`{bar}` {n} vote{'s' if n != 1 else ''} ({pct}%)")
    head = "📊 Poll closed: final results" if p.get("ended") else "📊 Poll"
    return emb(head, f"**{p['question']}**\n\n" + "\n".join(lines) + f"\n\n{total} vote{'s' if total != 1 else ''}" +
               ("" if p.get("ended") else " • Tap a button to vote (you can change it)"), color=0x3498DB)


def _poll_components(pid, p):
    if p.get("ended"): return []
    return [{"type": 1, "components": [{"type": 2, "style": 2, "emoji": {"name": NUM[i]}, "label": opt[:75], "custom_id": f"poll:{pid}:{i}"}
                                       for i, opt in enumerate(p["options"])]}]


def poll_find(key):
    all_ = load(POLLS, {}); key = str(key or "").strip()
    if key in all_: return key, all_[key]
    for pid, p in all_.items():
        if str(p.get("message")) == key: return pid, p
    return None, None


def cmd_poll(ctx):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    o = ctx.o
    if ctx.sub == "create":
        opts = [o[k] for k in ("option1", "option2", "option3", "option4", "option5") if o.get(k)]
        ch = str(o.get("channel") or ctx.channel); pid = uuid.uuid4().hex[:8]
        p = {"question": o["question"], "options": opts, "votes": {}, "channel": ch, "message": None, "ended": False,
             "by": ctx.uid, "created": time.time()}
        try: m = post(ch, {"embeds": [_poll_embed(p)], "components": _poll_components(pid, p)})
        except Exception as e: return ctx.reply(eph(f"⚠️ I couldn't post in <#{ch}> ({str(e)[:80]})."))
        p["message"] = m["id"]
        with _lock:
            all_ = load(POLLS, {}); all_[pid] = p; save(POLLS, all_)
        return ctx.reply(eph(f"✅ Poll posted in <#{ch}>. End it with `/poll end`. ID: `{pid}`"))
    if ctx.sub == "end":
        pid, p = poll_find(o.get("poll"))
        if not p: return ctx.reply(eph("I couldn't find that poll."))
        if p.get("ended"): return ctx.reply(eph("That poll is already closed."))
        with _lock:
            all_ = load(POLLS, {}); all_[pid]["ended"] = True; save(POLLS, all_); p = all_[pid]
        try: req("PATCH", f"/channels/{p['channel']}/messages/{p['message']}", {"embeds": [_poll_embed(p)], "components": []})
        except Exception as e: return ctx.reply(eph(f"Closed the poll, but I couldn't update the message ({str(e)[:80]})."))
        return ctx.reply(eph("✅ Poll closed. Results are on the poll message."))


def poll_button(inter, reply, uid, pid, idx):
    with _lock:
        all_ = load(POLLS, {}); p = all_.get(pid)
        if not p or p.get("ended"): return reply(inter, eph("This poll is closed."))
        idx = int(idx)
        if not 0 <= idx < len(p["options"]): return reply(inter, eph("That option doesn't exist."))
        prev = p.setdefault("votes", {}).get(uid); p["votes"][uid] = idx; save(POLLS, all_)
    reply(inter, {"embeds": [_poll_embed(p)], "components": _poll_components(pid, p), "allowed_mentions": NOPING}, typ=7)
    msg = f"✅ You voted for **{p['options'][idx]}**." if prev is None else \
          (f"You already voted for **{p['options'][idx]}**." if prev == idx else f"🔁 Changed your vote to **{p['options'][idx]}**.")
    try: followup(inter, eph(msg))
    except Exception: pass


# ---------- server tools: say / embeds / edit ----------
COLORS = {"purple": 0x9B59B6, "red": 0xE74C3C, "green": 0x2ECC71, "blue": 0x3498DB, "gold": 0xF1C40F, "yellow": 0xF1C40F,
          "orange": 0xE67E22, "pink": 0xE91E63, "black": 0x23272A, "white": 0xFFFFFF, "grey": 0x95A5A6, "gray": 0x95A5A6}


def _nl(s): return (s or "").replace("\\n", "\n")


def cmd_say(ctx):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    ch = str(ctx.o.get("channel") or ctx.channel)
    try: post(ch, {"content": _nl(ctx.o["message"])})
    except Exception as e: return ctx.reply(eph(f"⚠️ I couldn't post in <#{ch}> ({str(e)[:80]})."))
    return ctx.reply(eph(f"✅ Sent in <#{ch}>."))


def parse_color(c):
    c = (c or "purple").strip().lower()
    if c in COLORS: return COLORS[c]
    try: return int(c.lstrip("#"), 16) & 0xFFFFFF
    except ValueError: return None


def cmd_post_embed(ctx):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    o = ctx.o; ch = str(o.get("channel") or ctx.channel); color = parse_color(o.get("color"))
    if color is None: return ctx.reply(eph("Use a hex color like `#9b59b6` or a name like purple, red, green, blue, gold."))
    try: post(ch, {"embeds": [{"title": o["title"], "description": _nl(o["description"]), "color": color}]})
    except Exception as e: return ctx.reply(eph(f"⚠️ I couldn't post in <#{ch}> ({str(e)[:80]})."))
    return ctx.reply(eph(f"✅ Embed posted in <#{ch}>."))


def parse_msg_ref(s, default_ch):
    s = (s or "").strip()
    m = re.search(r"channels/(\d+|@me)/(\d+)/(\d+)", s)
    if m: return m.group(2), m.group(3)
    if s.isdigit(): return str(default_ch), s
    return None, None


def cmd_edit_message(ctx):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    o = ctx.o
    ch, mid = parse_msg_ref(o["message"], o.get("channel") or ctx.channel)
    if not mid: return ctx.reply(eph("Paste a message link (Right-click → Copy Message Link) or an ID."))
    try: msg = req("GET", f"/channels/{ch}/messages/{mid}")
    except Exception: return ctx.reply(eph("I couldn't find that message. If you used an ID, run this in its channel or pick the channel."))
    if msg["author"]["id"] != BOT_ID: return ctx.reply(eph("I can only edit messages I sent."))
    req("PATCH", f"/channels/{ch}/messages/{mid}", {"content": _nl(o["content"]), "allowed_mentions": NOPING})
    return ctx.reply(eph(f"✅ Edited [the message](https://discord.com/channels/{G}/{ch}/{mid})."))


# ---------- sticky messages ----------
STICKY = "sticky.json"
_sticky_timers = {}


def _sticky_body(text):
    return {"embeds": [emb("📌 Sticky message", _nl(text), color=0xF1C40F)], "flags": 4096, "allowed_mentions": NOPING}


def sticky_repost(ch):
    with _lock:
        s = load(STICKY, {}).get(ch)
        if not s or not s.get("enabled"): return
        old = s.get("last_msg")
    try: m = post(ch, _sticky_body(s["text"]))
    except Exception as e:
        print("sticky post failed", ch, type(e).__name__, flush=True); return
    if old:
        try: req("DELETE", f"/channels/{ch}/messages/{old}", max_wait=10)
        except Exception: pass
    with _lock:
        st = load(STICKY, {})
        if ch in st: st[ch]["last_msg"] = m["id"]; save(STICKY, st)


def sticky_message(d):
    ch = str(d.get("channel_id"))
    if (d.get("author") or {}).get("id") == BOT_ID: return
    s = load(STICKY, {}).get(ch)
    if not s or not s.get("enabled"): return
    with _lock:
        t = _sticky_timers.get(ch)
        if t: t.cancel()
        t = threading.Timer(10, sticky_repost, args=(ch,)); t.daemon = True; _sticky_timers[ch] = t; t.start()


def cmd_sticky(ctx, name):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    ch = str(ctx.o.get("channel") or ctx.channel)
    with _lock:
        st = load(STICKY, {}); s = st.get(ch)
        if name == "sticky-setup":
            st[ch] = {"text": ctx.o["text"], "enabled": True, "last_msg": (s or {}).get("last_msg")}; save(STICKY, st)
        elif not s:
            return ctx.reply(eph(f"<#{ch}> has no sticky message. Set one with /sticky-setup."))
        elif name == "sticky-preview":
            return ctx.reply(eph(f"Preview for <#{ch}> ({'on' if s.get('enabled') else 'off'}):", embeds=_sticky_body(s["text"])["embeds"]))
        elif name == "sticky-enable":
            s["enabled"] = True; save(STICKY, st)
        elif name == "sticky-disable":
            s["enabled"] = False; old = s.pop("last_msg", None); save(STICKY, st)
            if old:
                def rm():
                    try: req("DELETE", f"/channels/{ch}/messages/{old}", max_wait=10)
                    except Exception: pass
                bg(rm)
            return ctx.reply(eph(f"📌 Sticky in <#{ch}> is off and removed."))
    bg(lambda: sticky_repost(ch))
    return ctx.reply(eph(f"📌 Sticky in <#{ch}> is on. It moves back to the bottom about 10 seconds after new messages."))


# ---------- FAQ ----------
FAQ = "faq.json"


def _faq(): return load(FAQ, {})


def faq_choices(q):
    q = (q or "").lower()
    return [{"name": v["q"][:100], "value": k[:100]} for k, v in sorted(_faq().items()) if q in k or q in v["a"].lower()][:25]


def cmd_faq(ctx, name):
    if name == "faq":
        f = _faq(); k = (ctx.o.get("question") or "").strip().lower()
        e = f.get(k) or next((v for kk, v in f.items() if k and k in kk), None)
        if not e: return ctx.reply(eph("I couldn't find that question. Pick one from the list as you type."))
        return ctx.reply(pub(embeds=[emb(f"❓ {e['q']}", e["a"])]))
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    with _lock:
        f = _faq()
        if name == "faq-add":
            k = ctx.o["question"].strip().lower()[:100]; new = k not in f
            f[k] = {"q": ctx.o["question"].strip(), "a": _nl(ctx.o["answer"])}; save(FAQ, f)
            return ctx.reply(eph(f"✅ {'Added' if new else 'Updated'} FAQ: **{f[k]['q']}**"))
        if name == "faq-remove":
            k = ctx.o["question"].strip().lower(); e = f.pop(k, None)
            if not e: return ctx.reply(eph("That question isn't in the FAQ."))
            save(FAQ, f); return ctx.reply(eph(f"🗑️ Removed FAQ: **{e['q']}**"))
        if name == "faq-list":
            body = "\n".join(f"• **{v['q']}**" for _, v in sorted(f.items())) or "The FAQ is empty. Add one with /faq-add."
            return ctx.reply(eph("", embeds=[emb(f"❓ FAQ ({len(f)})", body[:4000])]))


# ---------- farewell + boost alerts ----------
FARE = "farewell.json"; BOOST = "boost.json"
FARE_DEFAULT = "👋 **{username}** left {server}. We now have {count} members."
BOOST_DEFAULT = "💜 {user} just boosted **{server}**! Thank you so much!"


def _fare_body(st, u, count):
    return {"embeds": [emb("👋 Goodbye", fill(st.get("message") or FARE_DEFAULT, u, count), color=0x95A5A6,
                           thumbnail={"url": avatar_url(u, None, 128)})], "allowed_mentions": NOPING}


def _boost_body(st, u):
    return {"content": f"<@{u['id']}>", "embeds": [emb("🚀 New server boost!", fill(st.get("message") or BOOST_DEFAULT, u), color=0xF47FFF,
            thumbnail={"url": avatar_url(u, None, 128)})], "allowed_mentions": {"users": [u["id"]]}}


def cmd_alerts(ctx, name):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    kind, act = name.split("-", 1)
    fn, label = (FARE, "Goodbye messages") if kind == "farewell" else (BOOST, "Boost alerts")
    with _lock:
        st = load(fn, {})
        if act == "setup":
            st.update(channel=str(ctx.o["channel"]), enabled=True)
            if ctx.o.get("message"): st["message"] = _nl(ctx.o["message"])
            save(fn, st)
            if kind == "boost" and not st.get("seeded"): bg(boost_seed)
            return ctx.reply(eph(f"✅ {label} are on in <#{st['channel']}>."))
        if not st.get("channel"): return ctx.reply(eph(f"Set it up first with /{kind}-setup."))
        if act in ("enable", "disable"):
            st["enabled"] = act == "enable"; save(fn, st)
            return ctx.reply(eph(f"{'✅' if st['enabled'] else '⏸️'} {label} are {'on' if st['enabled'] else 'off'} (<#{st['channel']}>)."))
    if act == "preview":
        u = (ctx.member or {}).get("user") or {"id": ctx.uid}
        body = _fare_body(st, u, member_count()) if kind == "farewell" else _boost_body(st, u)
        return ctx.reply(eph(f"Preview (would go to <#{st['channel']}>, currently {'on' if st.get('enabled') else 'off'}):", embeds=body["embeds"]))


def on_member_remove(d):
    u = d.get("user") or {}
    if u.get("bot") or str(d.get("guild_id")) != G: return
    st = load(FARE, {})
    if not st.get("enabled") or not st.get("channel"): return
    def go():
        try: post(st["channel"], _fare_body(st, u, member_count()))
        except Exception as e: print("farewell failed", type(e).__name__, flush=True)
    bg(go)


def boost_seed():
    try:
        mem = req("GET", f"/guilds/{G}/members?limit=1000")
        with _lock:
            st = load(BOOST, {}); st["boosters"] = {m["user"]["id"]: m["premium_since"] for m in mem if m.get("premium_since")}
            st["seeded"] = True; save(BOOST, st)
    except Exception as e: print("boost seed failed", type(e).__name__, flush=True)


def on_member_update(d):
    if str(d.get("guild_id")) != G: return
    u = d.get("user") or {}; uid = u.get("id"); ps = d.get("premium_since")
    if not uid: return
    with _lock:
        st = load(BOOST, {}); b = st.setdefault("boosters", {}); old = b.get(uid)
        if ps == old: return
        if ps: b[uid] = ps
        else: b.pop(uid, None)
        save(BOOST, st)
    if ps and st.get("seeded") and st.get("enabled") and st.get("channel"):
        print(time.strftime("%H:%M:%S"), "boost from", uid, flush=True)
        def go():
            try: post(st["channel"], _boost_body(st, u))
            except Exception as e: print("boost post failed", type(e).__name__, flush=True)
        bg(go)


# ---------- join roles ----------
JR = "join_roles.json"
GROK_ROLE = "1572387840774381639"


def role_unsafe(role, roles=None):
    """Reason a role can't be a join role, or None. Never Admin/Mod/Helper or anything with staff powers."""
    rid = str(role["id"])
    if rid in BLOCKED_ROLES: return "that's a staff or special role"
    if rid == G: return "that's @everyone"
    if role.get("managed"): return "that role belongs to a bot or integration"
    if int(role.get("permissions") or 0) & DANGEROUS: return "it has moderator/admin permissions"
    name = (role.get("name") or "").lower()
    if any(w in name for w in ("admin", "mod", "helper", "staff", "owner", "full access", "test")): return "its name looks like a staff role"
    if roles:
        grok = next((r for r in roles if str(r["id"]) == GROK_ROLE), None)
        if grok and role.get("position", 0) >= grok.get("position", 0): return "it's above my role"
    return None


def cmd_join_roles(ctx, name):
    if not ctx.admin: return ctx.reply(eph("Only admins can use this command."))
    with _lock:
        st = load(JR, {"roles": [], "enabled": False}); roles = st.setdefault("roles", [])
        if name == "join-roles-add":
            rid = str(ctx.o["role"]); allr = req("GET", f"/guilds/{G}/roles")
            role = next((r for r in allr if str(r["id"]) == rid), None)
            why = role_unsafe(role, allr) if role else "I can't find it"
            if why: return ctx.reply(eph(f"🛡️ I can't hand out <@&{rid}> on join: {why}."))
            if rid not in roles: roles.append(rid)
            st["enabled"] = True; save(JR, st)
            return ctx.reply(eph(f"✅ New members will get <@&{rid}>. Join roles are on."))
        if name == "join-roles-remove":
            rid = str(ctx.o["role"])
            if rid in roles: roles.remove(rid); save(JR, st); return ctx.reply(eph(f"🗑️ <@&{rid}> won't be given on join anymore."))
            return ctx.reply(eph(f"<@&{rid}> isn't a join role."))
        if name == "join-roles-list":
            body = "\n".join(f"• <@&{r}>" for r in roles) or "None yet. Add one with /join-roles-add."
            return ctx.reply(eph(f"**Join roles** ({'on' if st.get('enabled') else 'off'})\n{body}\n_The 👻 Ghost role is always given by the welcome message._"))
        st["enabled"] = name == "join-roles-enable"; save(JR, st)
        return ctx.reply(eph("✅ Join roles are on." if st["enabled"] else "⏸️ Join roles are off."))


def on_member_add(d):
    u = d.get("user") or {}
    if u.get("bot") or str(d.get("guild_id")) != G: return
    st = load(JR, {})
    if not st.get("enabled") or not st.get("roles"): return
    def go():
        time.sleep(2)
        try: allr = req("GET", f"/guilds/{G}/roles")
        except Exception: return
        byid = {str(r["id"]): r for r in allr}
        for rid in st["roles"]:
            r = byid.get(str(rid))
            if not r or role_unsafe(r, allr): continue  # re-checked every join: never a staff role
            try: req("PUT", f"/guilds/{G}/members/{u['id']}/roles/{rid}", max_wait=10, reason="join role")
            except Exception as e: print("join role failed", rid, type(e).__name__, flush=True)
    bg(go)


# ---------- XP (Owner only) ----------
def cmd_xp(ctx):
    if not _owner_ok(ctx.uid, ctx.inter): return ctx.reply(eph("Only the server Owner can use this command."))
    o = ctx.o
    if ctx.sub == "reset-all":  # same confirm buttons as /reset-leaderboard (handled in interactions.py)
        return ctx.reply(eph("⚠️ This sets **everyone's** message count and level back to **zero**. A backup is kept. Are you sure?",
            components=[{"type": 1, "components": [
                {"type": 2, "custom_id": "lbreset_no", "label": "Cancel", "style": 2},
                {"type": 2, "custom_id": "lbreset_yes", "label": "Yes, reset it", "style": 4}]}]))
    t = str(o["user"])
    if ctx.sub == "set":
        a = int(o["amount"]); args, done = ["set", t, str(a)], f"✅ <@{t}> now has **{a}** messages (Level {levels.level_for(a)})."
    elif ctx.sub == "set-level":
        n = levels.need(int(o["level"])) if int(o["level"]) > 0 else 0
        args, done = ["set", t, str(n)], f"✅ <@{t}> is now **Level {int(o['level'])}** ({n} messages)."
    elif ctx.sub == "remove":
        args, done = ["sub", t, str(int(o["amount"]))], f"✅ Took **{int(o['amount'])}** messages from <@{t}>."
    else: return ctx.reply(eph("Unknown option."))
    defer(ctx.inter, ctx.reply_raw)
    def go():
        try:
            r = subprocess.run(["python3", f"{D}/lb_admin.py"] + args, cwd=D, capture_output=True, text=True, timeout=180)
            out = (r.stdout or "").strip().splitlines()
            txt = f"{done}\nBackup saved, leaderboard refreshed.\n`{out[0] if out else 'done'}`" if r.returncode == 0 else f"⚠️ Something went wrong (exit {r.returncode})."
        except Exception as e: txt = f"⚠️ Something went wrong: {type(e).__name__}"
        dapi.edit_original(ctx.inter, {"content": txt, "allowed_mentions": NOPING})
    bg(go)


# ---------- add role ----------
STAFF_ROLE_IDS = {
    "1577842508099100813",   # 👑 Owner
    "1477990595736899634",   # 👑 Admin
    "1572407906169782353",   # 🛡️ Moderator
    "1572407907427815599",   # ⭐ Helper
    "1572431172133453844",   # 🧪 Full Access
    "1572705372140212324",   # 🧪 Admin View
}


def _is_staff_role(role):
    """Staff / special roles that the test account may never receive."""
    rid = str(role.get("id") or "")
    if rid in STAFF_ROLE_IDS:
        return True
    try:
        import role_manage as rm
        if rm.is_staff_role(role):
            return True
    except Exception:
        pass
    name = (role.get("name") or "").casefold()
    return "full access" in name or "admin view" in name


def _role_by_id(roles, rid):
    rid = str(rid)
    return next((r for r in (roles or []) if str(r.get("id")) == rid), None)


def _grok_top_pos(roles):
    me = req("GET", f"/guilds/{G}/members/{BOT_ID}") or {}
    ids = {str(x) for x in (me.get("roles") or [])}
    pos = []
    for r in roles or []:
        if str(r.get("id")) in ids:
            try:
                pos.append(int(r.get("position") or 0))
            except (TypeError, ValueError):
                pass
    return max(pos) if pos else 0


def cmd_add(ctx, audit_reason="Owner /add command"):
    """Owner-only: give any role to a member, with role_manage.py safety checks."""
    target_id = str(ctx.o.get("member") or "")
    role_id = str(ctx.o.get("role") or "")
    if not target_id or not role_id:
        return ctx.reply(eph("Pick a member and a role."))
    if role_id == str(G):
        return ctx.reply(eph("I can't change **@everyone**."))
    try:
        all_roles = req("GET", f"/guilds/{G}/roles") or []
    except Exception:
        return ctx.reply(eph("I couldn't load the server roles right now. Please try again."))
    role = _role_by_id(all_roles, role_id)
    if not role:
        return ctx.reply(eph("I can't find that role."))
    name = (role.get("name") or "role").strip() or "role"
    if role.get("managed"):
        return ctx.reply(eph(f"I can't give **{name}** — that role is managed by a bot or integration."))
    try:
        grok_top = _grok_top_pos(all_roles)
    except Exception:
        return ctx.reply(eph("I couldn't look up roles right now. Please try again."))
    try:
        pos = int(role.get("position") or 0)
    except (TypeError, ValueError):
        pos = 0
    if pos >= grok_top:
        return ctx.reply(eph(f"I can't give **{name}** because it's at or above my highest role."))
    try:
        member = req("GET", f"/guilds/{G}/members/{target_id}") or {}
    except dapi.HTTPErr as e:
        if e.code == 404:
            return ctx.reply(eph("I can't find that member in the server."))
        return ctx.reply(eph("I couldn't look up that member right now. Please try again."))
    except Exception:
        return ctx.reply(eph("I couldn't look up that member right now. Please try again."))
    user = member.get("user") or {}
    if user.get("bot") or target_id in BOTS or target_id == BOT_ID:
        return ctx.reply(eph("Bots cannot be given roles with /add."))
    have = {str(x) for x in (member.get("roles") or [])}
    if role_id in have:
        return ctx.reply(eph(f"<@{target_id}> already has <@&{role_id}>."))
    try:
        req("PUT", f"/guilds/{G}/members/{target_id}/roles/{role_id}",
            reason=audit_reason)
    except dapi.HTTPErr as e:
        msg = ("I don't have permission to do that (their role may be higher than mine)." if e.code == 403 else
               "They aren't in the server." if e.code == 404 else f"Discord said no ({e.code}).")
        return ctx.reply(eph(f"⚠️ {msg}"))
    except Exception:
        return ctx.reply(eph("Something went wrong giving that role. Please try again."))
    return ctx.reply(eph(f"✅ Gave <@{target_id}> the <@&{role_id}> role."))


def cmd_add_named(ctx, name):
    """Route /add-<slug> through cmd_add with the mapped role id."""
    ctx.o["role"] = ADD_ROLE_COMMANDS[name]
    return cmd_add(ctx, audit_reason=f"Owner /{name} command")


# ---------- add moderator ----------
def cmd_add_moderator(ctx):
    """Owner-only: give 🛡️ Moderator to a member. Never the test account or bots."""
    target_id = str(ctx.o.get("member") or "")
    if not target_id:
        return ctx.reply(eph("Pick a member to make a Moderator."))
    try:
        member = req("GET", f"/guilds/{G}/members/{target_id}") or {}
    except dapi.HTTPErr as e:
        if e.code == 404:
            return ctx.reply(eph("I can't find that member in the server."))
        return ctx.reply(eph("I couldn't look up that member right now. Please try again."))
    except Exception:
        return ctx.reply(eph("I couldn't look up that member right now. Please try again."))
    user = member.get("user") or {}
    if user.get("bot") or target_id in BOTS or target_id == BOT_ID:
        return ctx.reply(eph("Bots cannot be given the Moderator role."))
    roles = {str(x) for x in (member.get("roles") or [])}
    if MOD_ROLE in roles:
        return ctx.reply(eph(f"<@{target_id}> already has 🛡️ Moderator."))
    try:
        req("PUT", f"/guilds/{G}/members/{target_id}/roles/{MOD_ROLE}",
            reason="Owner /add-moderator command")
    except dapi.HTTPErr as e:
        msg = ("I don't have permission to do that (their role may be higher than mine)." if e.code == 403 else
               "They aren't in the server." if e.code == 404 else f"Discord said no ({e.code}).")
        return ctx.reply(eph(f"⚠️ {msg}"))
    except Exception:
        return ctx.reply(eph("Something went wrong giving that role. Please try again."))
    return ctx.reply(eph(f"✅ Gave <@{target_id}> the 🛡️ Moderator role."))


# ---------- recruiter invites ----------
def cmd_generate_recruiter(ctx):
    """Owner-only in #admin-chat: issue a fresh 14-day personal recruiter invite."""
    if ctx.channel != ADMIN_CHAT:
        return ctx.reply(eph(f"Use /generate-recruiter in <#{ADMIN_CHAT}>."))
    member_opt = ctx.o.get("member")
    target_id = str(member_opt or ctx.uid)
    try:
        import personal_invites
        url, dm_sent = personal_invites.issue_personal_invite(
            target_id, force=True, dm=bool(member_opt)
        )
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "generate-recruiter error", type(e).__name__, str(e)[:200], flush=True)
        return ctx.reply(eph("I couldn't generate a recruiter link right now. Please try again."))
    if not url:
        return ctx.reply(eph("I couldn't generate a recruiter link right now. Please try again."))
    if member_opt:
        if dm_sent:
            text = (
                f"🔗 Generated a new 14-day recruiter link for <@{target_id}> and DM'd it to them:\n"
                f"{url}"
            )
        else:
            text = (
                f"🔗 Generated a new 14-day recruiter link for <@{target_id}>, but their DMs are closed — "
                f"you can send it to them directly:\n{url}"
            )
    else:
        text = (
            f"🔗 Generated a new 14-day recruiter link for you:\n{url}\n"
            "*(Tip: use `/generate-recruiter member:@user` to make and DM one for them.)*"
        )
    return ctx.reply(pub(content=text))


# ---------- permanent role invites ----------
def cmd_invite_role(ctx, name):
    """Owner-only in any channel: show the one permanent never-expiring invite for a role."""
    display = INVITE_ROLE_DISPLAY.get(name) or name
    role_id = INVITE_ROLE_COMMANDS[name]
    try:
        url = role_invites.get_or_create_role_invite(role_id)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "invite-role error", name, type(e).__name__, str(e)[:200], flush=True)
        return ctx.reply(eph("I couldn't get that invite link right now. Please try again."))
    if not url:
        return ctx.reply(eph("I couldn't get that invite link right now. Please try again."))
    return ctx.reply(eph(
        f"🔗 Permanent invite link for **{display}** — never expires, unlimited uses, one link for this role:\n{url}"
    ))


# ---------- routing ----------
class Ctx:

    def __init__(self, inter, reply, uid, member):
        self.inter, self.reply_raw, self.uid, self.member = inter, reply, uid, member
        self.data = inter.get("data") or {}
        self.sub, self.o = opts_of(self.data)
        self.channel = str(inter.get("channel_id") or (inter.get("channel") or {}).get("id"))
        self.admin = is_admin(uid, member)

    def reply(self, data, typ=4):
        return self.reply_raw(self.inter, data, typ=typ)


MOD = ("ban", "kick", "timeout", "untimeout", "warn", "warnings", "clearwarnings", "purge", "slowmode", "lock", "unlock", "massmove")


HQ_MEMBER_COMMANDS = ("ban", "kick", "timeout", "untimeout", "warn", "warnings", "clearwarnings")


def _hq_target(ctx, name):
    """Turn Ghost HQ's string `user` option into a verified member id of The Ghost Community. Returns an error text or None."""
    import hq_members
    tid, err = hq_members.resolve(ctx.o.get("user"))
    if err: return err
    try:
        req("GET", f"/guilds/{G}/members/{tid}")
    except dapi.HTTPErr as e:
        if e.code in (400, 404):
            # Not (or no longer) in the server: bans and warning records still work for a real Discord account.
            if name in ("ban", "warnings", "clearwarnings"):
                try:
                    req("GET", f"/users/{tid}")
                except dapi.HTTPErr as e2:
                    return "That isn't a valid user ID." if e2.code in (400, 404) else f"Discord said no ({e2.code}). Try again."
            else:
                return "That user isn't in Ghost Squad 👻." if e.code == 404 else "That isn't a valid user ID."
        else:
            return f"Discord said no ({e.code}). Try again."
    ctx.o["user"] = tid
    return None


def handle_command(inter, reply, uid, member, name):
    if name not in NAMES: return False
    import hq_pick
    refusal = hq_pick.squad_refusal(inter)  # admin commands only work in Ghost HQ
    if refusal:
        reply(inter, eph(refusal)); return True
    if not pwguard.guard(inter, reply, name): return True
    ctx = Ctx(inter, reply, uid, member)
    # /add and every /add-* are Owner-level (Mark, 👑 Owner role, or the HQ test account).
    if name == "add" or name in ADD_ROLE_COMMANDS:
        import ghost_hq
        if not ghost_hq.is_hq_owner(uid, inter):
            ctx.reply(eph("Only the server Owner can use this command."))
            return True
    elif name not in PUBLIC_SLASH_COMMANDS and not _owner_ok(uid, inter):
        ctx.reply(eph("Only the server Owner can use this command."))
        return True
    if inter.get("_origin_guild") == dapi.ADMIN_GUILD and name in HQ_MEMBER_COMMANDS:
        err = _hq_target(ctx, name)  # Ghost HQ: STRING member option (autocomplete / pasted ID / mention)
        if err:
            ctx.reply(eph("⚠️ " + err))
            return True
    if name == "coinflip": cmd_coinflip(ctx)
    elif name == "roll": cmd_roll(ctx)
    elif name == "count" or name.startswith("counting-"): cmd_counting(ctx, name)
    elif name == "giveaway": cmd_giveaway(ctx)
    elif name == "avatar": cmd_avatar(ctx)
    elif name == "banner": cmd_banner(ctx)
    elif name == "server": cmd_server(ctx)
    elif name == "userinfo": cmd_userinfo(ctx)
    elif name == "analytics": cmd_analytics(ctx)
    elif name in MOD: cmd_mod(ctx, name)
    elif name == "poll": cmd_poll(ctx)
    elif name == "say": cmd_say(ctx)
    elif name == "post-embed": cmd_post_embed(ctx)
    elif name.startswith("sticky-"): cmd_sticky(ctx, name)
    elif name == "faq" or name.startswith("faq-"): cmd_faq(ctx, name)
    elif name == "add": cmd_add(ctx)
    elif name == "add-moderator": cmd_add_moderator(ctx)
    elif name in ADD_ROLE_COMMANDS: cmd_add_named(ctx, name)
    elif name == "generate-recruiter": cmd_generate_recruiter(ctx)
    elif name in INVITE_ROLE_COMMANDS: cmd_invite_role(ctx, name)
    elif name.startswith("farewell-") or name.startswith("boost-"): cmd_alerts(ctx, name)
    elif name.startswith("join-roles-"): cmd_join_roles(ctx, name)
    elif name == "xp": cmd_xp(ctx)
    else: return False
    return True


def handle_component(inter, reply, uid):
    cid = (inter.get("data") or {}).get("custom_id", "")
    if cid.startswith("gw:"): gw_button(inter, reply, uid, cid[3:]); return True
    if cid.startswith("poll:"):
        _, pid, idx = cid.split(":", 2); poll_button(inter, reply, uid, pid, idx); return True
    return False


def autocomplete(inter, reply):
    data = inter.get("data") or {}; name = data.get("name")
    sub, _ = opts_of(data)
    flat = data.get("options") or []
    if flat and flat[0].get("type") == 1: flat = flat[0].get("options") or []
    focused = next((x for x in flat if x.get("focused")), {}); q = str(focused.get("value") or "").lower()
    uid, member = dapi.clicker(inter)
    choices = []
    if name in ("faq", "faq-remove"):
        choices = faq_choices(q)
    elif name == "giveaway" and is_admin(uid, member):
        for gid, g in sorted(load(GW, {}).items(), key=lambda kv: -kv[1].get("created", 0)):
            if sub in ("end", "cancel") and (g.get("ended") or g.get("cancelled")): continue
            if sub == "reroll" and (not g.get("ended") or g.get("cancelled")): continue
            label = f"{g['prize']} ({'cancelled' if g.get('cancelled') else 'ended' if g.get('ended') else 'running'}, {len(g.get('entrants') or [])} entries)"
            if q in label.lower() or q in gid: choices.append({"name": label[:100], "value": gid})
    elif name == "poll" and is_admin(uid, member):
        for pid, p in sorted(load(POLLS, {}).items(), key=lambda kv: -kv[1].get("created", 0)):
            if p.get("ended"): continue
            if q in p["question"].lower() or q in pid: choices.append({"name": p["question"][:100], "value": pid})
    reply(inter, {"choices": choices[:25]}, typ=8)


# ---------- gateway hooks ----------
def on_message(d):
    if str(d.get("guild_id")) != G: return
    try: counting_message(d)
    except Exception as e: print("counting error", type(e).__name__, str(e)[:120], flush=True)
    try: sticky_message(d)
    except Exception as e: print("sticky error", type(e).__name__, str(e)[:120], flush=True)


_started = False


def start():
    global _started
    if _started: return
    _started = True
    threading.Thread(target=gw_loop, daemon=True).start()
    if not load(BOOST, {}).get("seeded"): bg(boost_seed)


if __name__ == "__main__":
    import sys
    if "--register" in sys.argv:
        names = [a for a in sys.argv[1:] if not a.startswith("--")]
        for n, i in register(names or None): print(n, i, flush=True)
