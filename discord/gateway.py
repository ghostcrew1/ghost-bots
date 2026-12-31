"""Live Discord gateway listener: runs a panel script the moment the Owner or test account reacts."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import railway_guard  # exits if this bot is hosted on Railway (see railway_hosting.json)

import bot_env; bot_env.inherit_discord_tokens()
import json, os, socket, subprocess, threading, time, random
import websocket
import youtube_fam
import role_invites

TOKEN = os.environ["DISCORD_BOT_TOKEN"]
OWNER = "1516119617980989466"
TEST = "1572421845968224266"
D = "/data/discord"


def _is_owner_event(uid, event=None):
    """Mark, 👑 Owner role in that server, or the HQ test-account special case."""
    try:
        import ghost_hq
        return ghost_hq.is_hq_owner(uid, event)
    except Exception:
        return str(uid or "") == OWNER
INTENTS = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 7) | (1 << 9) | (1 << 10) | (1 << 13) | (1 << 15)  # GUILDS, MEMBERS, MODERATION, VOICE_STATES, GUILD_MESSAGES, REACTIONS, MESSAGE_CONTENT


def test_panel_off():
    """True after the test panel was retired. See saved_testpanel_2026-11-18/RESTORE.md."""
    try:
        return bool(json.load(open(f"{D}/test_access.json")).get("disabled"))
    except Exception:
        return False



import urllib.error
import urllib.request
API = "https://discord.com/api/v10"
G = "1465029066401779815"
_GONE = ("unknown message", "unknown channel", "unknown emoji", "unknown reaction", "10003", "10008", "10014")

def _delete_already_gone(method, path, err, body=""):
    """404 / Unknown * on a message or reaction DELETE is success: the thing is already gone."""
    if method != "DELETE":
        return False
    pl = (path or "").lower()
    if "/messages" not in pl and "/reactions" not in pl:
        return False
    code = getattr(err, "code", None)
    text = f"{err} {body}".lower()
    if code == 404 or "404" in text:
        return True
    return any(g in text for g in _GONE)

def api(method, path):
    r = urllib.request.Request(API + path, method=method, data=b"" if method in ("PUT",) else None,
        headers={"Authorization": f"Bot {TOKEN}", "User-Agent": "DiscordBot (ghost, 1.0)", "X-Audit-Log-Reason": "panel"})
    try:
        urllib.request.urlopen(r, timeout=10).read()
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        if _delete_already_gone(method, path, e, body):
            return
        print("fast api error", method, path, e, flush=True)
    except Exception as e:
        if _delete_already_gone(method, path, e):
            return
        print("fast api error", method, path, e, flush=True)

def note_tap(uid, mid, emo, action):
    """So panel_watch/test_access does not apply the same tap again."""
    rec = {"uid": str(uid), "mid": str(mid), "emo": emo, "action": action, "t": time.time()}
    try:
        with open("/data/tmp/test_access.recent_taps.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass

def fast_path(d):
    """Act on the tap right away (one Discord call), before the full script tidies up."""
    try: ta = json.load(open(f"{D}/test_access.json"))
    except Exception: return
    if ta.get("disabled"):
        return
    u, mid, emo = d.get("user_id"), str(d.get("message_id")), d["emoji"].get("name")
    role = ta.get("role")
    can = u == OWNER or (u == TEST and ta.get("unlocked")) or u in (ta.get("pw_users") or [])
    def grant(who): threading.Thread(target=api, args=("PUT", f"/guilds/{G}/members/{who}/roles/{role}"), daemon=True).start()
    def revoke(who): threading.Thread(target=api, args=("DELETE", f"/guilds/{G}/members/{who}/roles/{role}"), daemon=True).start()
    def clear_tap():
        """Remove this user's reaction within ~1s. Never touches the bot's seed reactions."""
        if not u or not mid or not emo:
            return
        ch = d.get("channel_id") or ta.get("channel")
        if not ch:
            return
        import urllib.parse
        # Run now, not after test_access finishes (that can wait on a 120s flock).
        api("DELETE", f"/channels/{ch}/messages/{mid}/reactions/{urllib.parse.quote(emo)}/{u}")
    # Instantly clear user taps on the test-control panel, owner panel, reminder, and 🙋 requests.
    panel_ids = {str(ta.get("panel")), str(ta.get("owner_panel")), str(ta.get("reminder"))} | set(ta.get("requests") or {}) | set(ta.get("pw_pending") or {})
    if mid in panel_ids and emo:
        threading.Thread(target=clear_tap, daemon=True).start()
    if u == OWNER and emo in ("✅", "❌") and mid in (ta.get("pw_pending") or {}):
        # Owner answered a password approval DM: remember the answer and clear the buttons right away
        try: fd = json.load(open(f"{D}/pw_decisions.json"))
        except Exception: fd = {}
        fd[mid] = "yes" if emo == "✅" else "no"
        json.dump(fd, open(f"{D}/pw_decisions.json", "w"))
        dmc = ta["pw_pending"][mid]["dm"]
        threading.Thread(target=api, args=("DELETE", f"/channels/{dmc}/messages/{mid}"), daemon=True).start()
        if emo == "❌":
            who = str((ta.get("pw_pending") or {}).get(mid, {}).get("user") or "")
            view = ta.get("view_role") or "1572705372140212324"
            role = ta.get("role")
            if who and who != OWNER:
                threading.Thread(target=api, args=("DELETE", f"/guilds/{G}/members/{who}/roles/{role}"), daemon=True).start()
                threading.Thread(target=api, args=("DELETE", f"/guilds/{G}/members/{who}/roles/{view}"), daemon=True).start()
            for lst in ("granted", "pw_users", "view_users"):
                ta[lst] = [x for x in (ta.get(lst) or []) if str(x) != who]
            if who == TEST or not ta.get("granted") and not ta.get("pw_users") and not ta.get("view_users"):
                ta["unlocked"] = False
                ta["unlock_how"] = None
            try:
                json.dump(ta, open(f"{D}/test_access.json", "w"), indent=2)
            except Exception:
                pass
            def go():
                try:
                    import test_access as T
                    T.show_panels(ta)
                except Exception as e:
                    print("panel update failed", type(e).__name__, flush=True)
            threading.Thread(target=go, daemon=True).start()
        return
    owner_msgs = {str(ta.get("owner_panel")), str(ta.get("reminder"))} | set(ta.get("requests") or {})
    if mid in owner_msgs and u != OWNER:
        import urllib.parse
        threading.Thread(target=api, args=("DELETE", f"/channels/{CONTROL}/messages/{mid}/reactions/{urllib.parse.quote(emo)}/{u}"), daemon=True).start()
        return
    view = ta.get("view_role") or "1572705372140212324"
    def revoke_view(who):
        threading.Thread(target=api, args=("DELETE", f"/guilds/{G}/members/{who}/roles/{view}"), daemon=True).start()
    def push_panels(state):
        def go():
            try:
                import test_access as T
                T.show_panels(state)
            except Exception as e:
                print("panel update failed", type(e).__name__, flush=True)
        threading.Thread(target=go, daemon=True).start()
    def persist(state):
        try:
            json.dump(state, open(f"{D}/test_access.json", "w"), indent=2)
        except Exception:
            pass
    if mid == str(ta.get("panel")) and emo == "✅" and can:
        who = TEST if u == OWNER else u
        grant(who)
        note_tap(u, mid, emo, "on")
    elif mid == str(ta.get("panel")) and emo == "❌":
        # ❌ always drops Full Access AND admin view; does not require unlocked buttons
        who = TEST if u == OWNER else u
        revoke(who)
        revoke_view(who)
        note_tap(u, mid, emo, "off")
        for lst in ("granted", "pw_users", "view_users"):
            ta[lst] = [x for x in (ta.get(lst) or []) if str(x) != str(who)]
        if str(who) == TEST:
            ta["unlocked"] = False
        if not ta.get("granted") and not ta.get("pw_users") and not ta.get("view_users"):
            ta["unlock_how"] = None
        persist(ta); push_panels(ta)
    elif mid == str(ta.get("panel")) and emo == "🙋":
        note_tap(u, mid, emo, "ask")
        pending({"type": "ask", "user": u})
    elif u == OWNER and emo == "✅" and mid == str(ta.get("owner_panel")):
        note_tap(u, mid, emo, "owner_on")
        ta["unlocked"] = True
        ta["unlock_how"] = "owner"
        persist(ta); push_panels(ta)
        pending({"type": "owner_unlock"})
    elif u == OWNER and emo == "❌" and mid in (str(ta.get("owner_panel")), str(ta.get("reminder"))):
        note_tap(u, mid, emo, "owner_off")
        for who in set((ta.get("granted") or []) + (ta.get("pw_users") or []) + (ta.get("view_users") or []) + [TEST]):
            if who == OWNER:
                continue
            revoke(who)
            revoke_view(who)
        ta["unlocked"] = False
        ta["unlock_how"] = None
        ta["granted"] = []
        ta["pw_users"] = []
        ta["view_users"] = []
        persist(ta); push_panels(ta)
        if mid == str(ta.get("reminder")):
            gone(mid); pending({"type": "lock", "mid": mid})
    elif u == OWNER and emo == "👍" and mid == str(ta.get("reminder")):
        gone(mid); pending({"type": "fine", "mid": mid})
    elif u == OWNER and emo == "✅" and mid in (ta.get("requests") or {}):
        who = ta["requests"][mid]
        grant(who); gone(mid); pending({"type": "approve", "user": who, "mid": mid})

CONTROL = "1577838375782842378"
def gone(mid):
    threading.Thread(target=api, args=("DELETE", f"/channels/{CONTROL}/messages/{mid}"), daemon=True).start()
def pending(op):
    with open(f"{D}/ta_pending.jsonl", "a") as f: f.write(json.dumps(op) + "\n")

def panels():
    m = {}
    def ld(f):
        try: return json.load(open(f"{D}/{f}"))
        except Exception: return {}
    mt, vc, ta, cr = ld("maintenance.json"), ld("vc_freeze.json"), ld("test_access.json"), ld("code_red.json")
    if cr.get("panel_message"): m[str(cr["panel_message"])] = "code_red.py"
    if mt.get("panel_message"): m[str(mt["panel_message"])] = "maintenance.py"
    for k in ("panel_message", "panel_id", "panel"):
        if vc.get(k): m[str(vc[k])] = "vc_freeze.py"
    if not ta.get("disabled"):
        for k in ("panel", "owner_panel"):
            if ta.get(k): m[str(ta[k])] = "test_access.py"
        if ta.get("reminder"): m[str(ta["reminder"])] = "test_access.py"
        for pid in list(ta.get("pw_pending") or {}) + list(ta.get("dm_remind") or {}):
            m[str(pid)] = "test_access.py"
        for rid in (ta.get("requests") or {}):
            m[str(rid)] = "test_access.py"
    # Hardcoded fallbacks so a mid-write or empty JSON cannot drop a known panel tap.
    m.setdefault("1575697871272022069", "maintenance.py")
    m.setdefault("1575697859918172312", "code_red.py")
    m.setdefault("1575697889492078683", "vc_freeze.py")
    if not (ta.get("disabled")):
        m.setdefault("1575697899172667433", "test_access.py")
        if ta.get("panel"):
            m.setdefault(str(ta["panel"]), "test_access.py")
    return m

def run(script, *args):
    def go():
        subprocess.run(["flock", f"/data/tmp/lock-{script}", "timeout", "120", "python3", script, *args], cwd=D,
                       stdout=open("/data/tmp/gateway_runs.log", "a"), stderr=subprocess.STDOUT)
    threading.Thread(target=go, daemon=True).start()


def _clear_reaction(d):
    import urllib.parse
    emo = (d.get("emoji") or {}).get("name")
    if not emo:
        return
    threading.Thread(target=api, args=("DELETE", f"/channels/{d['channel_id']}/messages/{d['message_id']}/reactions/{urllib.parse.quote(emo)}/{d['user_id']}"), daemon=True).start()


def ack_control_panel(script, frozen):
    """Flip the panel embed immediately so a tap feels instant."""
    try:
        if script == "maintenance.py":
            import maintenance as M
            M.ack_panel(frozen)
        elif script == "vc_freeze.py":
            import vc_freeze as V
            V.ack_panel(frozen)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "panel ack failed", type(e).__name__, flush=True)

CODE_EMOJIS = {"🚨": "codered", "🟢": "codegreen", "🔵": "codeblue"}

def code(cmd, uid=None):
    """code red / code green / code blue: same command whether typed in #server-control or tapped on the panel."""
    import sys; sys.path.insert(0, D)
    import maintenance as M
    args = list(M.CODE_CMDS[cmd])
    if cmd == "codered" and uid:
        args += ["--request-for", str(uid)]
    def go():
        subprocess.run(args, cwd=D, stdout=open("/data/tmp/gateway_runs.log", "a"), stderr=subprocess.STDOUT)
    threading.Thread(target=go, daemon=True).start()

