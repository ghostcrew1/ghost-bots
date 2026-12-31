"""🤝 Server partnerships.

Squad side : #📋│become-a-partner (read-only; members just read it and tap the button) keeps the pinned "Become a Ghost Squad Partner" embed + 🤝 Become a Partner button.
             Approved / manual partner ads are posted in #📢│partner-ads (read-only, right under #partners). Never delete or move that channel.
HQ side    : #🤝│partner-requests (Owner + Admins only) with our copy-paste ad pinned and one card per request (Accept / Deny work for the Owner only).

Flow (interactions.py routes every component / modal here; the application pop-up lives in partner_apply.py):
  type 3  partner:open               -> blacklisted people refused; otherwise the required-field pop-up (type 9 modal, answered IMMEDIATELY)
  type 5  partner:submit             -> every field validated; invite resolved through the Discord API (must resolve to a server, must be
                                        permanent, not NSFW / one of ours / already partnered, member count >= MIN_MEMBERS) ->
                                        the FULL request is posted in Ghost HQ #🤝│partner-requests with ✅ Accept / ❌ Deny (Owner only) + their invite link
  type 3  partner:approve:<id>       -> (Owner's DM) card turns green; partner-ad embed posted in Squad #📢│partner-ads; requester DM'd OUR ad
  type 3  partner:deny:<id>          -> (Owner's DM) card turns red; requester DM'd a polite no
Requests and their outcome logs go to Ghost HQ #🤝│partner-requests (never to a DM); only the Owner can Accept or Deny.
Only the requester's own DM is contacted, and only after the Owner decides.
State: partners.json (override STATE_FILE for tests). No tokens/secrets are stored, logged or printed.
Staff-facing text calls Mark "the Owner". HQ /partner-ad posts a manual ad to #📢│partner-ads.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, re, sys, threading, time
from datetime import datetime, timezone

import dapi
from dapi import G

D = "/data/discord"
STATE_FILE = f"{D}/partners.json"
AD_FILE = f"{D}/partner_ad.txt"
HQ = dapi.ADMIN_GUILD                      # Ghost HQ
SQUAD_INVITE = "https://discord.gg/rVfzrECPM7"
MIN_MEMBERS = 10                           # minimum members a partner server must have (resolved from the invite)
COOLDOWN_SECONDS = 120
MAX_PENDING = 25

# Squad style is ▬▬ NAME ▬▬ (not a copy of another server's --PARTNERSHIP-- / ═ bars).
CAT_NAME = "▬▬ PARTNERS ▬▬"
CAT_NAMES = (CAT_NAME, "PARTNERS", "🤝 ═ PARTNERS ═", "🤝 PARTNERS")
PUBLIC_ID = "1578960682433650718"          # original #🤝│partners, kept forever; renamed become-a-partner
PUBLIC_NAME = "📋│become-a-partner"
PUBLIC_NAMES = (PUBLIC_NAME, "📋become-a-partner", "become-a-partner",
                "🤝│partners", "🤝partners", "partners")  # old names still resolve
ADS_NAME = "📢│partner-ads"
ADS_NAMES = (ADS_NAME, "📢partner-ads", "partner-ads")
ADS_ID = "1578966801105031319"             # created by the Owner; moved into PARTNERS, never deleted
OUR_AD_NAME = "👻│our-ad"
OUR_AD_NAMES = (OUR_AD_NAME, "👻our-ad", "our-ad")
SISTER_NAME = "🤝│allied-servers"
SISTER_NAMES = (SISTER_NAME, "💞│sister-servers", "😏│brother-servers", "💞sister-servers", "sister-servers")
HQ_NAME = "🤝│partner-requests"
HQ_NAMES = (HQ_NAME, "🤝partner-requests", "partner-requests")
INFO_CAT = "1465048492652363952"           # ▬▬ INFO ▬▬ (Squad) — PARTNERS sits just below this
SQUAD_OWNER_ROLE = "1577842508099100813"   # 👑 Owner in Ghost Squad (sister-servers posting)
STAFF_CAT = "1577838389682765996"          # ▬▬ STAFF ▬▬ (HQ)
GHOST_ROLE = "1572406494962516070"         # 👻 Ghost
RESTRICTED_ROLE = "1577911812685299922"    # ⏳ Restricted
VIEW_ROLE = "1572705372140212324"          # 🧪 Admin View
GROK_ROLE = "1572387840774381639"
PUBLIC_TOPIC = "Want to partner with Ghost Squad? Read the requirements and tap Become a Partner. Approved partners are featured in #📢│partner-ads."
ADS_TOPIC = "Ads from our partner servers 🤝"
OUR_AD_TOPIC = "Copy-paste our Ghost Squad ad into your partner channel."
SISTER_TOPIC = "Our closest partner communities. The Owner posts here."
HQ_TOPIC = "Partnership requests for Ghost Squad 👻. Only the Owner can Accept or Deny. Our copy-paste ad is pinned."

OPEN_ID = "partner:open"
SUBMIT_ID = "partner:submit"
AD_SUBMIT_ID = "partner:adsubmit"          # /partner-ad modal
APPROVE_PREFIX = "partner:approve:"
DENY_PREFIX = "partner:deny:"
DENYREASON_PREFIX = "partner:denyreason:"
REQ_TITLE = "🤝 Become a Ghost Squad Partner"
OLD_REQ_TITLES = ("🤝 Partner Requirements",)
AD_MARKER = "Ghost Squad ad (copy & paste)"
AD_TEXT_MAX = 2000

CMD = {"name": "partner-ad", "type": 1, "dm_permission": False, "default_member_permissions": "0",
       "description": "Owner and admins: post a partner ad in #📢│partner-ads (for a partnership arranged by DM or ticket)"}

COLOR_INFO, COLOR_OPEN, COLOR_OK, COLOR_NO = 0x1ABC9C, 0xF5B301, 0x2ECC71, 0xE5484D
NAME_MAX, LINK_MAX, MEM_MAX, DESC_MAX = 100, 200, 12, 500

ADD_REACTIONS, VIEW, SEND, MANAGE_MESSAGES = 1 << 6, 1 << 10, 1 << 11, 1 << 13
EMBED, ATTACH, HISTORY = 1 << 14, 1 << 15, 1 << 16
CREATE_PUBLIC_THREADS, CREATE_PRIVATE_THREADS, SEND_IN_THREADS = 1 << 35, 1 << 36, 1 << 38
MEMBER_DENY = SEND | ADD_REACTIONS | ATTACH | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS | SEND_IN_THREADS
BOT_ALLOW = VIEW | SEND | EMBED | ATTACH | HISTORY | MANAGE_MESSAGES

api = dapi.req                             # tests replace this; request bodies/headers are never logged
SYNC = False                               # tests set True so background work runs inline
_LOCK = threading.RLock()


# ---------------------------------------------------------------- state
def _default():
    return {"counter": 0, "public_channel_id": None, "ads_channel_id": None, "category_id": None, "our_ad_channel_id": None, "sister_channel_id": None,
            "panel_message_id": None, "hq_channel_id": None,
            "ad_message_id": None, "our_ad_message_id": None, "sister_message_id": None,
            "requests": {}, "partners": {}, "cooldowns": {}}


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


def get_request(rid):
    return (load().get("requests") or {}).get(str(rid))


def rid_fmt(n):
    return f"{int(n):03d}"


# ---------------------------------------------------------------- text helpers
def _clean_line(s, limit):
    return " ".join(str(s or "").replace("\r", " ").split())[:limit]


def _clean_block(s, limit):
    s = "".join(ch for ch in str(s or "").replace("\r\n", "\n").replace("\r", "\n") if ch == "\n" or ch >= " ")
    return s.strip()[:limit]


def _trim(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _defang(s):
    """No pings from user text (we also send allowed_mentions: none)."""
    return str(s or "").replace("@", "@\u200b")


_URL = re.compile(r"(?:https?://|www\.|discord\.gg/|discord(?:app)?\.com/invite/)\S+", re.I)


def _strip_links(s):
    return _URL.sub("[link removed]", str(s or ""))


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


def read_ad():
    try:
        with open(AD_FILE, encoding="utf-8") as f:
            t = f.read().strip()
        if t:
            return t
    except Exception:
        pass
    return f"👻 **Ghost Squad** — a chill gaming & YouTube community!\n🔗 Join us: {SQUAD_INVITE}"


def parse_members(s):
    """'1,200' -> 1200, '2k' -> 2000, '1.5k' -> 1500, 'about 80' -> 80. None when there is no number."""
    t = str(s or "").lower().replace(",", "").replace(" ", "")
    m = re.search(r"(\d+(?:\.\d+)?)(k?)", t)
    if not m:
        return None
    n = float(m.group(1)) * (1000 if m.group(2) else 1)
    return int(n) if 0 < n < 100_000_000 else None


_INVITE = re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]{2,40})(?![A-Za-z0-9-])", re.I)


def parse_invite_code(s):
    m = _INVITE.search(str(s or ""))
    return m.group(1) if m else None


# ---------------------------------------------------------------- invite resolution (Discord API)
def resolve_invite(code):
    """Returns (info, error). info = dict(code, id, name, icon, members, online, permanent, nsfw, badges) when it resolves."""
    try:
        data = api("GET", f"/invites/{code}?with_counts=true&with_expiration=true")
    except Exception as e:
        c = getattr(e, "code", None)
        if c in (404, 10006) or "HTTP 404" in str(e) or "Unknown Invite" in str(e):
            return None, "unknown"
        return None, "unreachable"
    g = (data or {}).get("guild")
    if not isinstance(g, dict) or not g.get("id"):
        return None, "unknown"
    feats = set(g.get("features") or [])
    badges = [b for b, f in (("Verified", "VERIFIED"), ("Partnered", "PARTNERED"), ("Community", "COMMUNITY")) if f in feats]
    return {"code": data.get("code") or code, "id": str(g["id"]), "name": g.get("name") or "?", "icon": g.get("icon"),
            "members": data.get("approximate_member_count"), "online": data.get("approximate_presence_count"),
            "permanent": not data.get("expires_at"), "nsfw": bool(g.get("nsfw")) or int(g.get("nsfw_level") or 0) == 3,
            "badges": badges}, None


def icon_url(info):
    if info.get("icon"):
        return f"https://cdn.discordapp.com/icons/{info['id']}/{info['icon']}.png?size=128"
    return None


def check_info(info, st=None, *, skip_duplicate=False):
    """Hard blockers -> a friendly reason, or None when the invite is OK.
    skip_duplicate: /partner-ad may post (or refresh) an ad for a server that's already listed."""
    st = st or load()
    if info["id"] in (str(G), str(HQ)):
        return "That invite can't be used for a partnership request."
    if not info["permanent"]:
        return "That invite expires. Please make a **permanent** invite (Expire After: Never, no max uses) and try again."
    if info["nsfw"]:
        return "Sorry, we only partner with SFW servers."
    if info["members"] is not None and int(info["members"]) < MIN_MEMBERS:
        return f"Sorry, partner servers need at least **{MIN_MEMBERS} members** and that server has {int(info['members'])}. Come back when you've grown! 💪"
    if not skip_duplicate:
        if info["id"] in (st.get("partners") or {}):
            return "That server is already one of our partners. 🤝"
        for r in (st.get("requests") or {}).values():
            if r.get("status") == "pending" and r.get("guild_id") == info["id"]:
                return "There's already a pending request for that server. Please wait for a reply."
    return None


