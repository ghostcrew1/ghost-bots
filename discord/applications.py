"""📝 Applications (Appy-style) for Ghost Squad 👻, hosted by the Apply grok bot (apply_gateway.py).

Members press an Apply button (or use /apply) in Ghost Squad 👻, answer the form in Discord pop-up forms
(5 questions per page), and the submission is posted to a staff review channel with Accept / Deny (+ optional
reason). The applicant gets a DM with the result and the form's role on accept.

Ghost HQ #📝│applications holds the pinned control panel (like Appy's dashboard). Every change there needs the
Owner's saved password (pwguard.check) and saves to applications.json, applying live with no code edit.

The bot that runs this is chosen by applications.json "host" (config only): Apply grok when its token
(DISCORD_APPLY_BOT_TOKEN) is present, otherwise Grok. Never logs tokens or passwords.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import copy, fcntl, json, os, threading, time

D = "/data/discord"
CFG = f"{D}/applications.json"
MAIN = "1465029066401779815"      # Ghost Squad 👻
HQ = "1577836105427066923"        # Ghost HQ
OWNER = "1516119617980989466"
GROK_APP = "1572385649699328010"
COLOR = 0x5865F2
GREEN, RED, AMBER = 0x2ECC71, 0xE74C3C, 0xF1C40F
MAX_Q = 10
PAGE = 5

# ───────────────────────── config ─────────────────────────
DEFAULT = {
    "version": 1,
    "host": {"token_env": "DISCORD_APPLY_BOT_TOKEN", "app_id": "1578615619597762612", "active_app": None},
    "settings": {"control_channel": None, "control_pin": None, "review_channel": None, "log_channel": None,
                 "reviewer_roles": [], "review_needs_password": False},
    "panel": {"channel": None, "message_id": None, "title": "📝 Applications",
              "description": "Want to help run Ghost Squad 👻? Pick an application below. Your answers go privately to the staff team."},
    "forms": {}, "submissions": {}, "drafts": {}, "next_id": 1, "legacy_appy": [],
}


def _lock():
    f = open(CFG + ".lock", "w"); fcntl.flock(f, fcntl.LOCK_EX); return f


def load():
    try:
        with open(CFG) as _f: d = json.load(_f)
    except Exception:
        d = {}
    out = copy.deepcopy(DEFAULT)
    for k, v in d.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k not in ("forms", "submissions", "drafts"):
            out[k].update(v)
        else:
            out[k] = v
    return out


def save(d):
    tmp = CFG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, CFG)


def mutate(fn):
    """Locked read-modify-write. fn(cfg) returns a result; cfg is saved afterwards."""
    with _lock():
        d = load(); r = fn(d); save(d); return r


def _name_key(name):
    """A–Z key that ignores leading emoji so '⭐ Helper' sorts as Helper."""
    return "".join(ch for ch in (name or "") if ch.isalnum() or ch.isspace()).strip().lower()


def forms_abc(d):
    return sorted(d["forms"].items(), key=lambda kv: _name_key(kv[1]["name"]))


def slug(name, existing):
    base = "".join(c.lower() if c.isalnum() else "-" for c in name).strip("-")[:24] or "form"
    base = "-".join(p for p in base.split("-") if p) or "form"
    s, i = base, 2
    while s in existing:
        s = f"{base}-{i}"; i += 1
    return s


def new_form(name):
    return {"name": name[:60], "open": False, "description": "", "questions": [], "review_channel": None,
            "accept_role": None, "required_role": None, "cooldown_hours": 24, "auto_review": False,
            "accept_message": "Welcome to the team! The Owner or staff will reach out with next steps.",
            "deny_message": "Thanks for applying. You can apply again in 30 days.", "created": int(time.time())}


# ───────────────────────── Discord helpers ─────────────────────────
def _dapi():
    import dapi
    return dapi


def req(*a, **kw):
    return _dapi().req(*a, **kw)


def grok_req(method, path, body=None, reason=None):
    """Fallback with Grok's token (role moves, HQ role grants, pins Apply grok can't do yet). Token never logged."""
    import urllib.request, urllib.error
    tok = os.environ.get("DISCORD_BOT_TOKEN")
    if not tok:
        raise RuntimeError("Grok token missing")
    try:
        import names
        body = names.maybe_annotate_request(method, path, body)
    except Exception:
        pass
    h = {"Authorization": "Bot " + tok, "Content-Type": "application/json", "User-Agent": "GhostBot (local, 1.0)"}
    if reason: h["X-Audit-Log-Reason"] = reason
    r = urllib.request.Request("https://discord.com/api/v10" + path, method=method, headers=h,
                               data=json.dumps(body).encode() if body is not None else None)
    try:
        raw = urllib.request.urlopen(r, timeout=15).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {method} {path}: {e.read().decode('utf-8', 'replace')[:200]}")
    return json.loads(raw) if raw else None


def hq_post(ch, body):
    """Post in Ghost HQ. Apply grok first; Grok as a fallback until Apply grok has joined HQ."""
    try:
        return req("POST", f"/channels/{ch}/messages", body)
    except Exception:
        return grok_req("POST", f"/channels/{ch}/messages", body)


def hq_edit(ch, mid, body):
    try:
        return req("PATCH", f"/channels/{ch}/messages/{mid}", body)
    except Exception:
        return grok_req("PATCH", f"/channels/{ch}/messages/{mid}", body)


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}; d.update(kw); return d


def clicker(inter):
    m = inter.get("member") or {}
    u = m.get("user") or inter.get("user") or {}
    return str(u.get("id")), m, u


def uname(u):
    return u.get("global_name") or u.get("username") or str(u.get("id"))


def _bg(fn, *a):
    def go():
        try: fn(*a)
        except Exception as e: print(time.strftime("%H:%M:%S"), "applications bg error", type(e).__name__, str(e)[:160], flush=True)
    threading.Thread(target=go, daemon=True).start()


def is_owner(uid, inter=None):
    if str(uid) == OWNER:
        return True
    try:
        import ghost_hq
        return ghost_hq.owner_ok(uid, inter)
    except Exception:
        return False


def default_reviewer_roles():
    # Ghost HQ: 👑 Owner, 🛡️ Admin, ⚔️ Moderator. Ghost Squad 👻: 👑 Owner, 👑 Admin, 🛡️ Moderator.
    return ["1577838318484332544", "1577838321663479840", "1577838325316849676",
            "1577842508099100813", "1477990595736899634", "1572407906169782353"]


def is_reviewer(inter, d):
    uid, m, _ = clicker(inter)
    if is_owner(uid, inter):
        return True
    roles = set(d["settings"].get("reviewer_roles") or default_reviewer_roles())
    return bool(roles & set(m.get("roles") or []))


def check_pw(uid, pw, inter=None):
    import pwguard
    return pwguard.check(uid, pw, inter=inter)


def log(d, text):
    ch = d["settings"].get("log_channel")
    if not ch:
        return
    body = {"embeds": [{"description": text[:3900], "color": COLOR, "footer": {"text": "📝 Applications"},
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}], "allowed_mentions": {"parse": []}}
    try:
        req("POST", f"/channels/{ch}/messages", body)
    except Exception:
        try: grok_req("POST", f"/channels/{ch}/messages", body)
        except Exception as e: print("applications log failed", type(e).__name__, flush=True)


# ───────────────────────── resolving channel / role inputs ─────────────────────────
def _core(s):
    return "".join(c.lower() for c in (s or "") if c.isalnum())


def resolve_channel(text, guilds=(MAIN, HQ)):
    """'#name', '<#id>', id or a name → (id, guild) | ('', None) to clear | None when not found."""
    t = (text or "").strip()
    if t.lower() in ("", "none", "-", "off", "clear"):
        return ("", None)
    t = t.strip("<>#")
    for gid in guilds:
        try:
            chans = req("GET", f"/guilds/{gid}/channels")
        except Exception:
            try: chans = grok_req("GET", f"/guilds/{gid}/channels")
            except Exception: continue
        for c in chans:
            if c.get("type") in (0, 5) and (c["id"] == t or (_core(t) and _core(c["name"]) == _core(t))):
                return (c["id"], gid)
    return None


def resolve_role(text, gid=MAIN):
    t = (text or "").strip()
    if t.lower() in ("", "none", "-", "off", "clear"):
        return ("", None)
    t = t.strip("<>@&")
    try:
        roles = req("GET", f"/guilds/{gid}/roles")
    except Exception:
        roles = grok_req("GET", f"/guilds/{gid}/roles")
    for r in roles:
        if r["id"] == t or (_core(t) and _core(r["name"]) == _core(t)):
            return (r["id"], r["name"])
    return None


# ───────────────────────── component builders ─────────────────────────
def btn(cid, label, style=2, emoji=None, disabled=False):
    b = {"type": 2, "custom_id": cid, "label": label, "style": style, "disabled": disabled}
    if emoji: b["emoji"] = {"name": emoji}
    return b


def row(*items):
    return {"type": 1, "components": list(items)}


def ti(cid, label, style=1, required=True, value=None, placeholder=None, min_len=None, max_len=None):
    t = {"type": 4, "custom_id": cid, "label": label[:45], "style": style, "required": required}
    if value not in (None, ""): t["value"] = str(value)[:4000]
    if placeholder: t["placeholder"] = placeholder[:100]
    if min_len is not None: t["min_length"] = min_len
    if max_len is not None: t["max_length"] = max_len
    return row(t)


def pw_input():
    return ti("pw", "Owner password", placeholder="Your 4-digit Owner password", min_len=1, max_len=12)


def modal(cid, title, *rows):
    return {"custom_id": cid, "title": title[:45], "components": list(rows)}


def modal_values(inter):
    out = {}
    for r in (inter.get("data") or {}).get("components") or []:
        for c in r.get("components") or ([r.get("component")] if r.get("component") else []):
            if c and c.get("custom_id"):
                out[c["custom_id"]] = c.get("value") or ""
    return out


def ch_txt(cid):
    return f"<#{cid}>" if cid else "*not set*"


def role_txt(rid):
    return f"<@&{rid}>" if rid else "*none*"


# ───────────────────────── HQ control panel ─────────────────────────
def control_embed(d):
    fields = []
    for fid, f in forms_abc(d):
        pend = sum(1 for s in d["submissions"].values() if s["form"] == fid and s["status"] == "pending")
        rv = f.get("review_channel") or d["settings"].get("review_channel")
        fields.append({"name": f"{'🟢 Open' if f['open'] else '🔴 Closed'} — {f['name']}",
                       "value": (f"{len(f['questions'])} questions • review {ch_txt(rv)} • role {role_txt(f.get('accept_role'))}\n"
                                 f"cooldown {f.get('cooldown_hours', 0)} h • {pend} pending"), "inline": False})
    if not fields:
        fields.append({"name": "No forms yet", "value": "Press **➕ New form** to make one.", "inline": False})
    p = d["panel"]
    fields.append({"name": "📣 Apply panel (Ghost Squad 👻)",
                   "value": (f"Channel {ch_txt(p.get('channel'))} • "
                             + (f"[posted](https://discord.com/channels/{MAIN}/{p['channel']}/{p['message_id']})" if p.get("message_id") and p.get("channel") else "not posted yet")),
                   "inline": False})
    fields.append({"name": "📥 Default review channel", "value": ch_txt(d["settings"].get("review_channel")), "inline": True})
    fields.append({"name": "📒 Log channel", "value": ch_txt(d["settings"].get("log_channel")), "inline": True})
    return {"title": "📝 Applications Control", "color": COLOR,
            "description": ("Like Appy's dashboard, right here. **Pick a form** below to edit its questions and settings, "
                            "or make a new one. Every change goes live at once (the Owner needs no password; everyone else is asked for it).\n"
                            "Members apply with the **Apply panel** or `/apply` in Ghost Squad 👻; submissions land in the review "
                            "channel with **Accept** / **Deny**.\n🤖 **Auto review** (per form) accepts only a clean record plus real, on-topic answers "
                            "(and an AI agree, when available). Gibberish or a bad record is denied; anything unclear goes to staff."),
            "fields": fields[:25], "footer": {"text": "Forms are listed A–Z • Apply grok"}}


def control_components(d):
    opts = [{"label": f["name"][:100], "value": fid, "emoji": {"name": "🟢" if f["open"] else "🔴"},
             "description": f"{len(f['questions'])} questions"} for fid, f in forms_abc(d)][:25]
    rows = []
    if opts:
        rows.append(row({"type": 3, "custom_id": "apl:pick", "placeholder": "✏️ Pick a form to edit…", "options": opts}))
    rows.append(row(btn("aplm:new", "New form", 3, "➕"), btn("aplm:post", "Post / update Apply panel", 1, "📣"),
                    btn("aplm:panel", "Panel & channels", 2, "🧩"), btn("apl:pending", "Pending", 2, "📥"),
                    btn("apl:refresh", "Refresh", 2, "🔄")))
    return rows


def control_message(d):
    return {"content": "", "embeds": [control_embed(d)], "components": control_components(d), "allowed_mentions": {"parse": []}}


def refresh_control(d=None):
    d = d or load()
    s = d["settings"]
    if s.get("control_channel") and s.get("control_pin"):
        try:
            req("PATCH", f"/channels/{s['control_channel']}/messages/{s['control_pin']}", control_message(d))
        except Exception as e:
            print("applications control refresh failed", type(e).__name__, str(e)[:120], flush=True)


def post_control(channel=None):
    """(Re)post and pin the HQ control panel with the current bot, deleting the 'pinned a message' notice."""
    import pin_clean
    d = load()
    ch = channel or d["settings"]["control_channel"]
    old = d["settings"].get("control_pin")
    msg = req("POST", f"/channels/{ch}/messages", control_message(d))
    try:
        req("PUT", f"/channels/{ch}/pins/{msg['id']}")
    except Exception:
        grok_req("PUT", f"/channels/{ch}/pins/{msg['id']}")
    try:
        pin_clean.delete_pin_notices(ch, msg["id"])
    except Exception:
        try: pin_clean.delete_pin_notices(ch, msg["id"], req=lambda m, p: grok_req(m, p))
        except Exception as e: print("pin notice cleanup failed", type(e).__name__, flush=True)
    if old and old != msg["id"]:
        for fn in (req, grok_req):
            try: fn("DELETE", f"/channels/{ch}/messages/{old}"); break
            except Exception: pass
    def upd(c):
        c["settings"]["control_channel"] = ch; c["settings"]["control_pin"] = msg["id"]
    mutate(upd)
    return msg["id"]


def _fit_text(f, fid=None):
    try:
        import apply_review as AR
        st = AR.fit_settings(f, fid)
        kws = ", ".join(st.get("keywords") or []) or "(none)"
        return f"Keywords: {kws}\nMinimum: {st.get('min_days', 0)} days in the server, {st.get('min_messages', 0)} messages."
    except Exception:
        return "(not set)"


def form_embed(d, fid):
    f = d["forms"][fid]
    qs = "\n".join(f"**{i}.** {q['text']}  `{'long' if q.get('style') == 2 else 'short'}{'' if q.get('required', True) else ', optional'}`"
                   for i, q in enumerate(f["questions"], 1)) or "*No questions yet. Press ➕ Add question.*"
    rv = f.get("review_channel")
    return {"title": f"{'🟢' if f['open'] else '🔴'} {f['name']}", "color": GREEN if f["open"] else RED,
            "description": (f.get("description") or "") + f"\n\n__Questions__\n{qs}",
            "fields": [
                {"name": "Status", "value": "Open" if f["open"] else "Closed", "inline": True},
                {"name": "Review channel", "value": ch_txt(rv) if rv else f"{ch_txt(d['settings'].get('review_channel'))} (default)", "inline": True},
                {"name": "Role on accept", "value": role_txt(f.get("accept_role")), "inline": True},
                {"name": "Required role to apply", "value": role_txt(f.get("required_role")), "inline": True},
                {"name": "Cooldown", "value": f"{f.get('cooldown_hours', 0)} h", "inline": True},
                {"name": "🤖 Auto review", "value": ("ON: accepts only a clean record + real, on-topic answers (and AI agree, when available). Gibberish or a bad record is denied; anything unclear goes to staff." if f.get("auto_review") else "OFF: staff review every application"), "inline": False},
                {"name": "Pending", "value": str(sum(1 for s in d['submissions'].values() if s['form'] == fid and s['status'] == 'pending')), "inline": True},
                {"name": "DM on accept", "value": (f.get("accept_message") or "—")[:1000], "inline": False},
                {"name": "🎯 Role fit (for auto review)", "value": _fit_text(f, fid), "inline": False},
                {"name": "DM on deny", "value": (f.get("deny_message") or "—")[:1000], "inline": False},
            ], "footer": {"text": f"form id: {fid} • Owner changes go live at once"}}


def form_components(d, fid):
    f = d["forms"][fid]
    hasq = bool(f["questions"])
    return [
        row(btn(f"aplm:tog:{fid}", "Close form" if f["open"] else "Open form", 4 if f["open"] else 3, "🔴" if f["open"] else "🟢"),
            btn(f"aplm:ren:{fid}", "Rename / description", 2, "✏️"), btn(f"aplm:set:{fid}", "Settings", 2, "⚙️"),
            btn(f"aplm:msg:{fid}", "DM messages", 2, "💬"), btn(f"aplm:del:{fid}", "Delete form", 4, "🗑️")),
        row(btn(f"aplm:qadd:{fid}", "Add question", 3, "➕", disabled=len(f["questions"]) >= MAX_Q),
            btn(f"aplm:qedit:{fid}", "Edit question", 2, "📝", disabled=not hasq),
            btn(f"aplm:qmove:{fid}", "Move question", 2, "↕️", disabled=len(f["questions"]) < 2),
            btn(f"aplm:qdel:{fid}", "Remove question", 2, "➖", disabled=not hasq),
            btn(f"aplm:preview:{fid}", "Preview", 2, "👁️", disabled=not hasq)),
        row(btn(f"aplm:auto:{fid}", "Auto review: ON (tap to turn off)" if f.get("auto_review") else "Auto review: OFF (tap to turn on)",
                3 if f.get("auto_review") else 2, "🤖"),
            btn(f"aplm:fit:{fid}", "Role fit settings", 2, "🎯")),
    ]


def form_message(d, fid, note=None):
    m = {"embeds": [form_embed(d, fid)], "components": form_components(d, fid), "allowed_mentions": {"parse": []}}
    m["content"] = note or ""
    return m


# ───────────────────────── Apply panel (Ghost Squad 👻) ─────────────────────────
def split_role_label(name):
    """Split '⭐ Helper' into ('⭐', 'Helper') for a Discord button emoji + label."""
    name = (name or "").strip()
    i = 0
    for i, ch in enumerate(name):
        if ch.isalnum():
            break
    else:
        return None, name
    em, rest = name[:i].strip(), name[i:].strip()
    return (em or None), (rest or name)


def panel_forms(d):
    """Role-application forms shown on the member panel (those that grant a role). A–Z."""
    return [(fid, f) for fid, f in forms_abc(d) if f.get("accept_role") and f.get("questions")]


def apply_panel_message(d):
    items = panel_forms(d)
    opens = [(fid, f) for fid, f in items if f.get("open")]
    desc = (d["panel"].get("description") or "Want to help run Ghost Squad 👻? Apply for a role below.").strip()
    if not opens:
        desc += "\n\n**Applications open soon.** These roles aren't taking applications yet. Check back later."
    lines = "\n".join(
        f"**{f['name']}**" + (f" — {f['description']}" if f.get("description") else "")
        + ("" if f.get("open") else "  *(opens soon)*")
        for _, f in items
    )
    if lines:
        desc = desc + "\n\n" + lines
    buttons = []
    for fid, f in items[:25]:
        em, label = split_role_label(f["name"])
        disabled = not f.get("open")
        buttons.append(btn(f"aplm:apply:{fid}", (label or f["name"])[:80], 1, em, disabled=disabled))
    comps = [row(*buttons[i:i + 5]) for i in range(0, len(buttons), 5)]
    return {"content": "", "embeds": [{"title": d["panel"].get("title") or "🎖️ Role applications", "color": COLOR,
                                       "description": desc,
                                       "footer": {"text": "Ghost Squad 👻 • you can also use /apply"}}],
            "components": comps, "allowed_mentions": {"parse": []}}


def post_apply_panel(pin=True):
    d = load(); p = d["panel"]
    if not p.get("channel"):
        return "Set the Apply panel channel first (🧩 Panel & channels)."
    body = apply_panel_message(d)
    posted_new = False
    if p.get("message_id"):
        try:
            req("PATCH", f"/channels/{p['channel']}/messages/{p['message_id']}", body)
            return "✅ Apply panel updated."
        except Exception:
            pass
    msg = req("POST", f"/channels/{p['channel']}/messages", body)
    posted_new = True
    mutate(lambda c: c["panel"].update(message_id=msg["id"]))
    if pin:
        try:
            import pin_clean
            req("PUT", f"/channels/{p['channel']}/pins/{msg['id']}")
            try:
                pin_clean.delete_pin_notices(p["channel"], msg["id"])
            except Exception:
                try:
                    pin_clean.delete_pin_notices(p["channel"], msg["id"], req=lambda m, path: grok_req(m, path))
                except Exception as e:
                    print("pin notice cleanup failed", type(e).__name__, flush=True)
        except Exception as e:
            print("apply panel pin failed", type(e).__name__, str(e)[:120], flush=True)
    return f"✅ Apply panel posted in <#{p['channel']}>."


def refresh_apply_panel(d=None):
    d = d or load(); p = d["panel"]
    if p.get("channel") and p.get("message_id"):
        try: req("PATCH", f"/channels/{p['channel']}/messages/{p['message_id']}", apply_panel_message(d))
        except Exception as e: print("apply panel refresh failed", type(e).__name__, flush=True)


def after_change(text):
    def go():
        d = load(); refresh_control(d); refresh_apply_panel(d); log(d, text)
    _bg(go)


# ───────────────────────── control modals ─────────────────────────
def open_control_modal(inter, reply, kind, fid):
    d = load()
    f = d["forms"].get(fid) if fid else None
    if fid and not f and kind not in ("new",):
        return reply(inter, eph("That form doesn't exist anymore. Press 🔄 Refresh."))
    n = len(f["questions"]) if f else 0
    M = {
        "new": lambda: modal("apls:new", "➕ New form", pw_input(), ti("name", "Form name", max_len=60, placeholder="e.g. Staff Application")),
        "ren": lambda: modal(f"apls:ren:{fid}", "✏️ Rename form", pw_input(), ti("name", "Form name", value=f["name"], max_len=60),
                             ti("desc", "Short description (shown on the panel)", 2, False, f.get("description"), max_len=300)),
        "del": lambda: modal(f"apls:del:{fid}", "🗑️ Delete form", pw_input(),
                             ti("confirm", "Type the form name to confirm", placeholder=f["name"], max_len=60)),
        "auto": lambda: modal(f"apls:auto:{fid}", ("🤖 Auto review OFF: " if f.get("auto_review") else "🤖 Auto review ON: ") + f["name"][:22], pw_input()),
        "fit": lambda: modal(f"apls:fit:{fid}", "🎯 Role fit settings", pw_input(),
                             ti("kws", "Topic keywords (comma-separated)", 2, False, ", ".join((f.get("fit") or {}).get("keywords") or __import__("apply_review").fit_settings(f, fid).get("keywords") or []), max_len=500),
                             ti("days", "Minimum days in the server", value=str((f.get("fit") or {}).get("min_days", __import__("apply_review").fit_settings(f, fid).get("min_days", 0))), max_len=4),
                             ti("msgs", "Minimum message count", value=str((f.get("fit") or {}).get("min_messages", __import__("apply_review").fit_settings(f, fid).get("min_messages", 0))), max_len=6)),
        "tog": lambda: modal(f"apls:tog:{fid}", ("🔴 Close " if f["open"] else "🟢 Open ") + f["name"][:30], pw_input()),
        "qadd": lambda: modal(f"apls:qadd:{fid}", "➕ Add question", pw_input(),
                              ti("text", "Question (up to 100 characters)", 2, max_len=100),
                              ti("style", "Answer size: short or long", value="long", max_len=5),
                              ti("req", "Required? yes or no", value="yes", max_len=3),
                              ti("pos", f"Position 1-{n + 1} (blank = last)", required=False, max_len=2)),
        "qedit": lambda: modal(f"apls:qedit:{fid}", "📝 Edit question", pw_input(),
                               ti("num", f"Question number 1-{n}", max_len=2),
                               ti("text", "New question text (blank = keep)", 2, False, max_len=100),
                               ti("style", "Answer size: short / long (blank = keep)", required=False, max_len=5),
                               ti("req", "Required? yes / no (blank = keep)", required=False, max_len=3)),
        "qmove": lambda: modal(f"apls:qmove:{fid}", "↕️ Move question", pw_input(),
                               ti("num", f"Question number 1-{n}", max_len=2), ti("pos", f"New position 1-{n}", max_len=2)),
        "qdel": lambda: modal(f"apls:qdel:{fid}", "➖ Remove question", pw_input(), ti("num", f"Question number 1-{n}", max_len=2)),
        "set": lambda: modal(f"apls:set:{fid}", "⚙️ Form settings", pw_input(),
                             ti("review", "Review channel (blank = default)", required=False, value=f.get("review_channel"), placeholder="#applications-review or channel id"),
                             ti("role", "Role on accept (name or id, none)", required=False, value=f.get("accept_role"), placeholder="⭐ Helper"),
                             ti("reqrole", "Role needed to apply (none = anyone)", required=False, value=f.get("required_role"), placeholder="👻 Ghost"),
                             ti("cool", "Cooldown in hours (0 = none)", value=f.get("cooldown_hours", 24), max_len=5)),
        "msg": lambda: modal(f"apls:msg:{fid}", "💬 DM messages", pw_input(),
                             ti("acc", "DM sent on accept", 2, False, f.get("accept_message"), max_len=1000),
                             ti("deny", "DM sent on deny", 2, False, f.get("deny_message"), max_len=1000)),
        "panel": lambda: modal("apls:panel", "🧩 Panel & channels", pw_input(),
                               ti("pch", "Apply panel channel (Ghost Squad 👻)", required=False, value=d["panel"].get("channel"), placeholder="#apply or channel id"),
                               ti("rch", "Default review channel", required=False, value=d["settings"].get("review_channel")),
                               ti("lch", "Log channel (none = off)", required=False, value=d["settings"].get("log_channel")),
                               ti("desc", "Apply panel text", 2, False, d["panel"].get("description"), max_len=1000)),
        "post": lambda: modal("apls:post", "📣 Post / update Apply panel", pw_input()),
    }
    if kind not in M:
        return reply(inter, eph("Unknown button."))
    payload = M[kind]()
    import pwguard
    if pwguard.is_owner_user(clicker(inter)[0], inter):
        comps = []
        for row in payload.get("components") or []:
            inner = [c for c in (row.get("components") or []) if c.get("custom_id") != "pw"]
            if inner:
                comps.append({**row, "components": inner})
        if not comps:
            # Password was the only field (toggle / auto-review / post). The Owner just does it.
            return control_submit(inter, reply, kind, fid)
        payload["components"] = comps
    return reply(inter, payload, typ=9)


def _int(s, lo, hi):
    try:
        v = int(str(s).strip())
    except Exception:
        return None
    return v if lo <= v <= hi else None


def _style(s, default=None):
    s = (s or "").strip().lower()
    if not s: return default
    if s.startswith("l") or s.startswith("p"): return 2
    if s.startswith("s"): return 1
    return None


def _yes(s, default=None):
    s = (s or "").strip().lower()
    if not s: return default
    if s in ("y", "yes", "true", "1", "required"): return True
    if s in ("n", "no", "false", "0", "optional"): return False
    return None


def control_submit(inter, reply, kind, fid):
    uid, _m, u = clicker(inter)
    v = modal_values(inter)
    pw = v.pop("pw", "")
    from_eph = bool(((inter.get("message") or {}).get("flags") or 0) & 64)
    if from_eph: reply(inter, None, typ=6)              # quiet ACK; the editor message is edited below
    else: reply(inter, {"flags": 64}, typ=5)
    if not is_owner(uid, inter):
        return reply(inter, eph("Only the Owner can change applications."))
    import pwguard
    if not pwguard.is_owner_user(uid, inter):
        ok, why = check_pw(uid, pw, inter); pw = None
        if not ok:
            return reply(inter, eph(why or "🔑 Wrong password."))
    pw = None
    who = uname(u)

    def show(fid2, note):
        d = load()
        if fid2 and fid2 in d["forms"]:
            return reply(inter, form_message(d, fid2, note), typ=7 if from_eph else 4)
        return reply(inter, eph(note))

    if kind == "new":
        name = v.get("name", "").strip()
        if not name: return reply(inter, eph("The form needs a name."))
        def mk(c):
            k = slug(name, c["forms"]); c["forms"][k] = new_form(name); return k
        k = mutate(mk); after_change(f"➕ **{who}** created form **{name}** (closed)")
        return show(k, f"✅ Created **{name}**. It starts **closed**. Add questions, then open it.")
    if kind == "panel":
        updates, errs = {}, []
        for key, field in (("pch", "panel_channel"), ("rch", "review_channel"), ("lch", "log_channel")):
            raw = v.get(key, "")
            r = resolve_channel(raw, (MAIN,) if key == "pch" else (HQ, MAIN))
            if r is None: errs.append(f"couldn't find channel `{raw}`")
            else: updates[field] = r[0] or None
        def ap(c):
            if "panel_channel" in updates:
                if updates["panel_channel"] != c["panel"].get("channel"): c["panel"]["message_id"] = None
                c["panel"]["channel"] = updates["panel_channel"]
            for f2 in ("review_channel", "log_channel"):
                if f2 in updates: c["settings"][f2] = updates[f2]
            if v.get("desc", "").strip(): c["panel"]["description"] = v["desc"].strip()
        mutate(ap); after_change(f"🧩 **{who}** changed the panel & channels")
        return reply(inter, eph("✅ Saved." + (" ⚠️ " + "; ".join(errs) if errs else "")))
    if kind == "post":
        msg = post_apply_panel(); after_change(f"📣 **{who}** posted/updated the Apply panel")
        return reply(inter, eph(msg))

    d = load()
    if fid not in d["forms"]:
        return reply(inter, eph("That form doesn't exist anymore."))
    f = d["forms"][fid]; n = len(f["questions"])
    if kind == "del":
        if v.get("confirm", "").strip().lower() != f["name"].lower():
            return reply(inter, eph("The name didn't match, so nothing was deleted."))
        def rm(c):
            c["forms"].pop(fid, None)
        mutate(rm); after_change(f"🗑️ **{who}** deleted form **{f['name']}** (its past submissions are kept)")
        return reply(inter, {"content": f"🗑️ Deleted **{f['name']}**. Past submissions were kept.", "embeds": [], "components": []},
                     typ=7 if from_eph else 4)
    if kind == "auto":
        on = not f.get("auto_review")
        mutate(lambda c: c["forms"][fid].update(auto_review=on))
        after_change(f"🤖 **{who}** turned auto review {'ON' if on else 'OFF'} for **{f['name']}**")
        return show(fid, f"✅ Auto review is now **{'ON' if on else 'OFF'}** for **{f['name']}**.")
    if kind == "fit":
        import apply_review as AR, re as _re
        kws = [x.strip().lower() for x in _re.split(r"[,;\s]+", v.get("kws") or "") if x.strip()]
        try: days = max(0, int(str(v.get("days") or "0").strip() or 0))
        except Exception: days = AR.fit_settings(f, fid).get("min_days", 0)
        try: msgs = max(0, int(str(v.get("msgs") or "0").strip() or 0))
        except Exception: msgs = AR.fit_settings(f, fid).get("min_messages", 0)
        mutate(lambda c: c["forms"][fid].update(fit={"keywords": kws, "min_days": days, "min_messages": msgs}))
        after_change(f"🎯 **{who}** updated role-fit settings for **{f['name']}**")
        return show(fid, "✅ Role-fit settings saved.")
    if kind == "tog":
        if not f["open"] and not f["questions"]:
            return show(fid, "⚠️ Add at least one question before opening the form.")
        mutate(lambda c: c["forms"][fid].update(open=not f["open"]))
        after_change(f"{'🔴' if f['open'] else '🟢'} **{who}** {'closed' if f['open'] else 'opened'} **{f['name']}**")
        return show(fid, f"✅ **{f['name']}** is now **{'closed' if f['open'] else 'open'}**." +
                    ("" if f["open"] or load()["panel"].get("message_id") else " Press 📣 Post Apply panel on the main panel when you're ready."))
    if kind == "ren":
        name = v.get("name", "").strip() or f["name"]
        mutate(lambda c: c["forms"][fid].update(name=name[:60], description=v.get("desc", "").strip()))
        after_change(f"✏️ **{who}** renamed/edited **{f['name']}** → **{name}**")
        return show(fid, "✅ Saved.")
    if kind == "msg":
        mutate(lambda c: c["forms"][fid].update(accept_message=v.get("acc", "").strip(), deny_message=v.get("deny", "").strip()))
        after_change(f"💬 **{who}** edited the DM messages for **{f['name']}**")
        return show(fid, "✅ DM messages saved.")
    if kind == "set":
        errs, up = [], {}
        r = resolve_channel(v.get("review", ""), (HQ, MAIN))
        if r is None: errs.append(f"couldn't find channel `{v.get('review')}`")
        else: up["review_channel"] = r[0] or None
        for key, field in (("role", "accept_role"), ("reqrole", "required_role")):
            rr = resolve_role(v.get(key, ""))
            if rr is None: errs.append(f"couldn't find role `{v.get(key)}`")
            else: up[field] = rr[0] or None
        cool = _int(v.get("cool", "0") or "0", 0, 8760)
        if cool is None: errs.append("cooldown must be 0-8760 hours")
        else: up["cooldown_hours"] = cool
        mutate(lambda c: c["forms"][fid].update(up)); after_change(f"⚙️ **{who}** changed settings for **{f['name']}**")
        return show(fid, "✅ Settings saved." + (" ⚠️ " + "; ".join(errs) + " (left unchanged)" if errs else ""))
    if kind == "qadd":
        text = v.get("text", "").strip(); st = _style(v.get("style"), 2); rq = _yes(v.get("req"), True)
        pos = _int(v.get("pos"), 1, n + 1) if v.get("pos", "").strip() else n + 1
        if not text or st is None or rq is None or pos is None:
            return show(fid, "⚠️ Check the fields: answer size is short/long, required is yes/no, and the position must be in range.")
        if n >= MAX_Q:
            return show(fid, f"⚠️ A form can have up to {MAX_Q} questions.")
        mutate(lambda c: c["forms"][fid]["questions"].insert(pos - 1, {"text": text[:100], "style": st, "required": rq}))
        after_change(f"➕ **{who}** added a question to **{f['name']}**")
        return show(fid, f"✅ Added question {pos}.")
    num = _int(v.get("num"), 1, n)
    if num is None:
        return show(fid, f"⚠️ Question number must be 1-{n}.")
    if kind == "qedit":
        q = dict(f["questions"][num - 1])
        if v.get("text", "").strip(): q["text"] = v["text"].strip()[:100]
        st = _style(v.get("style"), q.get("style", 2)); rq = _yes(v.get("req"), q.get("required", True))
        if st is None or rq is None: return show(fid, "⚠️ Answer size is short/long and required is yes/no.")
        q.update(style=st, required=rq)
        def ed(c): c["forms"][fid]["questions"][num - 1] = q
        mutate(ed); after_change(f"📝 **{who}** edited question {num} of **{f['name']}**")
        return show(fid, f"✅ Question {num} saved.")
    if kind == "qmove":
        pos = _int(v.get("pos"), 1, n)
        if pos is None: return show(fid, f"⚠️ New position must be 1-{n}.")
        def mv(c):
            qs = c["forms"][fid]["questions"]; qs.insert(pos - 1, qs.pop(num - 1))
        mutate(mv); after_change(f"↕️ **{who}** moved question {num} → {pos} in **{f['name']}**")
        return show(fid, f"✅ Moved question {num} to position {pos}.")
    if kind == "qdel":
        def dl(c): c["forms"][fid]["questions"].pop(num - 1)
        mutate(dl)
        d2 = load()
        if not d2["forms"][fid]["questions"] and d2["forms"][fid]["open"]:
            mutate(lambda c: c["forms"][fid].update(open=False))
        after_change(f"➖ **{who}** removed question {num} from **{f['name']}**")
        return show(fid, f"✅ Removed question {num}.")
    return reply(inter, eph("Unknown action."))


# ───────────────────────── applicant flow ─────────────────────────
def _page_modal(fid, f, page, preview=False):
    qs = f["questions"][page * PAGE:(page + 1) * PAGE]
    pages = (len(f["questions"]) + PAGE - 1) // PAGE
    rows = []
    for i, q in enumerate(qs):
        n = page * PAGE + i + 1
        label = f"{n}. {q['text']}"
        long_q = len(label) > 45
        rows.append(ti(f"q{n}", (label[:44] + "…") if long_q else label, q.get("style", 2), q.get("required", True),
                       placeholder=q["text"] if long_q else ("Your answer" + ("" if q.get("required", True) else " (optional)")),
                       max_len=1000 if q.get("style", 2) == 2 else 200))
    title = f"{'👁️ ' if preview else ''}{f['name']}"[:38] + (f" ({page + 1}/{pages})" if pages > 1 else "")
    return modal(f"apls:{'prev' if preview else 'ans'}:{fid}:{page}", title, *rows)


DENY_LOCK_DAYS = 30


def deny_lock(d, uid, now=None):
    """30-day GLOBAL lock: a denial on ANY role form blocks every role form. Returns the unix time it ends, or None.
    Voided tests (status 'voided') never count."""
    now = now or time.time()
    latest = 0
    for s in d["submissions"].values():
        if str(s.get("user")) == str(uid) and s.get("status") == "denied" and not s.get("voided"):
            latest = max(latest, s.get("decided") or s.get("submitted") or 0)
    until = latest + DENY_LOCK_DAYS * 86400
    return until if latest and until > now else None


def lock_text(until):
    u = int(until)
    return f"🔒 Your last role application was denied, so you can't apply for **any** role until <t:{u}:D> (<t:{u}:R>). It's a {DENY_LOCK_DAYS}-day wait for every role."


def can_apply(d, fid, uid, member):
    lock = deny_lock(d, uid)
    if lock:
        return lock_text(lock)
    f = d["forms"].get(fid)
    if not f or not f["open"] or not f["questions"]:
        return "That application is closed right now."
    if f.get("required_role") and f["required_role"] not in (member.get("roles") or []):
        return f"You need the <@&{f['required_role']}> role to apply."
    if f.get("accept_role") and f["accept_role"] in (member.get("roles") or []):
        return "You already have the role this application gives."
    mine = [s for s in d["submissions"].values() if s["user"] == uid and s["form"] == fid and not s.get("voided")]
    if any(s["status"] == "pending" for s in mine):
        return "You already have an application waiting for review. Hang tight!"
    if mine:
        last = max(mine, key=lambda s: s["submitted"])
        cd = float(f.get("cooldown_hours") or 0) * 3600   # (denials are covered by the global 30-day lock above)
        if cd and time.time() - last["submitted"] < cd:
            return f"You can apply again <t:{int(last['submitted'] + cd)}:R>."
    return None


def start_apply(inter, reply, fid):
    uid, member, _u = clicker(inter)
    if str(inter.get("guild_id")) != MAIN:
        return reply(inter, eph("Applications are in Ghost Squad 👻."))
    d = load()
    why = can_apply(d, fid, uid, member)
    if why:
        return reply(inter, eph(why))
    reply(inter, _page_modal(fid, d["forms"][fid], 0), typ=9)
    _bg(lambda: mutate(lambda c: c["drafts"].__setitem__(f"{uid}:{fid}", {"started": time.time(), "answers": {}})))


def next_page(inter, reply, fid, page):
    d = load(); f = d["forms"].get(fid)
    if not f:
        return reply(inter, eph("That application doesn't exist anymore."))
    return reply(inter, _page_modal(fid, f, page), typ=9)


def answer_submit(inter, reply, fid, page):
    uid, member, u = clicker(inter)
    vals = modal_values(inter)
    d = load(); f = d["forms"].get(fid)
    if not f or not f["open"]:
        return reply(inter, eph("Sorry, that application was closed while you were filling it in."))
    key = f"{uid}:{fid}"
    def add(c):
        dr = c["drafts"].setdefault(key, {"started": time.time(), "answers": {}})
        dr["answers"].update(vals); return dr
    dr = mutate(add)
    pages = (len(f["questions"]) + PAGE - 1) // PAGE
    if page + 1 < pages:
        return reply(inter, eph(f"Page {page + 1} of {pages} saved. Press continue for the next questions.",
                                components=[row(btn(f"aplm:next:{fid}:{page + 1}", f"Continue ({page + 2}/{pages})", 1, "➡️"))]))
    reply(inter, {"flags": 64}, typ=5)
    why = can_apply(load(), fid, uid, member)
    if why:
        return reply(inter, eph(why))
    sid = submit(uid, u, member, fid, dr)
    st = (load()["submissions"].get(sid) or {}).get("status")
    if st == "accepted":
        msg = f"✅ Your **{f['name']}** application was accepted. Check your DMs!"
    elif st == "denied":
        _lk = deny_lock(load(), uid)
        msg = (f"Your **{f['name']}** application was not approved (#{sid}). Check your DMs for details. "
               + (f"You can apply for a role again on <t:{int(_lk)}:D> ({DENY_LOCK_DAYS} days)." if _lk else ""))
    else:
        msg = (f"✅ Your **{f['name']}** application was sent to the staff team (#{sid}). "
               "You'll get a DM with the result, so keep your DMs open for Ghost Squad 👻.")
    return reply(inter, eph(msg))


def submit(uid, u, member, fid, dr):
    d = load(); f = d["forms"][fid]
    answers = [{"q": q["text"], "a": (dr["answers"].get(f"q{i}") or "").strip()} for i, q in enumerate(f["questions"], 1)]
    def mk(c):
        sid = str(c["next_id"]); c["next_id"] += 1
        c["submissions"][sid] = {"id": sid, "form": fid, "form_name": f["name"], "user": uid, "username": u.get("username"),
                                 "display": uname(u), "avatar": u.get("avatar"), "joined": member.get("joined_at"),
                                 "answers": answers, "started": dr.get("started"), "submitted": time.time(),
                                 "status": "pending", "review_channel": None, "message_id": None}
        c["drafts"].pop(f"{uid}:{fid}", None)
        return sid
    sid = mutate(mk)
    verdict = None
    if f.get("auto_review"):
        try:
            verdict = auto_verdict(uid, member, form=f, answers=answers, fid=fid)
        except Exception as e:
            print("auto review failed", type(e).__name__, flush=True)
            verdict = {"action": "staff", "reasons": ["auto review hit an error"], "evidence": "n/a"}
        mutate(lambda c: c["submissions"][sid].update(auto=verdict))
    s = load()["submissions"][sid]
    ch = f.get("review_channel") or d["settings"].get("review_channel")
    if ch:
        try:
            msg = hq_post(ch, review_message(s))
            mutate(lambda c: c["submissions"][sid].update(review_channel=ch, message_id=msg["id"]))
        except Exception as e:
            print("applications review post failed", type(e).__name__, str(e)[:120], flush=True)
    watched = False
    try:
        import member_records as MR
        watched = MR.is_watched(uid)
    except Exception:
        pass
    if watched and ch:
        try:
            w = MR.watch_state(uid)
            hq_post(ch, {"embeds": [{"title": "👀 Watchlist alert: a watched member applied", "color": 0xE67E22,
                                     "description": f"<@{uid}> applied for **{f['name']}** (#{sid})." + (f"\n**Why watched:** {w['reason']}" if w.get("reason") else "")
                                     + "\nAuto review is skipped for watched members. Staff decide.", "footer": {"text": "Ghost HQ only"}}],
                         "allowed_mentions": {"parse": []}})
        except Exception as e:
            print("watch alert failed", type(e).__name__, flush=True)
    if verdict and verdict["action"] in ("accept", "deny"):
        status = "accepted" if verdict["action"] == "accept" else "denied"
        reason = "" if status == "accepted" else (verdict.get("reason_to_user") or AUTO_DENY_REASON)
        finalize(sid, status, "auto", reason, deny_kind=verdict.get("deny_kind"))
    else:
        _bg(log, load(), f"📨 New **{f['name']}** application from <@{uid}> (#{sid})"
            + (f" — 🤖 sent to staff: {'; '.join(verdict['reasons'])}" if verdict else ""))
    _bg(refresh_control)
    return sid


AUTO_DENY_REASON = "We're unable to approve this application right now. Thanks for your interest in Ghost Squad 👻."
NEW_MIN_AGE = 24 * 3600
SYNC_MAX_AGE = 30 * 60


def record_verdict(uid, member, now=None):
    """Moderation-record half of auto review (no answers)."""
    import member_records as MR
    now = now or time.time()
    try:
        data = MR.load(); summ = MR.summary(uid, data)
    except Exception:
        return {"action": "staff", "reasons": ["couldn't read the member record"], "evidence": "lookup failed", "watched": False}
    ev = MR.evidence_text(uid) if summ["events"] else "no entries on record"
    meta = data.get("meta") or {}
    def out(action, *reasons, watched=False):
        return {"action": action, "reasons": list(reasons), "evidence": ev, "watched": watched}
    if summ["watch"]["on"]:
        return out("staff", "on the watchlist" + (f" ({summ['watch']['reason']})" if summ["watch"].get("reason") else ""), watched=True)
    if summ["severe"]:
        c = summ["counts"]
        bits = [f"{n} {k}{'s' if n != 1 else ''}" for k, n in (("kick", c["kick"]), ("ban", c["ban"]), ("unban", c["unban"]), ("timeout", c["timeout"])) if n]
        return out("deny", "record has " + ", ".join(bits))
    if not meta.get("backfilled"):
        return out("staff", "member record has not been backfilled yet")
    sync = meta.get("last_audit_sync")
    if not sync or now - float(sync) > SYNC_MAX_AGE:
        return out("staff", "audit log sync is out of date, so the record may be incomplete")
    try:
        if now - MR.snow_ts(uid) < NEW_MIN_AGE:
            return out("staff", "account is under 24 hours old")
    except Exception:
        return out("staff", "couldn't read the account age")
    j = member.get("joined_at") if member else None
    if not j:
        return out("staff", "missing join date")
    if now - _iso(j) < NEW_MIN_AGE:
        return out("staff", "joined the server under 24 hours ago")
    if summ["warnings"]:
        c = summ["counts"]
        return out("staff", f"has warnings/strikes on record ({c['warning']} warnings, {c['strike']} strikes, {c['automod']} auto-mod)")
    return out("accept", "clean record: no kicks, bans, timeouts or warnings")


# Tests can set this to a stub (or False to skip AI). Production leaves it None (real AI if a key exists).
AI_HOOK = None


def auto_verdict(uid, member, form=None, answers=None, now=None, fid=None, ai_fn=None, activity=None):
    """Record + answer quality + role fit + optional AI. Accept only when the record is clean, every answer
    passes, the role fit passes, and (if AI is available) the AI says accept. Clear gibberish / off-topic / a
    bad record are denied. Everything else goes to staff."""
    rec = record_verdict(uid, member, now=now)
    if answers is None:
        return rec
    import apply_review as AR
    qs = (form or {}).get("questions") or [{"text": a.get("q"), "style": 2, "required": True} for a in answers]
    quality = AR.grade_answers(qs, answers)
    activity = activity if activity is not None else AR.activity_for(uid, member, now)
    fit = AR.grade_fit(form or {}, answers, activity, fid=fid or (form or {}).get("id"))
    hook = AI_HOOK if ai_fn is None else ai_fn
    ai = None
    if hook is not False:
        try:
            fn = hook or AR.ai_review
            ai = fn(form or {}, answers, rec.get("evidence") or "", activity)
        except Exception as e:
            ai = {"verdict": "review", "error": type(e).__name__, "reason": "AI reviewer error"}
    final = AR.decide(rec, quality, fit, ai)
    final["evidence"] = rec.get("evidence")
    final["quality"] = quality
    final["fit"] = fit
    final["ai"] = ai
    return final


def review_embed(s, d=None):
    status = s["status"]
    color = {"pending": AMBER, "accepted": GREEN, "denied": RED, "voided": 0x95A5A6}.get(status, COLOR)
    extra_auto = 0
    if s.get("auto"):
        extra_auto = 1100 + 900 * sum(1 for k in ("quality", "fit", "ai") if (s.get("auto") or {}).get(k))
    names = sum(len(f"{i}. {qa['q']}"[:256]) for i, qa in enumerate(s["answers"], 1))
    fields, budget = [], max(60, (5300 - names - 450 - extra_auto) // max(1, len(s["answers"])))  # whole embed must stay < 6000 chars
    trimmed = False
    for i, qa in enumerate(s["answers"], 1):
        a = qa["a"] or "*(skipped)*"
        lim = min(1000, budget)
        if len(a) > lim: a = a[:lim - 1] + "…"; trimmed = True
        fields.append({"name": f"{i}. {qa['q']}"[:256], "value": a, "inline": False})
    dur = int((s["submitted"] - s["started"])) if s.get("started") else None
    stats = (f"User: <@{s['user']}>\nUser ID: `{s['user']}`\nUsername: `{s.get('username')}`\n"
             + (f"Duration: `{dur // 60}m {dur % 60}s`\n" if dur is not None and dur >= 0 else "")
             + (f"Joined server: <t:{int(_iso(s['joined']))}:R>\n" if s.get("joined") else "")
             + f"Submitted: <t:{int(s['submitted'])}:R>")
    fields.append({"name": "Submission stats", "value": stats, "inline": False})
    a = s.get("auto")
    if a:
        decided = {"accept": "accept", "deny": "deny", "staff": "sent to staff"}.get(a.get("action"), a.get("action"))
        fields.append({"name": "🤖 Auto review", "value": (f"Decided: **{decided}**\n" + "; ".join(a.get("reasons") or []) + "\n" + (a.get("evidence") or ""))[:1000], "inline": False})
        try:
            import apply_review as AR
            for title, val in AR.format_for_card(a.get("quality"), a.get("fit"), a.get("ai")):
                fields.append({"name": title, "value": val, "inline": False})
        except Exception:
            pass
    if s.get("voided"):
        fields.append({"name": "⚠️ Voided test", "value": s.get("void_reason") or "Marked as a test — not a real approval.", "inline": False})
    if status != "pending" and status != "voided":
        who = "🤖 Auto review (Apply grok)" if s.get("reviewer") == "auto" else f"<@{s.get('reviewer')}>"
        fields.append({"name": f"{'✅ Accepted' if status == 'accepted' else '❌ Denied'} by", "value":
                       f"{who} <t:{int(s.get('decided') or time.time())}:R>"
                       + (f"\n**Reason:** {s['reason'][:900]}" if s.get("reason") else "")
                       + (f"\n⚠️ {s['note']}" if s.get("note") else ""), "inline": False})
    e = {"title": f"📝 {s.get('display')}'s '{s['form_name']}' application", "color": color, "fields": fields[:25],
         "footer": {"text": f"Submission #{s['id']} • {status.title()}" + (" • long answers trimmed, press 📄 Full answers" if trimmed else "")}}
    if s.get("avatar"):
        e["thumbnail"] = {"url": f"https://cdn.discordapp.com/avatars/{s['user']}/{s['avatar']}.png?size=128"}
    return e


def _iso(t):
    import datetime
    try:
        return datetime.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()
    except Exception:
        return time.time()


def review_message(s):
    sid = s["id"]
    if s["status"] == "pending":
        comps = [row(btn(f"aplm:acc:{sid}", "Accept", 3, "✅"), btn(f"aplm:deny:{sid}", "Deny", 4, "❌"),
                     btn(f"apl:hist:{sid}", "History", 2, "🗂️"), btn(f"apl:full:{sid}", "Full answers", 2, "📄"))]
    else:
        comps = [row(btn(f"apl:hist:{sid}", "History", 2, "🗂️"), btn(f"apl:full:{sid}", "Full answers", 2, "📄"))]
    return {"content": "", "embeds": [review_embed(s)], "components": comps, "allowed_mentions": {"parse": []}}


def open_decision_modal(inter, reply, kind, sid):
    d = load(); s = d["submissions"].get(sid)
    if not is_reviewer(inter, d):
        return reply(inter, eph("Only the Owner and staff reviewers can do that."))
    if not s or s["status"] != "pending":
        return reply(inter, eph("That submission was already reviewed."))
    rows = []
    import pwguard
    if d["settings"].get("review_needs_password") and not pwguard.is_owner_user(clicker(inter)[0], inter):
        rows.append(pw_input())
    rows.append(ti("reason", "Reason (optional, the applicant sees it)", 2, False, max_len=900))
    return reply(inter, modal(f"apls:{kind}:{sid}", ("✅ Accept " if kind == "acc" else "❌ Deny ") + (s.get("display") or "")[:30], *rows), typ=9)


def finalize(sid, status, reviewer, reason="", deny_kind=None):
    """Apply one decision (human or 'auto'): mark it, give the role on accept, DM the applicant, update the review card in
    place, record it in the permanent member record, and log it to HQ. Returns the submission or None if already decided."""
    d = load()
    def claim(c):
        s = c["submissions"].get(sid)
        if not s or s["status"] != "pending": return None
        s.update(status=status, reviewer=reviewer, decided=time.time(), reason=(reason or "").strip())
        if deny_kind: s["deny_kind"] = deny_kind
        return dict(s)
    s = mutate(claim)
    if not s:
        return None
    f = d["forms"].get(s["form"]) or {}
    notes = []
    if status == "accepted" and f.get("accept_role"):
        try:
            req("PUT", f"/guilds/{MAIN}/members/{s['user']}/roles/{f['accept_role']}", reason=f"Application #{sid} accepted")
        except Exception as e:
            notes.append("couldn't give the role (" + ("member left" if "404" in str(e) else "check the bot's role position") + ")")
    dm = f.get("accept_message" if status == "accepted" else "deny_message") or ""
    if status == "denied":
        if not dm or "cooldown" in dm.lower() or "30 days" in dm: dm = "Thanks for applying."
        _until = int(s["decided"] + DENY_LOCK_DAYS * 86400)
        dm += f"\n\n🔒 You can apply for a role again in {DENY_LOCK_DAYS} days, on <t:{_until}:D> (<t:{_until}:R>)."
    emb = {"title": f"{'✅' if status == 'accepted' else '❌'} Your {s['form_name']} application was {status}", "color": GREEN if status == "accepted" else RED,
           "description": dm + (f"\n\n**Reason:** {s['reason']}" if s.get("reason") else ""), "footer": {"text": "Ghost Squad 👻"}}
    try:
        ch = req("POST", "/users/@me/channels", {"recipient_id": s["user"]})
        req("POST", f"/channels/{ch['id']}/messages", {"embeds": [emb], "allowed_mentions": {"parse": []}})
    except Exception:
        notes.append("couldn't DM them (DMs closed)")
    if notes:
        mutate(lambda c: c["submissions"][sid].update(note="; ".join(notes)))
    s = load()["submissions"][sid]
    try:
        import member_records as MR
        MR.add(s["user"], "application", s.get("reason") or None, "Apply grok (auto review)" if reviewer == "auto" else reviewer,
               source="apply", form=s["form_name"], status=status, ts=time.time())
    except Exception as e:
        print("member record write failed", type(e).__name__, flush=True)
    if s.get("review_channel") and s.get("message_id"):
        try: hq_edit(s["review_channel"], s["message_id"], review_message(s))
        except Exception as e: print("review card update failed", type(e).__name__, flush=True)
    icon = "✅" if status == "accepted" else "❌"
    if reviewer == "auto":
        a = s.get("auto") or {}
        ev = f"**Evidence:** {'; '.join(a.get('reasons') or [])}\n{a.get('evidence') or ''}"
        text = f"🤖 {icon} **Auto review {status}** <@{s['user']}>'s **{s['form_name']}** application (#{sid}).\n{ev}" + (f"\n⚠️ {s['note']}" if s.get("note") else "")
        if s.get("review_channel"):
            try:
                hq_post(s["review_channel"], {"embeds": [{"title": f"🤖 Auto review {status}: {s['form_name']} (#{sid})", "color": GREEN if status == "accepted" else RED,
                                                         "description": text[:3900], "footer": {"text": "Ghost HQ only • Apply grok"}}],
                                              "allowed_mentions": {"parse": []}})
            except Exception as e: print("auto decision post failed", type(e).__name__, flush=True)
        _bg(log, d, text)
    else:
        _bg(log, d, f"{icon} <@{reviewer}> {status} <@{s['user']}>'s **{s['form_name']}** application (#{sid})" + (f" — {s['reason']}" if s.get("reason") else ""))
    _bg(refresh_control)
    return s


def decision_submit(inter, reply, kind, sid):
    uid, _m, u = clicker(inter)
    v = modal_values(inter)
    reply(inter, None, typ=6)
    d = load()
    if not is_reviewer(inter, d):
        return reply(inter, eph("Only the Owner and staff reviewers can do that."))
    if d["settings"].get("review_needs_password"):
        import pwguard
        if not pwguard.is_owner_user(uid, inter):
            ok, why = check_pw(uid, v.pop("pw", ""), inter)
            if not ok: return reply(inter, eph(why or "🔑 Wrong password."))
    status = "accepted" if kind == "acc" else "denied"
    s = finalize(sid, status, uid, v.get("reason", "").strip())
    if not s:
        return reply(inter, eph("That submission was already reviewed."))
    reply(inter, review_message(s), typ=7)


def history(inter, reply, sid):
    d = load()
    if not is_reviewer(inter, d):
        return reply(inter, eph("Only staff reviewers can see that."))
    s = d["submissions"].get(sid)
    if not s: return reply(inter, eph("Not found."))
    mine = sorted([x for x in d["submissions"].values() if x["user"] == s["user"]], key=lambda x: x["submitted"])
    legacy = [x for x in d.get("legacy_appy") or [] if x.get("user") == s["user"]]
    lines = [f"#{x['id']} **{x['form_name']}** — {x['status']} <t:{int(x['submitted'])}:d>" for x in mine]
    lines += [f"Appy (old) **{x['form']}** — {x['status']} <t:{int(x['submitted'])}:d>" for x in legacy]
    return reply(inter, eph(f"🗂️ <@{s['user']}>'s applications:\n" + "\n".join(lines)))


def full_answers(inter, reply, sid):
    d = load()
    if not is_reviewer(inter, d):
        return reply(inter, eph("Only staff reviewers can see that."))
    s = d["submissions"].get(sid)
    if not s: return reply(inter, eph("Not found."))
    embeds, cur, size = [], [], 0
    for i, qa in enumerate(s["answers"], 1):
        fl = {"name": f"{i}. {qa['q']}"[:256], "value": (qa["a"] or "*(skipped)*")[:1024]}
        if size + len(fl["name"]) + len(fl["value"]) > 5000:
            embeds.append(cur); cur, size = [], 0
        cur.append(fl); size += len(fl["name"]) + len(fl["value"])
    embeds.append(cur)
    for i, chunk in enumerate(embeds):
        reply(inter, {"flags": 64, "embeds": [{"title": f"📄 #{sid} full answers" + (f" ({i + 1}/{len(embeds)})" if len(embeds) > 1 else ""),
                                               "color": COLOR, "fields": chunk}], "allowed_mentions": {"parse": []}})


def pending_list(inter, reply):
    d = load()
    if not is_owner(clicker(inter)[0], inter) and not is_reviewer(inter, d):
        return reply(inter, eph("Only the Owner can use this panel."))
    p = sorted([s for s in d["submissions"].values() if s["status"] == "pending"], key=lambda s: (s["form_name"].lower(), s["submitted"]))
    if not p: return reply(inter, eph("📥 Nothing waiting for review."))
    lines = []
    for s in p[:30]:
        link = f"https://discord.com/channels/{HQ if s.get('review_channel') and s['review_channel'] != MAIN else MAIN}/{s['review_channel']}/{s['message_id']}" if s.get("message_id") else ""
        lines.append(f"**{s['form_name']}** — <@{s['user']}> <t:{int(s['submitted'])}:R>" + (f" [open]({link})" if link else ""))
    return reply(inter, eph("📥 Pending (A–Z by form):\n" + "\n".join(lines)))


# ───────────────────────── slash commands ─────────────────────────
APPLY_CMD = {"name": "apply", "type": 1, "description": "Apply for a role in Ghost Squad 👻", "dm_permission": False,
             "options": [{"type": 3, "name": "form", "description": "Which application", "required": False, "autocomplete": True}]}
CONTROL_CMD = {"name": "applications", "type": 1, "description": "Owner only: open the 📝 Applications controls",
               "dm_permission": False, "options": [
                   {"type": 3, "name": "action", "description": "What to do (default: open the controls)", "required": False,
                    "choices": [{"name": "open controls", "value": "open"}, {"name": "repost pinned control panel", "value": "repost"}]}]}
NAMES = {"apply", "applications"}


def register(app_id):
    """Upsert this bot's commands: /apply in Ghost Squad 👻, /applications in Ghost HQ. Safe to re-run."""
    out = []
    r = req("POST", f"/applications/{app_id}/guilds/{MAIN}/commands", APPLY_CMD, max_wait=10); out.append((MAIN, r["name"], r["id"]))
    r = req("POST", f"/applications/{app_id}/guilds/{HQ}/commands", {**CONTROL_CMD, "default_member_permissions": "0"}, max_wait=10)
    out.append((HQ, r["name"], r["id"]))
    return out


