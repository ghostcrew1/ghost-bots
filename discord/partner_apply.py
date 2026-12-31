"""🤝 Become a Partner: the 🤝 button opens the required-field application pop-up straight away (no code check, no thread).

  button partner:open  -> blacklisted people are refused right away; everyone else gets the 4-box pop-up (answered IMMEDIATELY)
  modal  partner:submit -> EVERY field is validated again here (the pop-up alone can't be trusted): server name, Discord server invite
                           (must resolve through GET /invites/<code> to a real server), numeric member count, ad text
  success               -> the FULL request is posted in Ghost HQ #🤝│partner-requests (Accept / Deny / Open their server; only the Owner can decide) No tokens/secrets are stored, logged or printed.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import re, time
from datetime import datetime, timezone

import dapi
import partners as P

MIN_AD = 10
_VLOCK = P._LOCK
api = lambda *a, **k: P.api(*a, **k)               # tests replace P.api

FIELDS = (("name", "Server name", 1, P.NAME_MAX, "Your server's name", 2),
          ("invite", "Discord server invite link", 1, P.LINK_MAX, "https://discord.gg/yourcode", 2),
          ("members", "Member count", 1, P.MEM_MAX, "A number, e.g. 150", 1),
          ("ad", "Your server ad text", 2, 1000, "The ad you want us to post in #partner-ads", MIN_AD))


def _eph(text, **kw):
    return P._eph(text, **kw)


def form_modal(draft=None):
    draft = draft or {}
    rows = []
    for cid, label, style, mx, ph, mn in FIELDS:
        c = {"type": 4, "custom_id": cid, "label": label, "style": style, "required": True, "min_length": mn, "max_length": mx, "placeholder": ph}
        if draft.get(cid):
            c["value"] = str(draft[cid])[:mx]
        rows.append({"type": 1, "components": [c]})
    return {"custom_id": P.SUBMIT_ID, "title": "Become a Ghost Squad Partner", "components": rows}


_INVITE_FULL = re.compile(r"^(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]{2,40})/?$", re.I)
_VANITY = re.compile(r"^[A-Za-z0-9-]{2,32}$")
_MEMBERS = re.compile(r"^~?\d{1,3}(?:,\d{3})+\+?$|^~?\d+(?:\.\d+)?[kK]?\+?$")


def parse_invite(s):
    """Strict: the WHOLE answer must be a discord.gg/<code> or discord.com/invite/<code> link, or a bare vanity code. Else None."""
    s = (s or "").strip().strip("<>").strip()
    m = _INVITE_FULL.match(s)
    if m:
        return m.group(1)
    if _VANITY.match(s) and not s.isdigit():
        return s
    return None


def validate_form(vals):
    """(clean dict, [problems]). Every field is required; whitespace-only counts as blank."""
    bad = []
    name = P._clean_line(vals.get("name"), P.NAME_MAX)
    link = (vals.get("invite") or "").strip()
    mem = (vals.get("members") or "").strip()
    ad = P._clean_block(vals.get("ad"), 1000)
    if not name: bad.append("**Server name** is empty.")
    if not link: bad.append("**Discord server invite link** is empty.")
    if not mem: bad.append("**Member count** is empty.")
    if not ad: bad.append("**Server ad text** is empty.")
    elif len(ad) < MIN_AD: bad.append(f"**Server ad text** needs at least {MIN_AD} characters.")
    claimed = None
    if mem:
        if _MEMBERS.match(mem.replace(" ", "")):
            claimed = P.parse_members(mem)
        if claimed is None:
            bad.append("**Member count** must be a number, like `150` or `2k`.")
    code = None
    if link:
        code = parse_invite(link)
        if not code:
            bad.append("**Invite link** must be a Discord server invite like `https://discord.gg/yourcode`. Other links aren't accepted.")
    return dict(name=name, link=link, members_raw=mem, ad=ad, code=code, claimed=claimed), bad


# ---------------------------------------------------------------- button -> pop-up
def open_form(inter, reply, uid):
    """partner:open. Blacklist first (refused right away), then the pop-up at once (a modal can never follow a defer)."""
    try:
        import partner_blacklist as pbl
        blk = pbl.blocked_reply(uid)
    except Exception as e:
        blk = None
        print(time.strftime("%H:%M:%S"), "partner blacklist check failed", type(e).__name__, flush=True)
    if blk:
        return reply(inter, _eph(blk))
    left = P._cooldown_left(uid)
    if left > 0:
        return reply(inter, _eph(f"⏳ Please wait {left}s before sending another request."))
    return reply(inter, form_modal((P.load().get("drafts") or {}).get(uid)), typ=9)


def submit_form(inter, reply, uid):
    reply(inter, {"flags": 64}, typ=5)
    P._bg(_process_form, inter, uid)


def _retry_row():
    return [{"type": 1, "components": [{"type": 2, "style": 1, "label": "Try again", "emoji": {"name": "🤝"}, "custom_id": P.OPEN_ID}]}]


def _process_form(inter, uid):
    def out(text, again=False):
        try:
            dapi.edit_original(inter, {"content": text, "allowed_mentions": {"parse": []}, "components": _retry_row() if again else []})
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "partner follow-up failed", type(e).__name__, flush=True)
    vals = P._modal_values(inter)
    clean, bad = validate_form(vals)
    with P._LOCK:
        st = P.load()
        st.setdefault("drafts", {})[uid] = {"name": clean["name"], "invite": clean["link"], "members": clean["members_raw"], "ad": clean["ad"]}
        P.save(st)
    if bad:
        return out("⚠️ Almost! Please fix:\n" + "\n".join("• " + b for b in bad) + "\nTap the button to try again (your answers are kept).", again=True)
    try:
        import partner_blacklist as pbl
        blk = pbl.blocked_reply(uid)
    except Exception as e:
        blk = None
        print(time.strftime("%H:%M:%S"), "partner blacklist check failed", type(e).__name__, flush=True)
    if blk:
        return out(blk)
    now = time.time()
    st = P.load()
    last = (st.get("cooldowns") or {}).get(uid)
    if last and now - float(last) < P.COOLDOWN_SECONDS:
        return out(f"⏳ Please wait {int(P.COOLDOWN_SECONDS - (now - float(last)) + 0.999)}s before sending another request.")
    pend = [r for r in (st.get("requests") or {}).values() if r.get("status") == "pending"]
    if any(r.get("user_id") == uid for r in pend):
        return out("You already have a request waiting for the Owner. Please wait for the reply (you'll get a DM).")
    if len(pend) >= P.MAX_PENDING:
        return out("There are a lot of requests waiting right now. Please try again later.")
    info, err = P.resolve_invite(clean["code"])
    if err == "unreachable":
        return out("⚠️ I couldn't check that invite right now. Please try again in a minute.", again=True)
    if info is None:
        return out("That invite doesn't lead to a Discord server (it's dead, expired or not a server invite). Please send a working server invite.", again=True)
    why = P.check_info(info)
    if why:
        return out(why, again=True)
    user = ((inter.get("member") or {}).get("user")) or inter.get("user") or {}
    test = bool((inter.get("_test")))
    with P._LOCK:
        st = P.load()
        st["counter"] = int(st.get("counter") or 0) + 1
        rid = P.rid_fmt(st["counter"])
        r = {"id": rid, "user_id": uid, "username": user.get("username") or uid, "claimed_name": clean["name"],
             "claimed_members": clean["claimed"], "description": clean["ad"], "code": info["code"], "guild_id": info["id"],
             "resolved_name": info["name"], "members": info["members"], "online": info["online"], "badges": info["badges"],
             "permanent": info["permanent"], "nsfw": info["nsfw"], "icon_url": P.icon_url(info),
             "created_at": datetime.fromtimestamp(now, timezone.utc).isoformat(), "status": "pending", "hq_message_id": None,
             "test": test}
        st["requests"][rid] = r
        st["cooldowns"][uid] = now
        P.save(st)
    try:
        msg = P.post_to_hq(P.request_payload(r))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner HQ post failed", type(e).__name__, flush=True)
        with P._LOCK:
            st = P.load(); st["requests"].pop(rid, None)
            if int(st.get("counter") or 0) == int(rid): st["counter"] = int(rid) - 1
            st["cooldowns"].pop(uid, None); P.save(st)
        return out("⚠️ Sorry, your request couldn't be delivered right now. Please try again in a minute.", again=True)
    with P._LOCK:
        st = P.load()
        if rid in st["requests"]:
            st["requests"][rid]["hq_message_id"] = str(msg.get("id"))
        (st.get("drafts") or {}).pop(uid, None)
        P.save(st)
    out(f"✅ Thanks! Your request for **{P._defang(info['name'])}** went to the Owner. He'll review it himself and you'll get a **DM** with the answer, "
        "so keep your DMs open. 🤝")