# ---------------------------------------------------------------- payload builders
def requirements_embed():
    ads, ours = ads_channel_id(), (load().get("our_ad_channel_id") or "")
    our = f"<#{ours}>" if ours else "#👻│our-ad"
    return {
        "title": REQ_TITLE,
        "description": ("Ghost Squad 👻 is the community for the Owner's YouTube channel **Youtube_ghost8**: Fortnite, Minecraft, GTA 6 and more. "
                        "Got a friendly server that fits the vibe? Let's team up! 🎮"),
        "color": COLOR_INFO,
        "fields": [
            {"name": "📜 The rules", "inline": False, "value": (
                f"1. **Active servers only.** Real, living communities with at least {MIN_MEMBERS} members. No abandoned, archived, botted or scam servers.\n"
                "2. **Discord rules apply.** Your server follows Discord's [Terms of Service](https://discord.com/terms) and [Guidelines](https://discord.com/guidelines).\n"
                f"3. **Keep our ad up.** Post the Ghost Squad ad (copy it from {our}) and leave it up for as long as we're partners.\n"
                "4. **No NSFW.** Nothing explicit or extreme: no NSFW channels, content or themes.\n"
                "5. **Real Discord invite.** Give us a permanent Discord server invite. Anything else, or a dead invite, is turned away.")},
            {"name": "📢 Where your ad goes", "inline": False, "value": (
                f"Once the Owner accepts, your server ad is posted in <#{ads}> and you get the **Partners** role in Ghost Squad.")},
            {"name": "🚫 Take our ad down and you're blacklisted", "inline": False, "value": (
                "Delete the Ghost Squad ad and you lose the Partners role, your ad comes down and future requests are refused.")},
            {"name": "🚀 How to apply", "inline": False, "value": (
                "1️⃣ Tap **Become a Partner** below.\n"
                "2️⃣ Fill in the form: server name, Discord invite link, member count and your ad text. **Every box is required.**\n"
                "3️⃣ The Owner reviews your request himself and you get a **DM** with the answer. Keep your DMs open!")},
        ],
        "footer": {"text": "Requirements may change • Ghost Squad 👻 • Partnerships"},
    }


def requirements_components():
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "Become a Partner", "emoji": {"name": "🤝"}, "custom_id": OPEN_ID}]}]


def requirements_payload():
    return {"embeds": [requirements_embed()], "components": requirements_components(), "allowed_mentions": {"parse": []}}


