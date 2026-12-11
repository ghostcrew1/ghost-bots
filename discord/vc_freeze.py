#!/usr/bin/env python3
"""Freeze or unfreeze all voice channels. Owner-only !freeze/!unfreeze in #admin
and 🧊/🔥 reactions on the #server-control panel.
Voice freeze is refused while server maintenance is on."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, sys, time, urllib.error, urllib.parse, urllib.request
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

G = "1465029066401779815"
A = "https://discord.com/api/v10"
MARK = "1516119617980989466"
BOT_USER = "1572385649699328010"
GROK_ROLE = "1572387840774381639"
VIEW_ROLE = "1572705372140212324"
ADMIN_ROLE = "1477990595736899634"
MOD_ROLE = "1572407906169782353"
ADMIN_CHAT = "1578559195521749162"  # Ghost HQ #📒activity-log (!freeze/!unfreeze + replies)
ADMIN_CAT = "1577838637666664510"  # TGC 🔒 Bot System (admin area moved to Ghost HQ)
STATE = "/data/discord/vc_freeze.json"
MAINT_STATE = "/data/discord/maintenance.json"
TZ = ZoneInfo("America/New_York")

VIEW = 1 << 10       # 1024
SEND = 1 << 11       # 2048
READ = 1 << 16       # 65536
CONNECT = 1 << 20    # 1048576
SPEAK = 1 << 21      # 2097152
MARK_ALLOW = CONNECT | VIEW | SPEAK

H = {
    "Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": "GhostBot (local, 1.0)",
}

def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    url = A + path if path.startswith("/") else path
    for attempt in range(6):
        r = urllib.request.Request(url, method=method, headers=H, data=data)
        try:
            raw = urllib.request.urlopen(r, timeout=30).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 5:
                retry = e.headers.get("Retry-After") or e.headers.get("retry-after")
                try:
                    wait = float(retry)
                except (TypeError, ValueError):
                    try:
                        wait = float(json.loads(e.read().decode() or "{}").get("retry_after", 1))
                    except Exception:
                        wait = 1
                time.sleep(wait + 0.15)
                continue
            raise

def load_state():
    st = {}
    if os.path.exists(STATE):
        try:
            raw = open(STATE).read().strip()
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    st = parsed
        except (json.JSONDecodeError, OSError):
            st = {}
    st.setdefault("frozen", False)
    st.setdefault("originals", {})
    st.setdefault("last_admin", None)
    st.setdefault("panel_channel", None)
    st.setdefault("panel_message", None)
    st.setdefault("last_changed", None)
    return st

def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)
    os.chmod(STATE, 0o644)


def maintenance_active():
    try:
        return bool(json.load(open(MAINT_STATE)).get("frozen"))
    except Exception:
        return False

def now_et_label():
    dt = datetime.now(TZ)
    return dt.strftime("%a, %b %d, %Y, %I:%M %p ET").replace(" 0", " ")

def norm_ow(ow):
    return {
        "id": str(ow["id"]),
        "type": int(ow["type"]),
        "allow": str(int(ow.get("allow") or 0)),
        "deny": str(int(ow.get("deny") or 0)),
    }

def ow_key(ow):
    return (int(ow["type"]), str(ow["id"]))

def list_vcs():
    chs = req("GET", f"/guilds/{G}/channels")
    return [c for c in chs if c["type"] in (2, 13) and c.get("parent_id") != ADMIN_CAT]  # never freeze admin VCs

def frozen_overwrites(originals):
    """Build freeze overwrites from a channel's saved (pre-freeze) overwrites."""
    by = {ow_key(o): deepcopy(o) for o in originals}
    # Role overwrites: deny CONNECT, except the Grok bot role keeps CONNECT.
    for key, ow in list(by.items()):
        typ, oid = key
        if typ != 0:
            continue
        allow = int(ow["allow"])
        deny = int(ow["deny"])
        if oid == GROK_ROLE:
            allow |= CONNECT
            deny &= ~CONNECT
        else:
            allow &= ~CONNECT
            deny |= CONNECT
        ow["allow"] = str(allow)
        ow["deny"] = str(deny)
    # @everyone must have an overwrite denying CONNECT; VIEW stays as it was.
    if (0, G) not in by:
        by[(0, G)] = {"id": G, "type": 0, "allow": "0", "deny": str(CONNECT)}
    # Grok bot role must be able to connect.
    if (0, GROK_ROLE) not in by:
        by[(0, GROK_ROLE)] = {"id": GROK_ROLE, "type": 0, "allow": str(CONNECT), "deny": "0"}
    else:
        ow = by[(0, GROK_ROLE)]
        allow = int(ow["allow"]) | CONNECT
        deny = int(ow["deny"]) & ~CONNECT
        ow["allow"] = str(allow)
        ow["deny"] = str(deny)
    # Other member overwrites also lose CONNECT so the freeze applies to everyone but the Owner.
    for key, ow in list(by.items()):
        typ, oid = key
        if typ == 1 and oid != MARK:
            allow = int(ow["allow"]) & ~CONNECT
            deny = int(ow["deny"]) | CONNECT
            ow["allow"] = str(allow)
            ow["deny"] = str(deny)
    # Owner member overwrite: allow CONNECT|VIEW|SPEAK (keep any other allows).
    if (1, MARK) in by:
        ow = by[(1, MARK)]
        allow = int(ow["allow"]) | MARK_ALLOW
        deny = int(ow["deny"]) & ~MARK_ALLOW
        ow["allow"] = str(allow)
        ow["deny"] = str(deny)
    else:
        by[(1, MARK)] = {"id": MARK, "type": 1, "allow": str(MARK_ALLOW), "deny": "0"}
    return [by[k] for k in sorted(by)]

