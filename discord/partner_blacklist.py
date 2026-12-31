"""🚫 /partner-blacklist (Ghost HQ only): add / remove / list people who became partners, posted our ad, then deleted it.

add    : store in partner_blacklist.json (synced like the other state files); future partnership requests from that user are
         auto-declined politely (partners._process_submit calls blocked_reply) and logged in HQ #🤝│partner-requests;
         the Partners role is removed in Ghost Squad and any pending_roles entry cleared; their partner ad in #📢│partner-ads is
         deleted if one can be found (targeted, never a mass delete); a 5-day timeout in Ghost Squad if they're a member and can be
         timed out (otherwise skipped with a note); logged in HQ, in member_records.json (shows on HQ /record) and on the
         #📋│public-record lookup (status + date; reasons stay private there).
remove : unblock (does NOT lift an active timeout; the reply says so).
list   : embed of who is blacklisted, with reason, server and date.
Owner/admin command: pwguard asks for the owner password pop-up unless it's Mark or the 👑 Owner role.
Staff-facing text calls Mark "the Owner". No tokens or secrets are stored or logged.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, re, threading, time
from datetime import datetime, timedelta, timezone

import dapi
from dapi import G
import partners as P

D = "/data/discord"
STATE_FILE = f"{D}/partner_blacklist.json"
HQ = dapi.ADMIN_GUILD
TIMEOUT_DAYS = 5
NAME = "partner-blacklist"
_LOCK = threading.RLock()

_USER = {"type": 3, "name": "user", "description": "Ghost Squad member or someone who left: type a name or @username, or paste a user ID",
         "required": True, "autocomplete": True}
CMD = {"name": NAME, "type": 1, "dm_permission": False, "default_member_permissions": "0",
       "description": "Owner and admins: blacklist people who became partners, posted our ad, then deleted it",
       "options": [
           {"type": 1, "name": "add", "description": "Blacklist a partner: deny future requests, remove the Partners role and their ad, 5-day timeout",
            "options": [_USER,
                        {"type": 3, "name": "reason", "description": "Why (default: posted our ad, then deleted it)", "required": False, "max_length": 300},
                        {"type": 3, "name": "server", "description": "Their server name or invite (optional)", "required": False, "max_length": 150}]},
           {"type": 1, "name": "remove", "description": "Take someone off the partner blacklist (does not lift an active timeout)",
            "options": [_USER,
                        {"type": 3, "name": "reason", "description": "Why (optional)", "required": False, "max_length": 300}]},
           {"type": 1, "name": "list", "description": "Show everyone on the partner blacklist"},
       ]}

COLOR_NO, COLOR_OK, COLOR_LIST = 0xE5484D, 0x2ECC71, 0x992D22
DEFAULT_REASON = "became a partner, posted our ad, then deleted it"


def api(method, path, body=None, **kw):
    return P.api(method, path, body, **kw)


def _now():
    return int(time.time())


def load():
    try:
        d = json.load(open(STATE_FILE))
    except Exception:
        d = {}
    d.setdefault("users", {})
    d.setdefault("history", [])
    return d


def save(d):
    tmp = STATE_FILE + f".tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, STATE_FILE)


def entry(uid):
    return load()["users"].get(str(uid))


def is_blacklisted(uid):
    return str(uid) in load()["users"]


def _eph(text=None, **kw):
    d = {"flags": 64, "allowed_mentions": {"parse": []}}
    if text is not None:
        d["content"] = text
    d.update(kw)
    return d


def label(uid, saved=None):
    """'**Display** (@username)' from names saved on the entry / member record, else GET /users/{id}. Falls back to a mention."""
    uid = str(uid)
    ns = list(saved or [])
    try:
        import member_records as M
        ns = ns or M.stored_names(uid)
        if not ns:
            ns = M.lookup_names(uid)
            if ns: M.note_names(uid, *ns)
    except Exception:
        pass
    ns = [n for n in ns if n]
    if not ns:
        return f"<@{uid}>"
    un = ns[0]; disp = ns[1] if len(ns) > 1 else ns[0]
    return f"**{P._defang(disp)}** (@{P._defang(un)})" if disp != un else f"**{P._defang(un)}**"


def saved_names(uid, resolved_user=None):
    out = []
    if resolved_user:
        out = [n for n in (resolved_user.get("username"), resolved_user.get("global_name")) if n]
    try:
        import member_records as M
        out = out or M.stored_names(uid) or M.lookup_names(uid)
        if out: M.note_names(uid, *out)
    except Exception:
        pass
    return out


def on_member_remove(d):
    """Gateway GUILD_MEMBER_REMOVE (Ghost Squad): keep the person's name on their blacklist entry / history after they leave.
    Nothing is ever deleted here."""
    u = (d or {}).get("user") or {}
    uid = str(u.get("id") or "")
    if not uid or u.get("bot"):
        return
    ns = [n for n in (u.get("username"), u.get("global_name")) if n]
    try:
        import member_records as M
        if ns: M.note_names(uid, *ns)
    except Exception:
        pass
    with _LOCK:
        b = load(); changed = False
        e = b["users"].get(uid)
        if e is not None and ns and e.get("names") != ns:
            e["names"] = ns; changed = True
        for h in b["history"]:
            if h.get("uid") == uid and ns and not h.get("names"):
                h["names"] = ns; changed = True
        if changed: save(b)


def _dt(ts):
    return f"<t:{int(ts)}:d>"


# ---------------------------------------------------------------- auto-deny hook (called from partners._process_submit)
DECLINE = ("Thanks for your interest in partnering with Ghost Squad 👻. "
           "Unfortunately we can't offer a partnership at this time. We appreciate you understanding! 💜")


def blocked_reply(uid):
    """Polite decline text if this user is blacklisted, else None. Also logs the auto-decline in HQ."""
    e = entry(uid)
    if not e:
        return None
    def log():
        hq = P.hq_channel_id()
        if hq:
            try:
                api("POST", f"/channels/{hq}/messages",
                    {"content": f"🚫 **Partner request auto-declined**: <@{uid}> is on the partner blacklist "
                                f"(added {_dt(e.get('ts') or _now())}: {P._defang(e.get('reason') or DEFAULT_REASON)}). They got a polite decline.",
                     "allowed_mentions": {"parse": []}})
            except Exception as ex:
                print(time.strftime("%H:%M:%S"), "partner blacklist HQ log failed", type(ex).__name__, flush=True)
    threading.Thread(target=log, daemon=True).start()
    return DECLINE


# ---------------------------------------------------------------- side effects
def _remove_role(uid):
    rid, name = P.partner_role()
    notes = []
    with P._LOCK:
        st = P.load()
        if str(uid) in (st.get("pending_roles") or {}):
            st["pending_roles"].pop(str(uid), None); P.save(st)
            notes.append("cleared their pending Partners role")
    if not rid:
        return notes + ["couldn't find the Partners role"]
    try:
        m = api("GET", f"/guilds/{G}/members/{uid}")
    except Exception:
        return notes + ["not in Ghost Squad (no role to remove)"]
    if str(rid) not in [str(r) for r in (m.get("roles") or [])]:
        return notes + [f"didn't have the **{name}** role"]
    try:
        api("DELETE", f"/guilds/{G}/members/{uid}/roles/{rid}", None, reason="Partner blacklist")
        return notes + [f"removed the **{name}** role"]
    except Exception as e:
        return notes + [f"couldn't remove the **{name}** role ({type(e).__name__})"]


def _delete_ads(uid, server=None):
    """Delete this user's partner ad(s) in Squad #📢│partner-ads: ads recorded in partners.json for their requests/server,
    or messages they wrote / that mention them. Returns (deleted_count, note)."""
    ch = P.ads_channel_id()
    if not ch:
        return 0, "partner-ads channel not found"
    st = P.load()
    ids, guilds, codes = set(), set(), set()
    for rid, r in (st.get("requests") or {}).items():
        if str(r.get("user_id")) == str(uid):
            if r.get("public_message_id"): ids.add(str(r["public_message_id"]))
            if r.get("guild_id"): guilds.add(str(r["guild_id"]))
            if r.get("code"): codes.add(str(r["code"]).lower())
    for gid, p in (st.get("partners") or {}).items():
        if str(gid) in guilds and p.get("message_id"):
            ids.add(str(p["message_id"]))
    srv = (server or "").strip().lower()
    srv_code = (P.parse_invite_code(server or "") or "").lower()
    try:
        msgs = api("GET", f"/channels/{ch}/messages?limit=100") or []
    except Exception as e:
        return 0, f"couldn't read #partner-ads ({type(e).__name__})"
    hits = []
    for m in msgs:
        mid = str(m["id"])
        text = (m.get("content") or "") + " " + " ".join((e.get("title") or "") + " " + (e.get("description") or "") + " " +
                                                          " ".join(f.get("value") or "" for f in e.get("fields") or [])
                                                          for e in m.get("embeds") or [])
        low = text.lower()
        match = mid in ids or str((m.get("author") or {}).get("id")) == str(uid) or f"<@{uid}>" in text or f"<@!{uid}>" in text
        match = match or any(f"discord.gg/{c}" in low for c in codes)
        if not match and srv and len(srv) >= 3:
            titles = [(e.get("title") or "").lower() for e in m.get("embeds") or []]
            match = any(srv.lstrip("#🤝 ").strip() and srv.lstrip("#🤝 ").strip() in t for t in titles) or (srv_code and f"discord.gg/{srv_code}" in low)
        if match and not m.get("pinned"):
            hits.append(mid)
    deleted = 0
    for mid in hits[:5]:            # targeted: only this person's ads, at most 5
        try:
            api("DELETE", f"/channels/{ch}/messages/{mid}", None, reason="Partner blacklist: partner ad removed")
            deleted += 1
        except Exception:
            pass
    if deleted:
        with P._LOCK:
            st = P.load()
            for gid, p in list((st.get("partners") or {}).items()):
                if str(p.get("message_id")) in hits:
                    st["partners"].pop(gid, None)
            P.save(st)
    return deleted, (f"deleted {deleted} partner ad{'s' if deleted != 1 else ''}" if deleted else "no partner ad found for them")


def _timeout(uid, reason):
    """5-day timeout in Ghost Squad. Returns (ok, note)."""
    if str(uid) == str(dapi.OWNER):
        return False, "timeout skipped (the Owner can't be timed out)"
    until = (datetime.now(timezone.utc) + timedelta(days=TIMEOUT_DAYS)).isoformat()
    try:
        api("GET", f"/guilds/{G}/members/{uid}")
    except Exception:
        return False, "timeout skipped (not in Ghost Squad)"
    try:
        api("PATCH", f"/guilds/{G}/members/{uid}", {"communication_disabled_until": until}, reason=f"Partner blacklist: {reason}"[:500])
        return True, f"timed out in Ghost Squad for {TIMEOUT_DAYS} days (until {_dt(time.time() + TIMEOUT_DAYS * 86400)})"
    except Exception as e:
        return False, f"timeout skipped (couldn't time them out: {getattr(e, 'code', None) or type(e).__name__}; owner, admin or higher role?)"


def _records(uid, action, reason, by, server, timeout_note=None):
    """member_records.json entry (shown on HQ /record as a staff note). Returns True if saved."""
    try:
        import member_records as M
        verb = "🚫 Partner blacklist: ADDED" if action == "add" else "✅ Partner blacklist: REMOVED"
        txt = f"{verb} by staff. Reason: {reason or '—'}" + (f". Server: {server}" if server else "") + (f". {timeout_note}" if timeout_note else "")
        M.add(uid, "note", reason=txt[:500], by=by, guild=HQ, source="partner-blacklist")
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner blacklist member record failed", type(e).__name__, flush=True)
        return False


def public_status_line(uid):
    """Line for the #📋│public-record lookup: status + date only (reasons stay private there)."""
    ev = []
    try:
        import member_records as M
        ev = [e for e in M.events(uid) if e.get("source") == "partner-blacklist"]
    except Exception:
        pass
    if is_blacklisted(uid):
        e = entry(uid)
        return f"🚫 Partner blacklist: **Yes** (since {_dt(e.get('ts') or _now())})"
    if ev and "REMOVED" in (ev[-1].get("reason") or ""):
        return f"✅ Partner blacklist: **No** (removed {_dt(ev[-1]['ts'])})"
    return None


