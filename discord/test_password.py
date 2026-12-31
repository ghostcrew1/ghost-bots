"""Password unlock for the test account's Full Access buttons. Only a salted hash is stored."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import hashlib, hmac, json, os, sys, time, threading, urllib.parse
import maintenance as M
import test_access as T
HASH = "/data/discord/test_password.json"

def set_password(pw):
    salt = os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200000)
    json.dump({"salt": salt.hex(), "hash": h.hex(), "fails": 0, "locked_until": 0}, open(HASH, "w"))
    os.chmod(HASH, 0o600)

def rotate_random(dm=True, path=None):
    """Invalidate the current random code, store only a new hash, and (by default) DM the new code to the Owner.
    The plain number is never logged or saved. path= and dm=False are for tests; they must not touch the live file."""
    import secrets
    dest = path or HASH
    pw = f"{secrets.randbelow(900000) + 100000}"
    d = json.load(open(dest)) if os.path.exists(dest) else {"fails": 0, "locked_until": 0}
    salt = os.urandom(16)
    d["rand_salt"] = salt.hex(); d["rand_hash"] = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200000).hex()
    json.dump(d, open(dest, "w")); os.chmod(dest, 0o600)
    if not dm:
        return True
    try:
        import ghost_alerts  # Owner notification DMs come from Ghost Alerts (Dec 14, 2026)
        _new = ghost_alerts.notify_mark(embeds=[{
            "title": "🔑 New test panel password",
            "description": f"The server just went into maintenance, so here's a fresh password for #🧪test-control:\n\n# ||{pw}||\n\n"
                           "Your regular password still works too. This one changes every time maintenance turns on.",
            "color": 0x9B59B6}])
        if not _new:
            print("rotate_random: Ghost Alerts DM failed", flush=True)
            return False
        _clear_old_pw_dms(_new["channel_id"], _new["id"], via_alerts=True)
        return True
    except Exception as e:
        print("rotate_random: DM failed", type(e).__name__, flush=True)
        return False

def _clear_old_pw_dms(dmc, keep, via_alerts=False):
    """Only the newest password DM stays; older password DMs are deleted."""
    try:
        if via_alerts:
            import ghost_alerts
            _s, _msgs = ghost_alerts.req("GET", f"/channels/{dmc}/messages?limit=100")
            msgs = _msgs if _s == 200 and isinstance(_msgs, list) else []
        else:
            msgs = M.req("GET", f"/channels/{dmc}/messages?limit=100") or []
        for m in msgs:
            if m["id"] != keep and any((e.get("title") or "").startswith("🔑 New test panel password") for e in m.get("embeds") or []):
                try:
                    if via_alerts: ghost_alerts.req("DELETE", f"/channels/{dmc}/messages/{m['id']}")
                    else: M.req("DELETE", f"/channels/{dmc}/messages/{m['id']}")
                except Exception: pass
    except Exception: pass

def _later_delete(ch, mid, secs):
    def go():
        time.sleep(secs)
        try: M.req("DELETE", f"/channels/{ch}/messages/{mid}")
        except Exception: pass
    threading.Thread(target=go, daemon=True).start()

def _say(ch, text, secs=8):
    m = M.req("POST", f"/channels/{ch}/messages", {"content": text, "allowed_mentions": {"parse": []}})
    _later_delete(ch, m["id"], secs)

def _bg(fn, *a):
    threading.Thread(target=fn, args=a, daemon=True).start()

def _del(ch, mid):
    try: M.req("DELETE", f"/channels/{ch}/messages/{mid}")
    except Exception: pass

def _finish(ch, author, action):
    """Slow bookkeeping (state, panels, owner note) after the user already got their answer.
    action is lock, grant_fa, or grant_view."""
    import fcntl
    _lk = open("/data/tmp/test_access.state.lock", "w"); fcntl.flock(_lk, fcntl.LOCK_EX)
    st = T.load()
    if action == "lock":
        T.lock_user(st, author)
        txt = f"🔒 <@{author}> locked. Full Access and admin view are off."
    elif action == "grant_view":
        T.grant_admin_view(st, author)
        # Never unlock Full Access buttons or grant the Administrator role.
        txt = f"🔑 <@{author}> admin channels are open. Server settings stay off."
    else:
        # grant_fa: fixed password only
        T.grant_full_access(st, author, which="fixed")
        txt = f"🔑 <@{author}> Full Access / server settings is ON."
    people = T.members(ch)
    if author not in people: people.append(author)
    T.sync_perms(st, ch, people); T.save(st)
    T.refresh_panels(st, ch, st["panel"], st["role"], people)
    cm = M.req("POST", f"/channels/{M.CONTROL_CH}/messages", {"content": txt, "allowed_mentions": {"parse": []}})
    T.note(st, M.CONTROL_CH, cm["id"]); T.save(st)
    _lk.close()

import filter_data as _FD  # owner email lives in state file filter_lists.json (not in the public code repo)
OWNER_EMAIL = _FD.get("test_password", "OWNER_EMAIL", "")
APPROVE_SECS = 600

def email_owner(subject, body):
    return False  # email turned off: Owner gets Discord DMs only
    """Send from the Owner's Yahoo to itself when YAHOO_APP_PASSWORD is set; otherwise queue it."""
    import smtplib
    from email.message import EmailMessage
    frm, pw = OWNER_EMAIL, os.environ.get("YAHOO_APP_PASSWORD")
    if frm and pw:
        try:
            m = EmailMessage(); m["From"] = frm; m["To"] = OWNER_EMAIL; m["Subject"] = subject; m.set_content(body)
            with smtplib.SMTP_SSL("smtp.mail.yahoo.com", 465, timeout=20) as s:
                s.login(frm, pw); s.send_message(m)
            return True
        except Exception as e:
            print("email failed", type(e).__name__, flush=True)
    with open("/data/discord/email_queue.jsonl", "a") as f:
        f.write(json.dumps({"subject": subject, "body": body, "at": time.time()}) + "\n")
    return False

