"""Private AI assistant for every member (replaces /askgrok2 and #🤖ask-grok2).

A read-only panel channel (#🤖my-assistant in 💬 Chat) carries a "Start my private chat" button. Pressing it
makes (or reopens) ONE private thread (type 12, invitable false) that only that member and Grok can see.
Grok answers every message there from the owner of the thread, using the free AI chain (ai_chat.complete)
with per-member memory that is saved to disk so it survives restarts.

Flow (interactions.py routes every component interaction here):
  type 3  assistant_start   -> deferred ephemeral reply, thread created / reopened / unarchived, link sent
  type 3  assistant_clear   -> thread owner only: wipe this member's saved memory
  type 3  assistant_close   -> thread owner only: archive the thread (pressing Start again reopens it)

State: assistant.json (channel, panel message, user_id -> thread_id) and assistant_memory.json (0600).
Never toggles maintenance. Never prints tokens, request bodies or message text.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import fcntl
import json
import os
import random
import threading
import time
import urllib.error

import dapi
from dapi import G, APP

D = "/data/discord"
STATE_FILE = f"{D}/assistant.json"
MEMORY_FILE = f"{D}/assistant_memory.json"

CHANNEL_NAME = "🤖│my-assistant"
CHANNEL_NAMES = (CHANNEL_NAME, "🤖my-assistant", "🤖-my-assistant")
TOPIC = "Start a private chat with Grok that only you can see."
CHAT_CAT = "1572395088573890670"   # 💬 Chat
GHOST_ROLE = "1572406494962516070"  # 👻 Ghost
VIEW_ROLE = "1572705372140212324"   # 🧪 Admin View
GROK_ROLE = "1572387840774381639"   # Grok (bot role, Administrator)
BAN_APPEALS = f"{D}/ban_appeals.json"

START_ID, CLEAR_ID, CLOSE_ID = "assistant_start", "assistant_clear", "assistant_close"
AUTO_ARCHIVE = 1440  # 24 hours
THREAD_TYPE_PRIVATE = 12

MEMORY_MESSAGES = 12            # last 6 user+assistant turns
MEMORY_TTL = 14 * 24 * 3600.0   # forget a member's chat after 14 days of silence
MEMORY_CHARS = 1500
REPLY_COOLDOWN = 2.0            # seconds between answers to the same member
CREATE_SPACING = 1.0            # seconds between thread creations (guild-wide)

COLOR_PANEL = 0xF2F3F5

# Discord permission bits
ADD_REACTIONS, VIEW, SEND, MANAGE_MESSAGES = 1 << 6, 1 << 10, 1 << 11, 1 << 13
EMBED, ATTACH, HISTORY = 1 << 14, 1 << 15, 1 << 16
CREATE_PUBLIC_THREADS, CREATE_PRIVATE_THREADS, SEND_IN_THREADS = 1 << 35, 1 << 36, 1 << 38

api = dapi.req  # tests replace this; never log request bodies/headers
_sleep = time.sleep
_now = time.time
_LOCK = threading.RLock()
_USER_LOCKS = {}
_THREAD_LOCKS = {}
_last_reply = {}
_gate = {"lock": threading.Lock(), "last": 0.0}
_cache = {"mtime": None, "data": None}

PRIVATE_NOTE = ("\nThis is a PRIVATE one-on-one chat between you (Grok) and one member, like a personal assistant. "
                "Stay friendly, remember what they said earlier in this chat, and keep every answer read-only: you "
                "cannot change anything on the server.")


# ---------------------------------------------------------------- tiny file helpers
def _locked_write(path, data, mode=0o644):
    fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


# ---------------------------------------------------------------- state (channel, panel, user -> thread)
def _default():
    return {"channel_id": None, "panel_message_id": None, "threads": {}}


def load():
    """State dict. Cached by file mtime because should_handle() asks about every guild message."""
    with _LOCK:
        try:
            mt = os.stat(STATE_FILE).st_mtime_ns
        except OSError:
            mt = None
        if _cache["data"] is not None and _cache["mtime"] == mt and _cache.get("path") == STATE_FILE:
            return json.loads(json.dumps(_cache["data"]))
        raw = _read_json(STATE_FILE)
        st = _default()
        if isinstance(raw, dict):
            st.update(raw)
        if not isinstance(st.get("threads"), dict):
            st["threads"] = {}
        _cache.update(mtime=mt, data=st, path=STATE_FILE)
        return json.loads(json.dumps(st))


def save(st):
    with _LOCK:
        _locked_write(STATE_FILE, st, 0o644)
        _cache.update(mtime=None, data=None)


def channel_id():
    return str(load().get("channel_id") or "")


def is_panel_channel(cid):
    saved = channel_id()
    return bool(saved) and str(cid or "") == saved


def thread_owner(tid):
    """user_id that owns thread `tid`, or None when it is not an assistant thread."""
    tid = str(tid or "")
    if not tid:
        return None
    for uid, t in (load().get("threads") or {}).items():
        if str(t) == tid:
            return str(uid)
    return None


def is_thread(tid):
    return thread_owner(tid) is not None


# ---------------------------------------------------------------- memory (per member, on disk, 0600)
def _mem_load():
    raw = _read_json(MEMORY_FILE)
    return raw if isinstance(raw, dict) else {}


def get_memory(uid):
    now = _now()
    msgs = (_mem_load().get(str(uid)) or [])
    msgs = [m for m in msgs if isinstance(m, dict) and now - float(m.get("ts") or 0) <= MEMORY_TTL
            and m.get("role") in ("user", "assistant") and m.get("content")]
    return msgs[-MEMORY_MESSAGES:]


def remember(uid, user_text, answer):
    now = _now()
    with _LOCK:
        mem = _mem_load()
        for k in list(mem):  # drop every member's expired memory while we are here
            keep = [m for m in (mem.get(k) or []) if isinstance(m, dict) and now - float(m.get("ts") or 0) <= MEMORY_TTL]
            if keep:
                mem[k] = keep
            else:
                mem.pop(k, None)
        h = mem.setdefault(str(uid), [])
        h.append({"role": "user", "content": str(user_text)[:MEMORY_CHARS], "ts": now})
        h.append({"role": "assistant", "content": str(answer)[:MEMORY_CHARS], "ts": now})
        mem[str(uid)] = h[-MEMORY_MESSAGES:]
        _locked_write(MEMORY_FILE, mem, 0o600)


def clear_memory(uid):
    """Forget this member's chat. Returns True when something was removed."""
    with _LOCK:
        mem = _mem_load()
        had = str(uid) in mem
        mem.pop(str(uid), None)
        _locked_write(MEMORY_FILE, mem, 0o600)
        return had


