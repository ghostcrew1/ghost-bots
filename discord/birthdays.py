"""🎂 Birthdays + hidden age check (Dec 14, 2026).

- #✅│verify: after "✅ I'm 13 or older" the member gets a private step (birthday shoutouts) with
  🟢 Add my birthday (modal: month / day / year) and 🔴 No thanks. Verify access (👻 Ghost) is granted
  after this step either way (server_verify.finish_verify).
- /birthday set (Ghost Squad member command): add or change it later, same rules.
- Rules: under 13 by the date -> same as the 🚫 I'm under 13 button (server_verify.handle_under15 rules:
  Owner/staff/bots and already-verified members are never kicked) + Ghost HQ staff log.
  Invalid / obviously fake date (future, age over 100) -> asked once to re-enter.
- Stored on the permanent member record (member_records.json, users[uid]["birthday"]).
  Public record: month + day only. Staff /record: full date + current age (computed every time).
- Daily ~9 AM ET (railway/scheduler.py: python3 birthdays.py --daily): shoutout in Ghost Squad #💬│text-chat
  (no age) + 🎂 Birthday role for the day; removed the next day. Feb 29 birthdays are celebrated Feb 28 in non-leap years.
No tokens are stored or logged.
"""
import sys; sys.path.insert(0, '/data/discord')
import datetime as dt, json, os, threading, time

D = "/data/discord"
G = "1465029066401779815"
OWNER = "1516119617980989466"
GENERAL = "1465047758410088701"          # Ghost Squad #💬│text-chat
HQ_STAFF_LOG = "1577838386172002369"     # Ghost HQ #🔨ban-kick-timeout-log
STATE_FILE = f"{D}/birthdays_state.json"
ROLE_NAME = "🎂 Birthday"
ROLE_COLOR = 0xFF69B4
MIN_AGE = 13
MAX_AGE = 100
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
_MONTH_ALIASES = {m.lower(): i + 1 for i, m in enumerate(MONTHS)}
_MONTH_ALIASES.update({m[:3].lower(): i + 1 for i, m in enumerate(MONTHS)})
_MONTH_ALIASES["sept"] = 9
CMD = {"name": "birthday", "type": 1, "dm_permission": False, "description": "Birthday shoutouts in Ghost Squad 👻",
       "options": [{"type": 1, "name": "set", "description": "Add or change your birthday (only month + day are shown publicly)",
                    "options": [
                        {"type": 4, "name": "month", "description": "Month", "required": True,
                         "choices": [{"name": m, "value": i + 1} for i, m in enumerate(MONTHS)]},
                        {"type": 4, "name": "day", "description": "Day (1-31)", "required": True, "min_value": 1, "max_value": 31},
                        {"type": 4, "name": "year", "description": "Year you were born (never shown publicly)", "required": True,
                         "min_value": 1900, "max_value": 2100}]}]}

STEP_TEXT = ("🎂 **One last step: birthday shoutouts!**\n"
             "Add your birthday and Grok will give you a happy birthday shoutout and the 🎂 Birthday role on your day. "
             "Only the month and day are ever shown publicly.\n"
             "Either button finishes verification and unlocks the server.")
INVALID_TEXT = "⚠️ That date doesn't look right. Please check the month, day and year and try once more."
api = None   # tests replace; defaults to dapi.req


def _api(*a, **k):
    if api is not None:
        return api(*a, **k)
    import dapi
    return dapi.req(*a, **k)


def today_et():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        return dt.date.today()


# ---------------------------------------------------------------- date logic
def parse_month(v):
    s = str(v or "").strip().lower().rstrip(".")
    if s.isdigit():
        n = int(s)
        return n if 1 <= n <= 12 else None
    return _MONTH_ALIASES.get(s)


def _int(v):
    s = str(v if v is not None else "").strip()
    return int(s) if s.isdigit() else None


def age_on(year, month, day, today):
    """Whole years old on 'today' (Feb 29 birthdays count from Mar 1 in non-leap years)."""
    a = today.year - year
    if (today.month, today.day) < (month, day):
        a -= 1
    return a