def open_modal():
    def row(cid, label, style, mx, ph, mn=1):
        return {"type": 1, "components": [{"type": 4, "custom_id": cid, "label": label, "style": style, "required": True,
                                            "min_length": mn, "max_length": mx, "placeholder": ph}]}
    return {"custom_id": SUBMIT_ID, "title": "Request Partnership", "components": [
        row("name", "Server name", 1, NAME_MAX, "Your server's name"),
        row("invite", "Permanent invite link", 1, LINK_MAX, "https://discord.gg/yourcode (never expires)", 4),
        row("members", "Member count", 1, MEM_MAX, "e.g. 150"),
        row("desc", "Short description", 2, DESC_MAX, "What is your server about? (gaming / creator focus, vibe…)", 10),
    ]}


def _checks_text(r):
    mn = r.get("members")
    lines = [f"{'✅' if r.get('permanent') else '❌'} Permanent invite",
             f"{'✅' if (mn is not None and int(mn) >= MIN_MEMBERS) else '⚠️'} Members ≥ {MIN_MEMBERS}",
             f"{'✅' if not r.get('nsfw') else '❌'} Not flagged NSFW by Discord"]
    cm = r.get("claimed_members")
    if cm and mn and abs(int(cm) - int(mn)) > 0.3 * max(int(mn), 1):
        lines.append(f"⚠️ They claimed {cm} members, Discord says ~{mn}")
    return "\n".join(lines)


def request_embed(r):
    """The card the Owner gets by Grok DM. Everything he needs to check for scams: applicant, every answer, the clickable invite
    and what Discord itself says about that server."""
    status = r.get("status")
    if status == "approved":
        st_txt = "🟢 Accepted" + (f" • <t:{int(r['decided_at'])}:R>" if r.get("decided_at") else "")
        color = COLOR_OK
    elif status == "denied":
        st_txt = "🔴 Denied" + (f" • <t:{int(r['decided_at'])}:R>" if r.get("decided_at") else "")
        color = COLOR_NO
    else:
        st_txt, color = "🟡 Waiting for you", COLOR_OPEN
    mem = r.get("members")
    srv = f"**{_defang(r.get('resolved_name'))}**\n👥 ~{mem if mem is not None else '?'} members" + (f" • 🟢 ~{r['online']} online" if r.get("online") else "")
    srv += f"\n🆔 `{r.get('guild_id')}`"
    if r.get("badges"):
        srv += "\n🏅 " + ", ".join(r["badges"])
    link = f"https://discord.gg/{r.get('code')}"
    tag = "🧪 TEST • " if r.get("test") else ""
    emb = {"title": _trim(f"{tag}🤝 Partnership Request #{r['id']} — {_defang(r.get('resolved_name'))}", 256), "color": color,
           "fields": [
               {"name": "Applicant", "value": f"<@{r['user_id']}>\n`{_defang(r.get('username'))}` • ID `{r['user_id']}`", "inline": True},
               {"name": "Status", "value": st_txt, "inline": True},
               {"name": "Server (resolved by Discord from the invite)", "value": _trim(srv, 1024), "inline": False},
               {"name": "They typed", "value": _trim(f"Server name: {_defang(r.get('claimed_name'))}\nMember count: {r.get('claimed_members') or '?'}", 1024), "inline": False},
               {"name": "Invite link (check the server before you accept)", "value": f"[{link}]({link})", "inline": False},
               {"name": "Server ad text", "value": _trim(_defang(r.get("description")), 1024) or "—", "inline": False},
               {"name": "Checks", "value": _checks_text(r), "inline": False}],
           "footer": {"text": "Ghost HQ • only the Owner can Accept or Deny" + (" • TEST: Accept/Deny do nothing live" if r.get("test") else "")},
           "timestamp": r.get("created_at")}
    if r.get("icon_url"):
        emb["thumbnail"] = {"url": r["icon_url"]}
    return emb


def request_components(r):
    done = r.get("status") in ("approved", "denied")
    return [{"type": 1, "components": [
        {"type": 2, "style": 3, "label": "Accept", "emoji": {"name": "✅"}, "custom_id": f"{APPROVE_PREFIX}{r['id']}", "disabled": done},
        {"type": 2, "style": 4, "label": "Deny", "emoji": {"name": "❌"}, "custom_id": f"{DENY_PREFIX}{r['id']}", "disabled": done},
        {"type": 2, "style": 5, "label": "Open their server", "emoji": {"name": "🔗"}, "url": f"https://discord.gg/{r.get('code')}"}]}]


def request_payload(r):
    return {"embeds": [request_embed(r)], "components": request_components(r), "allowed_mentions": {"parse": []}}


def partner_ad_payload(r):
    """The nice partner-ad embed that goes in Squad #📢│partner-ads.

    Community-submitted descriptions have links stripped. Manual /partner-ad text
    (r['ad_text']) is posted as written, minus pings.
    """
    name = _defang(r.get("resolved_name"))
    raw = r.get("ad_text")
    desc = _defang(raw if raw is not None else _strip_links(r.get("description")))
    emb = {"title": _trim(f"🤝 {name}", 256), "description": _trim(desc, 1500), "color": COLOR_INFO,
           "fields": [{"name": "👥 Members", "value": f"~{r['members']}" if r.get("members") is not None else "—", "inline": True},
                      {"name": "🔗 Join", "value": f"https://discord.gg/{r['code']}", "inline": True}],
           "footer": {"text": "Ghost Squad 👻 • Official partner"}, "timestamp": datetime.now(timezone.utc).isoformat()}
    if r.get("icon_url"):
        emb["thumbnail"] = {"url": r["icon_url"]}
    return {"embeds": [emb], "components": [{"type": 1, "components": [
        {"type": 2, "style": 5, "label": _trim(f"Join {name}", 80), "emoji": {"name": "🤝"}, "url": f"https://discord.gg/{r['code']}"}]}],
        "allowed_mentions": {"parse": []}}


def dm_approved_embed(r):
    return {"title": "🤝 Partnership approved!", "color": COLOR_OK,
            "description": (f"Great news: **{_defang(r.get('resolved_name'))}** is now an official Ghost Squad 👻 partner and is featured in our "
                            "partners channel! 🎉\n\nPlease post our ad in your server's partner channel (copy & paste):"),
            "fields": [{"name": "Ghost Squad ad", "value": "```\n" + _trim(read_ad().replace("```", "'''"), 950) + "\n```", "inline": False}],
            "footer": {"text": "Ghost Squad 👻 • the Owner • Thanks for partnering with us!"}}


def dm_denied_embed(r):
    return {"title": "🤝 About your partnership request", "color": COLOR_NO,
            "description": (f"Thanks so much for asking to partner with Ghost Squad 👻 on behalf of **{_defang(r.get('resolved_name'))}**. "
                            "We can't partner right now, but it's nothing personal! You're welcome to ask again later. "
                            "Good luck with your server! 💜"),
            "footer": {"text": "Ghost Squad 👻 • the Owner"}}


