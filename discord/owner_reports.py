"""🚨 Confidential member / staff reports -> Owner-only #🔒owner-reports in Ghost HQ.

Any member can privately report another member OR a staff member / admin. The report goes straight to a channel
in Ghost HQ that only the Owner can see. Submitting a report never kicks, bans, times out, mutes or notifies
anybody (the reported person is never contacted), and Admins / Moderators / Helpers cannot see the reports.

Flow (interactions.py routes every component / modal interaction here, after tickets):
  type 3  owner_report_open_modal          -> modal (type 9), answered IMMEDIATELY (a modal can't follow a defer)
  type 5  owner_report_submit_modal        -> report #NNN saved, card posted to #🔒owner-reports, ephemeral confirmation
  type 3  owner_report_reply_modal:<id>    -> (Owner only) reply modal (type 9)
  type 5  owner_report_reply_submit:<id>   -> (Owner only) Grok DMs the reporter privately, card updated
  type 3  owner_report_resolve:<id>        -> (Owner only) card turns green, buttons disabled

State lives in owner_reports.json (override STATE_FILE in tests). No tokens/secrets are stored, logged or printed.
Staff-facing text never names the Owner personally ("the Owner").
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, re, sys, threading, time
from datetime import datetime, timezone

import dapi
from dapi import G, OWNER

D = "/data/discord"
STATE_FILE = f"{D}/owner_reports.json"
HQ_CONFIG = f"{D}/ghost_hq.json"
ADMIN_GUILD = dapi.ADMIN_GUILD  # Ghost HQ

COOLDOWN_SECONDS = 60
PERSON_MAX, STAFF_MAX, DETAILS_MAX, REPLY_MAX = 100, 40, 1000, 1500
CATEGORY_NAME = "🚨 Support & Reports"  # also matches bar-style Support
CATEGORY_ID = "1577908814899060856"
PANEL_CHANNEL_NAME = "🚨│report-a-user"
PANEL_CHANNEL_NAMES = (PANEL_CHANNEL_NAME, "🚨report-a-user")
HQ_CHANNEL_NAME = "🔒│owner-reports"
HQ_CHANNEL_NAMES = (HQ_CHANNEL_NAME, "🔒owner-reports")
HQ_CATEGORY_NAME = "📋 Logs & Alerts"  # also matches bar-style Logs
HQ_CATEGORY_ID = "1577838380203380808"
INFO_CATEGORY_NAME = "📌 Info"  # also matches bar-style Info
INFO_CATEGORY_ID = "1465048492652363952"
PROBLEM_CHANNEL_ID = "1577901949272203267"  # existing report-a-problem
GROK_ROLE = "1572387840774381639"            # Grok (bot role) in The Ghost Community

OPEN_ID = "owner_report_open_modal"
SUBMIT_ID = "owner_report_submit_modal"
REPLY_OPEN_PREFIX = "owner_report_reply_modal:"
REPLY_SUBMIT_PREFIX = "owner_report_reply_submit:"
RESOLVE_PREFIX = "owner_report_resolve:"
MODAL_TITLE = "Confidential Report to the Owner"
NOT_OWNER_MSG = "⛔ Only the Owner can review these reports."

# Discord permission bits
VIEW, SEND, ADD_REACTIONS, EMBED, ATTACH, HISTORY = 1 << 10, 1 << 11, 1 << 6, 1 << 14, 1 << 15, 1 << 16
MANAGE_MESSAGES = 1 << 13
CREATE_PUBLIC_THREADS, CREATE_PRIVATE_THREADS, SEND_IN_THREADS = 1 << 35, 1 << 36, 1 << 38

COLOR_PANEL, COLOR_NORMAL, COLOR_UNSURE, COLOR_STAFF, COLOR_REVIEWED = 0x5865F2, 0xF5B301, 0xF5821F, 0xE5484D, 0x2ECC71

api = dapi.req  # tests replace this; never log request bodies/headers
_LOCK = threading.RLock()


# ---------------------------------------------------------------- state
def _default():
    return {"counter": 0, "category_id": None, "panel_channel_id": None, "panel_message_id": None,
            "problem_channel_id": PROBLEM_CHANNEL_ID, "hq_channel_id": None, "reports": {}, "cooldowns": {}}


def load():
    with _LOCK:
        try:
            with open(STATE_FILE) as f:
                st = json.load(f)
        except Exception:
            st = {}
        d = _default(); d.update(st if isinstance(st, dict) else {})
        return d


def save(st):
    with _LOCK:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, indent=2, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)


def rid_fmt(n):
    return f"{int(n):03d}"


def get_report(rid):
    return (load().get("reports") or {}).get(str(rid))


def hq_channel_id():
    st = load()
    if st.get("hq_channel_id"):
        return str(st["hq_channel_id"])
    try:
        with open(HQ_CONFIG) as f:
            return str(((json.load(f).get("channels") or {}).get("owner_reports")) or "") or None
    except Exception:
        return None


# ---------------------------------------------------------------- text helpers
def _clean_line(s, limit):
    return " ".join(str(s or "").replace("\r", " ").split())[:limit]


def _clean_block(s, limit):
    s = "".join(ch for ch in str(s or "").replace("\r\n", "\n").replace("\r", "\n") if ch == "\n" or ch >= " ")
    return s.strip()[:limit]


def _trim(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _modal_values(inter):
    out = {}
    for row in (inter.get("data") or {}).get("components") or []:
        for c in (row.get("components") or [row.get("component") or {}]):
            if c.get("custom_id"):
                out[c["custom_id"]] = c.get("value") or ""
    return out


def _eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}
    d.update(kw)
    return d


_UNSURE = re.compile(r"\b(not sure|unsure|idk|i don'?t know|dont know|don'?t know|maybe|unknown)", re.I)
_NO = re.compile(r"^\s*(no|nope|nah|n|negative|false)\b|\bnot\s+(an?\s+)?(admin|administrator|staff|mod|moderator|helper|owner)\b", re.I)
_YES = re.compile(r"\b(yes|y|yeah|yep|yup|yea|true|admin|administrator|admins|mod|mods|moderator|staff|helper|owner)\b", re.I)


def staff_level(is_staff):
    """'staff' (looks like Yes / Admin / Mod), 'unsure' (Not sure) or 'no'/'unknown'."""
    s = str(is_staff or "")
    if _NO.search(s):
        return "no"
    if _UNSURE.search(s):
        return "unsure"
    if _YES.search(s):
        return "staff"
    return "unknown"


# ---------------------------------------------------------------- payload builders
def panel_embed():
    return {
        "title": "🚨 Report a Member or Staff",
        "description": ("See something that isn't right? You can **confidentially report any member — or any staff "
                        "member / admin** — for rule breaking, harassment, or abusing their power."),
        "color": COLOR_PANEL,
        "fields": [
            {"name": "🔒 Completely private",
             "value": "Your report goes **directly and privately to the Owner only**, in a channel Admins and Mods cannot see.",
             "inline": False},
            {"name": "🛡️ Nobody is notified or punished",
             "value": "Submitting a report **never kicks, bans, mutes or alerts** the person you report. "
                      "The Owner reviews it personally and decides what to do.",
             "inline": False},
            {"name": "📝 What to include",
             "value": "Who it is, whether they're staff, and what happened — the channel, the time and any proof "
                      "(message links, screenshots) help a lot. The Owner may reply to you by DM, so keep your DMs open.",
             "inline": False},
            {"name": "🎫 Something broken instead?",
             "value": f"For bugs or server problems use <#{PROBLEM_CHANNEL_ID}>.", "inline": False},
        ],
        "footer": {"text": "Ghost Squad 👻 • Confidential reports go to the Owner only"},
    }


def panel_components():
    return [{"type": 1, "components": [
        {"type": 2, "style": 4, "label": "Report a Member or Staff", "emoji": {"name": "🚨"}, "custom_id": OPEN_ID}]}]


def panel_payload():
    return {"embeds": [panel_embed()], "components": panel_components(), "allowed_mentions": {"parse": []}}


def open_modal():
    return {"custom_id": SUBMIT_ID, "title": MODAL_TITLE, "components": [
        {"type": 1, "components": [{"type": 4, "custom_id": "reported_person", "label": "Who are you reporting? (Name or @handle)",
                                    "style": 1, "required": True, "min_length": 1, "max_length": PERSON_MAX}]},
        {"type": 1, "components": [{"type": 4, "custom_id": "is_staff", "label": "Are they an Admin or Staff member?",
                                    "style": 1, "required": True, "min_length": 1, "max_length": STAFF_MAX,
                                    "placeholder": "Yes / No / Not sure"}]},
        {"type": 1, "components": [{"type": 4, "custom_id": "details", "label": "What happened? (Include channel/time/proof)",
                                    "style": 2, "required": True, "min_length": 1, "max_length": DETAILS_MAX}]},
    ]}


def reply_modal(rid):
    return {"custom_id": f"{REPLY_SUBMIT_PREFIX}{rid}", "title": _trim(f"Reply to Reporter — Report #{rid}", 45), "components": [
        {"type": 1, "components": [{"type": 4, "custom_id": "reply", "label": "Your private reply to the reporter", "style": 2,
                                    "required": True, "min_length": 1, "max_length": REPLY_MAX,
                                    "placeholder": "Grok will send this to the reporter by DM."}]}]}


def report_embed(r):
    reviewed = r.get("status") == "reviewed"
    level = staff_level(r.get("is_staff"))
    uid, uname = r.get("user_id"), r.get("username") or "unknown"
    if reviewed:
        color, status = COLOR_REVIEWED, "🟢 Reviewed by the Owner" + (f" • <t:{int(r['resolved_at'])}:R>" if r.get("resolved_at") else "")
    else:
        color = {"staff": COLOR_STAFF, "unsure": COLOR_UNSURE}.get(level, COLOR_NORMAL)
        status = "🟡 Pending Owner Review"
    staff_val = _trim(r.get("is_staff"), 100) or "—"
    if level == "staff":
        staff_val = "🚨 " + staff_val + " — **staff / admin report**"
    elif level == "unsure":
        staff_val = "⚠️ " + staff_val
    fields = [
        {"name": "Reported Person", "value": _trim(r.get("reported_person"), 1024) or "—", "inline": True},
        {"name": "Staff/Admin?", "value": _trim(staff_val, 1024), "inline": True},
        {"name": "Reported By", "value": f"<@{uid}>\n`{uname}` • ID `{uid}`", "inline": False},
        {"name": "Details", "value": _trim(r.get("details"), 1024) or "—", "inline": False},
        {"name": "Status", "value": status, "inline": False},
    ]
    replies = (r.get("replies") or [])[-5:]
    for rp in replies:
        mark = "💬 Reply sent to reporter" if rp.get("dm_ok") else "⚠️ Reply NOT delivered (reporter's DMs are closed)"
        fields.append({"name": _trim(f"{mark} • {datetime.fromtimestamp(rp['ts'], timezone.utc):%b %d, %H:%M} UTC", 256),
                       "value": _trim(rp.get("text"), 1000), "inline": False})
    return {"title": f"🔒 Confidential Report #{r['id']}", "color": color, "fields": fields,
            "footer": {"text": "Confidential • visible to the Owner only • no action was taken automatically"},
            "timestamp": r.get("created_at")}


def report_components(r):
    done = r.get("status") == "reviewed"
    return [{"type": 1, "components": [
        {"type": 2, "style": 2, "label": "Reply to Reporter", "emoji": {"name": "💬"},
         "custom_id": f"{REPLY_OPEN_PREFIX}{r['id']}", "disabled": done},
        {"type": 2, "style": 3, "label": "Reviewed" if done else "Mark Reviewed", "emoji": {"name": "✅"},
         "custom_id": f"{RESOLVE_PREFIX}{r['id']}", "disabled": done}]}]


def report_payload(r):
    # allowed_mentions {} => the <@reporter> text in the card pings nobody
    return {"embeds": [report_embed(r)], "components": report_components(r), "allowed_mentions": {"parse": []}}


def confirm_text(rid):
    return (f"✅ Your confidential report (#{rid}) has been sent privately to the Owner. "
            "No action was taken automatically and the reported person was not notified.")


# ---------------------------------------------------------------- DM to the reporter
def dm_reply_text(rid, text):
    return f"💬 Reply from the Owner regarding your report (#{rid}): {text}"


def dm_reporter(user_id, content):
    """DM the reporter from Grok. True on success, False when DMs are closed / unreachable. Never raises."""
    try:
        ch = api("POST", "/users/@me/channels", {"recipient_id": str(user_id)})
        api("POST", f"/channels/{ch['id']}/messages", {"content": content, "allowed_mentions": {"parse": []}})
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "owner report DM failed", type(e).__name__, flush=True)
        return False


# ---------------------------------------------------------------- Owner gate
def owner_only(uid):
    """STRICT: only the Owner's user id (roles / admin / HQ test accounts do NOT count)."""
    return str(uid) == OWNER