def check(month, day, year, today=None):
    """Return (status, info). status: 'ok' (info = dict), 'under13' (info = dict), 'invalid' (info = reason)."""
    today = today or today_et()
    m, d, y = parse_month(month), _int(day), _int(year)
    if not m or not d or not y:
        return "invalid", "missing or not a number"
    try:
        born = dt.date(y, m, d)
    except ValueError:
        return "invalid", "no such date"
    if born > today:
        return "invalid", "in the future"
    a = age_on(y, m, d, today)
    if a > MAX_AGE:
        return "invalid", "age over 100"
    info = {"month": m, "day": d, "year": y, "age": a}
    if a < MIN_AGE:
        return "under13", info
    return "ok", info


def month_day_text(b):
    return f"{MONTHS[int(b['month']) - 1]} {int(b['day'])}"


def public_line(uid):
    b = get(uid)
    return f"🎂 Birthday: **{month_day_text(b)}**" if b else None


def staff_line(uid, today=None):
    b = get(uid)
    if not b:
        try:
            import member_records
            if ((member_records.load().get("users") or {}).get(str(uid)) or {}).get("birthday_declined"):
                return "🎂 Birthday: declined"
        except Exception:
            pass
        return "🎂 Birthday: not set"
    a = age_on(int(b["year"]), int(b["month"]), int(b["day"]), today or today_et())
    return f"🎂 Birthday: **{month_day_text(b)}, {int(b['year'])}** • age **{a}**"


def is_birthday_today(b, today):
    m, d = int(b["month"]), int(b["day"])
    if (m, d) == (today.month, today.day):
        return True
    leap = today.year % 4 == 0 and (today.year % 100 != 0 or today.year % 400 == 0)
    return (m, d) == (2, 29) and not leap and (today.month, today.day) == (2, 28)


# ---------------------------------------------------------------- storage (permanent member record)
def get(uid):
    import member_records as M
    u = M.load()["users"].get(str(uid)) or {}
    b = u.get("birthday")
    return b if isinstance(b, dict) and b.get("month") else None


def save(uid, info, source):
    import member_records as M
    rec = {"month": info["month"], "day": info["day"], "year": info["year"], "set_at": time.time(), "source": source}
    def fn(d):
        u = M._user(d, uid); u["birthday"] = rec; u.pop("birthday_declined", None)
    M._mutate(fn)
    return rec


def all_birthdays():
    import member_records as M
    out = {}
    for uid, u in (M.load().get("users") or {}).items():
        b = u.get("birthday")
        if isinstance(b, dict) and b.get("month"):
            out[uid] = b
    return out


# ---------------------------------------------------------------- UI payloads
def _row(*c):
    return {"type": 1, "components": list(c)}


def step_payload(flow="v", attempt=1):
    btns = [{"type": 2, "style": 3, "label": "🎂 Add my birthday", "custom_id": f"bday:add:{flow}:{attempt}"}]
    if flow == "v":
        btns.append({"type": 2, "style": 4, "label": "No thanks", "custom_id": "bday:skip:v"})
    return {"flags": 64, "content": STEP_TEXT if attempt == 1 else INVALID_TEXT, "components": [_row(*btns)],
            "allowed_mentions": {"parse": []}}


def modal(flow="v", attempt=1):
    def ti(cid, label, ph, mx):
        return _row({"type": 4, "custom_id": cid, "label": label, "style": 1, "required": True, "placeholder": ph,
                     "min_length": 1, "max_length": mx})
    return {"custom_id": f"bday:m:{flow}:{attempt}", "title": "🎂 Your birthday",
            "components": [ti("month", "Month (1-12 or name)", "e.g. 7 or July", 9),
                           ti("day", "Day", "e.g. 14", 2),
                           ti("year", "Year you were born (never shown)", "e.g. 2008", 4)]}


def _modal_values(inter):
    vals = {}
    for row in (inter.get("data") or {}).get("components") or []:
        for c in row.get("components") or []:
            vals[c.get("custom_id")] = c.get("value")
    return vals


def _eph(text, **kw):
    d = {"flags": 64, "content": text, "allowed_mentions": {"parse": []}}
    d.update(kw)
    return d