def code_red(green=False):
    code("codegreen" if green else "codered")

LB = threading.Event()
def lb_worker():
    # redraw the message leaderboard right after new messages; bursts share one redraw
    while True:
        LB.wait(); LB.clear()
        try: subprocess.run(["flock", "/data/tmp/lock-msg_leaderboard.py", "timeout", "60", "python3", f"{D}/msg_leaderboard.py", "--force"],
                            cwd=D, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception: pass
threading.Thread(target=lb_worker, daemon=True).start()

def dm_sweeper():
    """Owner's DMs stay clean: bot messages delete 5 s after they arrive, except the newest
    password DM, anything still waiting on his ✅/❌, "📧 Backup email sent…" DMs and 🤝 partnership requests/notes (they always stay)."""
    import datetime
    H = {"Authorization": f"Bot {TOKEN}", "User-Agent": "DiscordBot (ghost, 1.0)", "Content-Type": "application/json"}
    def call(m, path, body=None):
        r = urllib.request.Request(API + path, method=m, headers=H, data=json.dumps(body).encode() if body is not None else None)
        d = urllib.request.urlopen(r, timeout=10).read()
        return json.loads(d) if d else None
    dmc = me = None
    while True:
        try:
            if not dmc:
                dmc = call("POST", "/users/@me/channels", {"recipient_id": OWNER})["id"]
                me = call("GET", "/users/@me")["id"]
            try: ta = json.load(open(f"{D}/test_access.json"))
            except Exception: ta = {}
            keep = set(ta.get("pw_pending") or {}) | set(ta.get("dm_remind") or {})
            try: keep |= set(json.load(open(f"{D}/dm_keep.json")))
            except Exception: pass
            msgs = call("GET", f"/channels/{dmc}/messages?limit=25") or []
            newest_pw = next((m["id"] for m in msgs if any((e.get("title") or "").startswith("🔑 New test panel password") for e in m.get("embeds") or [])), None)
            now = datetime.datetime.now(datetime.timezone.utc)
            for m in msgs:
                if m["author"]["id"] != me or m["id"] in keep or m["id"] == newest_pw: continue
                if m.get("pinned"): continue  # pinned DMs (like the YouTube invite) stay forever
                if m.get("reactions"): continue  # has buttons: still waiting on the Owner
                if (m.get("content") or "").lstrip().startswith("📧 Backup email sent"): continue  # permanent backup-email DMs always stay
                # 🤝 Partnership requests and their outcome notes go ONLY to the Owner's DM and must NEVER be auto-deleted.
                if m.get("components"): continue  # any message with buttons (Accept / Deny / Open their server) stays until the Owner is done
                _t = ((m.get("embeds") or [{}])[0].get("title") or "")
                _c = (m.get("content") or "").lstrip()
                if "Partnership Request" in _t or _c.startswith(("✅ **Partner", "❌ **Partner", "🚫 **Partner", "🧪 TEST request", "🏷️", "🤝")): continue
                age = (now - datetime.datetime.fromisoformat(m["timestamp"])).total_seconds()
                if age >= 5:
                    try: call("DELETE", f"/channels/{dmc}/messages/{m['id']}")
                    except Exception: pass
        except Exception:
            time.sleep(5)
        time.sleep(1.5)

threading.Thread(target=dm_sweeper, daemon=True).start()

def _uname(u):
    return u.get("global_name") or u.get("username") or u.get("id")

def mod_log(t, d):
    """Bans / unbans / kicks / timeouts -> #🔨ban-kick-timeout-log. Runs in a background thread."""
    import sys; sys.path.insert(0, D)
    try:
        import admin_log, maintenance as M
        if t in ("GUILD_BAN_ADD", "GUILD_BAN_REMOVE"):
            u = d.get("user", {}); uid = u.get("id"); typ = 22 if t == "GUILD_BAN_ADD" else 23
            by = reason = None
            for _ in range(3):
                time.sleep(1.5)
                try:
                    al = M.req("GET", f"/guilds/{G}/audit-logs?action_type={typ}&limit=5")
                    e = next((e for e in al.get("audit_log_entries", []) if e.get("target_id") == uid), None)
                    if e: by, reason = e.get("user_id"), e.get("reason"); break
                except Exception: pass
            who = f" by <@{by}>" if by else ""
            if typ == 22:
                txt = f"🔨 **Ban** — <@{uid}> ({_uname(u)}) was banned{who}."
            else:
                txt = f"♻️ **Unban** — <@{uid}> ({_uname(u)}) was unbanned{who}."
            if reason: txt += f"\nReason: {reason}"
            admin_log.log_ban(txt, admin_log.RED if typ == 22 else admin_log.GREEN)
        elif t == "GUILD_AUDIT_LOG_ENTRY_CREATE":
            typ, tgt, by, reason = d.get("action_type"), d.get("target_id"), d.get("user_id"), d.get("reason")
            if typ == 20:
                txt = f"👢 **Kick** — <@{tgt}> was kicked by <@{by}>."
            elif typ == 24:
                ch = next((c for c in d.get("changes") or [] if c.get("key") == "communication_disabled_until"), None)
                if not ch or by == BOT_ID: return  # bot's own spam timeouts are logged by spam_strikes.py
                if ch.get("new_value"):
                    txt = f"⏱️ **Timeout** — <@{tgt}> was timed out by <@{by}> until <t:{int(__import__('datetime').datetime.fromisoformat(ch['new_value'].replace('Z','+00:00')).timestamp())}:f>."
                else:
                    txt = f"⏱️ **Timeout removed** — <@{by}> removed <@{tgt}>'s timeout."
            else:
                return
            if reason: txt += f"\nReason: {reason}"
            admin_log.log_ban(txt, admin_log.ORANGE)
    except Exception as e:
        print("mod_log error", type(e).__name__, flush=True)

BOT_ID = "1572385649699328010"

_invite_uses = {}
_invite_ready = False
_invite_lock = threading.Lock()

def fetch_invite_uses():
    r = urllib.request.Request(
        API + f"/guilds/{G}/invites", method="GET",
        headers={"Authorization": f"Bot {TOKEN}", "User-Agent": "DiscordBot (ghost, 1.0)"},
    )
    raw = urllib.request.urlopen(r, timeout=10).read()
    data = json.loads(raw) if raw else []
    return {inv["code"]: int(inv.get("uses") or 0) for inv in data}

def refresh_invites():
    global _invite_uses, _invite_ready
    try:
        now = fetch_invite_uses()
        with _invite_lock:
            _invite_uses = now
            _invite_ready = True
    except Exception as e:
        print("invite cache error", type(e).__name__, flush=True)


def snapshot_invite_uses():
    """Fetch current invite uses, update the cache, return (prev, now, ready).

    Shared by YouTube/role-invite grants and join alerts so the used invite can
    be reported without a second fetch overwriting the snapshot.
    """
    global _invite_uses, _invite_ready
    now = fetch_invite_uses()
    with _invite_lock:
        prev = dict(_invite_uses)
        ready = _invite_ready
        _invite_uses = now
        _invite_ready = True
    return prev, now, ready


YT_FAM = "1572673992370683999"
TEST_ROLE = "1572425132310401125"
GHOST = "1572406494962516070"
FULL_ACCESS = "1572431172133453844"
# never restore staff roles or Full Access onto the test account on join
STAFF_ROLES = {"1477990595736899634", "1572407906169782353", "1572407907427815599"}  # Admin, Mod, Helper

def roles_to_restore(saved_roles):
    """Roles to put back on the test account at rejoin: Test Account, Ghost, YouTube Fam.
    Never Admin/Mod/Helper, and never Full Access (join starts locked)."""
    roles = [str(r) for r in (saved_roles or [])]
    for r in (TEST_ROLE, GHOST, YT_FAM):
        if r not in roles:
            roles.append(r)
    return [r for r in roles if r and r not in STAFF_ROLES and r != FULL_ACCESS and r != "1572705372140212324"]

def restore_code_red_roles(member):
    """If test.ghost.community rejoins after a Code Red kick, restore its saved roles once.

    Runs after default join handling (YouTube/test-control invites, restore_test_account,
    welcome, join-roles). Never grants staff roles, Full Access, or Admin View, so it
    does not fight start_locked from the Test Control invite handler. Clears the saved
    entry so it only restores once.
    """
    user = member.get("user") or {}
    mid = str(user.get("id") or "")
    if mid != TEST:
        return
    path = f"{D}/code_red_kicked.json"
    try:
        data = json.load(open(path))
    except Exception:
        return
    members = data.get("members") if isinstance(data, dict) else None
    if not isinstance(members, dict):
        return
    entry = members.get(mid)
    if not entry:
        return
    roles = [str(r) for r in (entry.get("roles") or []) if r]
    roles = [r for r in roles if r not in STAFF_ROLES and r != FULL_ACCESS and r != "1572705372140212324"]
    for role in roles:
        threading.Thread(target=api, args=("PUT", f"/guilds/{G}/members/{mid}/roles/{role}"), daemon=True).start()
    members.pop(mid, None)
    data["members"] = members
    try:
        tmp = path + ".tmp"
        json.dump(data, open(tmp, "w"), indent=2)
        os.replace(tmp, path)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "code_red_kicked clear failed", type(e).__name__, flush=True)
    print(time.strftime("%H:%M:%S"), "restored code red roles for test account", " ".join(roles) or "(none)", flush=True)
    try:
        import admin_log
        admin_log.log_ban(
            "🔄 **Code Red role restore** — test.ghost.community rejoined; restored saved roles"
            + (f" (`{'`, `'.join(roles)}`)" if roles else " (none left to restore)")
            + ". That saved entry was cleared so it only restores once.",
            admin_log.BLUE,
        )
    except Exception:
        pass