# ---------------------------------------------------------------- AI
def ai_enabled():
    try:
        import ai_chat
        return ai_chat.available()
    except Exception:
        return False


def ai_answer(uid, text, atts=None):
    """Free-model answer via ai_chat.complete with this member's saved memory. None when AI is unreachable."""
    try:
        import ai_chat
        if not ai_chat.available():
            return None
        images = ai_chat.images_from_attachments(atts) if atts else None
        user_text = (text or "").strip() or ("What's in this photo?" if images else "")
        if not user_text:
            return None
        msgs = [{"role": "system", "content": ai_chat.member_system(uid, content=user_text) + PRIVATE_NOTE}]
        msgs += [{"role": m["role"], "content": m["content"]} for m in get_memory(uid)]
        if images:
            content = [{"type": "text", "text": user_text}] + [{"type": "image_url", "image_url": {"url": u}} for u in images]
            msgs.append({"role": "user", "content": content})
        else:
            msgs.append({"role": "user", "content": user_text})
        out = ai_chat.complete(msgs, vision=bool(images))
        if out:
            remember(uid, user_text + (" [photo attached]" if images else ""), out)
        return out
    except Exception as e:
        print("assistant ai error", type(e).__name__, flush=True)
        return None


# ---------------------------------------------------------------- Discord helpers
def _is_http(e, *codes):
    return isinstance(e, dapi.HTTPErr) and (not codes or e.code in codes)