def dm_owner(payload):
    dm = M.req("POST", "/users/@me/channels", {"recipient_id": T.OWNER})
    return dm["id"], M.req("POST", f"/channels/{dm['id']}/messages", payload)

def uname(uid):
    try: return M.req("GET", f"/users/{uid}")["username"]
    except Exception: return uid

def notify(author, which, what):
    """Normal (not silent) Update Grok DM to the Owner. Never includes the code itself."""
    when = time.strftime("%I:%M %p ET, %b %d").lstrip("0")
    name = uname(author)
    if which == "fixed":
        kind = "fixed"
    elif which == "random":
        kind = "random"
    else:
        kind = "unknown (it did not match the fixed password or the current random code)"
    txt = (
        f"🔔 Password used in #🧪test-control\n"
        f"Who: <@{author}> ({name}, id {author})\n"
        f"When: {when}\n"
        f"Which: {kind}\n"
        f"Result: {what}"
    )
    def send():
        try:
            import system_alert
            system_alert.dm(txt)  # Update Grok, normal notification, not silent
        except Exception as e:
            print("password: alert DM failed", type(e).__name__, flush=True)
    _bg(send)
    _bg(email_owner, "Ghost Squad: test panel password used",
        f"{name} (id {author}) used a {kind} password in #🧪test-control at {when}: {what}.")

def _ask_owner(author, which="random"):
    # a password unlock needs the Owner's yes in DMs
    kind = "your own password" if which == "fixed" else "the random maintenance password"
    tail = "kicks them out." if which == "fixed" else "kicks them out and makes a new password."
    when = time.strftime("%I:%M %p ET, %b %d").lstrip("0")
    dmc, dm = dm_owner({"content": f"🔐 <@{author}> ({uname(author)}) used {kind} at {when} and is now unlocked in #🧪test-control.\n"
                                   f"Tap ✅ to keep them in, or ❌ to kick them out. No answer in {APPROVE_SECS // 60} minutes {tail}",
                        "allowed_mentions": {"parse": []}})
    for e in ("✅", "❌"):
        M.req("PUT", f"/channels/{dmc}/messages/{dm['id']}/reactions/{urllib.parse.quote(e)}/@me")
    import fcntl
    _lk = open("/data/tmp/test_access.state.lock", "w"); fcntl.flock(_lk, fcntl.LOCK_EX)
    st = T.load()
    st.setdefault("pw_pending", {})[dm["id"]] = {"user": author, "dm": dmc, "expires": time.time() + APPROVE_SECS, "which": which}
    T.save(st)
    _bg(email_owner, "Ghost Squad: random password used, approve?",
        f"{uname(author)} typed the random maintenance password in #🧪test-control at {time.strftime('%I:%M %p ET')}. "
        f"They are unlocked now. Open your Discord DMs from Grok and tap ✅ to keep them in or ❌ to kick them out. No answer in {APPROVE_SECS // 60} minutes kicks them out and makes a new password.")
    _lk.close()
    print("password: random, unlocked pending approval", author, flush=True)