def restore_test_account(member):
    """On rejoin, restore normal test-account roles. Always start locked: no Full Access."""
    user = member.get("user") or {}
    mid = str(user.get("id") or "")
    if mid != TEST:
        return
    try:
        saved = json.load(open(f"{D}/test_account_roles.json"))
    except Exception:
        saved = {}
    roles = roles_to_restore(saved.get("roles") or [])
    for role in roles:
        threading.Thread(target=api, args=("PUT", f"/guilds/{G}/members/{mid}/roles/{role}"), daemon=True).start()
    print(time.strftime("%H:%M:%S"), "restored test account roles", " ".join(roles), flush=True)
    try:
        import test_access
        test_access.start_locked(mid)
        print(time.strftime("%H:%M:%S"), "test account start locked", flush=True)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "start_locked error", type(e).__name__, str(e)[:200], flush=True)

def on_join_youtube(member, snapshot=None):
    """Compare a cached invite snapshot; grant ▶️ YouTube Fam or a staff role invite if used.

    snapshot is (prev, now, ready) from snapshot_invite_uses(), shared with join
    alerts. Returns the list of (code, delta) that increased, or None if the
    snapshot was not ready or the fetch failed.
    """
    user = member.get("user") or {}
    member_id = str(user.get("id") or "")
    is_bot = bool(user.get("bot"))
    if snapshot is None:
        try:
            snapshot = snapshot_invite_uses()
        except Exception as e:
            print("invite fetch on join failed", type(e).__name__, flush=True)
            return None
    prev, now, ready = snapshot
    if not ready:
        # First snapshot after a restart: don't guess. invite_rewards can catch it.
        return None
    increased = youtube_fam.increased_codes(prev, now)
    granted = False
    cfg = youtube_fam.load_config()
    code = youtube_fam.youtube_code(cfg)
    role_id = youtube_fam.youtube_role(cfg)
    if code and role_id:
        used = youtube_fam.youtube_used(prev, now, code)
        if youtube_fam.should_grant(member_id, is_bot=is_bot, used=used):
            youtube_fam.add_pending(member_id)
            threading.Thread(target=api, args=("PUT", f"/guilds/{G}/members/{member_id}/roles/{role_id}"), daemon=True).start()
            print(time.strftime("%H:%M:%S"), "youtube invite join", member_id, flush=True)
            granted = True
    for entry in role_invites.load():
        ecode, erole = str(entry.get("code") or ""), str(entry.get("role_id") or "")
        if not ecode or not erole or ecode == code:
            continue
        used = youtube_fam.youtube_used(prev, now, ecode)
        if not role_invites.should_grant(member_id, erole, is_bot=is_bot, used=used, entry=entry):
            continue
        threading.Thread(target=api, args=("PUT", f"/guilds/{G}/members/{member_id}/roles/{erole}"), daemon=True).start()
        for extra in entry.get("extra_roles") or []:
            if str(extra) not in role_invites.STAFF_ROLES | role_invites.FORBIDDEN_ROLES | {role_invites.FULL_ACCESS}:
                threading.Thread(target=api, args=("PUT", f"/guilds/{G}/members/{member_id}/roles/{extra}"), daemon=True).start()
        print(time.strftime("%H:%M:%S"), "role invite join", entry.get("role_name") or erole, member_id, flush=True)
        if entry.get("kind") == "test_control":
            try:
                import test_access
                test_access.start_locked(member_id)
                print(time.strftime("%H:%M:%S"), "test control start locked", member_id, flush=True)
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "start_locked error", type(e).__name__, str(e)[:200], flush=True)
        granted = True
    return increased