# ---------------------------------------------------------------- HQ log
def hq_log(text):
    try:
        _api("POST", f"/channels/{HQ_STAFF_LOG}/messages",
             {"embeds": [{"title": "🎂 Birthday age check", "description": text[:3900], "color": 0xE74C3C}],
              "allowed_mentions": {"parse": []}})
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "birthday hq log failed", type(e).__name__, flush=True)


def _who(inter, uid):
    u = ((inter.get("member") or {}).get("user") or inter.get("user") or {})
    name = u.get("global_name") or u.get("username") or uid
    return f"{name} (@{u.get('username') or '?'}, {uid})"


# ---------------------------------------------------------------- interaction handlers
def is_ours(inter):
    t = inter.get("type")
    data = inter.get("data") or {}
    if t in (3, 5) and str(data.get("custom_id") or "").startswith("bday:"):
        return True
    return t == 2 and data.get("name") == "birthday"


def handle(inter, reply, uid):
    import server_verify as SV
    uid = str(uid)
    t = inter.get("type")
    data = inter.get("data") or {}
    if t == 2:
        return handle_command(inter, reply, uid)
    parts = str(data.get("custom_id") or "").split(":")
    kind = parts[1] if len(parts) > 1 else ""
    flow = parts[2] if len(parts) > 2 else "v"
    attempt = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 1
    if kind == "skip":
        res = SV.finish_verify(inter, reply, uid)
        if flow == "v":
            try:
                import member_records as M
                M._mutate(lambda d: M._user(d, uid).__setitem__("birthday_declined", True))
            except Exception as e:
                print("birthday declined flag failed", type(e).__name__, flush=True)
        return res
    if kind == "add":
        return reply(inter, modal(flow, attempt), typ=9)
    if kind == "m":
        v = _modal_values(inter)
        return submit(inter, reply, uid, v.get("month"), v.get("day"), v.get("year"), flow, attempt)
    return reply(inter, _eph("That button is no longer active."))


def handle_command(inter, reply, uid):
    if str(inter.get("guild_id") or "") != G:
        return reply(inter, _eph("/birthday works in Ghost Squad 👻."))
    sub = ((inter.get("data") or {}).get("options") or [{}])[0]
    opts = {o["name"]: o.get("value") for o in sub.get("options") or []}
    return submit(inter, reply, uid, opts.get("month"), opts.get("day"), opts.get("year"), "c", 1)


def submit(inter, reply, uid, month, day, year, flow, attempt):
    import server_verify as SV
    status, info = check(month, day, year)
    if status == "invalid":
        print(time.strftime("%H:%M:%S"), "birthday invalid", uid, info, "attempt", attempt, flush=True)
        if attempt < 2:
            return reply(inter, step_payload(flow, 2))
        if flow == "v":
            return SV.finish_verify(inter, reply, uid, note="⚠️ That date still didn't look right, so no birthday was saved. You can add it later with /birthday set.")
        return reply(inter, _eph("⚠️ That date still doesn't look right, so nothing was saved. Try /birthday set again when you're ready."))
    if status == "under13":
        return under13(inter, reply, uid, info, flow)
    if flow != "v":
        save(uid, info, "command")
    md = month_day_text(info)
    if flow == "v":
        res = SV.finish_verify(inter, reply, uid, note=f"🎂 Birthday saved: **{md}**. You'll get a shoutout on your day!")
        try:
            save(uid, info, "verify")          # birthday saved after 👻 Ghost is granted
        except Exception as e:
            print("birthday save after verify failed", type(e).__name__, flush=True)
        return res
    return reply(inter, _eph(f"🎂 Birthday saved: **{md}**. Only the month and day are shown publicly. You'll get a shoutout on your day!"))