def _hq_log(embed):
    hq = P.hq_channel_id()
    if not hq:
        return False
    try:
        api("POST", f"/channels/{hq}/messages", {"embeds": [embed], "allowed_mentions": {"parse": []}})
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner blacklist HQ log failed", type(e).__name__, flush=True)
        return False


# ---------------------------------------------------------------- embeds
def log_embed(action, uid, by, reason, server=None, notes=None, name=None):
    add = action == "add"
    fields = [{"name": "👤 User", "value": f"{label(uid)} (<@{uid}>)" + f"\n`{uid}`", "inline": True},
              {"name": "🛡️ By", "value": f"<@{by}>", "inline": True},
              {"name": "📅 Date", "value": f"<t:{_now()}:f>", "inline": True},
              {"name": "📝 Reason", "value": P._defang(reason or "—")[:1000], "inline": False}]
    if server:
        fields.append({"name": "🌐 Server", "value": P._defang(server)[:200], "inline": False})
    if notes:
        fields.append({"name": "⚙️ What happened", "value": "\n".join("• " + n for n in notes)[:1024], "inline": False})
    return {"title": "🚫 Partner blacklist: added" if add else "✅ Partner blacklist: removed",
            "color": COLOR_NO if add else COLOR_OK, "fields": fields,
            "footer": {"text": "Ghost Squad 👻 • Partner blacklist • also saved to the member record and public record"}}