def handle_command(inter, reply, name):
    uid, member, _u = clicker(inter)
    data = inter.get("data") or {}
    opts = {o["name"]: o.get("value") for o in data.get("options") or []}
    if name == "apply":
        d = load()
        opens = [(fid, f) for fid, f in forms_abc(d) if f["open"] and f["questions"]]
        fid = opts.get("form")
        if not fid and len(opens) == 1: fid = opens[0][0]
        if not fid:
            if not opens: return reply(inter, eph("No applications are open right now."))
            return reply(inter, eph("Pick an application:", components=[row(*[btn(f"aplm:apply:{k}", f['name'][:80], 1, "📝") for k, f in opens[:5]])]))
        if fid not in d["forms"]:
            m = [k for k, f in opens if f["name"].lower() == str(fid).lower()]
            fid = m[0] if m else fid
        return start_apply(inter, reply, fid)
    if name == "applications":
        if str(inter.get("guild_id") or "") != HQ:  # HQ-ONLY: owner controls never run in Ghost Squad 👻
            return reply(inter, eph("🔒 That's an admin command, so it only works in Ghost HQ. Use it there."))
        if not is_owner(uid, inter):
            return reply(inter, eph("Only the Owner can use this command."))
        import pwguard
        if not pwguard.guard(inter, reply, name):
            return
        reply(inter, {"flags": 64}, typ=5)
        if opts.get("action") == "repost":
            mid = post_control()
            return reply(inter, eph(f"✅ Control panel reposted and pinned in <#{load()['settings']['control_channel']}>."))
        return reply(inter, {**control_message(load()), "flags": 64})