# ---------------------------------------------------------------- handlers
def is_owner_report_interaction(inter):
    cid = (inter.get("data") or {}).get("custom_id") or ""
    return inter.get("type") in (3, 5) and (cid in (OPEN_ID, SUBMIT_ID) or cid.startswith((REPLY_OPEN_PREFIX, REPLY_SUBMIT_PREFIX, RESOLVE_PREFIX)))


def handle_component(inter, reply, uid=None):
    """Route report buttons / modal submits. Returns True when the interaction was one of ours."""
    if not is_owner_report_interaction(inter):
        return False
    t = inter.get("type")
    cid = (inter.get("data") or {}).get("custom_id") or ""
    if uid is None:
        uid, _ = dapi.clicker(inter)
    uid = str(uid)
    if t == 3 and cid == OPEN_ID:
        reply(inter, open_modal(), typ=9)  # immediate: a modal can never follow a defer
    elif t == 5 and cid == SUBMIT_ID:
        _submit(inter, reply, uid)
    else:  # Ghost HQ review actions: the Owner and nobody else
        if not owner_only(uid):
            reply(inter, _eph(NOT_OWNER_MSG))
            return True
        rid = cid.split(":", 1)[1] if ":" in cid else ""
        if cid.startswith(REPLY_OPEN_PREFIX) and t == 3:
            if get_report(rid) is None: reply(inter, _eph("Couldn't find that report."))
            else: reply(inter, reply_modal(rid), typ=9)
        elif cid.startswith(REPLY_SUBMIT_PREFIX) and t == 5:
            _owner_reply(inter, reply, uid, rid)
        elif cid.startswith(RESOLVE_PREFIX) and t == 3:
            _resolve(inter, reply, uid, rid)
    return True