def backoff(fn, attempts=5, base=1.0, cap=20.0):
    """Run fn(), retrying 429 / 5xx / network errors with exponential backoff + jitter. Other errors raise at once."""
    for i in range(attempts):
        try:
            return fn()
        except dapi.HTTPErr as e:
            if e.code == 429:
                wait = max(float(e.retry_after or 0), base * (2 ** i))
            elif e.code >= 500:
                wait = base * (2 ** i)
            else:
                raise
            err = e
        except (TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            wait, err = base * (2 ** i), e
        if i == attempts - 1:
            raise err
        _sleep(min(cap, wait) * (1 + random.random() * 0.25))


def _throttle():
    """Space thread creations at least CREATE_SPACING seconds apart, guild-wide."""
    with _gate["lock"]:
        wait = _gate["last"] + CREATE_SPACING - time.monotonic()
        if wait > 0:
            _sleep(wait)
        _gate["last"] = time.monotonic()


def _eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}
    d.update(kw)
    return d


def _clean_name(name):
    name = "".join(ch for ch in str(name or "") if ch >= " " and ch not in "@#:`")
    name = " ".join(name.split())
    return name[:40] or "Member"


def thread_name(display):
    return f"🔒 {_clean_name(display)}'s private chat"[:100]


# ---------------------------------------------------------------- payload builders
def panel_embed():
    return {
        "title": "🤖 Your private assistant",
        "description": ("Tap **Start my private chat** to open a private thread that only you and Grok can see. "
                        "Ask questions about the server, get help, or just chat."),
        "color": COLOR_PANEL,
        "fields": [
            {"name": "Already have a chat?",
             "value": "Press the button again anytime — it takes you back to your existing thread.", "inline": False},
            {"name": "Privacy",
             "value": "Only you and Grok can see this thread. It auto-archives after inactivity.", "inline": False},
        ],
        "footer": {"text": "Ghost Squad 👻 • One private chat per member"},
    }


def panel_components():
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "Start my private chat", "emoji": {"name": "💬"}, "custom_id": START_ID}]}]


def panel_payload():
    return {"embeds": [panel_embed()], "components": panel_components(), "allowed_mentions": {"parse": []}}


def thread_components():
    return [{"type": 1, "components": [
        {"type": 2, "style": 2, "label": "Clear chat", "emoji": {"name": "🧹"}, "custom_id": CLEAR_ID},
        {"type": 2, "style": 4, "label": "Close", "emoji": {"name": "🔒"}, "custom_id": CLOSE_ID}]}]


def welcome_payload():
    return {"content": ("🔒 **Only you and Grok can see this.** Other members can't join this thread.\n"
                        "Hey! This is your private chat with me. Ask anything about Ghost Squad 👻 — "
                        "roles, ranks, rules, or just say hi."),
            "components": thread_components(), "allowed_mentions": {"parse": []}}


# ---------------------------------------------------------------- channel permissions
def _restricted_role():
    try:
        return str((_read_json(BAN_APPEALS) or {}).get("restricted_role_id") or "")
    except Exception:
        return ""


def normal_overwrites():
    """Read-only for members (they can only talk inside their own private thread). Clean/unfrozen state."""
    locked = SEND | ADD_REACTIONS | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS
    ows = [
        {"id": G, "type": 0, "allow": "0", "deny": str(VIEW | locked)},
        {"id": GHOST_ROLE, "type": 0, "allow": str(VIEW | HISTORY | SEND_IN_THREADS), "deny": str(locked)},
        {"id": VIEW_ROLE, "type": 0, "allow": "68672", "deny": "0"},  # matches test_access.admin_view_allow_bits (Admin View test role gets read+send everywhere)
        {"id": GROK_ROLE, "type": 0,
         "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES | CREATE_PRIVATE_THREADS | SEND_IN_THREADS),
         "deny": "0"},
    ]
    rid = _restricted_role()  # ⏳ Restricted (appeal hold) must never see the panel
    if rid:
        ows.append({"id": rid, "type": 0, "allow": "0", "deny": str(VIEW)})
    return ows


# Voice-only permission bits mean nothing on a text channel and Discord drops them after later edits, so they must
# not count as drift (same reason the old ask-grok2 module copied #text-chat's live freeze).
_TEXT_IRRELEVANT = (1 << 8) | (1 << 9) | (1 << 20) | (1 << 21) | (1 << 22) | (1 << 23) | (1 << 24) | (1 << 25)