def dm_user(user_id, embed):
    """DM an embed to the requester only. Returns True on success, False when DMs are closed."""
    try:
        ch = api("POST", "/users/@me/channels", {"recipient_id": str(user_id)})
        api("POST", f"/channels/{ch['id']}/messages", {"embeds": [embed], "allowed_mentions": {"parse": []}})
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner DM failed", type(e).__name__, flush=True)
        return False


# ---------------------------------------------------------------- permission gates
def approver_ok(inter, uid):
    """Only the Owner (Mark) can Accept or Deny, from his Grok DM. No staff, no admins, no other bots."""
    return str(uid) == str(dapi.OWNER)


# ---------------------------------------------------------------- handlers
def handle_component(inter, reply, uid=None):
    """Route partner buttons / modal submits. Returns True when the interaction was ours."""
    t = inter.get("type")
    cid = (inter.get("data") or {}).get("custom_id") or ""
    if t not in (3, 5) or not (cid in (OPEN_ID, SUBMIT_ID, AD_SUBMIT_ID) or cid.startswith((APPROVE_PREFIX, DENY_PREFIX, DENYREASON_PREFIX))):
        return False
    if uid is None:
        uid, _ = dapi.clicker(inter)
    uid = str(uid)
    import partner_apply as A
    if cid == OPEN_ID and t == 3:
        A.open_form(inter, reply, uid)
    elif cid == SUBMIT_ID and t == 5:
        A.submit_form(inter, reply, uid)
    elif cid == AD_SUBMIT_ID and t == 5:
        if not _staff_ok(inter, uid):
            reply(inter, _eph("Only the Owner or an Admin can do that."))
            return True
        _submit_manual(inter, reply, uid)
    elif cid.startswith((APPROVE_PREFIX, DENY_PREFIX, DENYREASON_PREFIX)) and t in (3, 5):
        if not approver_ok(inter, uid):
            reply(inter, _eph("Only the Owner can do that."))
            return True
        rid = cid.split(":", 2)[2]
        if cid.startswith(APPROVE_PREFIX):
            _decide(inter, reply, uid, rid, approve=True)
        elif cid.startswith(DENY_PREFIX):
            rec = get_request(rid)
            if rec is None or rec.get("status") != "pending":
                reply(inter, _eph(f"Request #{rid} was already {rec.get('status')}." if rec else "Couldn't find that request."))
            else:
                reply(inter, deny_modal(rid), typ=9)      # optional reason, answered IMMEDIATELY
        else:
            reply(inter, {"flags": 64}, typ=5)
            _bg(_deny_with_reason, inter, uid, rid, _modal_values(inter).get("reason"))
    return True


def _cooldown_left(uid):
    last = (load().get("cooldowns") or {}).get(str(uid))
    if not last:
        return 0
    return max(0, int(COOLDOWN_SECONDS - (time.time() - float(last)) + 0.999))


def _bg(fn, *a):
    if SYNC:
        return fn(*a)
    threading.Thread(target=fn, args=a, daemon=True).start()


def _finish(inter, text):
    try:
        dapi.edit_original(inter, {"content": text, "allowed_mentions": {"parse": []}})
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner follow-up failed", type(e).__name__, flush=True)


def _finish_fn(inter):
    return lambda text: _finish(inter, text)


# ---------------------------------------------------------------- Ghost HQ #🤝│partner-requests (every partnership message goes here)
def post_to_hq(payload):
    """Post to Ghost HQ #🤝│partner-requests (the Owner decides there; Accept/Deny only work for him). Returns the message dict."""
    hq = hq_channel_id()
    if not hq:
        raise RuntimeError("no HQ partner-requests channel")
    return api("POST", f"/channels/{hq}/messages", payload)


dm_owner = post_to_hq      # old name kept for callers/tests: it no longer DMs anyone


def _decide(inter, reply, uid, rid, approve):
    with _LOCK:
        st = load()
        rec = st["requests"].get(rid)
        if rec is None:
            return reply(inter, _eph("Couldn't find that request."))
        if rec.get("status") != "pending":
            return reply(inter, _eph(f"Request #{rid} was already {rec.get('status')}."))
        rec.update(status="approved" if approve else "denied", decided_by=uid, decided_at=int(time.time()))
        save(st)
        r = dict(rec)
    if not approve and not r.get("test"):       # (the Deny button now opens the reason pop-up; this path is a safety net)
        record_denial(r, None)
    reply(inter, request_payload(r), typ=7)     # update the clicked DM card in place
    if r.get("test"):                            # TEST requests never post an ad, give a role or DM the applicant
        _log(r, f"🧪 TEST request #{r['id']} {'accepted' if approve else 'denied'}. Nothing was posted, no role was given and nobody was contacted.")
        return
    _bg(_after_approve if approve else _after_deny, r)


def deny_modal(rid):
    return {"custom_id": f"{DENYREASON_PREFIX}{rid}", "title": f"Deny request #{rid}", "components": [{"type": 1, "components": [
        {"type": 4, "custom_id": "reason", "label": "Reason (optional, saved to their record)", "style": 2, "required": False,
         "max_length": 300, "placeholder": "Leave empty to deny without a reason"}]}]}


def record_denial(r, reason):
    """Put the declined partnership into the applicant's member record (shows on HQ /record). True when saved."""
    try:
        import member_records as M
        txt = (f"🤝 Partnership DECLINED by the Owner. Server: {r.get('resolved_name') or r.get('claimed_name') or '?'} "
               f"(discord.gg/{r.get('code')}, ~{r.get('members') if r.get('members') is not None else '?'} members). "
               f"Reason: {reason or 'none given'}")
        M.add(r["user_id"], "note", reason=txt[:500], by=dapi.OWNER, guild=G, source="partner-declined", name=r.get("username"))
        return True
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner decline record failed", type(e).__name__, flush=True)
        return False


def _deny_with_reason(inter, uid, rid, reason):
    """Deny pop-up submitted: mark denied, refresh the DM card, log to the member record, DM the applicant a polite no."""
    reason = _clean_block(reason, 300)
    with _LOCK:
        st = load()
        rec = st["requests"].get(rid)
        if rec is None:
            return _finish(inter, "Couldn't find that request.")
        if rec.get("status") != "pending":
            return _finish(inter, f"Request #{rid} was already {rec.get('status')}.")
        rec.update(status="denied", decided_by=uid, decided_at=int(time.time()), deny_reason=reason or None)
        save(st)
        r = dict(rec)
    try:
        if r.get("hq_message_id") and hq_channel_id():
            api("PATCH", f"/channels/{hq_channel_id()}/messages/{r['hq_message_id']}", request_payload(r))
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner card refresh failed", type(e).__name__, flush=True)
    if r.get("test"):
        saved = False
        _log(r, f"🧪 TEST request #{r['id']} denied. Nothing was recorded, posted or sent.")
    else:
        saved = record_denial(r, reason)
        _after_deny(r)
    _finish(inter, f"❌ Denied request #{rid}." + (" Saved to their member record." if saved else (" (Test: not recorded.)" if r.get("test") else " ⚠️ Couldn't save it to their member record.")))