def list_embed():
    users = load()["users"]
    rows = sorted(users.items(), key=lambda kv: kv[1].get("ts") or 0, reverse=True)
    if not rows:
        desc = "Nobody is on the partner blacklist. 🎉"
    else:
        parts = []
        for uid, e in rows[:25]:
            s = f"{label(uid, e.get('names'))} (<@{uid}>, `{uid}`) — {_dt(e.get('ts') or 0)}\n📝 {P._defang(e.get('reason') or DEFAULT_REASON)}"
            if e.get("server"):
                s += f"\n🌐 {P._defang(e['server'])}"
            parts.append(s)
        desc = "\n\n".join(parts)
        if len(rows) > 25:
            desc += f"\n\n*({len(rows) - 25} more not shown)*"
    return {"title": f"🚫 Partner Blacklist ({len(rows)})", "description": desc[:4000], "color": COLOR_LIST,
            "footer": {"text": "Ghost Squad 👻 • partners who posted our ad, then deleted it"}}


# ---------------------------------------------------------------- command
def _sub(inter):
    opts = (inter.get("data") or {}).get("options") or []
    if opts and opts[0].get("type") == 1:
        return opts[0]["name"], {o["name"]: o.get("value") for o in opts[0].get("options") or []}
    return None, {}


def _target_name(inter, uid):
    u = ((inter.get("data") or {}).get("resolved") or {}).get("users", {}).get(str(uid)) or {}
    return u.get("global_name") or u.get("username")