def _cooldown_left(uid, now=None):
    last = (load().get("cooldowns") or {}).get(str(uid))
    if not last:
        return 0
    return max(0, int(COOLDOWN_SECONDS - ((now or time.time()) - float(last)) + 0.999))


def _submit(inter, reply, uid):
    vals = _modal_values(inter)
    person = _clean_line(vals.get("reported_person"), PERSON_MAX)
    is_staff = _clean_line(vals.get("is_staff"), STAFF_MAX)
    details = _clean_block(vals.get("details"), DETAILS_MAX)
    if not person or not is_staff or not details:
        return reply(inter, _eph("Please fill in all three boxes and try again."))
    user = ((inter.get("member") or {}).get("user")) or inter.get("user") or {}
    username = user.get("username") or str(uid)
    hq = hq_channel_id()
    if not hq:
        return reply(inter, _eph("⚠️ Reports aren't set up yet. Please try again later."))
    now = time.time()
    with _LOCK:
        st = load()
        last = (st.get("cooldowns") or {}).get(uid)
        if last and now - float(last) < COOLDOWN_SECONDS:
            return reply(inter, _eph(f"⏳ Please wait {int(COOLDOWN_SECONDS - (now - float(last)) + 0.999)}s before sending another report."))
        st["counter"] = int(st.get("counter") or 0) + 1
        rid = rid_fmt(st["counter"])
        rec = {"id": rid, "user_id": uid, "username": username, "reported_person": person, "is_staff": is_staff,
               "details": details, "created_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
               "status": "pending", "hq_message_id": None, "replies": []}
        st["reports"][rid] = rec
        st["cooldowns"][uid] = now
        save(st)
    try:
        msg = api("POST", f"/channels/{hq}/messages", report_payload(rec))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "owner report HQ post failed", type(e).__name__, flush=True)
        with _LOCK:  # roll back so a failed send doesn't burn a number or the member's cooldown
            st = load()
            st["reports"].pop(rid, None)
            if int(st.get("counter") or 0) == int(rid): st["counter"] = int(rid) - 1
            st["cooldowns"].pop(uid, None)
            save(st)
        return reply(inter, _eph("⚠️ Sorry, your report couldn't be sent right now. Please try again in a minute."))
    with _LOCK:
        st = load()
        if rid in st["reports"]:
            st["reports"][rid]["hq_message_id"] = str(msg["id"])
            save(st)
    reply(inter, _eph(confirm_text(rid)))