def autocomplete(inter, reply):
    d = load()
    q = ""
    for o in (inter.get("data") or {}).get("options") or []:
        if o.get("focused"): q = (o.get("value") or "").lower()
    ch = [{"name": f["name"][:100], "value": fid} for fid, f in forms_abc(d) if f["open"] and f["questions"] and q in f["name"].lower()][:25]
    return reply(inter, {"choices": ch}, typ=8)


# ───────────────────────── router ─────────────────────────
MODAL_OPENER_PREFIX = "aplm:"


def is_ours(inter):
    import pwguard
    if pwguard.is_modal(inter):
        return True
    t = inter.get("type"); data = inter.get("data") or {}
    if t in (2, 4): return data.get("name") in NAMES
    cid = data.get("custom_id") or ""
    return cid.startswith(("apl:", "aplm:", "apls:"))


def handle(inter, reply):
    import pwguard
    if pwguard.resume(inter, reply, handle):
        return
    t = inter.get("type"); data = inter.get("data") or {}
    if t == 4: return autocomplete(inter, reply)
    if t == 2: return handle_command(inter, reply, data.get("name"))
    cid = data.get("custom_id") or ""
    parts = cid.split(":")
    head, kind = parts[0], parts[1] if len(parts) > 1 else ""
    arg = parts[2] if len(parts) > 2 else None
    uid = clicker(inter)[0]
    if head == "aplm":
        if kind == "apply": return start_apply(inter, reply, arg)
        if kind == "next": return next_page(inter, reply, arg, int(parts[3]))
        if kind in ("acc", "deny"): return open_decision_modal(inter, reply, kind, arg)
        if kind == "preview":
            if not is_owner(uid, inter): return reply(inter, eph("Only the Owner can use this panel."))
            d = load(); f = d["forms"].get(arg)
            if not f or not f["questions"]: return reply(inter, eph("Add a question first."))
            return reply(inter, _page_modal(arg, f, 0, preview=True), typ=9)
        if not is_owner(uid, inter): return reply(inter, eph("Only the Owner can use this panel."))
        return open_control_modal(inter, reply, kind, arg)
    if head == "apls":
        if kind == "ans": return answer_submit(inter, reply, arg, int(parts[3]))
        if kind == "prev": return reply(inter, eph("👁️ That was a preview, so nothing was sent."))
        if kind in ("acc", "deny"): return decision_submit(inter, reply, kind, arg)
        return control_submit(inter, reply, kind, arg)
    if head == "apl":
        if kind == "hist": return history(inter, reply, arg)
        if kind == "full": return full_answers(inter, reply, arg)
        if not is_owner(uid, inter): return reply(inter, eph("Only the Owner can use this panel."))
        if kind == "pending": return pending_list(inter, reply)
        if kind == "refresh":
            d = load(); return reply(inter, control_message(d), typ=7)
        if kind == "pick":
            fid = (data.get("values") or [None])[0]; d = load()
            if fid not in d["forms"]: return reply(inter, eph("That form doesn't exist anymore."))
            reply(inter, {**form_message(d, fid), "flags": 64})
            _bg(refresh_control)  # resets the select on the pinned panel
            return
    return reply(inter, eph("Unknown button."))