def _log(r, text):
    """Outcome notes go to Ghost HQ #🤝│partner-requests (threaded under the request card when there is one)."""
    body = {"content": _trim(text, 1900), "allowed_mentions": {"parse": []}}
    if r.get("hq_message_id"):
        body["message_reference"] = {"message_id": r["hq_message_id"], "fail_if_not_exists": False}
    try:
        post_to_hq(body)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner log failed", type(e).__name__, flush=True)


# ---------------------------------------------------------------- 🤝 Partners role (Ghost Squad)
_role_cache = {"at": 0.0, "id": None, "name": None}


def partner_role():
    """(role_id, name) of Mark's existing Partner role in Ghost Squad: a role whose name contains "partner" that is not a
    bot-managed role (so the PartnerCord bot role is never picked). Exact name "Partners"/"Partner" wins. Cached 10 min."""
    now = time.time()
    if _role_cache["id"] and now - _role_cache["at"] < 600:
        return _role_cache["id"], _role_cache["name"]
    try:
        roles = api("GET", f"/guilds/{G}/roles") or []
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner role lookup failed", type(e).__name__, flush=True)
        return None, None
    cands = [r for r in roles if "partner" in (r.get("name") or "").lower() and not r.get("managed")]
    if not cands:
        return None, None
    cands.sort(key=lambda r: ((r.get("name") or "").strip().lower() not in ("partners", "partner", "🤝 partners", "🤝 partner"),
                              -int(r.get("position") or 0)))
    r = cands[0]
    _role_cache.update(at=now, id=str(r["id"]), name=r.get("name"))
    return _role_cache["id"], _role_cache["name"]


def give_partner_role(user_id, reason="Partnership approved"):
    """Give the applicant the Partner role. Returns 'given', 'pending' (not in Ghost Squad yet; stored, given on join),
    'norole' or 'failed'."""
    rid, _name = partner_role()
    if not rid:
        return "norole"
    try:
        api("PUT", f"/guilds/{G}/members/{user_id}/roles/{rid}", None, reason=reason)
        return "given"
    except Exception as e:
        code = getattr(e, "code", None)
        if code == 404 or "10007" in str(e) or "Unknown Member" in str(e):
            with _LOCK:
                st = load()
                st.setdefault("pending_roles", {})[str(user_id)] = {"since": int(time.time()), "reason": reason}
                save(st)
            return "pending"
        print(time.strftime("%H:%M:%S"), "partner role give failed", type(e).__name__, flush=True)
        return "failed"


def on_member_add(d):
    """Gateway GUILD_MEMBER_ADD (Ghost Squad): an approved partner applicant who wasn't in the server yet gets the role now."""
    uid = str(((d or {}).get("user") or {}).get("id") or "")
    if not uid:
        return None
    with _LOCK:
        pend = (load().get("pending_roles") or {})
    if uid not in pend:
        return None
    try:                                   # 🚫 a blacklisted rejoiner never gets the Partners role
        import partner_blacklist as _pbl
        if _pbl.is_blacklisted(uid):
            with _LOCK:
                st = load(); (st.get("pending_roles") or {}).pop(uid, None); save(st)
            return "blacklisted"
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner blacklist join check failed", type(e).__name__, flush=True)
    res = give_partner_role(uid, "Partnership approved (joined Ghost Squad)")
    if res == "given":
        with _LOCK:
            st = load(); (st.get("pending_roles") or {}).pop(uid, None); save(st)
        try:
            rid, name = partner_role()
            _log({"hq_message_id": None}, f"🤝 Gave <@{uid}> the **{name}** role in Ghost Squad 👻: their partnership was approved and they just joined.")
        except Exception:
            pass
    return res


def _after_approve(r):
    pub = ads_channel_id()
    posted = False
    msg_id = None
    if pub:
        try:
            m = api("POST", f"/channels/{pub}/messages", partner_ad_payload(r))
            msg_id, posted = str(m["id"]), True
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "partner ad post failed", type(e).__name__, flush=True)
    dm_ok = dm_user(r["user_id"], dm_approved_embed(r))
    role_res = give_partner_role(r["user_id"])   # 🤝 Partners role in Ghost Squad (or stored until they join)
    _rname = partner_role()[1] or "Partner"
    with _LOCK:
        st = load()
        if posted:
            st["partners"][r["guild_id"]] = {"name": r.get("resolved_name"), "code": r.get("code"), "message_id": msg_id,
                                             "request": r["id"], "approved_by": r.get("decided_by"), "ts": int(time.time())}
        if r["id"] in st["requests"]:
            st["requests"][r["id"]].update(posted=posted, dm_ok=dm_ok, public_message_id=msg_id, role=role_res)
        save(st)
    _log(r, f"✅ **Partner approved** — request #{r['id']} **{_defang(r.get('resolved_name'))}** by <@{r.get('decided_by')}>\n"
            + (f"📣 Partner ad posted in <#{pub}>" if posted else "⚠️ Partner ad could NOT be posted. Post it by hand.")
            + "\n" + (f"✉️ Our ad was sent to <@{r['user_id']}> by DM" if dm_ok else f"⚠️ <@{r['user_id']}> has DMs closed. Send them the ad by hand.")
            + "\n" + {"given": f"🏷️ <@{r['user_id']}> now has the **{_rname}** role in Ghost Squad 👻",
                      "pending": f"🏷️ <@{r['user_id']}> isn't in Ghost Squad yet. They'll get the **{_rname}** role when they join.",
                      "norole": "⚠️ I couldn't find the Partner role in Ghost Squad. Give it by hand.",
                      }.get(role_res, f"⚠️ I couldn't give <@{r['user_id']}> the **{_rname}** role. Give it by hand."))


def _after_deny(r):
    dm_ok = dm_user(r["user_id"], dm_denied_embed(r))
    with _LOCK:
        st = load()
        if r["id"] in st["requests"]:
            st["requests"][r["id"]].update(dm_ok=dm_ok)
            save(st)
    _log(r, f"❌ **Partner denied** — request #{r['id']} **{_defang(r.get('resolved_name'))}** by <@{r.get('decided_by')}>\n"
            + ("✉️ A polite no was sent by DM" if dm_ok else f"⚠️ <@{r['user_id']}> has DMs closed, so the reply wasn't delivered."))



# ---------------------------------------------------------------- /partner-ad (HQ, Owner/Admin)
def _staff_ok(inter, uid):
    """Owner / 👑 Owner / Admin, and only from Ghost HQ. Used by Approve/Deny and /partner-ad."""
    try:
        import ghost_hq, pwguard
        origin = str(inter.get("_origin_guild") or inter.get("guild_id") or "")
        if not (ghost_hq.from_hq(inter) or origin == HQ):
            return False
        if pwguard.is_owner_user(uid, inter) or ghost_hq.is_hq_owner(uid, inter) or ghost_hq.owner_ok(uid, inter):
            return True
        have = {str(r) for r in ((inter.get("member") or {}).get("roles") or [])}
        want = {ghost_hq.role(k) for k in ("owner", "admin")} - {None}
        return bool(want & have)
    except Exception:
        return str(uid) == dapi.OWNER


