#!/usr/bin/env python3
"""CODE RED: Owner-only emergency kick (for a hacked server).

Does NOT freeze channels and does not ban anyone or delete messages,
channels, or roles. After the Owner confirms, it kicks every non-bot
member except the Owner and reshiblox.

  python3 code_red.py              keep the Code Red panel and expire stale confirms
  python3 code_red.py --request    send the Owner a confirmation DM (does not kick)
  python3 code_red.py --red        run the kicks; refused unless the Owner just confirmed
  python3 code_red.py --green      "code green": turn code red off (and code blue);
                                   unfreeze maintenance if it was on
  python3 code_red.py --status     print code_red.json (read-only; used by health_check)
  python3 code_red.py --test       dry run in #server-control; kicks nobody
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import fcntl, json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
sys.path.insert(0, "/data/discord")
import maintenance as M

STATE = "/data/discord/code_red.json"
SNAP_DIR = "/data/discord/code_red_snapshots"
BANNER = "/data/discord/art/code-red-banner.jpg"
FLOCK = "/data/tmp/lock-code_red.py"
STATE_LOCK = "/data/tmp/code_red.state.lock"
KICKED_STATE = "/data/discord/code_red_kicked.json"
EXPIRE_SEC = 5 * 60
RED = 0xE74C3C
GREEN = 0x2ECC71
OWNER = M.MARK  # 1516119617980989466
RESHIBLOX = "1232711447684055113"
PROTECTED = {OWNER, RESHIBLOX}
BOT_USER = M.BOT_USER
G = M.G
CONTROL_CH = M.CONTROL_CH
TITLE = "🚨 CODE RED"
PANEL_BUTTONS = [{"type": 1, "components": [
    {"type": 2, "custom_id": "codered_panel_red", "label": "✅ Code Red", "style": 4},
    {"type": 2, "custom_id": "codered_panel_off", "label": "❌ Turn off", "style": 2},
]}]
CONFIRM_BUTTONS = [{"type": 1, "components": [
    {"type": 2, "custom_id": "codered_confirm", "label": "✅ Confirm Code Red", "style": 4},
    {"type": 2, "custom_id": "codered_cancel", "label": "❌ Cancel", "style": 2},
]}]
DESC = (
    "Something has gone seriously wrong, so the server is on full lockdown. 🔒\n\n"
    "**Don't click any links**, and ignore any DMs from people claiming to be staff.\n\n"
    "The Owner is on it.\n\n— The Owner"
)


def load():
    try:
        st = json.load(open(STATE))
        if not isinstance(st, dict):
            return {"active": False}
        return st
    except Exception:
        return {"active": False}


def save(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.replace(tmp, STATE)


def _lock():
    lk = open(STATE_LOCK, "a")
    fcntl.flock(lk, fcntl.LOCK_EX)
    return lk


def alog(text, color):
    try:
        import admin_log
        admin_log.log_ban(text, color)
    except Exception:
        pass


def _api(method, path, body=None, reason=None, timeout=30):
    """Discord REST with 429 retries and optional audit-log reason. Never prints tokens."""
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(M.H)
    if reason:
        headers = dict(headers)
        headers["X-Audit-Log-Reason"] = reason
    url = M.A + path if path.startswith("/") else path
    for attempt in range(8):
        r = urllib.request.Request(url, method=method, headers=headers, data=data)
        try:
            raw = urllib.request.urlopen(r, timeout=timeout).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            err_body = e.read()
            if e.code == 429 and attempt < 7:
                retry = e.headers.get("Retry-After") or e.headers.get("retry-after")
                try:
                    wait = float(retry)
                except (TypeError, ValueError):
                    try:
                        wait = float(json.loads(err_body.decode() or "{}").get("retry_after", 1))
                    except Exception:
                        wait = 1
                time.sleep(wait + 0.2)
                continue
            text = err_body.decode("utf-8", "replace") if err_body else ""
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {text[:800]}") from None
        except (TimeoutError, ConnectionError, urllib.error.URLError):
            if method == "POST" or attempt >= 3:
                raise
            time.sleep(1 + attempt)


def now_et():
    return M.now_et_label()


def is_quiet():
    return os.path.exists("/data/discord/code_red_quiet")


def _user_label(u, member=None):
    u = u or {}
    name = (member or {}).get("nick") or u.get("global_name") or u.get("username") or u.get("id") or "?"
    return f"{name} (`{u.get('id')}`)"


def protected_reason(uid, bot=False):
    uid = str(uid)
    if uid == OWNER:
        return "owner"
    if uid == RESHIBLOX:
        return "reshiblox"
    if bot:
        return "bot"
    return None


def list_members():
    out, after = [], None
    while True:
        q = f"/guilds/{G}/members?limit=1000"
        if after:
            q += f"&after={after}"
        batch = _api("GET", q) or []
        out.extend(batch)
        if len(batch) < 1000:
            break
        after = (batch[-1].get("user") or {}).get("id")
        if not after:
            break
    return out


def classify_members(members):
    kick, skipped = [], []
    for m in members:
        u = m.get("user") or {}
        uid = str(u.get("id") or "")
        bot = bool(u.get("bot"))
        why = protected_reason(uid, bot)
        rec = {
            "id": uid,
            "username": u.get("username"),
            "global_name": u.get("global_name"),
            "nick": m.get("nick"),
            "bot": bot,
            "roles": list(m.get("roles") or []),
        }
        if why:
            rec["reason"] = why
            skipped.append(rec)
        else:
            kick.append(rec)
    return kick, skipped


def kick_member(uid):
    """Kick one member. 404 (already gone) counts as success. Never bans."""
    try:
        _api("DELETE", f"/guilds/{G}/members/{uid}",
             reason="Code Red — emergency kick by the Owner")
        return True, None
    except RuntimeError as e:
        msg = str(e)
        if "HTTP 404" in msg:
            return True, "already gone"
        return False, msg[:200]


def code_red_embed(title=TITLE, extra_fields=None):
    fields = [{"name": "Locked down", "value": now_et(), "inline": False}]
    if extra_fields:
        fields.extend(extra_fields)
    emb = {"title": title, "description": DESC, "color": RED, "fields": fields}
    if os.path.exists(BANNER):
        emb["image"] = {"url": "attachment://code-red-banner.jpg"}
    return emb


def post_public_alert():
    """Post a Code Red notice in #text-chat (optional @everyone) before kicking."""
    if not os.path.exists(BANNER):
        payload = {
            "embeds": [code_red_embed()],
            "allowed_mentions": {"parse": []},
        }
        if not is_quiet():
            payload["content"] = "@everyone"
            payload["allowed_mentions"] = {"parse": ["everyone"]}
        else:
            payload["flags"] = 4096
        try:
            return M.req("POST", f"/channels/{M.TEXT_CHAT}/messages", payload)
        except Exception as e:
            print("public alert failed:", type(e).__name__, file=sys.stderr)
            return None
    with open(BANNER, "rb") as f:
        data = f.read()
    payload = {
        "embeds": [code_red_embed()],
        "allowed_mentions": {"parse": []},
    }
    if not is_quiet():
        payload["content"] = "@everyone"
        payload["allowed_mentions"] = {"parse": ["everyone"]}
    else:
        payload["flags"] = 4096
    try:
        return M.req_multipart("POST", f"/channels/{M.TEXT_CHAT}/messages", payload,
                               "code-red-banner.jpg", data, content_type="image/jpeg")
    except Exception as e:
        print("public alert failed:", type(e).__name__, file=sys.stderr)
        return None