# ───────────────────────── host (config-only switch) ─────────────────────────
def host_app():
    """The app id that should run applications: Apply grok when its token exists, else Grok."""
    h = load()["host"]
    if h.get("app_id") and os.environ.get(h.get("token_env") or "DISCORD_APPLY_BOT_TOKEN"):
        return str(h["app_id"])
    return GROK_APP


def use_host():
    """Point dapi at the configured host bot (for CLI scripts)."""
    import bot_env; bot_env.inherit_discord_tokens()
    h = load()["host"]
    dp = _dapi()
    if host_app() != GROK_APP:
        dp.APP = str(h["app_id"]); dp.TOKEN = os.environ[h.get("token_env") or "DISCORD_APPLY_BOT_TOKEN"]
    return dp.APP


# ───────────────────────── setup / seed / CLI ─────────────────────────
_done = {"main": False, "hq": False}


def bot_guilds():
    return {g["id"] for g in req("GET", "/users/@me/guilds")}


def ensure_setup():
    """Idempotent. Registers this bot's commands where it has joined and posts the pinned HQ control panel once."""
    gs = bot_guilds()
    app_id = _dapi().APP
    if MAIN in gs and not _done["main"]:
        r = req("POST", f"/applications/{app_id}/guilds/{MAIN}/commands", APPLY_CMD, max_wait=10)
        _done["main"] = True; print(time.strftime("%H:%M:%S"), "registered /apply in Ghost Squad", r["id"], flush=True)
    if HQ in gs:
        if not _done["hq"]:
            r = req("POST", f"/applications/{app_id}/guilds/{HQ}/commands", {**CONTROL_CMD, "default_member_permissions": "0"}, max_wait=10)
            _done["hq"] = True; print(time.strftime("%H:%M:%S"), "registered /applications in Ghost HQ", r["id"], flush=True)
        d = load()
        if d["settings"].get("control_channel") and not d["settings"].get("control_pin"):
            mid = post_control(); print(time.strftime("%H:%M:%S"), "posted + pinned control panel", mid, flush=True)