_send_lock = threading.Lock()
_resume = {"session_id": None, "seq": None}


def _ws_send(ws, payload):
    with _send_lock:
        ws.send(json.dumps(payload))


def _force_close(ws):
    """Drop a dead gateway socket immediately so recv() does not sit on a long timeout."""
    try:
        sock = getattr(ws, "sock", None)
        if sock is not None:
            try:
                sock.settimeout(1)
            except Exception:
                pass
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
        try:
            ws.close()
        except Exception:
            pass
    except Exception:
        pass


def session():
    # Only block on a fresh invite snapshot the first time; reconnects reuse the cache
    # and resume missed joins instead of waiting on a possibly slow REST call.
    if not _invite_ready:
        refresh_invites()
    ws = websocket.create_connection("wss://gateway.discord.gg/?v=10&encoding=json", timeout=15)
    hello = json.loads(ws.recv()); interval = hello["d"]["heartbeat_interval"] / 1000
    seq = {"s": _resume["seq"]}; alive = {"ok": True}; acked = {"ok": True}
    ws.settimeout(5)
    def beat():
        time.sleep(interval * random.random())
        while alive["ok"]:
            if not acked["ok"]:
                print(time.strftime("%H:%M:%S"), "heartbeat not ACKed, reconnecting", flush=True)
                alive["ok"] = False
                _force_close(ws)
                break
            acked["ok"] = False
            try: _ws_send(ws, {"op": 1, "d": seq["s"]})
            except Exception:
                alive["ok"] = False
                _force_close(ws)
                break
            end = time.monotonic() + interval
            ack_by = time.monotonic() + 12  # a healthy ACK takes <1 s; 12 s of silence = zombie socket
            while alive["ok"] and time.monotonic() < end:
                if not acked["ok"] and time.monotonic() > ack_by:
                    print(time.strftime("%H:%M:%S"), "heartbeat ACK overdue (12s), reconnecting", flush=True)
                    alive["ok"] = False
                    _force_close(ws)
                    break
                time.sleep(min(0.5, max(0.05, end - time.monotonic())))
    threading.Thread(target=beat, daemon=True).start()
    ident = {"token": TOKEN, "intents": INTENTS,
             "properties": {"os": "linux", "browser": "ghostbot", "device": "ghostbot"}}
    if _resume["session_id"] is not None and _resume["seq"] is not None:
        _ws_send(ws, {"op": 6, "d": {"token": TOKEN, "session_id": _resume["session_id"], "seq": _resume["seq"]}})
    else:
        _ws_send(ws, {"op": 2, "d": ident})
    last_event = time.monotonic()
    try:
        while alive["ok"]:
            try:
                raw = ws.recv()
            except (websocket.WebSocketTimeoutException, TimeoutError):
                if not alive["ok"]:
                    break
                if time.monotonic() - last_event > max(interval * 2, 30):
                    print(time.strftime("%H:%M:%S"), "gateway silent, reconnecting", flush=True)
                    break
                continue
            except (websocket.WebSocketConnectionClosedException, OSError) as e:
                print(time.strftime("%H:%M:%S"), "gateway reconnect: socket closed", type(e).__name__, flush=True)
                break
            if not raw: break
            last_event = time.monotonic()
            p = json.loads(raw)
            if p.get("s") is not None:
                seq["s"] = p["s"]
                _resume["seq"] = p["s"]
            if p["op"] == 11: acked["ok"] = True
            if p["op"] == 1:
                try: _ws_send(ws, {"op": 1, "d": seq["s"]})
                except Exception: pass
            if p["op"] == 7:
                print(time.strftime("%H:%M:%S"), "gateway reconnect: opcode 7", flush=True)
                break
            if p["op"] == 9:
                print(time.strftime("%H:%M:%S"), "gateway reconnect: invalid session", bool(p.get("d")), flush=True)
                if not p.get("d"):
                    _resume["session_id"] = None
                    _resume["seq"] = None
                break
            if p.get("t") == "READY":
                _resume["session_id"] = (p.get("d") or {}).get("session_id")
                _resume["seq"] = seq["s"]
                print("gateway ready", flush=True)
                try:
                    import guild_guard  # 👻 auto-leave servers that aren't Ghost Squad / Ghost HQ / test server
                    guild_guard.on_gateway_event(p.get("t"), p.get("d"), TOKEN, "Grok")
                except Exception:
                    pass
                try:
                    import hq_access
                    threading.Thread(target=hq_access.seed_from_guild, daemon=True).start()
                except Exception:
                    pass
                threading.Thread(target=refresh_invites, daemon=True).start()
                try:
                    import early_leave  # 🚪 seed join times for the 2-day early-leave alert
                    threading.Thread(target=early_leave.seed_from_guild, daemon=True).start()
                except Exception:
                    pass
                try:
                    import hq_members
                    hq_members.prewarm()  # /record name autocomplete over Ghost Squad members
                except Exception:
                    pass
            if p.get("t") == "RESUMED":
                print("gateway ready", flush=True)
            if p.get("t") == "GUILD_CREATE":
                try:
                    import guild_guard  # 👻 auto-leave servers that aren't Ghost Squad / Ghost HQ / test server
                    guild_guard.on_gateway_event(p.get("t"), p.get("d"), TOKEN, "Grok")
                except Exception:
                    pass
            t = p.get("t")
            if t in ("VOICE_STATE_UPDATE", "GUILD_CREATE"):
                try:
                    import vc_xp  # Voice Channel XP: track who is in VC (The Ghost Community only)
                    if t == "VOICE_STATE_UPDATE": vc_xp.on_voice_state(p["d"])
                    else: vc_xp.on_guild_create(p["d"])
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "vc xp event error", t, type(e).__name__, str(e)[:200], flush=True)
            if t in ("MESSAGE_CREATE", "MESSAGE_UPDATE"):
                try:
                    import bump_reminder  # DISBOARD "Bump done!" -> thank + 2h reminder (REST post runs off-thread)
                    if bump_reminder.is_bump_success(p["d"]):
                        threading.Thread(target=bump_reminder.on_message, args=(p["d"],), daemon=True).start()
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "bump reminder error", type(e).__name__, str(e)[:200], flush=True)
            if t in ("INTERACTION_CREATE", "VOICE_STATE_UPDATE", "GUILD_CREATE", "CHANNEL_DELETE", "GUILD_MEMBER_ADD",
                     "GUILD_MEMBER_REMOVE", "GUILD_MEMBER_UPDATE"):
                try:
                    import interactions, vc_maker, extras
                    if t == "INTERACTION_CREATE":
                        threading.Thread(target=interactions.handle_safe, args=(p["d"],), daemon=True).start()
                    elif t == "VOICE_STATE_UPDATE": vc_maker.on_voice_state(p["d"])
                    elif t == "GUILD_CREATE" and str(p["d"].get("id")) == G: vc_maker.on_guild_create(p["d"])
                    elif t == "CHANNEL_DELETE": vc_maker.on_channel_delete(p["d"])
                    elif t == "GUILD_MEMBER_ADD" and str(p["d"].get("guild_id")) == "1577836105427066923":
                        try:
                            import hq_access
                            threading.Thread(target=hq_access.on_member_add, args=(p["d"],), daemon=True).start()
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "hq access join error", type(e).__name__, str(e)[:200], flush=True)
                    elif t == "GUILD_MEMBER_ADD" and str(p["d"].get("guild_id")) == G:
                        print(time.strftime("%H:%M:%S"), "member joined -> welcome.py", flush=True)
                        import member_records; threading.Thread(target=member_records.on_member_add, args=(p["d"],), daemon=True).start()  # 📒 permanent record + HQ-only alerts
                        try:
                            import early_leave; threading.Thread(target=early_leave.record_join, args=(p["d"],), daemon=True).start()  # 🚪 remember join time
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "early-leave join hook error", type(e).__name__, flush=True)
                        try:
                            import partners as _ptn; threading.Thread(target=_ptn.on_member_add, args=(p["d"],), daemon=True).start()  # 🤝 approved partner who wasn't here yet gets the Partners role
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "partner role join error", type(e).__name__, str(e)[:200], flush=True)
                        invite_snapshot = None
                        increased_invites = None
                        try:
                            invite_snapshot = snapshot_invite_uses()
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "invite fetch on join failed", type(e).__name__, str(e)[:200], flush=True)
                        try:
                            increased_invites = on_join_youtube(p["d"], snapshot=invite_snapshot)  # ▶️ YouTube Fam if they used the YouTube invite
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "youtube invite error", type(e).__name__, str(e)[:200], flush=True)
                        try:
                            restore_test_account(p["d"])  # saved roles + YouTube Fam; never Admin/Mod/Helper
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "test role restore error", type(e).__name__, str(e)[:200], flush=True)
                        try:
                            import verify
                            result = verify.grant_on_join(p["d"])  # 👻 Ghost on join (skips bots, pending, ⏳ Restricted)
                            print(time.strftime("%H:%M:%S"), "ghost on join", result, flush=True)
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "ghost join role error", type(e).__name__, str(e)[:200], flush=True)
                        try:
                            import server_verify
                            threading.Thread(target=server_verify.on_join, args=(p["d"],), daemon=True).start()  # ✅ picture code in #✅│verify
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "server verify join error", type(e).__name__, str(e)[:200], flush=True)
                        run("welcome.py")  # welcome in #welcome-center once they have 👻 Ghost
                        extras.on_member_add(p["d"])  # /join-roles (never staff roles)
                        try:
                            restore_code_red_roles(p["d"])  # after default join handling; once
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "code red role restore error", type(e).__name__, str(e)[:200], flush=True)
                        try:
                            import join_alert
                            threading.Thread(
                                target=join_alert.on_member_add,
                                args=(p["d"],),
                                kwargs={"increased_invites": increased_invites},
                                daemon=True,
                            ).start()
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "join alert error", type(e).__name__, str(e)[:200], flush=True)
                    elif t == "GUILD_MEMBER_REMOVE":
                        extras.on_member_remove(p["d"])  # /farewell
                        if str(p["d"].get("guild_id")) == G:
                            import member_records; threading.Thread(target=member_records.on_member_remove, args=(p["d"],), daemon=True).start()
                            try:
                                import server_verify; threading.Thread(target=server_verify.on_leave, args=(p["d"],), daemon=True).start()  # drop their code picture
                            except Exception as e: print("server verify leave hook error", type(e).__name__, flush=True)
                            try:
                                import partner_blacklist; threading.Thread(target=partner_blacklist.on_member_remove, args=(p["d"],), daemon=True).start()
                            except Exception as e: print("partner blacklist leave hook error", type(e).__name__, flush=True)
                            try:
                                import early_leave; threading.Thread(target=early_leave.on_member_remove, args=(p["d"],), daemon=True).start()  # 🚪 HQ alert if they left within 2 days
                            except Exception as e: print("early-leave hook error", type(e).__name__, flush=True)
                            try:
                                import goodbye; threading.Thread(target=goodbye.on_member_remove, args=(p["d"],), daemon=True).start()  # 👋 goodbye in #welcome-center
                            except Exception as e: print("goodbye hook error", type(e).__name__, flush=True)
                    elif t == "GUILD_MEMBER_UPDATE":
                        extras.on_member_update(p["d"])  # /boost alerts
                        if str(p["d"].get("guild_id")) == G:
                            try:
                                import verify
                                # Pending members (rules screening) get Ghost once pending flips to false.
                                verify.grant_on_join(p["d"])
                                import server_verify; threading.Thread(target=server_verify.on_update, args=(p["d"],), daemon=True).start()  # screening finished -> code
                                try:
                                    import verify_lock; threading.Thread(target=verify_lock.on_member_update, args=(p["d"],), daemon=True).start()  # 🔒 role-only channels
                                except Exception as e:
                                    print("verify_lock hook error", type(e).__name__, flush=True)
                            except Exception as e:
                                print(time.strftime("%H:%M:%S"), "ghost update role error", type(e).__name__, str(e)[:200], flush=True)
                        try:
                            import role_boards
                            threading.Thread(target=role_boards.on_member_update, args=(p["d"],), daemon=True).start()
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "role board member update error", type(e).__name__, str(e)[:200], flush=True)
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "event error", t, type(e).__name__, str(e)[:200], flush=True)
            if p.get("t") in ("GUILD_BAN_ADD", "GUILD_BAN_REMOVE", "GUILD_AUDIT_LOG_ENTRY_CREATE"):
                threading.Thread(target=mod_log, args=(p["t"], p["d"]), daemon=True).start()
            if p.get("t") == "MESSAGE_CREATE":
                d = p["d"]
                if int(d.get("type") or 0) == 6:
                    # "X pinned a message to this channel" — drop notices from our bots.
                    try:
                        import pin_clean
                        if pin_clean.is_ours(d):
                            threading.Thread(
                                target=pin_clean.delete_notice_id,
                                args=(d.get("channel_id"), d.get("id")),
                                daemon=True,
                            ).start()
                    except Exception as e:
                        print(time.strftime("%H:%M:%S"), "pin clean error", type(e).__name__, str(e)[:200], flush=True)
                    continue
                try:   # ✅ typed picture code in #✅│verify (in chat, no threads)
                    import server_verify
                    if server_verify.is_verify_message(d):
                        threading.Thread(target=server_verify.on_message, args=(d,), daemon=True).start()
                        continue
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "server verify error", type(e).__name__, str(e)[:200], flush=True)
                cmd = (d.get("content") or "").strip().lower().lstrip("@").replace(" ", "")
                if str(d.get("channel_id")) == CONTROL and cmd in ("codered", "codegreen", "codeblue") and _is_owner_event(d.get("author", {}).get("id"), d):
                    print(time.strftime("%H:%M:%S"), cmd.upper(), "trigger", flush=True)
                    threading.Thread(target=api, args=("DELETE", f"/channels/{d['channel_id']}/messages/{d['id']}"), daemon=True).start()
                    code(cmd, d.get("author", {}).get("id"))
                    continue
                try:
                    import extras; extras.on_message(d)  # counting game + sticky messages
                except Exception as e: print(time.strftime("%H:%M:%S"), "extras error", type(e).__name__, str(e)[:200], flush=True)
                askgrok_handled = False
                try:
                    import askgrok
                    askgrok_handled = bool(askgrok.on_message(d))
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "askgrok error", type(e).__name__, str(e)[:200], flush=True)
                try: tch = str(json.load(open(f"{D}/test_access.json")).get("channel"))
                except Exception: tch = None
                off = test_panel_off()
                if (not askgrok_handled and not d.get("author", {}).get("bot")
                        and d.get("guild_id") and (off or str(d.get("channel_id")) != tch)):
                    LB.set()
                if askgrok_handled:
                    grok_chat = False
                else:
                  try:
                    import mention_chat
                    mention_chat.observe(d)  # may clear a follow-up session (no reply)
                    grok_chat = mention_chat.should_handle(d)
                  except Exception as e:
                    grok_chat = False
                    print(time.strftime("%H:%M:%S"), "mention chat error", type(e).__name__, str(e)[:200], flush=True)
                # Password handler first, but not for @Grok mentions (those are chat, not a password try).
                # code red/green/blue above only match the bare command with no @Grok, so they never collide.
                if not grok_chat and not off and not d.get("author", {}).get("bot") and tch and str(d.get("channel_id")) == tch:
                    print(time.strftime("%H:%M:%S"), "password attempt", flush=True)
                    import sys; sys.path.insert(0, D)
                    import test_password
                    threading.Thread(target=test_password.handle, args=(tch, d["id"], d.get("content", ""), d["author"]["id"]), daemon=True).start()
                elif grok_chat:
                    threading.Thread(target=mention_chat.handle, args=(d,), daemon=True).start()
            if p.get("t") in ("MESSAGE_REACTION_REMOVE", "MESSAGE_REACTION_REMOVE_ALL", "MESSAGE_REACTION_REMOVE_EMOJI"):
                try:
                    import starboard  # ⭐ starboard: keep the star count on the repost up to date
                    threading.Thread(target=starboard.on_reaction, args=(p["d"],), daemon=True).start()
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "starboard hook error", type(e).__name__, flush=True)
            if p.get("t") == "MESSAGE_REACTION_ADD":
                d = p["d"]
                ch = str(d.get("channel_id") or "")
                mid = str(d.get("message_id") or "")
                emo = (d.get("emoji") or {}).get("name")
                uid = d.get("user_id")
                # any reaction counts for starboard (Dec 19, 2026)
                try:
                    import starboard  # ⭐ starboard: reactions from 3+ people (any emoji) -> repost in #⭐│starboard (once), count kept updated
                    threading.Thread(target=starboard.on_reaction, args=(d,), daemon=True).start()
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "starboard hook error", type(e).__name__, flush=True)
                if ch == CONTROL:
                    print(time.strftime("%H:%M:%S"), "reaction", emo, "by", uid, "on", mid, flush=True)
                try:
                    import code_red as CR
                    if CR.handle_dm_reaction(d):
                        continue
                except Exception as e:
                    print(time.strftime("%H:%M:%S"), "code red dm reaction error", type(e).__name__, str(e)[:200], flush=True)
                try: tpanel = str(json.load(open(f"{D}/test_access.json")).get("panel"))
                except Exception: tpanel = None
                isbot = d.get("member", {}).get("user", {}).get("bot")
                if uid in (OWNER, TEST) or (mid == tpanel and not isbot):
                    script = panels().get(mid)
                    # During maintenance, only the Owner may use any control panel.
                    try:
                        import maintenance as M
                        frozen_now = M.is_frozen()
                        panel_tap = (script in ("maintenance.py", "code_red.py", "vc_freeze.py") or ch == M.CONTROL_CH)
                    except Exception:
                        frozen_now, panel_tap = False, False
                    if frozen_now and panel_tap and not _is_owner_event(uid, d):
                        import urllib.parse
                        if emo:
                            threading.Thread(target=api, args=("DELETE", f"/channels/{ch}/messages/{mid}/reactions/{urllib.parse.quote(emo)}/{uid}"), daemon=True).start()
                        print(time.strftime("%H:%M:%S"), "blocked panel tap during maintenance", emo, uid, script, flush=True)
                        continue
                    # ✅/❌ on the Code Red panel: Owner only. ✅ requests a confirm DM; ❌ turns Code Red off.
                    if script == "code_red.py" and emo in ("✅", "❌"):
                        import urllib.parse
                        threading.Thread(target=api, args=("DELETE", f"/channels/{d['channel_id']}/messages/{d['message_id']}/reactions/{urllib.parse.quote(emo)}/{d['user_id']}"), daemon=True).start()
                        if _is_owner_event(d.get("user_id"), d):
                            cmd = "codered" if emo == "✅" else "codegreen"
                            print(time.strftime("%H:%M:%S"), "tap", emo, "->", cmd, flush=True)
                            code(cmd, d.get("user_id"))
                        continue
                    if script == "maintenance.py" and emo in CODE_EMOJIS:
                        # 🟢/🔵 (and leftover 🚨) on the Server Maintenance panel: Owner only
                        import urllib.parse
                        threading.Thread(target=api, args=("DELETE", f"/channels/{d['channel_id']}/messages/{d['message_id']}/reactions/{urllib.parse.quote(emo)}/{d['user_id']}"), daemon=True).start()
                        if _is_owner_event(d.get("user_id"), d):
                            print(time.strftime("%H:%M:%S"), "tap", emo, "->", CODE_EMOJIS[emo], flush=True)
                            code(CODE_EMOJIS[emo], d.get("user_id"))
                        continue
                    if script:
                        if script == "test_access.py":
                            if test_panel_off():
                                continue
                            fast_path(d)
                        print(time.strftime("%H:%M:%S"), "tap", emo, "->", script, flush=True)
                        if script == "maintenance.py" and emo in ("🔒", "🔓") and _is_owner_event(uid, d):
                            _clear_reaction(d)
                            threading.Thread(target=ack_control_panel, args=("maintenance.py", emo == "🔒"), daemon=True).start()
                            run("maintenance.py", "--freeze" if emo == "🔒" else "--unfreeze")
                            continue
                        if script == "vc_freeze.py" and emo in ("🧊", "🔥") and _is_owner_event(uid, d):
                            _clear_reaction(d)
                            threading.Thread(target=ack_control_panel, args=("vc_freeze.py", emo == "🧊"), daemon=True).start()
                            run("vc_freeze.py", "--freeze" if emo == "🧊" else "--unfreeze")
                            continue
                        run(script)
    finally:
        alive["ok"] = False
        _force_close(ws)