def _ow_sig(overwrites):
    items = []
    for o in overwrites or []:
        allow = int(o.get("allow") or 0) & ~_TEXT_IRRELEVANT
        deny = int(o.get("deny") or 0) & ~_TEXT_IRRELEVANT
        items.append((str(o.get("id")), int(o.get("type") or 0), str(allow), str(deny)))
    return tuple(sorted(items))


def _record_originals(cid, force=False):
    """Save the clean overwrites into maintenance.json originals so unfreeze restores them. Never freezes/unfreezes."""
    import maintenance as M
    st = M.load_state()
    frozen_before = bool(st.get("frozen"))
    cid = str(cid)
    st.setdefault("originals", {})
    want = [M.norm_ow(o) for o in normal_overwrites()]
    if force or cid not in st["originals"]:
        st["originals"][cid] = want
        M.save_state(st)
        st = M.load_state()
    if bool(st.get("frozen")) != frozen_before:
        st["frozen"] = frozen_before
        M.save_state(st)
    return st


def desired_live_overwrites(st=None):
    """Overwrites the channel should wear right now: frozen version while maintenance is on, clean otherwise."""
    import maintenance as M
    st = st if st is not None else M.load_state()
    cid = channel_id()
    if st.get("frozen"):
        originals = (st.get("originals") or {}).get(cid) if cid else None
        originals = originals or normal_overwrites()
        return [M.norm_ow(o) for o in M.frozen_overwrites(originals, M.member_role_ids())]
    # Unfrozen: the intended layout, not a stale maintenance.json snapshot.
    # Stale originals (saved before ⏳ Restricted existed) were fighting
    # ban_appeals.ensure_lockdown(), which kept re-adding the Restricted deny.
    return [M.norm_ow(o) for o in normal_overwrites()]


def _find_channel(chans, stored=None):
    by_id = {str(c["id"]): c for c in chans}
    if stored and str(stored) in by_id:
        return by_id[str(stored)]
    for c in chans:
        if c.get("type") == 0 and (c.get("name") or "") in CHANNEL_NAMES and str(c.get("parent_id") or "") == CHAT_CAT:
            return c
    return None


def ensure_channel():
    """Create or repair #🤖my-assistant in 💬 Chat. Never toggles maintenance."""
    import maintenance as M
    mst = M.load_state()
    frozen = bool(mst.get("frozen"))
    st = load()
    chans = api("GET", f"/guilds/{G}/channels", max_wait=30) or []
    found = _find_channel(chans, st.get("channel_id"))
    if found:
        cid = str(found["id"])
        if str(st.get("channel_id") or "") != cid:
            st["channel_id"] = cid
            save(st)
        mst = _record_originals(cid)
        patch = {}
        if (found.get("name") or "") not in CHANNEL_NAMES:
            patch["name"] = CHANNEL_NAME
        if str(found.get("parent_id") or "") != CHAT_CAT:
            patch["parent_id"] = CHAT_CAT
        if (found.get("topic") or "") != TOPIC:
            patch["topic"] = TOPIC
        want = desired_live_overwrites(mst)
        if _ow_sig(found.get("permission_overwrites")) != _ow_sig(want):
            patch["permission_overwrites"] = want
        if patch:
            api("PATCH", f"/channels/{cid}", patch, max_wait=30, reason="private assistant channel repair")
        return cid
    # Create already wearing the right live overwrites (frozen if maintenance is on).
    ows = [M.norm_ow(o) for o in (M.frozen_overwrites(normal_overwrites(), M.member_role_ids()) if frozen else normal_overwrites())]
    ch = api("POST", f"/guilds/{G}/channels",
             {"name": CHANNEL_NAME, "type": 0, "parent_id": CHAT_CAT, "topic": TOPIC, "permission_overwrites": ows},
             max_wait=20, reason="create private assistant panel channel")
    cid = str(ch["id"])
    st = load()
    st.update(channel_id=cid, panel_message_id=None)
    save(st)
    _record_originals(cid, force=True)
    print("created private assistant channel", CHANNEL_NAME, cid, flush=True)
    return cid