def legacy_from_archive():
    """Old Appy submissions from the archive file (read-only), as simple history rows."""
    try:
        with open(f"{D}/archive_applications_2026-12-04.json") as _f: a = json.load(_f)
    except Exception:
        return []
    out = []
    for c in a.get("channels", {}).values():
        status = {"pending": "pending", "accepted": "accepted", "denied": "denied"}.get(c.get("name"))
        if not status: continue
        for m in c.get("messages", []):
            for e in m.get("embeds") or []:
                t = e.get("title") or ""
                if "Application Submitted" not in t: continue
                form = t.split("'")[1] if t.count("'") >= 2 else "?"
                uid = None
                for f in e.get("fields") or []:
                    if "UserId:" in (f.get("value") or ""):
                        uid = f["value"].split("`")[1]
                if uid:
                    out.append({"user": uid, "form": form, "status": status, "submitted": _iso(m["timestamp"])})
    return out



# Roles members can apply for in #🎖️│role-applications (Helper + regular/community roles).
# Not included: 🤝 Recruiter (earned by inviting friends, not by applying), 👻 Ghost (given by Verify), 🛡️ Moderator / 👑 Admin / 👑 Owner, other staff or bot roles.
ROLE_APPLICATIONS = [
    {"id": "early-access", "name": "🎬 Early Access", "role": "1572636061778051082", "cooldown_hours": 72,
     "description": "See sneak peeks before everyone else.",
     "accept_message": "You now have 🎬 Early Access. Enjoy the sneak peeks!",
     "questions": [
         {"text": "Why do you want Early Access?", "style": 2, "required": True},
         {"text": "How active are you in Ghost Squad 👻?", "style": 2, "required": True},
         {"text": "Anything the Owner should know?", "style": 2, "required": False},
     ]},
    {"id": "gamer", "name": "🎮 Gamer", "role": "1572406492890406932", "cooldown_hours": 72,
     "description": "Join the Gamer chat and hang out with other players.",
     "accept_message": "You now have 🎮 Gamer. See you in gamer chat!",
     "questions": [
         {"text": "What games do you play?", "style": 2, "required": True},
         {"text": "Why do you want the Gamer role?", "style": 2, "required": True},
         {"text": "How often do you play with other people?", "style": 1, "required": True},
     ]},
    {"id": "helper", "name": "⭐ Helper", "role": "1572407907427815599", "cooldown_hours": 168,
     "description": "Help welcome new members and keep the server friendly.",
     "accept_message": "Welcome to the Helper team! The Owner or staff will reach out with next steps.",
     "questions": [
         {"text": "Why do you want to be a Helper in Ghost Squad 👻?", "style": 2, "required": True},
         {"text": "How would you help a new member who just joined?", "style": 2, "required": True},
         {"text": "How many hours a week can you be active?", "style": 1, "required": True},
         {"text": "Have you helped in a Discord server before? Tell us about it.", "style": 2, "required": False},
     ]},
    {"id": "stream-pings", "name": "🔴 Stream Pings", "role": "1572406494010286150", "cooldown_hours": 72,
     "description": "Get pinged when a stream goes live.",
     "accept_message": "You now have 🔴 Stream Pings. You'll be pinged when a stream goes live!",
     "questions": [
         {"text": "Why do you want stream pings?", "style": 2, "required": True},
         {"text": "How do you usually watch streams?", "style": 1, "required": True},
     ]},
    {"id": "youtube-fam", "name": "▶️ YouTube Fam", "role": "1572673992370683999", "cooldown_hours": 72,
     "description": "Hang out with the YouTube Fam and talk about new videos.",
     "accept_message": "You now have ▶️ YouTube Fam. Welcome to the fam!",
     "questions": [
         {"text": "Why do you want to join YouTube Fam?", "style": 2, "required": True},
         {"text": "What's your favorite kind of video or short from this channel?", "style": 2, "required": True},
         {"text": "How active would you be in the YouTube Fam channels?", "style": 1, "required": True},
     ]},
    {"id": "youtube-pings", "name": "🔔 YouTube Pings", "role": "1572397209700401267", "cooldown_hours": 72,
     "description": "Get pinged when a new video or short is posted.",
     "accept_message": "You now have 🔔 YouTube Pings. You'll be pinged when a new video drops!",
     "questions": [
         {"text": "Why do you want YouTube pings?", "style": 2, "required": True},
         {"text": "What kind of videos do you want to hear about?", "style": 1, "required": True},
     ]},
]