def autocomplete(inter):
    """Type-4 autocomplete: Ghost Squad members + people who left (member_records.json), same search as /removerecord."""
    import remove_record_cmd
    return remove_record_cmd.autocomplete(inter)


def resolve_user(typed):
    """(uid, None) or (None, error). Accepts a picked choice, a name/@username, a mention or a pasted ID."""
    import remove_record_cmd
    return remove_record_cmd.resolve_target({"member": typed})


def handle_command(inter, reply, uid):
    try:
        import ghost_hq
        origin = str(inter.get("_origin_guild") or inter.get("guild_id") or "")
        in_hq = ghost_hq.from_hq(inter) or origin == HQ
    except Exception:
        in_hq = str(inter.get("guild_id") or "") == HQ
    if not in_hq:
        return reply(inter, _eph("This lives in Ghost HQ only. Run it there."))
    if not P._staff_ok(inter, uid):
        return reply(inter, _eph("Only the Owner or an Admin can use this command."))
    sub, o = _sub(inter)
    if sub == "list":
        return reply(inter, _eph(embeds=[list_embed()]))
    if sub not in ("add", "remove"):
        return reply(inter, _eph("Pick add, remove or list."))
    target, err = resolve_user(o.get("user"))
    if not target:
        return reply(inter, _eph("⚠️ " + (err or "Couldn't find that person. Type their name or paste their user ID.")))
    target = str(target)
    reply(inter, {"flags": 64}, typ=5)
    P._bg(_do, inter, str(uid), sub, target, o)


def _finish(inter, payload):
    try:
        dapi.edit_original(inter, payload)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner blacklist reply failed", type(e).__name__, flush=True)


def _do(inter, by, sub, target, o):
    reason = P._clean_line(o.get("reason"), 300) if o.get("reason") else None
    server = P._clean_line(o.get("server"), 150) if o.get("server") else None
    ru = ((inter.get("data") or {}).get("resolved") or {}).get("users", {}).get(str(target))
    names_ = saved_names(target, ru)
    name = _target_name(inter, target)
    if sub == "add":
        reason = reason or DEFAULT_REASON
        with _LOCK:
            d = load()
            if target in d["users"]:
                return _finish(inter, _eph(f"<@{target}> is already on the partner blacklist."))
            d["users"][target] = {"ts": _now(), "by": by, "reason": reason, "server": server, "name": name, "names": names_}
            d["history"].append({"action": "add", "uid": target, "by": by, "ts": _now(), "reason": reason, "names": names_})
            save(d)
        notes = _remove_role(target)
        n, ad_note = _delete_ads(target, server)
        notes.append(ad_note)
        ok, t_note = _timeout(target, reason)
        notes.append(t_note)
        notes.append("future partnership requests from them are auto-declined")
        _records(target, "add", reason, by, server, t_note)
        _hq_log(log_embed("add", target, by, reason, server, notes, name))
        return _finish(inter, _eph(f"🚫 <@{target}> is now on the partner blacklist.\n" + "\n".join("• " + x for x in notes)))
    # remove
    with _LOCK:
        d = load()
        if target not in d["users"]:
            return _finish(inter, _eph(f"<@{target}> isn't on the partner blacklist."))
        old = d["users"].pop(target, None) or {}
        d["history"].append({"action": "remove", "uid": target, "by": by, "ts": _now(), "reason": reason,
                             "names": old.get("names") or names_})
        save(d)
    _records(target, "remove", reason, by, None)
    notes = ["they can send partnership requests again", "an active timeout is NOT lifted. Remove it by hand if needed"]
    _hq_log(log_embed("remove", target, by, reason, None, notes, name))
    return _finish(inter, _eph(f"✅ <@{target}> was removed from the partner blacklist.\n" + "\n".join("• " + x for x in notes)))