def ensure_panel(cid=None):
    """Post (or edit in place) the panel message with the Start button. Idempotent."""
    cid = str(cid or channel_id() or "")
    if not cid:
        return None
    st = load()
    mid = st.get("panel_message_id")
    msg = None
    if mid:
        try:
            msg = api("PATCH", f"/channels/{cid}/messages/{mid}", panel_payload())
        except Exception:
            msg = None
    if msg is None:  # adopt a surviving panel message before posting a second one
        try:
            for m in api("GET", f"/channels/{cid}/messages?limit=50") or []:
                if str((m.get("author") or {}).get("id")) == APP and any(
                        c.get("custom_id") == START_ID for row in (m.get("components") or []) for c in (row.get("components") or [])):
                    msg = api("PATCH", f"/channels/{cid}/messages/{m['id']}", panel_payload())
                    break
        except Exception:
            msg = None
    if msg is None:
        msg = api("POST", f"/channels/{cid}/messages", panel_payload())
    st = load()
    st.update(channel_id=cid, panel_message_id=str(msg["id"]))
    save(st)
    return str(msg["id"])


def ensure_setup():
    cid = ensure_channel()
    mid = ensure_panel(cid)
    try:
        import verify_lock
        verify_lock.reapply_after_setup("assistant.ensure_setup")   # keep verify lockdown / maintenance hiding after rewriting overwrites
    except Exception as e:
        print("verify lockdown reapply failed:", type(e).__name__, flush=True)
    return {"channel_id": cid, "panel_message_id": mid}


# ---------------------------------------------------------------- private threads
def _user_lock(uid):
    with _LOCK:
        return _USER_LOCKS.setdefault(str(uid), threading.Lock())


def _get_thread(tid):
    try:
        return api("GET", f"/channels/{tid}")
    except dapi.HTTPErr as e:
        if e.code in (403, 404):
            return None
        raise


def _ensure_member(tid, uid):
    try:
        api("GET", f"/channels/{tid}/thread-members/{uid}")
        return
    except dapi.HTTPErr as e:
        if e.code not in (404, 10065):
            raise
    backoff(lambda: api("PUT", f"/channels/{tid}/thread-members/{uid}"))


def ensure_thread(uid, display=None):
    """Create, reopen or unarchive this member's one private thread. Returns (thread_id, 'created'|'reopened')."""
    uid = str(uid)
    with _user_lock(uid):
        parent = channel_id()
        if not parent:
            raise RuntimeError("assistant panel channel is not set up")
        tid = (load().get("threads") or {}).get(uid)
        if tid:
            th = _get_thread(tid)
            if th and str(th.get("parent_id") or "") == parent and th.get("type") == THREAD_TYPE_PRIVATE:
                meta = th.get("thread_metadata") or {}
                if meta.get("archived") or meta.get("locked"):
                    backoff(lambda: api("PATCH", f"/channels/{tid}", {"archived": False, "locked": False}))
                _ensure_member(tid, uid)
                return str(tid), "reopened"
        _throttle()
        th = backoff(lambda: api("POST", f"/channels/{parent}/threads", {
            "name": thread_name(display), "type": THREAD_TYPE_PRIVATE, "invitable": False,
            "auto_archive_duration": AUTO_ARCHIVE}, reason="private assistant thread"))
        tid = str(th["id"])
        with _LOCK:  # save before anything else can fail so the member never gets a second thread
            st = load()
            st["threads"][uid] = tid
            save(st)
        backoff(lambda: api("PUT", f"/channels/{tid}/thread-members/{uid}"))
        try:
            api("POST", f"/channels/{tid}/messages", welcome_payload())
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "assistant welcome failed", type(e).__name__, flush=True)
        return tid, "created"


# ---------------------------------------------------------------- interactions
def handle_component(inter, reply, uid=None):
    """Route the three assistant buttons. Returns True when the interaction was ours."""
    cid = (inter.get("data") or {}).get("custom_id") or ""
    if inter.get("type") != 3 or cid not in (START_ID, CLEAR_ID, CLOSE_ID):
        return False
    if uid is None:
        uid, _ = dapi.clicker(inter)
    uid = str(uid)
    if cid == START_ID:
        _start(inter, reply, uid)
    else:
        _owner_button(inter, reply, uid, cid)
    return True