def panel_embed(st=None):
    st = st or load()
    pending = st.get("pending") or {}
    if st.get("active"):
        status, color = "🚨 **ON**", RED
    elif pending.get("status") == "waiting" and float(pending.get("expires") or 0) > time.time():
        status, color = "⏳ Waiting for the Owner to confirm in DM", 0xF1C40F
    else:
        status, color = "off", 0x9B59B6
    last = ""
    if st.get("active") and st.get("since"):
        last = now_et() if not st.get("since_label") else st["since_label"]
        try:
            last = time.strftime("%a, %b %-d, %Y, %-I:%M %p ET", time.localtime(st["since"]))
        except Exception:
            last = now_et()
    elif st.get("ended"):
        try:
            last = "Ended " + time.strftime("%a, %b %-d, %Y, %-I:%M %p ET", time.localtime(st["ended"]))
        except Exception:
            last = "ended"
    else:
        last = "Not yet"
    return {
        "title": "🚨 Code Red",
        "description": (
            "Emergency lockdown that kicks every member except the Owner, reshiblox, and bots "
            "out of the server. Messages, channels, and roles are not deleted, and nobody is banned.\n\n"
            "✅ Trigger Code Red: sends the Owner a confirmation DM first. Nobody is kicked "
            "until the Owner confirms with ✅ (or cancels with ❌). The request expires in 5 minutes.\n"
            "❌ Turn Code Red off (Code Green). This also ends Code Blue.\n\n"
            "Only the Owner's buttons count. The Owner can also type code red or code green here."
        ),
        "color": color,
        "fields": [
            {"name": "Status", "value": status, "inline": True},
            {"name": "Last changed", "value": last, "inline": True},
        ],
    }


