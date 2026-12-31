#!/usr/bin/env python3
"""2-day early-leave alert (Dec 12, 2026).

When a HUMAN member leaves Ghost Squad within 48 hours of joining, post an alert in Ghost HQ
#\U0001f44b\u2502new-members (where join alerts are logged) with their name, @username, user ID, how long they stayed,
and a ready-to-copy feedback DM (with @1mark2evans0 and https://discord.gg/rVfzrECPM7) so Mark can DM them himself.
Discord does not let bots DM people who left the server, so nothing is DM'd automatically.

Join times: early_leave.json {"joins": {uid: {"joined_at": ts, "username":..., "display":...}}} is written on
GUILD_MEMBER_ADD and seeded from current Ghost Squad members' joined_at on startup. Fallbacks on leave: the event's
joined_at (if present) and the latest 'join' event in member_records.json. Unknown join time -> no alert.
Kicked or banned members (audit log action 20 kick / 22 ban within the last 2 minutes, e.g. under-13 kicks) are skipped.
Never prints tokens.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import datetime, fcntl, json, os, time, urllib.request, urllib.error

D = "/data/discord"
FILE = f"{D}/early_leave.json"
RECORDS = f"{D}/member_records.json"
SQUAD = "1465029066401779815"
HQ = "1577836105427066923"
NEW_MEMBERS_CH = "1578588713997307977"   # Ghost HQ #U0001f44b│new-members
WINDOW = 48 * 3600
MOD_WINDOW = 120                          # kick/ban audit entry this close to the leave = removed by staff/bot
OWNER_USERNAME = "@1mark2evans0"
INVITE = "https://discord.gg/rVfzrECPM7"
EPOCH = 1420070400000


def channel_id():
    try:
        import ghost_hq
        return ghost_hq.ch("new_members") or NEW_MEMBERS_CH
    except Exception:
        return NEW_MEMBERS_CH


class _Lock:
    def __enter__(self):
        self.f = open(FILE + ".lock", "w"); fcntl.flock(self.f, fcntl.LOCK_EX); return self
    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN); self.f.close()


def _load(path=None):
    try:
        with open(path or FILE) as f:
            d = json.load(f)
        if not isinstance(d, dict): d = {}
    except Exception:
        d = {}
    d.setdefault("joins", {}); d.setdefault("alerted", {})
    return d


def _save(d):
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1, ensure_ascii=False); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, FILE)


def parse_ts(v):
    if v is None or v == "": return None
    if isinstance(v, (int, float)): return float(v) if v > 0 else None
    try:
        dt = datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        if dt.tzinfo is None: dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _names(member):
    u = member.get("user") or {}
    username = u.get("username") or ""
    display = member.get("nick") or u.get("global_name") or username
    return username, display


def record_join(member):
    """GUILD_MEMBER_ADD in Ghost Squad: remember this join time (latest join wins)."""
    if str(member.get("guild_id") or SQUAD) != SQUAD: return False
    u = member.get("user") or {}; uid = str(u.get("id") or "")
    if not uid or u.get("bot"): return False
    ts = parse_ts(member.get("joined_at")) or time.time()
    username, display = _names(member)
    with _Lock():
        d = _load()
        d["joins"][uid] = {"joined_at": ts, "username": username, "display": display}
        _save(d)
    return True


def seed(members):
    """Startup: store joined_at for every current human Ghost Squad member (Discord is the source of truth)."""
    n = 0
    with _Lock():
        d = _load()
        for m in members or []:
            u = m.get("user") or {}; uid = str(u.get("id") or "")
            ts = parse_ts(m.get("joined_at"))
            if not uid or u.get("bot") or ts is None: continue
            username, display = _names(m)
            d["joins"][uid] = {"joined_at": ts, "username": username, "display": display}; n += 1
        d["seeded_at"] = time.time()
        _save(d)
    return n


def seed_from_guild():
    try:
        import member_records
        n = seed(list(member_records.iter_squad_members()))
        print(time.strftime("%H:%M:%S"), "early-leave join times seeded:", n, flush=True)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "early-leave seed failed", type(e).__name__, str(e)[:200], flush=True)


def _records_latest_join(uid):
    """Latest Ghost Squad 'join' event for uid in member_records.json, or None."""
    try:
        with open(RECORDS) as f:
            u = (json.load(f).get("users") or {}).get(str(uid)) or {}
    except Exception:
        return None
    best = None
    for e in u.get("events") or []:
        if e.get("kind") != "join": continue
        if str(e.get("guild") or SQUAD) != SQUAD: continue
        t = parse_ts(e.get("ts"))
        if t is not None and (best is None or t > best): best = t
    return best


def join_time(uid, event=None):
    """Most recent join time we know for uid (stored join, event joined_at, member_records), or None."""
    cands = []
    rec = (_load()["joins"].get(str(uid)) or {}).get("joined_at")
    if rec: cands.append(float(rec))
    ev = parse_ts((event or {}).get("joined_at"))
    if ev: cands.append(ev)
    rj = _records_latest_join(uid)
    if rj: cands.append(rj)
    return max(cands) if cands else None


def format_duration(sec):
    sec = max(0, int(sec))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days: parts.append(f"{days} day" + ("s" if days != 1 else ""))
    if hours: parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if mins and not days: parts.append(f"{mins} minute" + ("s" if mins != 1 else ""))
    if not parts: return "less than a minute"
    return " ".join(parts)


def dm_text(display):
    name = (display or "there").strip() or "there"
    return (f"Hey {name}!\n\n"
            "Thanks for checking out Ghost Squad earlier. We noticed you left pretty quickly — would you mind letting the Owner "
            f"({OWNER_USERNAME}) know why you left or sharing a quick review so we can make the server better?"
            "\n\nNo pressure at all, and you're always welcome back anytime:\n"
            f"{INVITE}")


def command_reply(name=None):
    """/leave-message: the ready-to-copy DM in a code block."""
    return ("📋 Copy and paste this to DM them:\n```\n" + dm_text(name or "there") + "\n```")


CMD = {"name": "leave-message", "type": 1, "dm_permission": False,
       "description": "Get the ready-to-copy feedback DM for someone who left Ghost Squad early",
       "options": [{"type": 3, "name": "name", "description": "Their name (default: there)", "required": False, "max_length": 80}]}


def handle_command(inter, reply, uid):
    """/leave-message (Ghost HQ only; password pop-up unless Mark/👑 Owner — pwguard already ran)."""
    try:
        import ghost_hq
        in_hq = ghost_hq.from_hq(inter) or str(inter.get("_origin_guild") or inter.get("guild_id") or "") == HQ
    except Exception:
        in_hq = str(inter.get("guild_id") or "") == HQ
    if not in_hq:
        return reply(inter, {"content": "🔒 /leave-message only works in Ghost HQ.", "flags": 64, "allowed_mentions": {"parse": []}})
    name = None
    for o in (inter.get("data") or {}).get("options") or []:
        if o.get("name") == "name": name = o.get("value")
    name = str(name).replace("`", "").strip()[:80] if name else None
    return reply(inter, {"content": command_reply(name), "flags": 64, "allowed_mentions": {"parse": []}})


def alert_text(uid, username, display, stayed):
    who = f"@{username}" if username else f"<@{uid}>"
    return (f"🚪 **Early leave** \u2014 **{display or username or uid}** ({who}, ID `{uid}`) left Ghost Squad 👻 "
            f"after **{format_duration(stayed)}** (under 2 days).\n"
            "Discord won't let bots DM people who left, so if you want to ask why they left, copy this and DM them yourself:\n"
            "```\n" + dm_text(display or username) + "\n```")


def _grok_get(path):
    tok = os.environ.get("DISCORD_BOT_TOKEN")
    if not tok: raise RuntimeError("no token")
    r = urllib.request.Request("https://discord.com/api/v10" + path, headers={"Authorization": "Bot " + tok, "User-Agent": "GhostBot (local, 1.0)"})
    return json.loads(urllib.request.urlopen(r, timeout=20).read())


def removed_by_moderation(uid, now=None, get=None):
    """True if the audit log shows a kick (20) or ban (22) of uid in the last MOD_WINDOW seconds."""
    now = now or time.time(); get = get or _grok_get
    for action in (20, 22):
        try:
            data = get(f"/guilds/{SQUAD}/audit-logs?action_type={action}&limit=10")
        except Exception:
            continue
        for e in (data or {}).get("audit_log_entries") or []:
            if str(e.get("target_id")) != str(uid): continue
            ts = ((int(e["id"]) >> 22) + EPOCH) / 1000
            if -30 <= now - ts <= MOD_WINDOW:
                return "kicked" if action == 20 else "banned"
    return None


def _post(channel, text):
    import system_alert
    return system_alert.channel(channel, text=text)


def on_member_remove(d, *, now=None, post=None, mod_check=None, sleep=time.sleep):
    """GUILD_MEMBER_REMOVE: alert HQ #new-members if a human left Ghost Squad within 48h of joining."""
    res = {"alert": False, "reason": None}
    if str(d.get("guild_id") or "") != SQUAD:
        res["reason"] = "other guild"; return res
    u = d.get("user") or {}; uid = str(u.get("id") or "")
    if not uid:
        res["reason"] = "no user"; return res
    if u.get("bot"):
        res["reason"] = "bot"; return res
    now = now or time.time()
    try:
        joined = join_time(uid, d)
        stored = _load()["joins"].get(uid) or {}
        if joined is None:
            res["reason"] = "unknown join time"; return res
        stayed = now - joined
        if stayed >= WINDOW or stayed < -60:
            res["reason"] = "stayed 48h or more"; return res
        if mod_check is None:
            sleep(3)   # give Discord a moment to write the audit entry for kicks/bans
            mod_check = removed_by_moderation
        why = mod_check(uid, now=time.time() if now is None else now)
        if why:
            res["reason"] = why; return res
        username = u.get("username") or stored.get("username") or ""
        display = u.get("global_name") or stored.get("display") or username
        with _Lock():
            st = _load()
            last = st["alerted"].get(uid)
            if last and abs(float(last) - now) < 300:
                res["reason"] = "already alerted"; return res
            st["alerted"][uid] = now
            st["alerted"] = {k: v for k, v in st["alerted"].items() if now - float(v) < 7 * 86400}
            _save(st)
        (post or _post)(channel_id(), alert_text(uid, username, display, stayed))
        res["alert"] = True; res["reason"] = "posted"
    except Exception as e:
        res["reason"] = f"error {type(e).__name__}"
        print(time.strftime("%H:%M:%S"), "early-leave alert error", type(e).__name__, str(e)[:200], flush=True)
    finally:
        try:
            with _Lock():
                st = _load()
                if uid in st["joins"]:
                    st["joins"].pop(uid, None); _save(st)
        except Exception:
            pass
    return res