def code_blue_on():
    try: return bool(json.load(open("/data/discord/code_blue.json")).get("active"))
    except Exception: return False

def blue_refuse(ch, mid, author):
    """Code blue: every password (fixed, random, '@person <pw>') is refused. Nothing is unlocked or changed."""
    _bg(_del, ch, mid)
    try:
        r = M.req("POST", f"/channels/{ch}/messages", {"content": "🔵 Passwords are turned off right now.", "allowed_mentions": {"parse": []}})
        _later_delete(ch, r["id"], 10)
        import fcntl
        with open("/data/tmp/test_access.state.lock", "w") as _lk:  # backup cleanup by the 5-second watcher
            fcntl.flock(_lk, fcntl.LOCK_EX)
            st = T.load(); T.note(st, ch, r["id"], 10); T.save(st)
    except Exception as e:
        print("blue_refuse reply failed", type(e).__name__, flush=True)
    try:
        import admin_log; admin_log.log_bg(f"🔵 **Password refused (code blue)** — <@{author}> typed in #🧪test-control while code blue is on. Nothing was unlocked.", admin_log.BLUE)
    except Exception: pass
    notify(author, None, "failed — passwords are turned off right now (code blue).")
    print("password: refused (code blue)", author, flush=True)


def _fixed_password_ok(password):
    """Compare against the fixed hash only. Never logs or returns the value."""
    if not password or not os.path.exists(HASH):
        return False
    d = json.load(open(HASH))
    try:
        digest = hashlib.pbkdf2_hmac("sha256", str(password).encode(), bytes.fromhex(d["salt"]), 200000).hex()
        return hmac.compare_digest(digest, d["hash"])
    except Exception:
        return False


def slash_unlock(target, password=None, *, verified=False):
    """Owner /unlock: clear a lockout and grant Full Access. password is never logged.
    When verified=True, pwguard already checked (or skipped for the Owner)."""
    target = str(target or "")
    if not target or target == T.OWNER:
        return "Pick a person to unlock (you can't unlock the Owner this way)."
    if code_blue_on():
        return "🔵 Passwords are turned off right now."
    if not os.path.exists(HASH):
        return "No password is set yet."
    if not verified:
        ok = _fixed_password_ok(password)
        password = None
        if not ok:
            return "Wrong password, nothing changed"
    password = None
    d = json.load(open(HASH))
    if (d.get("locked_users") or {}).pop(target, None) is not None:
        json.dump(d, open(HASH, "w"))
        os.chmod(HASH, 0o600)
    st = T.load()
    for pid, pe in list((st.get("pw_pending") or {}).items()):
        if pe.get("user") == target:
            st["pw_pending"].pop(pid)
            _bg(_del, pe["dm"], pid)
    T.grant_full_access(st, target, apply=True, which="fixed")
    ch = st.get("channel")
    if ch:
        people = T.members(ch)
        if target not in people:
            people.append(target)
        T.sync_perms(st, ch, people)
    T.save(st)
    T.show_panels(st)
    try:
        import admin_log
        admin_log.activity_bg(f"🔓 Owner gave <@{target}> ({uname(target)}) access again with /unlock (lockout cleared, Full Access on).")
    except Exception:
        pass
    try:
        import system_alert
        when = time.strftime("%I:%M %p ET, %b %d").lstrip("0")
        name = uname(target)
        system_alert.dm(
            f"🔔 /unlock used on the test panel\n"
            f"Who: <@{target}> ({name}, id {target})\n"
            f"When: {when}\n"
            f"Which: Owner /unlock (fixed password)\n"
            f"Result: unlocked Full Access / server settings"
        )
    except Exception as e:
        print("password: unlock alert failed", type(e).__name__, flush=True)
    print("password: owner slash unlock", target, flush=True)
    return f"✅ <@{target}> has access again. Their lockout is cleared and Full Access is on."