def apply_overwrites(channel_id, overwrites):
    try:
        req("PATCH", f"/channels/{channel_id}", {"permission_overwrites": overwrites})
    except urllib.error.HTTPError as e:
        if e.code != 404: raise  # a VC Maker channel deleted mid-run is fine: nothing to freeze/restore

def do_freeze(st):
    vcs = list_vcs()
    already = bool(st.get("frozen"))
    prev_ids = set(st.get("originals") or {})
    # Idempotent: never overwrite originals already saved from a previous freeze.
    # New VCs that appeared while frozen do get their current overwrites saved.
    for ch in vcs:
        cid = ch["id"]
        if cid not in st["originals"]:
            st["originals"][cid] = [norm_ow(o) for o in ch.get("permission_overwrites") or []]
    from concurrent.futures import ThreadPoolExecutor
    def sig(o): return sorted((int(x["type"]), str(x["id"]), int(x.get("allow") or 0), int(x.get("deny") or 0)) for x in o or [])
    jobs = [(ch["id"], frozen_overwrites(st["originals"][ch["id"]])) for ch in vcs]
    jobs = [j for j, ch in zip(jobs, vcs) if sig(ch.get("permission_overwrites")) != sig(j[1])]
    with ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(lambda j: apply_overwrites(*j), jobs))
    applied = len(vcs)
    new_locked = len(set(st["originals"]) - prev_ids)
    st["frozen"] = True
    if not already or new_locked:
        st["last_changed"] = datetime.now(TZ).isoformat()
    return applied, already, new_locked

def do_unfreeze(st):
    if not st.get("frozen") and not st.get("originals"):
        return 0, 0, False
    vcs = {c["id"]: c for c in list_vcs()}
    restored = 0
    missing = 0
    for cid, original in list(st["originals"].items()):
        if cid not in vcs:
            st["originals"].pop(cid, None)
            missing += 1
            continue
        restored += 1
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(lambda j: apply_overwrites(*j), [(c, o) for c, o in st["originals"].items() if c in vcs]))
    st["originals"] = {}
    st["frozen"] = False
    st["last_changed"] = datetime.now(TZ).isoformat()
    return restored, missing, True