def ad_modal():
    def row(cid, label, style, mx, ph, mn=1):
        return {"type": 1, "components": [{"type": 4, "custom_id": cid, "label": label, "style": style, "required": True,
                                            "min_length": mn, "max_length": mx, "placeholder": ph}]}
    return {"custom_id": AD_SUBMIT_ID, "title": "Post a partner ad", "components": [
        row("name", "Server name", 1, NAME_MAX, "The partner server's name"),
        row("invite", "Permanent invite link", 1, LINK_MAX, "https://discord.gg/theircode (never expires)", 4),
        row("ad", "Ad text", 2, AD_TEXT_MAX, "The ad as you want it to appear in #📢│partner-ads", 1),
    ]}


def handle_command(inter, reply, uid):
    """/partner-ad in Ghost HQ: open the post-an-ad modal immediately (type 9)."""
    try:
        import ghost_hq
        origin = str(inter.get("_origin_guild") or inter.get("guild_id") or "")
        if origin != HQ and not ghost_hq.from_hq(inter):
            return reply(inter, _eph("This lives in Ghost HQ only. Run it there."))
    except Exception:
        if str(inter.get("guild_id") or "") != HQ:
            return reply(inter, _eph("This lives in Ghost HQ only. Run it there."))
    if not _staff_ok(inter, uid):
        return reply(inter, _eph("Only the Owner or an Admin can use this command."))
    return reply(inter, ad_modal(), typ=9)   # immediate: a modal can never follow a defer


def _submit_manual(inter, reply, uid):
    reply(inter, {"flags": 64}, typ=5)
    _bg(_process_manual, inter, uid)


def _process_manual(inter, uid):
    out = _finish_fn(inter)
    vals = _modal_values(inter)
    name = _clean_line(vals.get("name"), NAME_MAX)
    link = _clean_line(vals.get("invite"), LINK_MAX)
    ad = _clean_block(vals.get("ad"), AD_TEXT_MAX)
    if not name or not ad:
        return out("Please fill in every box and try again.")
    code = parse_invite_code(link)
    if not code:
        return out("I couldn't find a Discord invite in that box. Paste a permanent invite like `https://discord.gg/theircode`.")
    info, err = resolve_invite(code)
    if err == "unreachable":
        return out("⚠️ I couldn't check that invite right now. Please try again in a minute.")
    if info is None:
        return out("That invite doesn't work. Please check it's a real, **permanent** Discord invite and try again.")
    why = check_info(info, skip_duplicate=True)
    if why:
        return out(why)
    pub = ads_channel_id()
    if not pub:
        return out("⚠️ The partner-ads channel isn't set up yet. Please try again later.")
    user = ((inter.get("member") or {}).get("user")) or inter.get("user") or {}
    rec = {"id": "manual", "user_id": uid, "username": user.get("username") or str(uid),
           "claimed_name": name, "description": ad, "ad_text": ad, "code": info["code"], "guild_id": info["id"],
           "resolved_name": info["name"], "members": info["members"], "online": info["online"],
           "badges": info["badges"], "permanent": info["permanent"], "nsfw": info["nsfw"],
           "icon_url": icon_url(info), "status": "approved", "decided_by": uid, "source": "manual"}
    try:
        m = api("POST", f"/channels/{pub}/messages", partner_ad_payload(rec))
        msg_id = str(m["id"])
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "partner-ad post failed", type(e).__name__, flush=True)
        return out("⚠️ Sorry, the ad couldn't be posted right now. Please try again in a minute.")
    with _LOCK:
        st = load()
        st.setdefault("partners", {})[info["id"]] = {"name": info["name"], "code": info["code"], "message_id": msg_id,
                                                     "request": "manual", "approved_by": uid, "ts": int(time.time())}
        save(st)
    rec["public_message_id"] = msg_id
    rec["hq_message_id"] = None
    _log(rec, (
        f"✅ **Partner ad posted** by <@{uid}> — **{_defang(info['name'])}**\n"
        f"🔗 https://discord.gg/{info['code']}\n"
        f"👥 Discord says ~{info['members'] if info['members'] is not None else '?'} members\n"
        f"📣 Posted in <#{pub}>"
    ))
    out(f"✅ Posted **{_defang(info['name'])}** in <#{pub}>. The invite resolved to that name"
        + (f" (~{info['members']} members)" if info.get("members") is not None else "") + ".")


# ---------------------------------------------------------------- channels (idempotent)
def public_channel_id(st=None):
    return str((st or load()).get("public_channel_id") or "") or None


def ads_channel_id(st=None):
    """#📢│partner-ads, where approved and /partner-ad posts go. Falls back to the Owner-created id."""
    return str((st or load()).get("ads_channel_id") or ADS_ID) or ADS_ID


def is_kept(channel_id=None, name=None):
    """True for the PARTNERS category and its channels (and HQ #partner-requests): never delete or move them."""
    ids = {ADS_ID, PUBLIC_ID}
    try:
        st = load()
        for k in ("public_channel_id", "ads_channel_id", "hq_channel_id", "category_id",
                  "our_ad_channel_id", "sister_channel_id"):
            if st.get(k):
                ids.add(str(st[k]))
    except Exception:
        pass
    if channel_id and str(channel_id) in ids:
        return True
    if name:
        import ghost_hq
        if ghost_hq.name_in(name, *ADS_NAMES, *PUBLIC_NAMES, *HQ_NAMES, *OUR_AD_NAMES, *SISTER_NAMES):
            return True
        if ghost_hq.category_core(name) == "PARTNERS":
            return True
    return False


def hq_channel_id(st=None):
    return str((st or load()).get("hq_channel_id") or "") or None