def slash_lock(target):
    """Owner /lock: same as the Owner's ❌ — strip Full Access and Admin View."""
    target = str(target or "")
    if not target:
        return "Pick a person to lock."
    if target == T.OWNER:
        return "You can't lock the Owner."
    st = T.load()
    for pid, pe in list((st.get("pw_pending") or {}).items()):
        if pe.get("user") == target:
            st["pw_pending"].pop(pid)
            _bg(_del, pe["dm"], pid)
    T.lock_user(st, target, apply=True)
    ch = st.get("channel")
    if ch:
        T.sync_perms(st, ch, T.members(ch))
    T.save(st)
    T.show_panels(st)
    try:
        import admin_log
        admin_log.activity_bg(f"🔒 Owner locked <@{target}> ({uname(target)}) out with /lock (Full Access and admin view removed).")
    except Exception:
        pass
    try:
        import system_alert
        when = time.strftime("%I:%M %p ET, %b %d").lstrip("0")
        name = uname(target)
        system_alert.dm(
            f"🔔 /lock used on the test panel\n"
            f"Who: <@{target}> ({name}, id {target})\n"
            f"When: {when}\n"
            f"Which: Owner /lock\n"
            f"Result: locked — Full Access and admin view removed"
        )
    except Exception as e:
        print("password: lock alert failed", type(e).__name__, flush=True)
    print("password: owner slash lock", target, flush=True)
    return f"⛔ <@{target}> is locked out. Full Access and admin view are off."


def _refetch_content(ch, mid):
    """REST fallback when the gateway event had empty content. Never logs the text."""
    try:
        msg = M.req("GET", f"/channels/{ch}/messages/{mid}") or {}
        return msg.get("content") or ""
    except Exception as e:
        print("password: content refetch failed", type(e).__name__, flush=True)
        return ""

