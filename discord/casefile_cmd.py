"""/casefile in Ghost HQ (Owner and admins; password pop-up for everyone but Mark and 👑 Owner): find a person's case-file thread BY NAME.

Type part of a username, display name or thread name (case-insensitive, partial). Autocomplete suggests people who already have a
case file. A pasted user ID still works as a fallback. The reply is ephemeral: link to the thread, offense count, date of the last offense.
Hosted by Grok (gateway.py via interactions.py). Read-only, except that it adds the person asking to the private thread so the link opens.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import re, time
import dapi

HQ = "1577836105427066923"
COLOR = 0x95A5A6
CMD = {"name": "casefile", "type": 1, "dm_permission": False, "default_member_permissions": "0",
       "description": "Owner and admins: find a person's case-file thread by name",
       "options": [
           {"type": 3, "name": "name", "description": "Part of a username, display name or thread name (or a user ID)",
            "required": True, "autocomplete": True, "max_length": 100},
       ]}
NAMES = {"casefile"}
_ID = re.compile(r"^\d{15,22}$")


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}; d.update(kw); return d


def _state():
    import case_purge
    return case_purge.state()


def _uid_of(key, t):
    if t.get("uid"): return str(t["uid"])
    m = re.search(r"(\d{15,22})\s*$", t.get("name") or "")
    return m.group(1) if m else (str(key) if _ID.match(str(key)) else "")


def _label(t, uid):
    disp = t.get("display") or re.sub(r"\s*\d{15,22}\s*$", "", t.get("name") or "") or uid
    un = t.get("username") or ""
    out = f"{disp} (@{un})" if un and un.lower() != disp.lower() else disp
    return ("🧪 " if t.get("test") else "") + out


def _haystack(key, t, uid):
    return " ".join(x for x in (t.get("display"), t.get("username"), t.get("name"), uid, str(key)) if x).lower()


def find(query, st=None):
    """Case-file threads whose username / display name / thread name / id contains the query (case-insensitive, partial).
    Returns [(key, thread_info, uid)], best matches first."""
    st = st or _state()
    q = str(query or "").strip().lstrip("@").lower()
    q = re.sub(r"^<@!?(\d+)>$", r"\1", q)
    out = []
    for key, t in (st.get("threads") or {}).items():
        uid = _uid_of(key, t)
        hay = _haystack(key, t, uid)
        if not q or q in hay:
            names = [n.lower() for n in (t.get("display"), t.get("username")) if n]
            rank = 0 if q and (q in names or q == uid) else (1 if any(n.startswith(q) for n in names) else 2)
            out.append((rank, (t.get("display") or t.get("name") or "").lower(), key, t, uid))
    out.sort(key=lambda x: (x[0], x[1]))
    return [(k, t, u) for _r, _n, k, t, u in out]


def choices(query, limit=25):
    out = []
    for key, t, uid in find(query)[:limit]:
        name = f"{_label(t, uid)} — {int(t.get('offenses') or 0)} offense(s)"
        out.append({"name": name[:100], "value": str(key)[:100]})
    return out


def link(t):
    return f"https://discord.com/channels/{HQ}/{t['thread']}"


def _ts(t):
    return int(float(t.get("last") or t.get("created") or 0))


def result_embed(key, t, uid):
    n = int(t.get("offenses") or 0)
    last = t.get("last")
    desc = (f"**Thread:** <#{t['thread']}>\n"
            f"**Offenses:** {n}\n"
            f"**Last offense:** " + (f"<t:{int(float(last))}:F> (<t:{int(float(last))}:R>)" if last else "n/a") + "\n"
            f"**Case file opened:** <t:{int(float(t.get('created') or 0))}:D>")
    emb = {"title": f"📁 Case file — {_label(t, uid)}"[:250], "description": desc, "color": COLOR,
           "fields": [{"name": "Member", "value": f"<@{uid}> `{uid}`", "inline": False}],
           "footer": {"text": "Case Files • nothing here is ever deleted automatically"}}
    if t.get("test"):
        emb["fields"].append({"name": "🧪 TEST", "value": "This is a labeled test case, not a real member.", "inline": False})
    comps = [{"type": 1, "components": [{"type": 2, "style": 5, "label": "Open case file", "emoji": {"name": "📁"}, "url": link(t)}]}]
    return {"embeds": [emb], "components": comps, "allowed_mentions": {"parse": []}}


def _allowed(inter, uid):
    import pwguard, ghost_hq
    if not inter.get("_pw_ok"):
        return False          # pwguard.guard already ran: Mark/👑 Owner skip the password, others entered it
    if pwguard.is_owner_user(uid, inter) or ghost_hq.owner_ok(uid, inter):
        return True
    roles = set(map(str, (inter.get("member") or {}).get("roles") or []))
    return bool(roles & {str(ghost_hq.role("admin") or "-"), str(ghost_hq.role("owner") or "-")})


def _add_viewer(t, uid):
    try:
        dapi.req("PUT", f"/channels/{t['thread']}/thread-members/{uid}", max_wait=5)
        return True
    except Exception:
        return False


def lookup(query, uid=None, add_viewer=True):
    """Returns a reply payload dict (ephemeral flags applied by the caller)."""
    q = str(query or "").strip()
    if not q:
        return eph("Type part of a name (or a user ID).")
    st = _state()
    hits = find(q, st)
    if not hits and not _ID.match(q.strip("<@!>")):
        try:   # a real member with no thread: say so by name
            import hq_members
            tid, _e = hq_members.resolve(q)
            if tid:
                return eph(f"📁 <@{tid}> has **no case file**. They have no offenses on record here. 👍")
        except Exception:
            pass
    if not hits:
        if _ID.match(q.strip("<@!>")):
            return eph(f"📁 <@{q.strip('<@!>')}> has **no case file**.")
        return eph(f"📁 No case file matches “{q[:60]}”. Nobody with that name has a thread yet.")
    exact = [h for h in hits if q.lower().lstrip("@") in (str(h[0]).lower(), h[2], (h[1].get("display") or "").lower(), (h[1].get("username") or "").lower())]
    if len(hits) > 1 and len(exact) == 1: hits = exact
    if len(hits) > 1:
        lines = [f"**{i}.** {_label(t, u)} — {int(t.get('offenses') or 0)} offense(s) — <#{t['thread']}>" for i, (k, t, u) in enumerate(hits[:10], 1)]
        more = f"\n…and {len(hits) - 10} more. Type more of the name." if len(hits) > 10 else ""
        return eph(f"📁 {len(hits)} case files match “{q[:60]}”:\n" + "\n".join(lines) + more + "\nPick one from the dropdown (or type more of the name).")
    key, t, u = hits[0]
    if add_viewer and uid:
        _add_viewer(t, uid)
    return result_embed(key, t, u)


def autocomplete(inter):
    focused = ""
    for o in (inter.get("data") or {}).get("options") or []:
        if o.get("focused"): focused = str(o.get("value") or "")
    try:
        ch = choices(focused)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "casefile autocomplete failed", type(e).__name__, flush=True); ch = []
    dapi.req("POST", f"/interactions/{inter['id']}/{inter['token']}/callback", {"type": 8, "data": {"choices": ch}}, max_wait=1, timeout=5)
    return ch


def handle_command(inter, reply, uid):
    if str(inter.get("_origin_guild") or inter.get("guild_id")) != HQ:
        return reply(inter, eph("This lives in Ghost HQ only. Run it there."))
    if not _allowed(inter, uid):
        return reply(inter, eph("Only the Owner and admins can use this command."))
    reply(inter, {"flags": 64}, typ=5)
    opts = {o["name"]: o.get("value") for o in (inter.get("data") or {}).get("options") or []}
    try:
        msg = lookup(opts.get("name"), uid)
    except Exception as e:
        print("casefile lookup failed", type(e).__name__, flush=True)
        msg = eph("⚠️ Couldn't read the case files right now.")
    return reply(inter, {**msg, "flags": 64})


def register(app_id=None):
    app_id = app_id or dapi.APP
    r = dapi.req("POST", f"/applications/{app_id}/guilds/{HQ}/commands", {**CMD, "default_member_permissions": None}, max_wait=10)
    try:
        import ghost_hq
        ghost_hq.save_hq_commands(app_id, ["casefile"])
    except Exception as e:
        print("hq_commands save failed", type(e).__name__, flush=True)
    return r