def _update_hq_card(r):
    hq = hq_channel_id()
    if not hq or not r.get("hq_message_id"):
        return
    api("PATCH", f"/channels/{hq}/messages/{r['hq_message_id']}", report_payload(r))


def _owner_reply(inter, reply, uid, rid):
    text = _clean_block(_modal_values(inter).get("reply"), REPLY_MAX)
    r = get_report(rid)
    if r is None:
        return reply(inter, _eph("Couldn't find that report."))
    if not text:
        return reply(inter, _eph("Your reply was empty — nothing was sent."))
    ok = dm_reporter(r["user_id"], dm_reply_text(rid, text))
    with _LOCK:
        st = load()
        rec = st["reports"].get(rid)
        if rec is None:
            return reply(inter, _eph("Couldn't find that report."))
        rec.setdefault("replies", []).append({"text": text, "ts": time.time(), "dm_ok": ok})
        save(st)
        r = dict(rec)
    try:
        _update_hq_card(r)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "owner report card update failed", type(e).__name__, flush=True)
    if ok:
        reply(inter, _eph(f"✅ Your reply was sent privately to <@{r['user_id']}> by DM and added to report #{rid}."))
    else:
        reply(inter, _eph(f"⚠️ <@{r['user_id']}> has DMs closed, so the reply couldn't be delivered. It was still saved on report #{rid}."))