def update_panel(st=None):
    if M.panels_removed():
        return
    st = st if st is not None else load()
    ch_id = st.get("panel_channel") or CONTROL_CH
    msg_id = st.get("panel_message")
    if not ch_id or not msg_id:
        return
    try:
        M.req("PATCH", f"/channels/{ch_id}/messages/{msg_id}",
              {"embeds": [panel_embed(st)], "components": PANEL_BUTTONS,
               "allowed_mentions": {"parse": []}})
    except RuntimeError:
        pass


def post_and_pin_panel(st, channel_id=CONTROL_CH):
    if M.panels_removed():
        return {}
    msg = M.req("POST", f"/channels/{channel_id}/messages", {
        "embeds": [panel_embed(st)],
        "components": PANEL_BUTTONS,
        "allowed_mentions": {"parse": []},
    })
    try:
        M.req("PUT", f"/channels/{channel_id}/pins/{msg['id']}")
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, msg["id"])
    except RuntimeError:
        pass
    st["panel_channel"] = channel_id
    st["panel_message"] = msg["id"]
    save(st)
    return msg


def ensure_panel(st=None):
    if M.panels_removed():
        return "removed"
    st = st if st is not None else load()
    ch_id = st.get("panel_channel") or CONTROL_CH
    if not M.channel_exists(ch_id):
        ch_id = CONTROL_CH
        st["panel_channel"] = ch_id
        st["panel_message"] = None
    msg_id = st.get("panel_message")
    msg = M.get_message(ch_id, msg_id) if msg_id else None
    if not msg:
        post_and_pin_panel(st, ch_id)
        return "reposted"
    # Code Red is buttons-only: clear any leftover reactions so they are not re-added.
    if msg.get("reactions"):
        try:
            M.req("DELETE", f"/channels/{ch_id}/messages/{msg['id']}/reactions")
        except RuntimeError:
            pass
    # Restore buttons only if they were cleared; do not PATCH the embed every few seconds.
    comps = msg.get("components") or []
    has_buttons = any(
        c.get("custom_id") in ("codered_panel_red", "codered_panel_off")
        or any(x.get("custom_id") in ("codered_panel_red", "codered_panel_off")
               for x in (c.get("components") or []))
        for c in comps
    )
    if not has_buttons:
        try:
            M.req("PATCH", f"/channels/{ch_id}/messages/{msg_id}",
                  {"embeds": [panel_embed(st)], "components": PANEL_BUTTONS,
                   "allowed_mentions": {"parse": []}})
        except RuntimeError:
            pass
    st["panel_channel"] = ch_id
    st["panel_message"] = msg["id"]
    save(st)
    return "ok"


def refresh_panels(st=None):
    try:
        update_panel(st if st is not None else load())
    except Exception:
        pass
    try:
        M.update_panel(M.load_state())
    except Exception:
        pass


def launch(flag, *extra):
    """Start --request / --red / --green detached (waits for this process's lock)."""
    subprocess.Popen(
        ["flock", FLOCK, "timeout", "600", "python3", "code_red.py", flag, *extra],
        cwd="/data/discord", stdin=subprocess.DEVNULL,
        stdout=open("/data/tmp/gateway_runs.log", "a"), stderr=subprocess.STDOUT,
        close_fds=True, start_new_session=True,
    )