def panel_embed(st):
    frozen = bool(st.get("frozen"))
    status = "🧊 Frozen" if frozen else "🔥 Open"
    changed = st.get("last_changed")
    if changed:
        try:
            dt = datetime.fromisoformat(changed)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            last = dt.astimezone(TZ).strftime("%a, %b %d, %Y, %I:%M %p ET").replace(" 0", " ")
        except Exception:
            last = now_et_label()
    else:
        last = "Not yet"
    return {
        "title": "VC Control",
        "description": (
            "VC Control — react 🧊 to freeze all voice channels, 🔥 to unfreeze. "
            "Only the Owner's reactions count."
        ),
        "color": 0x5DADE2 if frozen else 0xE67E22,
        "fields": [
            {"name": "Status", "value": status, "inline": True},
            {"name": "Last changed", "value": last, "inline": True},
        ],
    }

def channel_exists(channel_id):
    try:
        req("GET", f"/channels/{channel_id}")
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise

def message_exists(channel_id, message_id):
    try:
        req("GET", f"/channels/{channel_id}/messages/{message_id}")
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise

def add_panel_reactions(channel_id, message_id):
    for emoji in ("🧊", "🔥"):
        enc = urllib.parse.quote(emoji)
        try:
            req("PUT", f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}/@me")
        except urllib.error.HTTPError:
            pass

def create_panel_channel():
    body = {
        "name": "server-control",
        "type": 0,
        "parent_id": ADMIN_CAT,
        "topic": "Owner-only controls. 🧊/🔥 voice freeze. 🔒/🔓 server maintenance.",
        "permission_overwrites": [
            {"id": G, "type": 0, "allow": "0", "deny": str(VIEW | SEND)},
            {"id": GROK_ROLE, "type": 0, "allow": str(VIEW | SEND | READ), "deny": "0"},
            {"id": MOD_ROLE, "type": 0, "allow": str(VIEW | READ), "deny": str(SEND)},
            {"id": ADMIN_ROLE, "type": 0, "allow": str(VIEW | SEND | READ), "deny": "0"},
            {"id": VIEW_ROLE, "type": 0, "allow": str(VIEW | SEND | READ), "deny": "0"},
        ],
    }
    return req("POST", f"/guilds/{G}/channels", body)

def post_and_pin_panel(st, channel_id):
    msg = req("POST", f"/channels/{channel_id}/messages", {
        "embeds": [panel_embed(st)],
        "allowed_mentions": {"parse": []},
    })
    try:
        req("PUT", f"/channels/{channel_id}/pins/{msg['id']}")
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, msg["id"])
    except urllib.error.HTTPError:
        pass
    add_panel_reactions(channel_id, msg["id"])
    st["panel_channel"] = channel_id
    st["panel_message"] = msg["id"]
    return msg

def _removed():
    try:
        return bool(json.load(open("/data/discord/panels_removed.json")).get("removed"))
    except Exception:
        return False

def ensure_panel(st):
    if _removed():
        return "removed"
    ch_id = st.get("panel_channel")
    msg_id = st.get("panel_message")
    if ch_id and not channel_exists(ch_id):
        ch_id, msg_id = None, None
    if not ch_id:
        ch = create_panel_channel()
        ch_id = ch["id"]
        post_and_pin_panel(st, ch_id)
        return "created"
    if not msg_id or not message_exists(ch_id, msg_id):
        post_and_pin_panel(st, ch_id)
        return "reposted"
    # Keep the bot's 🧊 and 🔥 present so the panel can be tapped again.
    add_panel_reactions(ch_id, msg_id)
    return "ok"

def update_panel(st):
    if _removed():
        return
    ch_id = st.get("panel_channel")
    msg_id = st.get("panel_message")
    if not ch_id or not msg_id:
        return
    try:
        req("PATCH", f"/channels/{ch_id}/messages/{msg_id}", {
            "embeds": [panel_embed(st)],
            "allowed_mentions": {"parse": []},
        })
        add_panel_reactions(ch_id, msg_id)
    except urllib.error.HTTPError:
        pass