def _resolve(inter, reply, uid, rid):
    with _LOCK:
        st = load()
        rec = st["reports"].get(rid)
        if rec is None:
            return reply(inter, _eph("Couldn't find that report."))
        if rec.get("status") == "reviewed":
            return reply(inter, _eph(f"Report #{rid} is already marked reviewed."))
        rec.update(status="reviewed", resolved_by=uid, resolved_at=int(time.time()))
        save(st)
        r = dict(rec)
    reply(inter, report_payload(r), typ=7)  # update the clicked HQ card in place (green, buttons disabled)


# ---------------------------------------------------------------- setup (idempotent)
def community_overwrites():
    """Public + read-only: view/history yes; send / react / threads no. Grok (role + user) can post and manage."""
    return [
        {"id": G, "type": 0, "allow": str(VIEW | HISTORY),
         "deny": str(SEND | ADD_REACTIONS | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS | SEND_IN_THREADS)},
        {"id": GROK_ROLE, "type": 0, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES), "deny": "0"},
        {"id": dapi.APP, "type": 1, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES), "deny": "0"},
    ]


def hq_overwrites():
    """STRICT owner-only: @everyone / Admin / Moderator / Helper / Bots denied; Owner role + Owner user + Grok user allowed."""
    import ghost_hq
    allow = VIEW | SEND | HISTORY | EMBED
    ow = [ghost_hq.everyone_hidden_overwrite()]
    for key in ("admin", "moderator", "helper", "bots"):
        rid = ghost_hq.role(key)
        if rid:
            ow.append({"id": rid, "type": 0, "allow": "0", "deny": str(VIEW | SEND)})
    own = ghost_hq.role("owner")
    if own:
        ow.append({"id": own, "type": 0, "allow": str(allow), "deny": "0"})
    ow.append({"id": OWNER, "type": 1, "allow": str(allow), "deny": "0"})
    ow.append({"id": dapi.APP, "type": 1, "allow": str(allow), "deny": "0"})
    return ow


def _save_hq_cfg(cid):
    with _LOCK:
        with open(HQ_CONFIG) as f:
            cfg = json.load(f)
        if (cfg.setdefault("channels", {})).get("owner_reports") != cid:
            cfg["channels"]["owner_reports"] = cid
            tmp = HQ_CONFIG + ".tmp"
            with open(tmp, "w") as f:
                json.dump(cfg, f, indent=2)  # same ascii-escaped style as the rest of the file
            os.replace(tmp, HQ_CONFIG)


def verify_hq_lock(ch):
    """True only when the channel's overwrites match the strict Owner-only lock (checked on a GET channel result)."""
    import ghost_hq
    ows = {str(o["id"]): o for o in ch.get("permission_overwrites") or []}
    def deny(i): return int((ows.get(str(i)) or {}).get("deny") or 0)
    def allow(i): return int((ows.get(str(i)) or {}).get("allow") or 0)
    need = VIEW | SEND | HISTORY | EMBED
    ok = bool(deny(ADMIN_GUILD) & VIEW)
    for key in ("admin", "moderator", "helper"):
        rid = ghost_hq.role(key)
        ok = ok and bool(rid) and bool(deny(rid) & VIEW) and not (allow(rid) & VIEW)
    for i in (ghost_hq.role("owner"), OWNER, dapi.APP):
        ok = ok and bool(i) and (allow(i) & need) == need
    # nobody else may have VIEW allowed
    allowed_ids = {str(ghost_hq.role("owner")), OWNER, dapi.APP}
    for i, o in ows.items():
        if int(o.get("allow") or 0) & VIEW and i not in allowed_ids:
            ok = False
    return ok