def _confirm_embed(st, status="waiting"):
    if status == "waiting":
        return {
            "title": "🚨 CODE RED — confirm first",
            "color": RED,
            "description": (
                "Only the Owner can confirm this.\n\n"
                "Confirming will **kick every member** out of Ghost Squad 👻 "
                "except the Owner, **reshiblox**, and bots. Messages, channels, and "
                "roles will not be deleted, and nobody will be banned. A backup of "
                "who was kicked (and their roles) will be saved.\n\n"
                "This request expires in **5 minutes**.\n\n"
                "Press **✅ Confirm Code Red** to kick everyone who isn't protected.\n"
                "Press **❌ Cancel** to cancel. Nobody will be kicked."
            ),
        }
    if status == "confirmed":
        return {
            "title": "✅ CODE RED confirmed",
            "color": GREEN,
            "description": (
                "Confirmed. Kicking every member except the Owner, reshiblox, and bots. "
                "A backup of who was kicked will be saved."
            ),
        }
    if status == "cancelled":
        return {
            "title": "❌ CODE RED canceled",
            "color": 0x99AAB5,
            "description": "Canceled. Nobody was kicked.",
        }
    if status == "expired":
        return {
            "title": "⏰ CODE RED confirmation expired",
            "color": 0x99AAB5,
            "description": "This confirmation expired. Nobody was kicked. Press ✅ on the Code Red panel if you still need it.",
        }
    if status == "done":
        kicked = st.get("kicked") or []
        failed = st.get("failed") or []
        n, f = len(kicked), len(failed)
        extra = f" Could not kick {f}." if f else ""
        snap = st.get("snapshot")
        snap_txt = f"\nBackup saved to `{os.path.basename(snap)}`." if snap else ""
        return {
            "title": "🚨 CODE RED is on",
            "color": RED,
            "description": f"Kicked **{n}** member{'s' if n != 1 else ''}.{extra}{snap_txt}",
        }
    return {"title": "🚨 CODE RED", "color": RED, "description": str(status)}


def _edit_dm(pending, embed, components=None):
    if not pending or not pending.get("channel") or not pending.get("message"):
        return
    body = {"embeds": [embed], "components": components or [], "allowed_mentions": {"parse": []}}
    try:
        M.req("PATCH", f"/channels/{pending['channel']}/messages/{pending['message']}", body)
    except Exception:
        pass
    if not components:
        try:
            M.req("DELETE", f"/channels/{pending['channel']}/messages/{pending['message']}/reactions")
        except Exception:
            pass


def owner_dm_channel(uid=None):
    ch = _api("POST", "/users/@me/channels", {"recipient_id": str(uid or OWNER)})
    return ch["id"]


def _request_for_uid():
    if "--request-for" in sys.argv:
        try:
            return str(sys.argv[sys.argv.index("--request-for") + 1])
        except Exception:
            return OWNER
    return OWNER


def can_confirm_code_red(uid, inter=None):
    """Mark, the member who requested this confirmation, or anyone with the 👑 Owner role."""
    uid = str(uid or "")
    if uid == OWNER:
        return True
    try:
        pending = load().get("pending") or {}
        if uid and uid == str(pending.get("requested_by") or ""):
            return True
    except Exception:
        pass
    try:
        import ghost_hq
        if ghost_hq.is_hq_owner(uid, inter):
            return True
        if ghost_hq.user_holds_owner_role(uid):
            return True
    except Exception:
        pass
    return False


def _void_old_pending(st, status="expired"):
    pending = st.get("pending") or {}
    if pending.get("status") == "waiting" and pending.get("message"):
        _edit_dm(pending, _confirm_embed(st, status), components=[])
    return pending


def expire_pending(st=None, save_state=True):
    """If a waiting confirmation is past its deadline, mark it expired and edit the DM."""
    st = st if st is not None else load()
    pending = st.get("pending") or {}
    if pending.get("status") != "waiting":
        return st, False
    if time.time() < float(pending.get("expires") or 0):
        return st, False
    pending["status"] = "expired"
    pending["ended"] = time.time()
    st["pending"] = pending
    if save_state:
        save(st)
    _edit_dm(pending, _confirm_embed(st, "expired"), components=[])
    try:
        update_panel(st)
    except Exception:
        pass
    alog("⏰ **CODE RED confirmation expired** — nobody was kicked.", 0x99AAB5)
    return st, True


def schedule_expire(expires):
    """Detach a short sleeper so expiry still happens if panel_watch is briefly down."""
    subprocess.Popen(
        ["python3", "code_red.py", "--expire-at", str(expires)],
        cwd="/data/discord", stdin=subprocess.DEVNULL,
        stdout=open("/data/tmp/gateway_runs.log", "a"), stderr=subprocess.STDOUT,
        close_fds=True, start_new_session=True,
    )