if __name__ == "__main__":
    import sys; sys.path.insert(0, D)
    try: import test_password  # warm up so the first password reply is instant
    except Exception as e: print("warmup failed", e, flush=True)
    try:
        import vc_maker, interactions, verify  # VC Maker worker + slash commands/buttons + verify
        vc_maker.start()
        import extras; extras.start()  # giveaway timer loop + boost seed
        import askgrok; askgrok.start()  # private /askgrok channel + 10-min session watcher
        try:
            import assistant; assistant.ensure_setup()  # #🤖my-assistant panel + private threads (replaces /askgrok2); idempotent
        except Exception as e: print("assistant setup failed", type(e).__name__, str(e)[:200], flush=True)
        import tickets; tickets.ensure_setup()  # #🎫report-a-problem panel + Ghost HQ #🎫reports (idempotent)
        try:
            import public_record; public_record.ensure_setup()  # #📋│public-record panel (idempotent; never toggles maintenance)
        except Exception as e: print("public record setup failed", type(e).__name__, str(e)[:200], flush=True)
        try:
            import partners; partners.ensure_setup()  # #🤝│partners panel + HQ #🤝│partner-requests + pinned ad (idempotent; never toggles maintenance)
        except Exception as e: print("partners setup failed", type(e).__name__, str(e)[:200], flush=True)
        try:
            import server_verify
            if server_verify.gate_on(): server_verify.ensure_setup()  # #✅│verify channel permissions + pinned panel (idempotent)
        except Exception as e: print("server verify setup failed", type(e).__name__, str(e)[:200], flush=True)
    except Exception as e: print("vc_maker start failed", e, flush=True)
    try:
        import bump_reminder; bump_reminder.start()  # 2h DISBOARD /bump reminder ticker (45 s)
        import vc_xp; vc_xp.start()  # Voice Channel XP ticker (60 s)
        import games; games.start()  # /tictactoe + /trivia sweeper (idle expiry, XP retry)
    except Exception as e: print("bump/vc xp start failed", e, flush=True)
    while True:
        try: session()
        except Exception as e: print("gateway error:", e, flush=True)
        time.sleep(2)