def ensure_setup(post_panel=True):
    """Create/repair the community category + channels + panel and the Owner-only Ghost HQ channel."""
    import ghost_hq
    out = {}
    st = load()
    # ---- Ghost HQ: owner-only destination
    hq_chans = api("GET", f"/guilds/{ADMIN_GUILD}/channels")
    by_id = {str(c["id"]): c for c in hq_chans}
    stored = st.get("hq_channel_id") or ghost_hq.ch("owner_reports")
    hq_ch = by_id.get(str(stored)) if stored else None
    if hq_ch is None:
        hq_ch = ghost_hq.find_channel(hq_chans, id="1577908705184317490", names=HQ_CHANNEL_NAMES, types=(0,))
    if hq_ch is None:
        found = ghost_hq.find_category(hq_chans, id=HQ_CATEGORY_ID, name=HQ_CATEGORY_NAME)
        cat = ghost_hq.cat(HQ_CATEGORY_NAME) or (found or {}).get("id") or HQ_CATEGORY_ID
        hq_ch = api("POST", f"/guilds/{ADMIN_GUILD}/channels", {
            "name": HQ_CHANNEL_NAME, "type": 0, "parent_id": cat,
            "topic": "Confidential member / staff reports. Visible to the Owner only.",
            "permission_overwrites": hq_overwrites()}, reason="Owner-only confidential reports")
        out["hq_created"] = True
    hq_id = str(hq_ch["id"])
    # ---- The Ghost Community: category + channels
    chans = api("GET", f"/guilds/{G}/channels")
    cat = ghost_hq.find_category(chans, id=CATEGORY_ID, name=CATEGORY_NAME)
    if cat is None:
        info = ghost_hq.find_category(chans, id=INFO_CATEGORY_ID, name=INFO_CATEGORY_NAME)
        cat = api("POST", f"/guilds/{G}/channels", {
            "name": CATEGORY_NAME, "type": 4, "position": (int(info["position"]) + 1) if info else 1,
            "permission_overwrites": community_overwrites()}, reason="Support & Reports category")
        out["category_created"] = True
    cat_id = str(cat["id"])
    prob_id = str(st.get("problem_channel_id") or PROBLEM_CHANNEL_ID)
    prob = next((c for c in chans if str(c["id"]) == prob_id), None)
    if prob is not None and str(prob.get("parent_id")) != cat_id:
        api("PATCH", f"/channels/{prob_id}", {"parent_id": cat_id}, reason="Move into Support & Reports")  # no lock_permissions: keeps its overwrites
        out["problem_moved"] = True
    panel = None
    stored_panel = st.get("panel_channel_id")
    if stored_panel:
        panel = next((c for c in chans if str(c["id"]) == str(stored_panel)), None)
    if panel is None:
        panel = ghost_hq.find_channel(chans, names=PANEL_CHANNEL_NAMES, types=(0,))
    if panel is None:
        panel = api("POST", f"/guilds/{G}/channels", {
            "name": PANEL_CHANNEL_NAME, "type": 0, "parent_id": cat_id,
            "topic": "Report a member or staff member confidentially. Reports go to the Owner only.",
            "permission_overwrites": community_overwrites()}, reason="Confidential report panel")
        out["panel_created"] = True
    pid = str(panel["id"])
    msg = None
    mid = st.get("panel_message_id")
    if post_panel:
        if mid and not out.get("panel_created"):
            try:
                msg = api("PATCH", f"/channels/{pid}/messages/{mid}", panel_payload())
            except Exception:
                msg = None
        if msg is None:
            msg = api("POST", f"/channels/{pid}/messages", panel_payload())
            out["panel_posted"] = True
    with _LOCK:
        st = load()
        st.update(category_id=cat_id, panel_channel_id=pid, problem_channel_id=prob_id, hq_channel_id=hq_id)
        if msg is not None:
            st["panel_message_id"] = str(msg["id"])
        save(st)
    _save_hq_cfg(hq_id)
    out.update(category_id=cat_id, panel_channel_id=pid, problem_channel_id=prob_id, hq_channel_id=hq_id,
               panel_message_id=str(msg["id"]) if msg else mid)
    return out


if __name__ == "__main__":
    if "--setup" in sys.argv:
        print(ensure_setup())