def request_confirm(for_uid=None):
    """Send (or refresh) the confirmation DM to the requester (Mark by default). Never kicks."""
    for_uid = str(for_uid or _request_for_uid() or OWNER)
    lk = _lock()
    try:
        st = load()
        expire_pending(st, save_state=True)
        st = load()
        if st.get("active"):
            return "code red: already on, nothing to do"
        old = st.get("pending") or {}
        if old.get("status") == "waiting" and old.get("message"):
            _edit_dm(old, {
                "title": "🚨 CODE RED — replaced",
                "color": 0x99AAB5,
                "description": "A newer confirmation DM replaced this one. Nobody was kicked.",
            }, components=[])
        ch = owner_dm_channel(for_uid)
        expires = time.time() + EXPIRE_SEC
        payload = {
            "embeds": [_confirm_embed(st, "waiting")],
            "components": CONFIRM_BUTTONS,
            "allowed_mentions": {"parse": []},
        }
        msg = M.req("POST", f"/channels/{ch}/messages", payload)
        st["pending"] = {
            "status": "waiting",
            "channel": ch,
            "message": msg["id"],
            "requested_at": time.time(),
            "expires": expires,
            "requested_by": for_uid,
        }
        save(st)
        update_panel(st)
        schedule_expire(expires)
        who = "the Owner" if for_uid == OWNER else f"<@{for_uid}>"
        alog("⏳ **CODE RED confirmation DM sent** to " + who + " — nobody has been kicked yet. "
             "Expires in 5 minutes. ✅ Confirm Code Red confirms, ❌ Cancel cancels.", 0xF1C40F)
        return f"code red: confirmation DM sent ({msg['id']})"
    finally:
        lk.close()


def _set_pending_status(st, status):
    pending = dict(st.get("pending") or {})
    pending["status"] = status
    pending["ended"] = time.time()
    st["pending"] = pending
    save(st)
    return pending


def _pending_matches(st, channel_id, message_id):
    pending = st.get("pending") or {}
    if pending.get("status") != "waiting":
        return False
    if str(pending.get("channel") or "") != str(channel_id or ""):
        return False
    if str(pending.get("message") or "") != str(message_id or ""):
        return False
    return True


def confirm_from_owner(channel_id=None, message_id=None, edit_dm=True):
    """Mark a waiting confirmation as confirmed and launch --red. Returns a short status."""
    lk = _lock()
    try:
        st = load()
        expire_pending(st, save_state=True)
        st = load()
        if st.get("active"):
            return "already-on"
        pending = st.get("pending") or {}
        if channel_id or message_id:
            if not _pending_matches(st, channel_id, message_id):
                return "mismatch"
        if pending.get("status") != "waiting":
            return pending.get("status") or "none"
        if time.time() >= float(pending.get("expires") or 0):
            expire_pending(st, save_state=True)
            return "expired"
        pending = _set_pending_status(st, "confirmed")
        if edit_dm:
            _edit_dm(pending, _confirm_embed(st, "confirmed"), components=[])
        try:
            update_panel(st)
        except Exception:
            pass
        launch("--red")
        return "confirmed"
    finally:
        lk.close()


def cancel_from_owner(channel_id=None, message_id=None, reason="cancelled"):
    lk = _lock()
    try:
        st = load()
        pending = st.get("pending") or {}
        if channel_id or message_id:
            if not _pending_matches(st, channel_id, message_id):
                return "mismatch"
        if pending.get("status") != "waiting":
            return pending.get("status") or "none"
        status = "cancelled" if reason == "cancelled" else reason
        pending = _set_pending_status(st, status)
        _edit_dm(pending, _confirm_embed(st, status), components=[])
        try:
            update_panel(st)
        except Exception:
            pass
        if status == "cancelled":
            alog("❌ **CODE RED canceled** by the Owner — nobody was kicked.", 0x99AAB5)
        return status
    finally:
        lk.close()