def ack_panel(frozen, st=None):
    if _removed():
        return False
    """Instant status flip on the VC Control embed. Does not write state."""
    st = st or load_state()
    view = dict(st)
    view["frozen"] = bool(frozen)
    from datetime import datetime
    view["last_changed"] = datetime.now(TZ).isoformat()
    ch_id = view.get("panel_channel") or "1572415054358253779"
    msg_id = view.get("panel_message") or view.get("panel_id") or view.get("panel")
    if not ch_id or not msg_id:
        return False
    try:
        req("PATCH", f"/channels/{ch_id}/messages/{msg_id}",
            {"embeds": [panel_embed(view)], "allowed_mentions": {"parse": []}})
        return True
    except RuntimeError:
        return False


def post_admin(content, reply_to=None):
    body = {"content": content, "allowed_mentions": {"parse": []}}
    if reply_to:
        body["message_reference"] = {"message_id": reply_to, "channel_id": ADMIN_CHAT}
    req("POST", f"/channels/{ADMIN_CHAT}/messages", body)

def freeze_message(n):
    return (
        f"🧊 All voice channels are frozen ({n} locked). "
        "People can still see them, but only the Owner can join."
    )

def unfreeze_message(n, missing):
    extra = f" {missing} channel(s) had been deleted and were skipped." if missing else ""
    return f"🔥 All voice channels are open again ({n} restored). Everyone can join as before.{extra}"

def reaction_users(channel_id, message_id, emoji):
    enc = urllib.parse.quote(emoji)
    users, after = [], None
    while True:
        q = f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}?limit=100"
        if after:
            q += f"&after={after}"
        batch = req("GET", q) or []
        users.extend(batch)
        if len(batch) < 100:
            break
        after = batch[-1]["id"]
    return users

def delete_reaction(channel_id, message_id, emoji, user_id):
    enc = urllib.parse.quote(emoji)
    try:
        req("DELETE", f"/channels/{channel_id}/messages/{message_id}/reactions/{enc}/{user_id}")
    except urllib.error.HTTPError:
        pass

def check_panel(st):
    """Handle 🧊/🔥 on the control panel. Only the Owner's reactions trigger an action."""
    if _removed():
        return None
    ch_id = st.get("panel_channel")
    msg_id = st.get("panel_message")
    if not ch_id or not msg_id:
        return None
    action = None
    # Collect both emojis first so we can prefer 🔥 if both were tapped.
    mark_ice = False
    mark_fire = False
    for emoji, flag_name in (("🧊", "ice"), ("🔥", "fire")):
        try:
            users = reaction_users(ch_id, msg_id, emoji)
        except urllib.error.HTTPError:
            continue
        ids = {u["id"] for u in users}
        if MARK in ids:
            if flag_name == "ice":
                mark_ice = True
            else:
                mark_fire = True
            delete_reaction(ch_id, msg_id, emoji, MARK)
        for u in users:
            uid = u["id"]
            if uid not in (MARK, BOT_USER):
                delete_reaction(ch_id, msg_id, emoji, uid)
    if mark_fire:
        action = "unfreeze"
    elif mark_ice:
        action = "freeze"
    return action

def seed_admin(st):
    msgs = req("GET", f"/channels/{ADMIN_CHAT}/messages?limit=100") or []
    if msgs:
        st["last_admin"] = max(m["id"] for m in msgs)
    else:
        st["last_admin"] = "0"
    return st["last_admin"]

def check_admin_commands(st):
    last = st.get("last_admin")
    if not last:
        seed_admin(st)
        return []
    path = f"/channels/{ADMIN_CHAT}/messages?limit=100"
    if last != "0":
        path += f"&after={last}"
    msgs = sorted(req("GET", path) or [], key=lambda m: int(m["id"]))
    actions = []
    for m in msgs:
        st["last_admin"] = m["id"]
        if m["author"]["id"] != MARK:
            continue
        text = (m.get("content") or "").strip().lower()
        if text == "!freeze":
            actions.append(("freeze", m["id"]))
        elif text == "!unfreeze":
            actions.append(("unfreeze", m["id"]))
    return actions

def _alog(text, color):
    try:
        import admin_log; admin_log.activity(text, color)
    except Exception: pass