def _start(inter, reply, uid):
    if not is_panel_channel(inter.get("channel_id")):
        return reply(inter, _eph("Use the Start button in the #🤖my-assistant channel."))
    reply(inter, {"flags": 64}, typ=5)  # thread creation can outlast the 3 s deadline
    member = inter.get("member") or {}
    display = dapi.display(member) if member else uid
    try:
        tid, how = ensure_thread(uid, display)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "assistant start failed", type(e).__name__, flush=True)
        return reply(inter, _eph("⚠️ I couldn't open your private chat right now. Please try again in a minute."))
    note = "Welcome back!" if how == "reopened" else "All set!"
    reply(inter, _eph(f"💬 {note} Your private chat is here: <#{tid}>"))


def _owner_button(inter, reply, uid, cid):
    tid = str(inter.get("channel_id") or "")
    owner = thread_owner(tid)
    if owner is None:
        return reply(inter, _eph("This isn't an assistant chat."))
    if owner != uid:
        return reply(inter, _eph("Only the person this chat belongs to can use these buttons."))
    if cid == CLEAR_ID:
        had = clear_memory(uid)
        return reply(inter, _eph("🧹 Chat cleared. I won't remember anything from before this point." if had
                                 else "🧹 Nothing to clear yet — we're starting fresh."))
    reply(inter, _eph("🔒 Chat closed. Press **Start my private chat** in the panel any time to pick it back up."))
    try:
        backoff(lambda: api("PATCH", f"/channels/{tid}", {"archived": True}))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "assistant close failed", type(e).__name__, flush=True)


# ---------------------------------------------------------------- messages inside a private thread
def should_handle(d):
    """True for a human message written by the thread's owner inside their private thread."""
    if not d:
        return False
    author = d.get("author") or {}
    if author.get("bot"):
        return False
    if str(d.get("guild_id") or "") != G:
        return False
    if d.get("type") not in (None, 0, 19):
        return False
    owner = thread_owner(d.get("channel_id"))
    if owner is None or str(author.get("id") or "") != owner:
        return False  # staff peeking with Manage Threads, or anyone else, gets no AI answer
    content = (d.get("content") or "").strip()
    return bool(content or d.get("attachments"))


def _thread_lock(tid):
    with _LOCK:
        return _THREAD_LOCKS.setdefault(str(tid), threading.Lock())


def handle_message(d, fallback=None, safe=None):
    """Answer one message in a private thread. fallback() -> rule-based text; safe(text) -> filtered text."""
    if not should_handle(d):
        return False
    uid = str((d.get("author") or {}).get("id"))
    ch = str(d.get("channel_id"))
    with _thread_lock(ch):
        now = time.monotonic()
        if now - _last_reply.get(uid, -1e9) < REPLY_COOLDOWN:
            return False
        _last_reply[uid] = now
        try:
            api("POST", f"/channels/{ch}/typing")
        except Exception:
            pass
        text = ai_answer(uid, d.get("content") or "", d.get("attachments") or None)
        if not text and fallback:
            try:
                text = fallback()
            except Exception:
                text = None
        if not text:
            text = "I couldn't reach my brain for a second 😅 Try that again in a moment."
        elif safe:
            text = safe(text) or text
        body = {"content": str(text)[:1900], "allowed_mentions": {"parse": []}}
        mid = str(d.get("id") or "")
        if mid:
            body["message_reference"] = {"message_id": mid, "fail_if_not_exists": False}
        api("POST", f"/channels/{ch}/messages", body)
        return True


# ---------------------------------------------------------------- health check support
def status():
    """Facts for health_check: channel id/name/parent/overwrites sync, panel message, thread count."""
    st = load()
    return {"channel_id": str(st.get("channel_id") or ""), "panel_message_id": str(st.get("panel_message_id") or ""),
            "threads": len(st.get("threads") or {})}


if __name__ == "__main__":
    if "--setup" in _s.argv:
        print(ensure_setup())