def handle_confirm_click(inter, reply, uid):
    """✅ Confirm / ❌ Cancel buttons on the Owner's confirmation DM."""
    cid = (inter.get("data") or {}).get("custom_id", "")
    if not can_confirm_code_red(uid, inter):
        return reply(inter, {"content": "Only the Owner can confirm or cancel Code Red.",
                             "flags": 64, "allowed_mentions": {"parse": []}})
    msg = inter.get("message") or {}
    channel_id = inter.get("channel_id") or (inter.get("channel") or {}).get("id")
    message_id = msg.get("id")
    if cid == "codered_cancel":
        result = cancel_from_owner(channel_id, message_id)
        if result == "cancelled":
            return reply(inter, {"embeds": [_confirm_embed(load(), "cancelled")],
                                 "components": [], "allowed_mentions": {"parse": []}}, typ=7)
        return reply(inter, {"content": "This confirmation is no longer active. Nobody was kicked.",
                             "flags": 64, "allowed_mentions": {"parse": []}})
    if cid == "codered_confirm":
        result = confirm_from_owner(channel_id, message_id, edit_dm=False)
        if result == "confirmed":
            return reply(inter, {"embeds": [_confirm_embed(load(), "confirmed")],
                                 "components": [], "allowed_mentions": {"parse": []}}, typ=7)
        if result == "already-on":
            return reply(inter, {"content": "Code Red is already on.",
                                 "flags": 64, "allowed_mentions": {"parse": []}})
        if result == "expired":
            return reply(inter, {"embeds": [_confirm_embed(load(), "expired")],
                                 "components": [], "allowed_mentions": {"parse": []}}, typ=7)
        return reply(inter, {"content": "This confirmation is no longer active. Nobody was kicked.",
                             "flags": 64, "allowed_mentions": {"parse": []}})
    return reply(inter, {"content": "Unknown button.", "flags": 64, "allowed_mentions": {"parse": []}})


def handle_panel_click(inter, reply, uid):
    """✅ / ❌ buttons on the #server-control Code Red panel. Ephemeral reply."""
    cid = (inter.get("data") or {}).get("custom_id", "")
    if not can_confirm_code_red(uid, inter):
        return reply(inter, {"content": "Only the Owner can use the Code Red panel.",
                             "flags": 64, "allowed_mentions": {"parse": []}})
    if cid == "codered_panel_off":
        launch("--green")
        return reply(inter, {"content": "❌ Turning Code Red off (and Code Blue, if it is on).",
                             "flags": 64, "allowed_mentions": {"parse": []}})
    if cid == "codered_panel_red":
        st = load()
        if st.get("active"):
            return reply(inter, {"content": "Code Red is already on.",
                                 "flags": 64, "allowed_mentions": {"parse": []}})
        # Reply first (3s interaction window), then send the DM.
        launch("--request", "--request-for", str(uid))
        return reply(inter, {"content": (
            "A confirmation DM was sent. Confirm with **✅ Confirm Code Red** or cancel with "
            "**❌ Cancel**. Nobody will be kicked unless you confirm. The request expires in 5 minutes."
        ), "flags": 64, "allowed_mentions": {"parse": []}})
    return reply(inter, {"content": "Unknown button.", "flags": 64, "allowed_mentions": {"parse": []}})


def handle_dm_reaction(d):
    """Owner ✅ / ❌ on the confirmation DM. Returns True if this event was ours."""
    mid = str(d.get("message_id") or "")
    ch = str(d.get("channel_id") or "")
    uid = str(d.get("user_id") or "")
    emo = (d.get("emoji") or {}).get("name")
    if uid == BOT_USER or (d.get("member") or {}).get("user", {}).get("bot"):
        return False
    st = load()
    pending = st.get("pending") or {}
    if str(pending.get("message") or "") != mid or str(pending.get("channel") or "") != ch:
        return False
    # Clear the user's reaction; never touch the bot's seed reactions here beyond this user.
    try:
        M.delete_reaction(ch, mid, emo, uid)
    except Exception:
        pass
    if not can_confirm_code_red(uid, d):
        return True
    if pending.get("status") != "waiting":
        return True
    if emo == "✅":
        confirm_from_owner(ch, mid, edit_dm=True)
    elif emo == "❌":
        cancel_from_owner(ch, mid)
    return True