GHOST_ROLE = "1572406494962516070"

UNLOCK_NOTE = (
    "🎖️│role-applications is locked: hidden from @everyone, 👻 Ghost, and every other member role "
    "(including role-specific ones). Only the Owner, 👑 Admin, and the bots can see it. "
    "To unlock later, give View Channel the same way other public channels do: allow 👻 Ghost to view, "
    "keep @everyone and ⏳ Restricted denied view, and keep the channel read-only (deny Send Messages "
    "for @everyone and 👻 Ghost). Leave Apply grok and Grok with View, Send Messages, and Manage Messages. "
    "🧪 Admin View can also get view, like the other public channels. Do not open the forms until you're ready."
)


def ensure_role_forms(c=None):
    """Add one closed form per applyable member/community role if missing. Never opens a form."""
    def go(d):
        for spec in ROLE_APPLICATIONS:
            if spec["id"] in d["forms"]:
                f = d["forms"][spec["id"]]
                # Keep existing questions/settings; only fill the accept role if it was never set.
                if not f.get("accept_role"):
                    f["accept_role"] = spec["role"]
                if "auto_review" not in f:
                    f["auto_review"] = True   # role forms default ON; Staff Application stays OFF
                if not f.get("fit"):
                    f["fit"] = dict(__import__("apply_review").FIT_DEFAULTS.get(spec["id"]) or {})
                continue
            f = new_form(spec["name"])
            f.update(description=spec["description"], questions=list(spec["questions"]), auto_review=True,
                     fit=dict(__import__("apply_review").FIT_DEFAULTS.get(spec["id"]) or {}),
                     accept_role=spec["role"], required_role=GHOST_ROLE,
                     cooldown_hours=spec["cooldown_hours"], accept_message=spec["accept_message"],
                     deny_message="Thanks for applying. You can apply again in 30 days.", open=False)
            d["forms"][spec["id"]] = f
        return d
    if c is None:
        return mutate(go)
    return go(c)