def _normalize_code(content):
    """Drop invisible format characters, spaces, and spoiler bars (||code||) copied from the DM.
    Letters are kept, so non-number text is still rejected as 'numbers only'."""
    import unicodedata
    s = unicodedata.normalize("NFKC", content or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    s = s.strip()
    # Copied from the DM line "# ||code||": drop a leading heading marker and backticks.
    s = s.strip(chr(96)).strip()
    if s.startswith("#"):
        s = s.lstrip("#").strip()
    for _ in range(2):
        if s.startswith("||") and s.endswith("||") and len(s) > 4:
            s = s[2:-2].strip().strip(chr(96)).strip()
    s = "".join(c for c in s if not c.isspace())
    # Full-width digits become ASCII via NFKC above.
    return s

def handle(ch, mid, content, author):
    try:
        if json.load(open("/data/discord/test_access.json")).get("disabled"):
            return
    except Exception:
        pass
    if code_blue_on():
        return blue_refuse(ch, mid, author)
    if not (content or "").strip():
        # Gateway delivered no text (e.g. message content missing): read it back over REST before deleting.
        content = _refetch_content(ch, mid)
    content = _normalize_code(content)
    _bg(_del, ch, mid)  # delete the typed message instantly, including a leftover '@person digits'
    def _del_retry():
        time.sleep(0.4)
        _del(ch, mid)
    _bg(_del_retry)
    if not content.strip().isdigit():
        return _say(ch, f"🔢 <@{author}> numbers only in this channel.", 4)
    if not os.path.exists(HASH):
        return _say(ch, "🔑 No password is set yet. Ask the Owner.")
    d = json.load(open(HASH))
    if time.time() < d.get("locked_until", 0):
        notify(author, None, "failed — password entry is paused after too many wrong tries.")
        return _say(ch, "⏳ Too many wrong tries. Try again in a few minutes.")
    if time.time() < (d.get("locked_users") or {}).get(author, 0):
        notify(author, None, "failed — this person is locked out for now.")
        return _say(ch, f"⛔ <@{author}> you're locked out for now.", 5)
    guess = content.strip().encode()
    which = None
    if hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", guess, bytes.fromhex(d["salt"]), 200000).hex(), d["hash"]):
        which = "fixed"
    elif d.get("rand_hash") and hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", guess, bytes.fromhex(d["rand_salt"]), 200000).hex(), d["rand_hash"]):
        which = "random"
    ok = bool(which)
    if ok:
        if d.get("fails"):
            d["fails"] = 0; json.dump(d, open(HASH, "w"))
        if which == "random":
            # One-time use: invalidate immediately and DM a new hashed code to the Owner.
            try:
                rotate_random()
            except Exception as e:
                print("password: rotate after random use failed", type(e).__name__, flush=True)
        st = T.load()  # quick peek, no waiting on the lock
        already = (bool(T.can_use(st, author)) or T.has_admin_view(st, author) or T.has_role(st.get("role"), author)) and author != T.OWNER
        if already:
            action = "lock"
        elif which == "random":
            action = "grant_view"
        else:
            action = "grant_fa"
        if action == "lock":
            role = st["role"]
            view = T.view_role_of(st)
            # Apply immediately — do not wait on the test_access flock.
            try: M.req("DELETE", f"/guilds/{M.G}/members/{author}/roles/{role}")
            except Exception as e: print("password: revoke FA failed", type(e).__name__, flush=True)
            try: M.req("DELETE", f"/guilds/{M.G}/members/{author}/roles/{view}")
            except Exception as e: print("password: revoke view failed", type(e).__name__, flush=True)
            try:
                T.lock_user(st, author, apply=False)
                T.show_panels(st); T.save(st)
            except Exception as e:
                print("password: panel update failed", type(e).__name__, flush=True)
            _bg(_say, ch, f"🔒 <@{author}> locked again. Full Access and admin view are off.", 5)
            _bg(_finish, ch, author, "lock")
            try:
                import admin_log
                admin_log.activity_bg(f"🔒 **Panel access locked** — <@{author}> typed the password again; 🧪 Full Access and admin view removed.", admin_log.GREY)
            except Exception: pass
            notify(author, which, "locked their access")
            print("password: correct, locked", author, flush=True)
        elif action == "grant_view":
            try: M.req("PUT", f"/guilds/{M.G}/members/{author}/roles/{T.view_role_of(st)}")
            except Exception as e: print("password: grant view failed", type(e).__name__, flush=True)
            try:
                T.grant_admin_view(st, author, apply=False)
                T.show_panels(st); T.save(st)
            except Exception as e:
                print("password: panel update failed", type(e).__name__, flush=True)
            _bg(_say, ch, f"🔑 <@{author}> admin channels are open for you. Server settings stay off.", 6)
            _bg(_finish, ch, author, "grant_view")
            try:
                import admin_log
                admin_log.activity_bg(f"🔑 **Random code used** — <@{author}> got admin channel view only (no Full Access / server settings). Code was one-time and has been replaced.", admin_log.BLUE)
            except Exception: pass
            notify(author, which, "unlocked admin channel view only (no server settings). The random code was replaced.")
            if author != T.OWNER:
                _bg(_ask_owner, author, which)
            print("password: correct random, admin view only", author, flush=True)
        else:
            try: M.req("PUT", f"/guilds/{M.G}/members/{author}/roles/{st['role']}")
            except Exception as e: print("password: grant FA failed", type(e).__name__, flush=True)
            try:
                T.grant_full_access(st, author, apply=False, which="fixed")
                T.show_panels(st); T.save(st)
            except Exception as e:
                print("password: panel update failed", type(e).__name__, flush=True)
            _bg(_say, ch, f"✅ <@{author}> password correct. Full Access / server settings is ON.", 5)
            _bg(_finish, ch, author, "grant_fa")
            try:
                import admin_log
                admin_log.activity_bg(f"🔑 **Full Access granted** — <@{author}> used the Owner's password. Server settings / 🧪 Full Access is ON.", admin_log.BLUE)
            except Exception: pass
            notify(author, which, "unlocked Full Access / server settings")
            if author != T.OWNER:
                _bg(_ask_owner, author, which)
            print("password: correct, full access (fixed)", author, flush=True)
    else:
        d["fails"] = d.get("fails", 0) + 1
        if d["fails"] >= 5:
            d["fails"] = 0; d["locked_until"] = time.time() + 600
            try:
                import admin_log; admin_log.log_bg(f"⚠️ **5 wrong password tries** in #🧪test-control (last by <@{author}>). Password entry paused for 10 minutes.", admin_log.RED)
            except Exception: pass
            _bg(lambda: M.req("POST", f"/channels/{M.CONTROL_CH}/messages",
                  {"content": f"<@{T.OWNER}> ⚠️ 5 wrong password tries on the test account panel. Password entry is paused for 10 minutes.",
                   "allowed_mentions": {"users": [T.OWNER]}}))
        json.dump(d, open(HASH, "w"))
        _say(ch, f"❌ <@{author}> wrong password.", 5)
        paused = " Password entry is paused for 10 minutes." if time.time() < d.get("locked_until", 0) else ""
        notify(author, None, "failed — wrong code." + paused)
        print("password: wrong", flush=True)