def update_kicked_state(kicked_ok):
    """Merge kicked members (with roles) into code_red_kicked.json for later restore."""
    try:
        data = json.load(open(KICKED_STATE))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    members = data.get("members")
    if not isinstance(members, dict):
        members = {}
    now = time.time()
    for rec in kicked_ok:
        uid = str(rec.get("id") or "")
        if not uid:
            continue
        members[uid] = {
            "id": uid,
            "username": rec.get("username"),
            "global_name": rec.get("global_name"),
            "nick": rec.get("nick"),
            "roles": list(rec.get("roles") or []),
            "kicked_at": now,
        }
    data["when"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    data["when_et"] = now_et()
    data["members"] = members
    tmp = KICKED_STATE + ".tmp"
    json.dump(data, open(tmp, "w"), indent=2)
    os.replace(tmp, KICKED_STATE)


def write_snapshot(kick, skipped, failed, kicked_ok):
    os.makedirs(SNAP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(SNAP_DIR, f"code_red_{stamp}.json")
    payload = {
        "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "when_et": now_et(),
        "protected": {"owner": OWNER, "reshiblox": RESHIBLOX, "bots": "all bots"},
        "planned_kicks": kick,
        "kicked": kicked_ok,
        "failed": failed,
        "skipped": skipped,
    }
    json.dump(payload, open(path, "w"), indent=2)
    try:
        update_kicked_state(kicked_ok)
    except Exception as e:
        print("code_red_kicked.json update failed:", type(e).__name__, file=sys.stderr)
    return path


def turn_on():
    """Kick after a valid Owner confirmation. Never bans or deletes content."""
    lk = _lock()
    try:
        st = load()
        if st.get("active"):
            return "code red: already on, nothing to do"
        pending = st.get("pending") or {}
        if pending.get("status") != "confirmed":
            return "code red: refused (no Owner confirmation) — nobody was kicked"
        # Confirmation must be recent (the DM expires in 5 minutes; allow a short run window).
        confirmed_at = float(pending.get("ended") or pending.get("expires") or 0)
        if confirmed_at and time.time() - confirmed_at > 120 and pending.get("ended"):
            # Still allow if they confirmed just now; 120s is plenty to start the kicks.
            if time.time() - float(pending.get("ended")) > 180:
                return "code red: confirmation went stale — nobody was kicked"
        members = list_members()
        kick, skipped = classify_members(members)
        alert = post_public_alert()
        kicked_ok, failed = [], []
        for rec in kick:
            ok, err = kick_member(rec["id"])
            if ok:
                if err:
                    rec = dict(rec, note=err)
                kicked_ok.append(rec)
            else:
                failed.append(dict(rec, error=err))
        snap = write_snapshot(kick, skipped, failed, kicked_ok)
        st.update({
            "active": True,
            "since": time.time(),
            "ended": None,
            "kicked": [r["id"] for r in kicked_ok],
            "failed": [{"id": r["id"], "error": r.get("error")} for r in failed],
            "skipped": [{"id": r["id"], "reason": r.get("reason")} for r in skipped],
            "snapshot": snap,
            "alert_channel": M.TEXT_CHAT if alert else None,
            "alert_message": (alert or {}).get("id"),
            "pending": pending,
        })
        save(st)
        n, f = len(kicked_ok), len(failed)
        skip_bits = []
        n_bots = sum(1 for r in skipped if r.get("reason") == "bot")
        skip_bits.append("the Owner")
        skip_bits.append("reshiblox")
        skip_bits.append(f"{n_bots} bot" + ("s" if n_bots != 1 else ""))
        fail_txt = ""
        if failed:
            names = ", ".join(_user_label({"id": r["id"], "username": r.get("username")}, r) for r in failed[:8])
            fail_txt = f" Could not kick {f}: {names}."
        alog(
            f"🚨 **CODE RED turned ON** by the Owner — kicked **{n}** member"
            f"{'s' if n != 1 else ''}. Skipped {', '.join(skip_bits)}.{fail_txt} "
            f"Nobody was banned, and no messages, channels, or roles were deleted. "
            f"Backup: `{os.path.basename(snap)}` and `code_red_kicked.json`.",
            RED,
        )
        try:
            _edit_dm(pending, _confirm_embed(st, "done"), components=[])
        except Exception:
            pass
        refresh_panels(st)
        return f"code red ON: kicked {n}" + (f", failed {f}" if f else "")
    finally:
        lk.close()


def turn_off():
    """Code green: clear code red, turn code blue off, unfreeze maintenance if needed."""
    lk = _lock()
    try:
        # End code blue first (quiet, DM only).
        blue = None
        try:
            import code_blue
            blue = code_blue.turn_off()
        except Exception as e:
            print("code green: code blue off failed:", type(e).__name__, file=sys.stderr)
        st = load()
        ms = M.load_state()
        frozen = bool(ms.get("frozen"))
        red_on = bool(st.get("active"))
        # Drop a waiting confirm without kicking.
        pending = st.get("pending") or {}
        if pending.get("status") == "waiting":
            pending["status"] = "cancelled"
            pending["ended"] = time.time()
            st["pending"] = pending
            _edit_dm(pending, {
                "title": "❌ CODE RED canceled",
                "color": 0x99AAB5,
                "description": "Code Green was used, so this confirmation was canceled. Nobody was kicked.",
            }, components=[])
        unfreeze_note = ""
        if frozen:
            n, missing, changed = M.do_unfreeze(ms)
            M.save_state(ms)
            M.update_panel(ms)
            extra = f", skipped {missing} deleted" if missing else ""
            unfreeze_note = f"{n} channels restored{extra}" + ("" if changed else " (already open)")
            note = None
            try:
                payload = {"embeds": [{"title": "✅ CODE GREEN — all good now", "color": GREEN,
                                       "description": "Everything is back to normal and the server is open again. Thanks for your patience! 👻\n— The Owner"}]}
                if is_quiet():
                    payload.update({"allowed_mentions": {"parse": []}, "flags": 4096})
                else:
                    payload.update({"content": "@everyone", "allowed_mentions": {"parse": ["everyone"]}})
                note = M.req("POST", f"/channels/{M.TEXT_CHAT}/messages", payload)
            except RuntimeError as e:
                print("over note failed:", e, file=sys.stderr)
            if note:
                ms = M.load_state()
                ms["online_notice"] = {"channel": M.TEXT_CHAT, "id": note["id"], "delete_at": time.time() + 12 * 3600}
                M.save_state(ms)
        st.update({"active": False, "ended": time.time()})
        save(st)
        refresh_panels(st)
        if not red_on and not frozen and not blue:
            return "code green: nothing else to do (server already open)"
        parts = []
        if blue:
            parts.append("code blue off")
        if red_on:
            parts.append("code red off")
        if unfreeze_note:
            parts.append(unfreeze_note)
        alog("✅ **CODE GREEN** by the Owner — " + (", ".join(parts) if parts else "all clear") + ".", GREEN)
        return "code green: " + (", ".join(parts) if parts else "all clear")
    finally:
        lk.close()


def check_panel(st):
    """Buttons on the Code Red panel are handled by interactions.py. No reactions are used."""
    return


def test():
    """Dry run: post a summary in #server-control. Kicks nobody."""
    members = list_members()
    kick, skipped = classify_members(members)
    n_bots = sum(1 for r in skipped if r.get("reason") == "bot")
    names = ", ".join(
        (r.get("nick") or r.get("global_name") or r.get("username") or r["id"])
        for r in kick[:20]
    ) or "none"
    summary = (
        f"**Dry run, nobody was kicked.** A confirmed Code Red would kick **{len(kick)}** "
        f"member{'s' if len(kick) != 1 else ''}"
        + (f" ({names})" if kick else "")
        + f", and would skip the Owner, reshiblox, and {n_bots} bot"
        + ("s" if n_bots != 1 else "")
        + ". Pressing ✅ Code Red first sends a confirmation DM (✅ Confirm Code Red / ❌ Cancel)."
    )
    emb = panel_embed(load())
    emb["title"] = "🚨 CODE RED (TEST)"
    emb["fields"].append({"name": "Test summary", "value": summary[:1024], "inline": False})
    m = M.req("POST", f"/channels/{CONTROL_CH}/messages", {
        "content": f"<@{OWNER}>",
        "embeds": [emb],
        "allowed_mentions": {"users": [OWNER]},
    })
    alog(f"🧪 **CODE RED test** — dry run posted in <#{CONTROL_CH}> (nobody was kicked). Would kick {len(kick)}.", 0x3498DB)
    return f"test posted {m['id']} in {CONTROL_CH}; would kick {len(kick)}; skipped {len(skipped)}"


def main():
    if "--status" in sys.argv:
        print(json.dumps(load()))
        return
    if "--test" in sys.argv:
        print(test())
        return
    if "--expire-at" in sys.argv:
        try:
            when = float(sys.argv[sys.argv.index("--expire-at") + 1])
        except Exception:
            when = 0
        delay = max(0, when - time.time()) + 0.5
        if delay:
            time.sleep(min(delay, EXPIRE_SEC + 5))
        lk = _lock()
        try:
            expire_pending()
        finally:
            lk.close()
        return
    if "--request" in sys.argv:
        print(request_confirm())
        return
    if "--red" in sys.argv:
        print(turn_on())
        return
    if "--green" in sys.argv:
        print(turn_off())
        return
    # Default (panel_watch): never kick; keep the panel and expire stale confirms.
    lk = _lock()
    try:
        st = load()
        expire_pending(st, save_state=True)
        st = load()
        ensure_panel(st)
        check_panel(load())
    finally:
        lk.close()


if __name__ == "__main__":
    main()
