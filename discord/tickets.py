"""📝 "Report a Problem" ticket system.

Members click 🚨 Report a Problem in The Ghost Community's #🎫report-a-problem, fill in a modal, and the report
lands as a card in Ghost HQ's private #🎫reports where staff can 💬 reply to the reporter (Grok DMs them) or
✅ mark the report resolved.

Flow (interactions.py routes every component/modal interaction here first):
  type 3  ticket_open_modal            -> modal (type 9), answered IMMEDIATELY (a modal can't follow a defer)
  type 5  ticket_submit_modal          -> counter++, record saved, HQ card posted, ephemeral thanks
  type 3  ticket_reply_modal:<id>      -> staff reply modal (type 9)
  type 5  ticket_reply_submit:<id>     -> DM reporter (graceful fallback), append reply to HQ card
  type 3  ticket_resolve:<id>          -> HQ card turns green, Resolve disabled, reporter DM'd

State lives in tickets.json (override with STATE_FILE for tests). No tokens/secrets are stored or printed.
Staff-facing text never names the Owner personally.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, sys, threading, time
from datetime import datetime, timezone

import dapi
from dapi import G, OWNER

D = "/data/discord"
STATE_FILE = f"{D}/tickets.json"
HQ_CONFIG = f"{D}/ghost_hq.json"
ADMIN_GUILD = dapi.ADMIN_GUILD  # Ghost HQ

COOLDOWN_SECONDS = 60
SUBJECT_MAX, DETAILS_MAX, REPLY_MAX = 100, 1000, 1500
PANEL_CHANNEL_NAME = "🎫│report-a-problem"
PANEL_CHANNEL_NAMES = (PANEL_CHANNEL_NAME, "🎫report-a-problem")
HQ_CHANNEL_NAME = "🎫│reports"
HQ_CHANNEL_NAMES = (HQ_CHANNEL_NAME, "🎫reports")
INFO_CATEGORY_NAME = "📌 Info"  # also matches bar-style Info
INFO_CATEGORY_ID = "1465048492652363952"
HQ_CATEGORY_NAME = "📋 Logs & Alerts"  # also matches bar-style Logs
HQ_CATEGORY_ID = "1577838380203380808"
GROK_ROLE = "1572387840774381639"  # Grok (bot role) in The Ghost Community

OPEN_ID = "ticket_open_modal"
SUBMIT_ID = "ticket_submit_modal"
REPLY_OPEN_PREFIX = "ticket_reply_modal:"
REPLY_SUBMIT_PREFIX = "ticket_reply_submit:"
RESOLVE_PREFIX = "ticket_resolve:"

# Discord permission bits
VIEW, SEND, ADD_REACTIONS, EMBED, ATTACH, HISTORY = 1 << 10, 1 << 11, 1 << 6, 1 << 14, 1 << 15, 1 << 16
MANAGE_MESSAGES = 1 << 13
CREATE_PUBLIC_THREADS, CREATE_PRIVATE_THREADS, SEND_IN_THREADS = 1 << 35, 1 << 36, 1 << 38

COLOR_PANEL, COLOR_OPEN, COLOR_RESOLVED = 0xE5484D, 0xF5B301, 0x2ECC71

api = dapi.req  # tests replace this; never log request bodies/headers
_LOCK = threading.RLock()


# ---------------------------------------------------------------- state
def _default():
    return {"counter": 0, "panel_channel_id": None, "panel_message_id": None, "hq_channel_id": None,
            "tickets": {}, "cooldowns": {}}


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
        now = time.time()
        st["cooldowns"] = {u: t for u, t in (st.get("cooldowns") or {}).items() if now - float(t) < 3600}
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, indent=2, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)


def get_ticket(tid):
    return (load().get("tickets") or {}).get(str(tid))


def tid_fmt(n):
    return f"{int(n):03d}"


def hq_channel_id():
    st = load()
    cid = st.get("hq_channel_id")
    if cid:
        return str(cid)
    try:
        with open(HQ_CONFIG) as f:
            return str(((json.load(f).get("channels") or {}).get("reports")) or "") or None
    except Exception:
        return None


# ---------------------------------------------------------------- text helpers
def _clean_line(s, limit):
    s = " ".join(str(s or "").replace("\r", " ").split())
    return s[:limit]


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


# ---------------------------------------------------------------- payload builders
def panel_embed():
    return {
        "title": "🚨 Report a Problem",
        "description": ("Something broken or going wrong in the server? Click **Report a Problem** below to send a "
                        "private report directly to the staff team."),
        "color": COLOR_PANEL,
        "fields": [
            {"name": "What to include", "value": "What went wrong and where it happened — a broken channel, a bot issue, "
                                                  "a member problem… anything.", "inline": False},
            {"name": "Privacy", "value": "Only the staff team sees your report. We may reply to you by DM, so keep your DMs open.",
             "inline": False},
        ],
        "footer": {"text": "Ghost Squad 👻 • Reports go straight to the staff team"},
    }


def panel_components():
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "Report a Problem", "emoji": {"name": "🚨"}, "custom_id": OPEN_ID}]}]


def panel_payload():
    return {"embeds": [panel_embed()], "components": panel_components(), "allowed_mentions": {"parse": []}}


def open_modal():
    return {"custom_id": SUBMIT_ID, "title": "Report a Problem", "components": [
        {"type": 1, "components": [{"type": 4, "custom_id": "subject", "label": "What went wrong?", "style": 1,
                                    "required": True, "min_length": 1, "max_length": SUBJECT_MAX,
                                    "placeholder": "Broken channel, bot issue, member problem..."}]},
        {"type": 1, "components": [{"type": 4, "custom_id": "details", "label": "Details", "style": 2,
                                    "required": True, "min_length": 1, "max_length": DETAILS_MAX,
                                    "placeholder": "Tell us what happened and where."}]},
    ]}


def reply_modal(tid):
    return {"custom_id": f"{REPLY_SUBMIT_PREFIX}{tid}", "title": f"Reply to Report #{tid}", "components": [
        {"type": 1, "components": [{"type": 4, "custom_id": "reply", "label": "Your reply to the reporter", "style": 2,
                                    "required": True, "min_length": 1, "max_length": REPLY_MAX,
                                    "placeholder": "Grok will send this to the reporter by DM."}]}]}


def ticket_embed(t):
    resolved = t.get("status") == "resolved"
    uid, uname = t.get("user_id"), t.get("username") or "unknown"
    if resolved:
        who = f"<@{t['resolved_by']}>" if t.get("resolved_by") else "staff"
        status = f"🟢 Resolved by {who}" + (f" • <t:{int(t['resolved_at'])}:R>" if t.get("resolved_at") else "")
    else:
        status = "🟡 Open"
    fields = [
        {"name": "Reporter", "value": f"<@{uid}>\n`{uname}` • ID `{uid}`", "inline": True},
        {"name": "Status", "value": status, "inline": True},
        {"name": "Details", "value": _trim(t.get("details"), 1024) or "—", "inline": False},
    ]
    replies = t.get("replies") or []
    for r in replies[-5:]:
        mark = "💬 Reply sent" if r.get("dm_ok") else "⚠️ Reply NOT delivered (reporter's DMs are closed)"
        fields.append({"name": _trim(f"{mark} — by staff • {datetime.fromtimestamp(r['ts'], timezone.utc):%b %d, %H:%M} UTC", 256),
                       "value": f"<@{r['by']}>: " + _trim(r.get("text"), 700), "inline": False})
    if len(replies) > 5:
        fields[3]["name"] = f"(+{len(replies) - 5} earlier) " + fields[3]["name"]
    return {"title": _trim(f"🎫 Report #{t['id']} — {t.get('subject')}", 256),
            "color": COLOR_RESOLVED if resolved else COLOR_OPEN, "fields": fields,
            "footer": {"text": "Submitted in Ghost Squad 👻"}, "timestamp": t.get("created_at")}


def ticket_components(t):
    resolved = t.get("status") == "resolved"
    return [{"type": 1, "components": [
        {"type": 2, "style": 2, "label": "Reply to Reporter", "emoji": {"name": "💬"},
         "custom_id": f"{REPLY_OPEN_PREFIX}{t['id']}"},
        {"type": 2, "style": 3, "label": "Resolved" if resolved else "Mark Resolved", "emoji": {"name": "✅"},
         "custom_id": f"{RESOLVE_PREFIX}{t['id']}", "disabled": resolved}]}]


def ticket_payload(t):
    return {"embeds": [ticket_embed(t)], "components": ticket_components(t), "allowed_mentions": {"parse": []}}


# ---------------------------------------------------------------- DMs to the reporter
def dm_reporter(user_id, embed):
    """DM an embed to the reporter. Returns True on success, False when their DMs are closed / unreachable."""
    try:
        ch = api("POST", "/users/@me/channels", {"recipient_id": str(user_id)})
        api("POST", f"/channels/{ch['id']}/messages", {"embeds": [embed], "allowed_mentions": {"parse": []}})
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "ticket DM failed", type(e).__name__, flush=True)
        return False


def _dm_reply_embed(t, text):
    return {"title": f"💬 Reply to your report #{t['id']}", "color": COLOR_PANEL,
            "description": _trim(text, 3900),
            "fields": [{"name": "Your report", "value": _trim(t.get("subject"), 200), "inline": False}],
            "footer": {"text": "Ghost Squad 👻 staff team"}}


def _dm_resolved_embed(t):
    return {"title": f"✅ Report #{t['id']} resolved", "color": COLOR_RESOLVED,
            "description": f"The staff team marked your report **{_trim(t.get('subject'), 200)}** as resolved. Thanks for letting us know!",
            "footer": {"text": "Ghost Squad 👻 staff team"}}


# ---------------------------------------------------------------- staff gate
def staff_ok(inter, uid):
    """Owner/Admin/Moderator role in Ghost HQ (or the Owner / HQ test account)."""
    try:
        import ghost_hq
        if ghost_hq.is_hq_owner(uid, inter):
            return True
        want = {ghost_hq.role(k) for k in ("owner", "admin", "moderator")} - {None}
    except Exception:
        return str(uid) == OWNER
    have = {str(r) for r in ((inter.get("member") or {}).get("roles") or [])}
    return bool(want & have)


def _in_hq(inter):
    try:
        import ghost_hq
        return ghost_hq.from_hq(inter)
    except Exception:
        return str(inter.get("guild_id") or "") == ADMIN_GUILD


# ---------------------------------------------------------------- handlers
def handle_component(inter, reply, uid=None):
    """Route ticket buttons / modal submits. Returns True when the interaction was a ticket one."""
    t = inter.get("type")
    cid = (inter.get("data") or {}).get("custom_id") or ""
    if t not in (3, 5) or not (cid in (OPEN_ID, SUBMIT_ID) or cid.startswith((REPLY_OPEN_PREFIX, REPLY_SUBMIT_PREFIX, RESOLVE_PREFIX))):
        return False
    if uid is None:
        uid, _ = dapi.clicker(inter)
    uid = str(uid)
    if t == 3 and cid == OPEN_ID:
        left = _cooldown_left(uid)
        if left > 0:
            reply(inter, _eph(f"⏳ Please wait {left}s before sending another report."))
        else:
            reply(inter, open_modal(), typ=9)  # immediate: a modal can never follow a defer
    elif t == 5 and cid == SUBMIT_ID:
        _submit(inter, reply, uid)
    elif cid.startswith((REPLY_OPEN_PREFIX, REPLY_SUBMIT_PREFIX, RESOLVE_PREFIX)):
        if not _in_hq(inter) or not staff_ok(inter, uid):
            reply(inter, _eph("Only the staff team can do that."))
            return True
        tid = cid.split(":", 1)[1]
        if cid.startswith(REPLY_OPEN_PREFIX) and t == 3:
            if get_ticket(tid) is None: reply(inter, _eph("Couldn't find that report."))
            else: reply(inter, reply_modal(tid), typ=9)
        elif cid.startswith(REPLY_SUBMIT_PREFIX) and t == 5:
            _staff_reply(inter, reply, uid, tid)
        elif cid.startswith(RESOLVE_PREFIX) and t == 3:
            _resolve(inter, reply, uid, tid)
    return True


def _cooldown_left(uid):
    last = (load().get("cooldowns") or {}).get(str(uid))
    if not last:
        return 0
    return max(0, int(COOLDOWN_SECONDS - (time.time() - float(last)) + 0.999))


def _submit(inter, reply, uid):
    vals = _modal_values(inter)
    subject = _clean_line(vals.get("subject"), SUBJECT_MAX)
    details = _clean_block(vals.get("details"), DETAILS_MAX)
    if not subject or not details:
        return reply(inter, _eph("Please fill in both boxes and try again."))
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
        tid = tid_fmt(st["counter"])
        rec = {"id": tid, "user_id": uid, "username": username, "subject": subject, "details": details,
               "created_at": datetime.fromtimestamp(now, timezone.utc).isoformat(), "status": "open",
               "hq_message_id": None, "replies": []}
        st["tickets"][tid] = rec
        st["cooldowns"][uid] = now
        save(st)
    try:
        msg = api("POST", f"/channels/{hq}/messages", ticket_payload(rec))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "ticket HQ post failed", type(e).__name__, flush=True)
        with _LOCK:  # roll back so a failed send doesn't burn a number or the member's cooldown
            st = load()
            st["tickets"].pop(tid, None)
            if int(st.get("counter") or 0) == int(tid): st["counter"] = int(tid) - 1
            st["cooldowns"].pop(uid, None)
            save(st)
        return reply(inter, _eph("⚠️ Sorry, your report couldn't be sent right now. Please try again in a minute."))
    with _LOCK:
        st = load()
        if tid in st["tickets"]:
            st["tickets"][tid]["hq_message_id"] = str(msg["id"])
            save(st)
    reply(inter, _eph(f"✅ Thanks! Your report (#{tid}) has been sent privately to the staff team."))


def _update_hq_card(t):
    hq = hq_channel_id()
    if not hq or not t.get("hq_message_id"):
        return
    api("PATCH", f"/channels/{hq}/messages/{t['hq_message_id']}", ticket_payload(t))


def _staff_reply(inter, reply, uid, tid):
    text = _clean_block(_modal_values(inter).get("reply"), REPLY_MAX)
    t = get_ticket(tid)
    if t is None:
        return reply(inter, _eph("Couldn't find that report."))
    if not text:
        return reply(inter, _eph("Your reply was empty — nothing was sent."))
    ok = dm_reporter(t["user_id"], _dm_reply_embed(t, text))
    with _LOCK:
        st = load()
        rec = st["tickets"].get(tid)
        if rec is None:
            return reply(inter, _eph("Couldn't find that report."))
        rec.setdefault("replies", []).append({"by": uid, "text": text, "ts": time.time(), "dm_ok": ok})
        save(st)
        t = dict(rec)
    try:
        _update_hq_card(t)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "ticket card update failed", type(e).__name__, flush=True)
    if ok:
        reply(inter, _eph(f"✅ Your reply was sent to <@{t['user_id']}> by DM and added to report #{tid}."))
    else:
        reply(inter, _eph(f"⚠️ <@{t['user_id']}> has DMs closed, so the reply couldn't be delivered. "
                          f"It was still saved on report #{tid}."))


def _resolve(inter, reply, uid, tid):
    with _LOCK:
        st = load()
        rec = st["tickets"].get(tid)
        if rec is None:
            return reply(inter, _eph("Couldn't find that report."))
        if rec.get("status") == "resolved":
            return reply(inter, _eph(f"Report #{tid} is already resolved."))
        rec.update(status="resolved", resolved_by=uid, resolved_at=int(time.time()))
        save(st)
        t = dict(rec)
    reply(inter, ticket_payload(t), typ=7)  # update the clicked HQ card in place
    threading.Thread(target=lambda: dm_reporter(t["user_id"], _dm_resolved_embed(t)), daemon=True).start()


# ---------------------------------------------------------------- setup (idempotent)
def _find_channel(guild, name, parent_id=None, stored=None):
    chans = api("GET", f"/guilds/{guild}/channels")
    by_id = {str(c["id"]): c for c in chans}
    if stored and str(stored) in by_id:
        return by_id[str(stored)], chans
    for c in chans:
        names = name if isinstance(name, (list, tuple)) else (name,)
        import ghost_hq as _hq
        if c.get("type") == 0 and _hq.name_in(c.get("name") or "", *names) and (parent_id is None or str(c.get("parent_id")) == str(parent_id)):
            return c, chans
    return None, chans


def _cat_id(chans, name, id=None):
    import ghost_hq
    found = ghost_hq.find_category(chans, id=id, name=name)
    return str(found["id"]) if found else None


def community_overwrites():
    return [
        {"id": G, "type": 0, "allow": str(VIEW | HISTORY),
         "deny": str(SEND | ADD_REACTIONS | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS | SEND_IN_THREADS)},
        {"id": GROK_ROLE, "type": 0, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES), "deny": "0"},
        {"id": dapi.APP, "type": 1, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES), "deny": "0"},
    ]


def hq_overwrites():
    import ghost_hq
    staff = VIEW | HISTORY
    ow = [ghost_hq.everyone_hidden_overwrite()]
    for key in ("owner", "admin", "moderator"):
        rid = ghost_hq.role(key)
        if rid:
            ow.append({"id": rid, "type": 0, "allow": str(staff), "deny": str(SEND)})
    bots = ghost_hq.role("bots")
    if bots:
        ow.append({"id": bots, "type": 0, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES), "deny": "0"})
    ow.append({"id": dapi.APP, "type": 1, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES), "deny": "0"})
    return ow


def _ow_sig(ows):
    items = []
    for o in ows or []:
        items.append((str(o.get("id")), int(o.get("type") or 0),
                      str(int(o.get("allow") or 0)), str(int(o.get("deny") or 0))))
    return tuple(sorted(items))


def _repair_overwrites(ch, want, reason):
    """PATCH permission_overwrites when an existing channel has drifted. Returns True if patched."""
    if not ch:
        return False
    if _ow_sig(ch.get("permission_overwrites")) == _ow_sig(want):
        return False
    api("PATCH", f"/channels/{ch['id']}", {"permission_overwrites": want}, reason=reason)
    return True


def _save_hq_cfg(cid):
    with _LOCK:
        with open(HQ_CONFIG) as f:
            cfg = json.load(f)
        if (cfg.setdefault("channels", {})).get("reports") != cid:
            cfg["channels"]["reports"] = cid
            tmp = HQ_CONFIG + ".tmp"
            with open(tmp, "w") as f:
                json.dump(cfg, f, indent=2)  # same ascii-escaped style as the rest of the file
            os.replace(tmp, HQ_CONFIG)


def ensure_setup():
    """Create/repair #🎫reports (Ghost HQ), #🎫report-a-problem (The Ghost Community) and the panel message."""
    import ghost_hq
    out = {}
    # --- Ghost HQ destination
    st = load()
    hq_ch, chans = _find_channel(ADMIN_GUILD, HQ_CHANNEL_NAMES, stored=st.get("hq_channel_id") or ghost_hq.ch("reports"))
    if hq_ch is None:
        cat = ghost_hq.cat(HQ_CATEGORY_NAME) or _cat_id(chans, HQ_CATEGORY_NAME, id=HQ_CATEGORY_ID) or HQ_CATEGORY_ID
        hq_ch = api("POST", f"/guilds/{ADMIN_GUILD}/channels", {
            "name": HQ_CHANNEL_NAME, "type": 0, "parent_id": cat,
            "topic": "Private reports from Ghost Squad 👻. Reply to the reporter or mark a report resolved.",
            "permission_overwrites": hq_overwrites()}, reason="Report a Problem tickets")
        out["hq_created"] = True
    elif _repair_overwrites(hq_ch, hq_overwrites(), "Report a Problem tickets: repair HQ overwrites"):
        out["hq_overwrites_repaired"] = True
    hq_id = str(hq_ch["id"])
    # --- community panel channel
    panel_ch, chans = _find_channel(G, PANEL_CHANNEL_NAMES, stored=st.get("panel_channel_id"))
    if panel_ch is None:
        cat = _cat_id(chans, INFO_CATEGORY_NAME, id=INFO_CATEGORY_ID) or INFO_CATEGORY_ID
        panel_ch = api("POST", f"/guilds/{G}/channels", {
            "name": PANEL_CHANNEL_NAME, "type": 0, "parent_id": cat,
            "topic": "Something broken or going wrong? Click the button to send a private report to the staff team.",
            "permission_overwrites": community_overwrites()}, reason="Report a Problem panel")
        out["panel_created"] = True
    elif _repair_overwrites(panel_ch, community_overwrites(), "Report a Problem panel: repair overwrites"):
        out["panel_overwrites_repaired"] = True
    pid = str(panel_ch["id"])
    # --- panel message (edit in place when it still exists)
    mid = st.get("panel_message_id")
    msg = None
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
        st.update(panel_channel_id=pid, panel_message_id=str(msg["id"]), hq_channel_id=hq_id)
        save(st)
    _save_hq_cfg(hq_id)
    out.update(panel_channel_id=pid, panel_message_id=str(msg["id"]), hq_channel_id=hq_id)
    try:
        import verify_lock
        verify_lock.reapply_after_setup("tickets.ensure_setup")   # keep verify lockdown / maintenance hiding after rewriting overwrites
    except Exception as e:
        print("verify lockdown reapply failed:", type(e).__name__, flush=True)
    return out


if __name__ == "__main__":
    if "--setup" in sys.argv:
        print(ensure_setup())