def run_action(st, action, reply_to=None, announce=True):
    if action in ("freeze", "unfreeze") and maintenance_active():
        msg = (
            "🔒 Server maintenance is on, so voice freeze is paused "
            "until the server is unfrozen."
        )
        if announce:
            post_admin(msg, reply_to=reply_to)
        return "refused: server maintenance is on"
    if action == "freeze":
        n, already, new_locked = do_freeze(st)
        save_state(st)
        update_panel(st)
        if already and not new_locked:
            msg = "🧊 Voice channels are already frozen."
            out = f"already frozen ({n} channels)"
        elif already and new_locked:
            msg = f"🧊 Voice channels were already frozen; locked {new_locked} new channel(s)."
            out = f"already frozen, locked {new_locked} new"
        else:
            msg = freeze_message(n)
            out = f"froze {n} channels"
            _alog(f"🧊 **Voice chat FROZEN** — {n} voice channels locked (Admin VCs skipped). Only the Owner can join.", 0x5DADE2)
        if announce:
            post_admin(msg, reply_to=reply_to)
        return out
    if action == "unfreeze":
        n, missing, changed = do_unfreeze(st)
        save_state(st)
        if changed:
            update_panel(st)
        if changed:
            msg = unfreeze_message(n, missing)
            out = f"unfroze {n} channels" + (f", skipped {missing} deleted" if missing else "")
            _alog(f"🔥 **Voice chat UNFROZEN** — {n} voice channels open again" + (f", {missing} deleted ones skipped." if missing else "."), 0xE67E22)
        else:
            msg = "🔥 Voice channels are already open."
            out = "already open"
        if announce:
            post_admin(msg, reply_to=reply_to)
        return out
    return "no action"

def status_text(st):
    n = len(st.get("originals") or {})
    flag = "🧊 Frozen" if st.get("frozen") else "🔥 Open"
    changed = st.get("last_changed") or "Not yet"
    if changed and changed != "Not yet":
        try:
            dt = datetime.fromisoformat(changed)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            changed = dt.astimezone(TZ).strftime("%a, %b %d, %Y, %I:%M %p ET").replace(" 0", " ")
        except Exception:
            pass
    return f"{flag} (saved originals: {n}; last changed: {changed})"

def main():
    st = load_state()
    args = [a for a in sys.argv[1:] if a.startswith("--")]
    if "--status" in args:
        ensure_panel(st)
        save_state(st)
        print(status_text(st))
        return
    if "--freeze" in args:
        print(run_action(st, "freeze"))
        return
    if "--unfreeze" in args:
        print(run_action(st, "unfreeze"))
        return

    # Default / watch mode (used by the 15-minute routine).
    panel = ensure_panel(st)
    results = [f"panel {panel}"]
    if not st.get("last_admin"):
        seed_admin(st)
        results.append(f"seeded last_admin={st['last_admin']}")
        # If already frozen, still lock any new VCs that appeared.
        if st.get("frozen") and not maintenance_active():
            n, already, new_locked = do_freeze(st)
            update_panel(st)
            results.append(f"synced freeze on {n} channels" + (f" ({new_locked} new)" if new_locked else ""))
        save_state(st)
        # Still check the panel on a seed run so a fresh 🧊/🔥 is not ignored,
        # but never act on old !freeze/!unfreeze messages.
        action = check_panel(st)
        if action:
            results.append(run_action(st, action))
        else:
            results.append("no panel action")
        print("; ".join(results))
        return

    commands = check_admin_commands(st)
    for action, mid in commands:
        results.append(run_action(st, action, reply_to=mid))
    # If frozen, lock any new temp VCs even when nobody issued a command.
    if st.get("frozen") and not commands and not maintenance_active():
        n, already, new_locked = do_freeze(st)
        update_panel(st)
        results.append(f"synced freeze on {n} channels" + (f" ({new_locked} new)" if new_locked else ""))
    action = check_panel(st)
    if action:
        results.append("panel " + run_action(st, action))
    elif not commands:
        results.append("no commands")
    save_state(st)
    print("; ".join(results) + "; " + status_text(st))

if __name__ == "__main__":
    main()