def public_overwrites():
    """Everyone can read, nobody but Grok can send. Same shape as the other public read-only panel channels."""
    return [
        {"id": G, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": GHOST_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": RESTRICTED_ROLE, "type": 0, "allow": "0", "deny": str(VIEW | MEMBER_DENY)},
        {"id": VIEW_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": GROK_ROLE, "type": 0, "allow": str(BOT_ALLOW), "deny": "0"},
        {"id": dapi.APP, "type": 1, "allow": str(BOT_ALLOW), "deny": "0"},
    ]


def hq_overwrites():
    """Hidden from @everyone; the Owner and Admin roles can read (buttons do the work); bots post."""
    import ghost_hq
    ow = [ghost_hq.everyone_hidden_overwrite()]
    for key in ("owner", "admin"):
        rid = ghost_hq.role(key)
        if rid:
            ow.append({"id": rid, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(SEND)})
    bots = ghost_hq.role("bots")
    if bots:
        ow.append({"id": bots, "type": 0, "allow": str(BOT_ALLOW), "deny": "0"})
    ow.append({"id": dapi.APP, "type": 1, "allow": str(BOT_ALLOW), "deny": "0"})
    return ow


def _find(chans, names, parent=None, stored=None):
    import ghost_hq
    by_id = {str(c["id"]): c for c in chans}
    if stored and str(stored) in by_id:
        return by_id[str(stored)]
    for c in chans:
        if c.get("type") == 0 and ghost_hq.name_in(c.get("name") or "", *names) and (parent is None or str(c.get("parent_id")) == str(parent)):
            return c
    return None


def _next_pos(chans, cat):
    kids = [c for c in chans if str(c.get("parent_id") or "") == str(cat) and c.get("type") == 0]
    return max([int(c.get("position") or 0) for c in kids] or [-1]) + 1


def _ensure_channel(guild, chans, names, name, cat, topic, ows, stored, reason, frozen_sync=False):
    ch = _find(chans, names, stored=stored)
    if ch is None:
        ch = api("POST", f"/guilds/{guild}/channels", {"name": name, "type": 0, "parent_id": cat, "topic": topic,
                                                       "rate_limit_per_user": 0, "position": _next_pos(chans, cat),
                                                       "permission_overwrites": ows}, reason=reason)
        created = True
    else:
        created, body = False, {}
        if (ch.get("name") or "") != name: body["name"] = name
        if (ch.get("topic") or "") != topic: body["topic"] = topic
        if cat and str(ch.get("parent_id") or "") != str(cat):
            body["parent_id"] = cat   # intended move into ▬▬ PARTNERS ▬▬ (never used to leave it)
        frozen = False
        if frozen_sync:
            try:
                import maintenance as Maint
                frozen = bool(Maint.is_frozen())
            except Exception:
                frozen = False
        if not frozen and _sig(ch.get("permission_overwrites"), ows):
            body["permission_overwrites"] = ows
        if body:
            ch = api("PATCH", f"/channels/{ch['id']}", body, reason=reason) or ch
    if frozen_sync:
        try:
            import public_record
            public_record.sync_maintenance(ch, ows)   # if maintenance is on, remember + freeze like the other channels (never toggles it)
        except Exception as e:
            print("partners maintenance sync failed:", type(e).__name__, flush=True)
    return ch, created


def _sig(have, want):
    def s(ows):
        return tuple(sorted((str(o.get("id")), int(o.get("type") or 0), int(o.get("allow") or 0), int(o.get("deny") or 0)) for o in ows or []))
    # only the roles we manage must match; extras added by other systems (e.g. Admin View access bits) are tolerated
    h = {x[0]: x for x in s(have)}
    return any(h.get(w[0]) != w for w in s(want))


def _pin_or_edit(cid, payload, match, st_key):
    """Post+pin a message (or edit the pinned one in place). Deletes Discord's pin notice."""
    pins = []
    try:
        pins = api("GET", f"/channels/{cid}/pins") or []
    except Exception:
        pass
    mine = [m for m in pins if match(m)]
    if mine:
        msg = api("PATCH", f"/channels/{cid}/messages/{mine[0]['id']}", payload) or mine[0]
        created = False
    else:
        msg = api("POST", f"/channels/{cid}/messages", payload)
        api("PUT", f"/channels/{cid}/pins/{msg['id']}")
        created = True
        try:
            import pin_clean
            pin_clean.delete_pin_notices(cid, msg["id"], req=lambda m, p, *a: api(m, p))
        except Exception as e:
            print("partners pin-notice cleanup failed:", type(e).__name__, flush=True)
    with _LOCK:
        st = load(); st[st_key] = str(msg["id"]); save(st)
    return msg, created


def ad_payload():
    return {"content": ("📋 **" + AD_MARKER + "**\nPost this in your partner channel. Everything inside the box is the ad:\n"
                        "```\n" + read_ad().replace("```", "'''") + "\n```"),
            "allowed_mentions": {"parse": []}}


def sister_overwrites():
    """Members can read; only the 👑 Owner (and Grok, for the intro) can post."""
    return [
        {"id": G, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": GHOST_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": RESTRICTED_ROLE, "type": 0, "allow": "0", "deny": str(VIEW | MEMBER_DENY)},
        {"id": VIEW_ROLE, "type": 0, "allow": str(VIEW | HISTORY), "deny": str(MEMBER_DENY)},
        {"id": SQUAD_OWNER_ROLE, "type": 0, "allow": str(VIEW | SEND | EMBED | ATTACH | HISTORY), "deny": "0"},
        {"id": GROK_ROLE, "type": 0, "allow": str(BOT_ALLOW), "deny": "0"},
        {"id": dapi.APP, "type": 1, "allow": str(BOT_ALLOW), "deny": "0"},
    ]


def our_ad_payload():
    """Pinned copy of our ad in #👻│our-ad, easy to copy."""
    box = "```\n" + read_ad().replace("```", "'''") + "\n```"
    return {"embeds": [{
        "title": "👻 Our Ghost Squad ad",
        "description": ("Partners: copy everything inside the box and post it in your own partner channel.\n\n" + box),
        "color": COLOR_INFO,
        "footer": {"text": "Ghost Squad 👻 • Share this with your members"},
    }], "allowed_mentions": {"parse": []}}


def sister_payload():
    return {"embeds": [{
        "title": "🤝 Allied Servers",
        "description": ("Home for Ghost Squad's closest partner communities — servers we stand with, not just a listing.\n\n"
                        "The Owner posts here. When an allied server is added, you'll see it below."),
        "color": COLOR_INFO,
        "footer": {"text": "Ghost Squad 👻 • Allied servers"},
    }], "allowed_mentions": {"parse": []}}


def _ensure_category(chans):
    """Create ▬▬ PARTNERS ▬▬ just below ▬▬ INFO ▬▬, or reuse it. Never deletes it."""
    import ghost_hq
    st = load()
    found = ghost_hq.find_category(chans, id=st.get("category_id"), name="PARTNERS")
    if found is None:
        for c in chans:
            if c.get("type") == 4 and ghost_hq.category_core(c.get("name") or "") == "PARTNERS":
                found = c
                break
    info = next((c for c in chans if str(c.get("id")) == INFO_CAT), None)
    want_pos = int((info or {}).get("position") or 0) + 1
    if found is None:
        found = api("POST", f"/guilds/{G}/channels",
                    {"name": CAT_NAME, "type": 4, "position": want_pos},
                    reason="Partnerships category")
        created = True
        try:
            api("PATCH", f"/guilds/{G}/channels", [{"id": found["id"], "position": want_pos}])
        except Exception:
            pass
    else:
        created = False
        if (found.get("name") or "") != CAT_NAME:
            found = api("PATCH", f"/channels/{found['id']}", {"name": CAT_NAME},
                        reason="Partnerships category name") or found
        if int(found.get("position") or 0) != want_pos:
            try:
                api("PATCH", f"/guilds/{G}/channels", [{"id": found["id"], "position": want_pos}])
            except Exception:
                pass
    return found, created


def _order_in_category(cat_id, ordered_ids):
    """If the four PARTNERS channels are out of order, set their positions. Does not move them out."""
    ids = [str(i) for i in ordered_ids if i]
    if len(ids) < 2:
        return
    try:
        chans = api("GET", f"/guilds/{G}/channels") or []
    except Exception:
        return
    kids = [c for c in chans if str(c.get("parent_id") or "") == str(cat_id) and c.get("type") == 0]
    present = [i for i in ids if any(str(c["id"]) == i for c in kids)]
    live = sorted((c for c in kids if str(c["id"]) in set(present)), key=lambda c: int(c.get("position") or 0))
    if [str(c["id"]) for c in live] == present:
        return
    base = min((int(c.get("position") or 0) for c in kids), default=0)
    body = [{"id": i, "position": base + n} for n, i in enumerate(present)]
    try:
        api("PATCH", f"/guilds/{G}/channels", body)
    except Exception as e:
        print("partners category order failed:", type(e).__name__, flush=True)


def _ensure_ads_channel(chans, stored, cat_id):
    """Find or create #📢│partner-ads in ▬▬ PARTNERS ▬▬. Keeps the Owner-created id."""
    ch = _find(chans, ADS_NAMES, stored=stored or ADS_ID)
    if ch is None:
        ch = {str(c["id"]): c for c in chans}.get(ADS_ID)
    if ch is None:
        ch = api("POST", f"/guilds/{G}/channels", {"name": ADS_NAME, "type": 0, "parent_id": cat_id,
                                                   "topic": ADS_TOPIC, "rate_limit_per_user": 0,
                                                   "permission_overwrites": public_overwrites()},
                 reason="Partnerships: partner-ads channel")
        created = True
    else:
        created, body = False, {}
        if (ch.get("name") or "") != ADS_NAME:
            body["name"] = ADS_NAME
        if (ch.get("topic") or "") != ADS_TOPIC:
            body["topic"] = ADS_TOPIC
        if str(ch.get("parent_id") or "") != str(cat_id):
            body["parent_id"] = cat_id   # one-time move from INFO into PARTNERS
        frozen = False
        try:
            import maintenance as Maint
            frozen = bool(Maint.is_frozen())
        except Exception:
            frozen = False
        if not frozen:
            ev = next((o for o in (ch.get("permission_overwrites") or []) if str(o.get("id")) == str(G)), {})
            members_ok = bool(int(ev.get("allow") or 0) & VIEW) and bool(int(ev.get("deny") or 0) & SEND)
            if not members_ok:
                body["permission_overwrites"] = public_overwrites()
        if body:
            ch = api("PATCH", f"/channels/{ch['id']}", body, reason="Partnerships: repair partner-ads") or ch
    try:
        import public_record
        public_record.sync_maintenance(ch, public_overwrites())
    except Exception as e:
        print("partners ads maintenance sync failed:", type(e).__name__, flush=True)
    return ch, created


def ensure_setup():
    """Create/repair the ▬▬ PARTNERS ▬▬ category, its four Squad channels, HQ #partner-requests, and pins."""
    import ghost_hq
    out = {}
    st = load()
    # --- HQ (unchanged location)
    hq_chans = api("GET", f"/guilds/{HQ}/channels")
    hq_cat = (ghost_hq.find_category(hq_chans, id=STAFF_CAT, name="Staff") or {}).get("id") or STAFF_CAT
    hq_ch, c1 = _ensure_channel(HQ, hq_chans, HQ_NAMES, HQ_NAME, hq_cat, HQ_TOPIC, hq_overwrites(),
                                st.get("hq_channel_id"), "Partnerships: HQ requests")
    out["hq_created"] = c1
    # --- Squad category + channels
    chans = api("GET", f"/guilds/{G}/channels")
    cat, out["category_created"] = _ensure_category(chans)
    cat_id = str(cat["id"])
    try:
        chans = api("GET", f"/guilds/{G}/channels")
    except Exception:
        pass
    pub_ch, c2 = _ensure_channel(G, chans, PUBLIC_NAMES, PUBLIC_NAME, cat_id, PUBLIC_TOPIC, public_overwrites(),
                                 st.get("public_channel_id") or PUBLIC_ID, "Partnerships: become-a-partner",
                                 frozen_sync=True)
    out["public_created"] = c2
    ads_ch, c3 = _ensure_ads_channel(chans, st.get("ads_channel_id") or ADS_ID, cat_id)
    out["ads_created"] = c3
    our_ch, c4 = _ensure_channel(G, chans, OUR_AD_NAMES, OUR_AD_NAME, cat_id, OUR_AD_TOPIC, public_overwrites(),
                                 st.get("our_ad_channel_id"), "Partnerships: our-ad", frozen_sync=True)
    out["our_ad_created"] = c4
    sis_ch, c5 = _ensure_channel(G, chans, SISTER_NAMES, SISTER_NAME, cat_id, SISTER_TOPIC, sister_overwrites(),
                                 st.get("sister_channel_id"), "Partnerships: sister-servers", frozen_sync=True)
    out["sister_created"] = c5
    with _LOCK:
        st = load()
        st.update(hq_channel_id=str(hq_ch["id"]), public_channel_id=str(pub_ch["id"]),
                  ads_channel_id=str(ads_ch["id"]), category_id=cat_id,
                  our_ad_channel_id=str(our_ch["id"]), sister_channel_id=str(sis_ch["id"]))
        save(st)
    # Keep the existing requirements panel (same channel id, so the button stays valid).
    _, out["panel_posted"] = _pin_or_edit(str(pub_ch["id"]), requirements_payload(),
                                          lambda m: ((m.get("embeds") or [{}])[0].get("title") or "") in (REQ_TITLE,) + OLD_REQ_TITLES,
                                          "panel_message_id")
    _, out["ad_posted"] = _pin_or_edit(str(hq_ch["id"]), ad_payload(),
                                       lambda m: AD_MARKER in (m.get("content") or ""), "ad_message_id")
    # Owner posts his own ad in #our-ad (Dec 10, 2026); never auto-post the bot copy there.
    out["our_ad_posted"] = False
    _, out["sister_posted"] = _pin_or_edit(str(sis_ch["id"]), sister_payload(),
                                           lambda m: ((m.get("embeds") or [{}])[0].get("title") or "") in ("💞 Sister Servers", "🤝 Allied Servers"),
                                           "sister_message_id")
    _order_in_category(cat_id, [pub_ch["id"], ads_ch["id"], our_ch["id"], sis_ch["id"]])
    out.update(public_channel_id=str(pub_ch["id"]), ads_channel_id=str(ads_ch["id"]),
               hq_channel_id=str(hq_ch["id"]), category_id=cat_id,
               our_ad_channel_id=str(our_ch["id"]), sister_channel_id=str(sis_ch["id"]))
    try:
        import verify_lock
        verify_lock.reapply_after_setup("partners.ensure_setup")   # keep verify lockdown / maintenance hiding after rewriting overwrites
    except Exception as e:
        print("verify lockdown reapply failed:", type(e).__name__, flush=True)
    return out



if __name__ == "__main__":
    import bot_env
    bot_env.ensure_discord_tokens()
    if "--setup" in sys.argv:
        print(ensure_setup())