def seed():
    ch = json.load(open("/data/tmp/apl_channels.json")) if os.path.exists("/data/tmp/apl_channels.json") else {}  # one-off seed input
    def go(c):
        ctrl = ch.get("📝│applications"); rev = ch.get("📥│applications-review")
        if ctrl and not c["settings"].get("control_channel"): c["settings"]["control_channel"] = ctrl
        if rev and not c["settings"].get("review_channel"): c["settings"]["review_channel"] = rev
        if not c["settings"].get("log_channel"): c["settings"]["log_channel"] = "1578559195521749162"  # HQ 📒│activity-log
        if "staff-application" not in c["forms"]:
            f = new_form("Staff Application")
            f["description"] = "Help keep Ghost Squad 👻 friendly and safe."
            f["cooldown_hours"] = 168
            f["questions"] = [
                {"text": "How old are you and what timezone are you in?", "style": 1, "required": True},
                {"text": "Why do you want to join the Ghost Squad 👻 staff team?", "style": 2, "required": True},
                {"text": "Have you moderated a Discord server before? Tell us about it.", "style": 2, "required": False},
                {"text": "Someone is spamming or cussing in chat. What do you do?", "style": 2, "required": True},
                {"text": "How many hours a week can you be active?", "style": 1, "required": True},
            ]
            c["forms"]["staff-application"] = f
        ensure_role_forms(c)
        if not c.get("legacy_appy"): c["legacy_appy"] = legacy_from_archive()
    mutate(go)
    return load()


if __name__ == "__main__":
    import sys
    if "--seed" in sys.argv:
        d = seed(); print("seeded forms:", [f["name"] for _, f in forms_abc(d)], "legacy rows:", len(d["legacy_appy"]))
    if "--register" in sys.argv:
        use_host(); print(register(_dapi().APP))