def under13(inter, reply, uid, info, flow):
    """Same rule as the 🚫 I'm under 13 button (server_verify.handle_under15): notice + kick for a not-yet-verified
    member; Owner/staff/bots and already-verified members are never kicked. Nothing is saved. HQ staff log either way."""
    import server_verify as SV
    import verify as V
    member = inter.get("member") or {}
    protected = SV.is_protected(uid, member)
    verified = V.ghost_id() in {str(r) for r in (member.get("roles") or [])}
    if protected:
        action = "no action (Owner/staff test)"
    elif verified:
        action = "no automatic kick (already a verified member) - please review"
    else:
        action = "removed (kicked) like the 🚫 I'm under 13 button"
    hq_log(f"**Member:** {_who(inter, uid)}\n**Entered birthday:** {month_day_text(info)}, {info['year']} (age {info['age']})\n"
           f"**Where:** {'#✅│verify birthday step' if flow == 'v' else '/birthday set'}\n**Result:** {action}")
    return SV.handle_under15(inter, reply, uid)


# ---------------------------------------------------------------- daily shoutout + role
def load_state():
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        return {}


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE_FILE)


def ensure_role():
    st = load_state()
    rid = st.get("role")
    roles = _api("GET", f"/guilds/{G}/roles", max_wait=60) or []
    if rid and any(str(r["id"]) == str(rid) for r in roles):
        return str(rid)
    for r in roles:
        if r.get("name") == ROLE_NAME:
            rid = str(r["id"]); break
    else:
        r = _api("POST", f"/guilds/{G}/roles", {"name": ROLE_NAME, "color": ROLE_COLOR, "hoist": True, "mentionable": False,
                                                 "permissions": "0"}, reason="🎂 Birthday role (birthday shoutouts)")
        rid = str(r["id"])
    st = load_state(); st["role"] = rid; save_state(st)
    return rid


def shoutout_text(uids):
    who = ", ".join(f"<@{u}>" for u in uids)
    if len(uids) == 1:
        return f"🎂🎉 **Happy birthday, {who}!** 🎉🎂\nThe whole Ghost Squad 👻 hopes you have an awesome day! Drop some birthday wishes below! 🥳"
    return f"🎂🎉 **Happy birthday to {who}!** 🎉🎂\nThe whole Ghost Squad 👻 hopes you all have an awesome day! Drop some birthday wishes below! 🥳"


def daily(today=None, dry=False):
    today = today or today_et()
    rid = ensure_role() if not dry else "ROLE"
    members = _api("GET", f"/guilds/{G}/members?limit=1000", max_wait=60) or []
    by_id = {str(m["user"]["id"]): m for m in members if not (m.get("user") or {}).get("bot")}
    bdays = all_birthdays()
    todays = sorted(u for u, b in bdays.items() if u in by_id and is_birthday_today(b, today))
    removed, added = [], []
    for u, m in by_id.items():
        if rid in [str(r) for r in m.get("roles") or []] and u not in todays:
            if not dry:
                _api("DELETE", f"/guilds/{G}/members/{u}/roles/{rid}", reason="🎂 Birthday is over", max_wait=30)
            removed.append(u)
    for u in todays:
        if rid not in [str(r) for r in by_id[u].get("roles") or []]:
            if not dry:
                _api("PUT", f"/guilds/{G}/members/{u}/roles/{rid}", reason="🎂 Happy birthday!", max_wait=30)
            added.append(u)
    st = load_state()
    posted = False
    if todays and st.get("last_post") != today.isoformat():
        if not dry:
            _api("POST", f"/channels/{GENERAL}/messages", {"content": shoutout_text(todays), "allowed_mentions": {"users": todays}})
            st = load_state(); st["last_post"] = today.isoformat(); save_state(st)
        posted = True
    out = {"date": today.isoformat(), "birthdays": len(todays), "role_added": len(added), "role_removed": len(removed), "posted": posted}
    print("birthdays daily:", json.dumps(out), flush=True)
    return out


def register(app_id=None):
    import dapi
    return dapi.req("POST", f"/applications/{app_id or dapi.APP}/guilds/{G}/commands", CMD, max_wait=30)


if __name__ == "__main__":
    import bot_env; bot_env.inherit_discord_tokens()
    if "--daily" in sys.argv:
        daily(dry="--dry-run" in sys.argv)
    elif "--register" in sys.argv:
        r = register(); print("registered /birthday", r.get("id"))
    elif "--role" in sys.argv:
        print("role", ensure_role())
