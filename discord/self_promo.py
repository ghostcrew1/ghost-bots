"""#📢│self-promo: channel setup plus Grok Enforcer link and invite checks.

In this channel, only Discord server invite links are allowed
(discord.gg / discord.com/invite / discordapp.com/invite). Any other URL is
deleted. Invites are resolved with GET /invites/<code>?with_counts=true and
removed if they are invalid or expired, or if the invited server looks like a
scam or is a bad fit for a teen-friendly gaming community (keywords first,
then the shared ai_chat helper; keywords only if AI is unavailable).

Mark and anyone holding the 👑 Owner role are exempt (their posts are left
alone). On a hit, Enforcer deletes the message, DMs the poster the reason,
and (for scam / bad-server hits) posts to #🚨│automod-alerts with a defanged
link, the server name, and the reason.

Never prints tokens. Load them with:
    from bot_env import ensure_discord_tokens; ensure_discord_tokens()
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import filter_data as _FD  # private lists in state file filter_lists.json

D = "/data/discord"
if D not in sys.path:
    sys.path.insert(0, D)

G = "1465029066401779815"
OWNER = "1516119617980989466"
OWNER_ROLE = "1577842508099100813"  # 👑 Owner in Ghost Squad
GHOST_ROLE = "1572406494962516070"
VIEW_ROLE = "1572705372140212324"  # 🧪 Admin View
RESTRICTED_ROLE = "1577911812685299922"
CHAT_CAT = "1572395088573890670"  # ▬▬ CHAT ▬▬
ALERTS = "1577838639394721892"  # #🚨│automod-alerts
CHANNEL_NAME = "📢│self-promo"
CHANNEL_NAMES = ("📢│self-promo", "📢self-promo", "self-promo", "📢-self-promo")
SLOWMODE = 21600  # 6 hours
STATE = f"{D}/self_promo.json"
API = "https://discord.com/api/v10"
COLOR = 0x9B59B6

VIEW = 1 << 10
SEND = 1 << 11
READ = 1 << 16
ADD_REACTIONS = 1 << 6

RULES_TITLE = "📢 Self Promo"
RULES_DESCRIPTION = (
    "Share your **Discord server invite** here.\n\n"
    "**Rules**\n"
    "• **Only Discord server invites** are allowed (`discord.gg` / `discord.com/invite`)\n"
    "• **No website links** — no YouTube, TikTok, Twitch, or any other URL\n"
    "• **One post every 6 hours**\n"
    "• **No scams, fake giveaways, or NSFW**\n"
    "• Invites to servers that aren't a good fit for this community will be removed"
)
RULES_FOOTER = "Ghost Squad 👻"
DM_WEBSITE = (
    "Your post in #📢│self-promo was removed: only Discord server invites are "
    "allowed here — no website links. You can post one invite every 6 hours."
)
DM_INVALID = (
    "Your post in #📢│self-promo was removed: that Discord invite is invalid or expired."
)

# discord.gg/CODE, discord.com/invite/CODE, discordapp.com/invite/CODE
# (optional www / ptb / canary). Code is alphanumeric plus hyphen.
INVITE_RE = re.compile(
    r"(?i)(?:https?://)?(?:(?:www|ptb|canary)\.)?"
    r"(?:discord(?:app)?\.com/invite|discord\.gg)/([a-zA-Z0-9-]+)"
)
# http(s), www, or a bare domain with a common TLD plus a path or query.
URL_RE = re.compile(
    r"(?i)(?:https?://[^\s<>\]\)]+|www\.[^\s<>\]\)]+"
    r"|(?:[a-z0-9-]+\.)+(?:com|net|org|gg|io|tv|me|co|uk|xyz|app|info|shop|"
    r"link|to|cc|ru|tk|ly|be|fm|page|site|club|live|dev)(?:/[^\s<>\]\)]*)?)"
)

# reason -> phrases / words (word-boundary when the term is alphanumeric)
BAD_KEYWORDS = {k: tuple(v) for k, v in _FD.get("self_promo", "BAD_KEYWORDS", {}).items()}


def desired_overwrites():
    """Verification-gated public chat overwrites, plus explicit Ghost send/read."""
    return [
        {"id": G, "type": 0, "allow": "0", "deny": str(VIEW)},
        {"id": GHOST_ROLE, "type": 0, "allow": str(VIEW | SEND | READ), "deny": "0"},
        {"id": VIEW_ROLE, "type": 0, "allow": str(ADD_REACTIONS | VIEW | SEND | READ), "deny": "0"},
        {"id": RESTRICTED_ROLE, "type": 0, "allow": "0", "deny": str(VIEW)},
    ]


def rules_embed():
    return {
        "title": RULES_TITLE,
        "description": RULES_DESCRIPTION,
        "color": COLOR,
        "footer": {"text": RULES_FOOTER},
    }


def load_state():
    try:
        data = json.load(open(STATE))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def channel_id(st=None):
    st = load_state() if st is None else st
    return str(st.get("channel_id") or "") or None


def is_self_promo_channel(ch_or_id, name=None, st=None):
    """True if this is #📢│self-promo (by saved id or known name)."""
    if isinstance(ch_or_id, dict):
        cid = str(ch_or_id.get("id") or "")
        name = ch_or_id.get("name") if name is None else name
    else:
        cid = str(ch_or_id or "")
    if not cid and not name:
        return False
    saved = channel_id(st)
    if saved and cid == saved:
        return True
    return (name or "") in CHANNEL_NAMES


def is_exempt(msg):
    """Mark and anyone holding the 👑 Owner role are exempt."""
    author = (msg or {}).get("author") or {}
    uid = str(author.get("id") or "")
    if uid == OWNER:
        return True
    member = (msg or {}).get("member") or {}
    roles = [str(r) for r in (member.get("roles") or [])]
    if OWNER_ROLE in roles:
        return True
    try:
        import ghost_hq
        inter = {"guild_id": str((msg or {}).get("guild_id") or G), "member": member}
        if ghost_hq.has_owner_role(inter):
            return True
    except Exception:
        pass
    return False


def _strip_url_junk(raw):
    return (raw or "").rstrip(".,;:!?)]}>\"'")


def is_invite_url(url):
    return bool(INVITE_RE.search(url or ""))


def extract_invite_codes(text):
    codes = []
    seen = set()
    for m in INVITE_RE.finditer(text or ""):
        code = m.group(1)
        key = code.lower()
        if key in seen:
            continue
        seen.add(key)
        codes.append(code)
    return codes


def classify_text(text):
    """Split message text into invite codes vs any other website URL."""
    text = text or ""
    invites = extract_invite_codes(text)
    masked = INVITE_RE.sub(" ", text)
    others = []
    seen = set()
    for m in URL_RE.finditer(masked):
        raw = _strip_url_junk(m.group(0))
        if not raw or is_invite_url(raw):
            continue
        key = raw.lower()
        if key in seen:
            continue
        seen.add(key)
        others.append(raw)
    return {"invites": invites, "other_urls": others}


def message_text(msg):
    """Content plus embed URLs/text, so unfurled or markdown links are caught."""
    parts = [(msg or {}).get("content") or ""]
    for e in (msg or {}).get("embeds") or []:
        if not isinstance(e, dict):
            continue
        for k in ("url", "title", "description"):
            if e.get(k):
                parts.append(str(e.get(k)))
        auth = e.get("author") or {}
        if isinstance(auth, dict) and auth.get("url"):
            parts.append(str(auth["url"]))
        for f in e.get("fields") or []:
            if isinstance(f, dict):
                if f.get("value"):
                    parts.append(str(f["value"]))
                if f.get("name"):
                    parts.append(str(f["name"]))
    return "\n".join(p for p in parts if p)


def defang(url):
    """Make a link non-clickable for staff alerts (hxxp + bracketed dots)."""
    s = (url or "").strip()
    if not s:
        return s
    if s.lower().startswith("https://"):
        s = "hxxps://" + s[8:]
    elif s.lower().startswith("http://"):
        s = "hxxp://" + s[7:]
    # Bracket every '.' in the host (up to the first '/' after the scheme).
    if "://" in s:
        scheme, rest = s.split("://", 1)
        if "/" in rest:
            host, path = rest.split("/", 1)
            return scheme + "://" + host.replace(".", "[.]") + "/" + path
        return scheme + "://" + rest.replace(".", "[.]")
    if "/" in s:
        host, path = s.split("/", 1)
        return host.replace(".", "[.]") + "/" + path
    return s.replace(".", "[.]")


def invite_url(code):
    return "https://discord.gg/" + str(code or "")


def _keyword_in(blob, term):
    term = (term or "").lower()
    if not term:
        return False
    if re.fullmatch(r"[a-z0-9]+", term):
        return re.search(r"\b" + re.escape(term) + r"\b", blob) is not None
    return term in blob


def keyword_hit(text):
    """Return (reason, term) if the text matches a blocked phrase, else None."""
    blob = (text or "").lower()
    if not blob:
        return None
    compact = re.sub(r"[^a-z0-9+]+", "", blob)
    for reason, terms in BAD_KEYWORDS.items():
        for term in terms:
            if _keyword_in(blob, term):
                return reason, term
            # Catch vanity slugs like "freenitro" for the phrase "free nitro".
            compact_term = re.sub(r"[^a-z0-9+]+", "", (term or "").lower())
            if compact_term and len(compact_term) >= 8 and compact_term in compact:
                return reason, term
    return None


def invite_expired(data, now=None):
    exp = (data or {}).get("expires_at")
    if not exp:
        return False
    try:
        if str(exp).endswith("Z"):
            exp = str(exp)[:-1] + "+00:00"
        when = datetime.datetime.fromisoformat(str(exp))
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        now = datetime.datetime.now(datetime.timezone.utc) if now is None else now
        if now.tzinfo is None:
            now = now.replace(tzinfo=datetime.timezone.utc)
        return when <= now
    except Exception:
        return False


def guild_haystack(guild, data=None):
    guild = guild or {}
    features = guild.get("features") or []
    feat = " ".join(features) if isinstance(features, (list, tuple)) else str(features)
    parts = [
        guild.get("name") or "",
        guild.get("description") or "",
        guild.get("vanity_url_code") or "",
        feat,
        (data or {}).get("code") or "",
    ]
    return " ".join(str(p) for p in parts if p)


def _parse_ai_verdict(text):
    if not text:
        return None
    raw = text.strip()
    first = (raw.split("\n", 1)[0] or "").strip().strip(".*: ").upper()
    word = first.split()[0] if first.split() else ""
    reason = raw.split("\n", 1)[1].strip() if "\n" in raw else raw[len(word):].strip(" -—:.")
    if word in ("YES", "Y", "TRUE", "INAPPROPRIATE", "BAD"):
        return {"inappropriate": True, "reason": reason or "not a good fit for this community"}
    if word in ("NO", "N", "FALSE", "OK", "FINE"):
        return {"inappropriate": False, "reason": reason or "looks fine"}
    # JSON-ish fallback
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
        except Exception:
            d = None
        if isinstance(d, dict):
            v = str(d.get("verdict") or d.get("inappropriate") or d.get("answer") or "").strip().lower()
            why = str(d.get("reason") or "")[:200]
            if v in ("yes", "true", "inappropriate", "bad"):
                return {"inappropriate": True, "reason": why or "not a good fit for this community"}
            if v in ("no", "false", "ok", "fine"):
                return {"inappropriate": False, "reason": why or "looks fine"}
    return None


def ai_is_inappropriate(guild, data=None, complete=None):
    """Optional yes/no check. Returns a verdict dict, or None if AI is unavailable."""
    fn = complete
    if fn is None:
        try:
            import ai_chat
            if not ai_chat.available():
                return None
            fn = ai_chat.complete
        except Exception:
            return None
    guild = guild or {}
    name = guild.get("name") or "(unknown)"
    desc = guild.get("description") or "(none)"
    vanity = guild.get("vanity_url_code") or "(none)"
    features = ", ".join(guild.get("features") or []) or "(none)"
    nsfw_level = guild.get("nsfw_level")
    members = (data or {}).get("approximate_member_count")
    user = (
        f"Server name: {name}\n"
        f"Description: {desc}\n"
        f"NSFW level: {nsfw_level}\n"
        f"Features: {features}\n"
        f"Vanity: {vanity}\n"
        f"Approximate members: {members}\n"
    )
    messages = [
        {
            "role": "system",
            "content": (
                "You are checking a Discord server advertised in Ghost Squad, "
                "a teen-friendly gaming community. Reply with YES or NO on the "
                "first line, then a short reason. YES means the server is "
                "inappropriate (NSFW/18+, hate or slurs, raiding or nuking, "
                "selling accounts, leaks or cracks, gore, scams, crypto, fake "
                "giveaways, or otherwise a bad fit). NO means it appears fine "
                "for teens. Do not invent facts."
            ),
        },
        {"role": "user", "content": "Is this server inappropriate for a teen-friendly gaming community?\n\n" + user},
    ]
    try:
        text = fn(messages, max_tokens=80)
    except TypeError:
        try:
            text = fn(messages)
        except Exception:
            return None
    except Exception:
        return None
    return _parse_ai_verdict(text)


def judge_invite(data, *, now=None, ai=None, use_ai=True):
    """Decide if a resolved invite may stay. data is the /invites payload or None."""
    if not data or not isinstance(data, dict):
        return {
            "ok": False,
            "reason": "invalid or expired invite",
            "server_name": None,
            "source": "invalid",
            "alert": False,
        }
    guild = data.get("guild") or None
    name = (guild or {}).get("name") if guild else None
    if invite_expired(data, now=now):
        return {
            "ok": False,
            "reason": "this invite is expired",
            "server_name": name,
            "source": "expired",
            "alert": False,
        }
    if not guild:
        return {
            "ok": False,
            "reason": "not a Discord server invite",
            "server_name": None,
            "source": "invalid",
            "alert": False,
        }
    nsfw_level = int(guild.get("nsfw_level") or 0)
    if guild.get("nsfw") or nsfw_level in (1, 3):
        return {
            "ok": False,
            "reason": "NSFW/18+ server",
            "server_name": name,
            "source": "nsfw",
            "alert": True,
        }
    hit = keyword_hit(guild_haystack(guild, data))
    if hit:
        reason, term = hit
        return {
            "ok": False,
            "reason": f"{reason} ({term})",
            "server_name": name,
            "source": "keywords",
            "keyword": term,
            "alert": True,
        }
    if use_ai:
        verdict = None
        try:
            verdict = ai_is_inappropriate(guild, data, complete=ai) if True else None
        except Exception:
            verdict = None
        # If a custom `ai` callable was passed, try it even when the helper failed.
        if verdict is None and ai is not None:
            try:
                verdict = ai(guild, data)
            except Exception:
                verdict = None
        if verdict and verdict.get("inappropriate"):
            return {
                "ok": False,
                "reason": verdict.get("reason") or "not a good fit for this community",
                "server_name": name,
                "source": "ai",
                "alert": True,
            }
    return {
        "ok": True,
        "reason": None,
        "server_name": name,
        "source": "ok",
        "alert": False,
    }


def fetch_invite(code, req_fn=None):
    """GET /invites/<code>?with_counts=true. Returns (status, data_or_none)."""
    path = f"/invites/{urllib.parse.quote(str(code or ''), safe='')}?with_counts=true"
    if req_fn is not None:
        return req_fn("GET", path)
    try:
        import dapi
        data = dapi.req("GET", path)
        return 200, data
    except Exception as e:
        code_n = getattr(e, "code", None)
        if code_n in (404, 10006):
            return int(code_n or 404), None
        if "HTTP 404" in str(e):
            return 404, None
        return int(code_n or 0) or None, None


def _mod_token():
    import bot_env
    bot_env.ensure_discord_tokens(required=("DISCORD_MOD_BOT_TOKEN", "DISCORD_BOT_TOKEN"))
    tok = os.environ.get("DISCORD_MOD_BOT_TOKEN")
    if not tok:
        raise RuntimeError("DISCORD_MOD_BOT_TOKEN is not set and could not be inherited from a live bot process")
    return tok


def _api(method, path, body=None, token=None, max_wait=5.0):
    import bot_env
    bot_env.ensure_discord_tokens()
    tok = token or os.environ.get("DISCORD_MOD_BOT_TOKEN") or os.environ.get("DISCORD_BOT_TOKEN")
    data = json.dumps(body).encode() if body is not None else None
    h = {
        "Authorization": "Bot " + tok,
        "Content-Type": "application/json",
        "User-Agent": "GhostBot (local, 1.0)",
    }
    last = None
    for attempt in range(5):
        r = urllib.request.Request(API + path, method=method, headers=h, data=data)
        try:
            raw = urllib.request.urlopen(r, timeout=15).read()
            return (204 if method == "DELETE" and not raw else 200), (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code == 429:
                try:
                    wait = float(json.loads(raw.decode() or "{}").get("retry_after", 1))
                except Exception:
                    wait = 1.0
                if wait <= max_wait and attempt < 4:
                    time.sleep(wait + 0.15)
                    last = e
                    continue
                return 429, None
            if e.code in (404, 10008, 10003, 10006):
                return e.code, None
            return e.code, None
        except (TimeoutError, ConnectionError, urllib.error.URLError) as e:
            last = e
            if method == "POST" or attempt >= 2:
                return 0, None
            time.sleep(1)
    return 0, None


def delete_message(channel_id, message_id, api=None):
    api = api or _api
    code, _ = api("DELETE", f"/channels/{channel_id}/messages/{message_id}")
    return code in (200, 204, 404)


def dm_user(uid, text, api=None):
    api = api or _api
    code, ch = api("POST", "/users/@me/channels", {"recipient_id": str(uid)})
    if not (code in (200, 201) and isinstance(ch, dict) and ch.get("id")):
        return {"ok": False}
    c2, msg = api("POST", f"/channels/{ch['id']}/messages",
                  {"content": text, "allowed_mentions": {"parse": []}})
    mid = msg.get("id") if isinstance(msg, dict) else None
    return {"ok": c2 in (200, 201), "channel_id": ch["id"], "message_id": mid}


def alert_staff(reason, *, server_name=None, url=None, uid=None, api=None):
    api = api or _api
    lines = ["🚨 **Self-promo invite removed**"]
    if server_name:
        lines.append(f"**Server:** {server_name}")
    lines.append(f"**Reason:** {reason}")
    if url:
        lines.append(f"**Link:** {defang(url)}")
    if uid:
        lines.append(f"**Posted by:** <@{uid}>")
    body = {
        "embeds": [{
            "title": "Self-promo filter",
            "description": "\n".join(lines),
            "color": 0xE74C3C,
        }],
        "allowed_mentions": {"parse": []},
    }
    code, _ = api("POST", f"/channels/{ALERTS}/messages", body)
    return code in (200, 201)


def _dm_reason(kind, judgment=None):
    if kind == "website":
        return DM_WEBSITE
    if kind in ("invalid", "expired"):
        return DM_INVALID
    name = (judgment or {}).get("server_name")
    reason = (judgment or {}).get("reason") or "it isn't allowed here"
    if name:
        return (
            f"Your post in #📢│self-promo was removed: the invited server "
            f"**{name}** isn't allowed here ({reason})."
        )
    return f"Your post in #📢│self-promo was removed: {reason}."


def evaluate_message(msg, *, fetch=None, ai=None, use_ai=True, now=None, st=None):
    """Pure decision. Never talks to Discord unless `fetch` does."""
    out = {
        "action": "skip",
        "kind": None,
        "reason": None,
        "alert": False,
        "server_name": None,
        "url": None,
        "dm": None,
        "judgment": None,
    }
    if not msg:
        out["kind"] = "empty"
        return out
    author = msg.get("author") or {}
    if author.get("bot") or msg.get("webhook_id"):
        out["kind"] = "bot"
        return out
    if int(msg.get("type") or 0) != 0:
        out["kind"] = "system"
        return out
    gid = str(msg.get("guild_id") or "")
    if gid and gid != G:
        out["kind"] = "not squad"
        return out
    cid = str(msg.get("channel_id") or "")
    if not is_self_promo_channel(cid, st=st):
        out["kind"] = "other channel"
        return out
    if is_exempt(msg):
        out["kind"] = "exempt"
        return out
    text = message_text(msg)
    found = classify_text(text)
    if found["other_urls"]:
        out.update({
            "action": "delete",
            "kind": "website",
            "reason": "website link not allowed",
            "alert": False,
            "url": found["other_urls"][0],
            "dm": _dm_reason("website"),
        })
        return out
    if not found["invites"]:
        out["kind"] = "no links"
        return out
    fetch = fetch or fetch_invite
    for code in found["invites"]:
        try:
            status, data = fetch(code)
        except TypeError:
            status, data = fetch("GET", f"/invites/{code}?with_counts=true")
        except Exception:
            status, data = None, None
        if status in (404, 10006) or not data:
            judgment = judge_invite(None, now=now, use_ai=False)
        else:
            judgment = judge_invite(data, now=now, ai=ai, use_ai=use_ai)
        if not judgment.get("ok"):
            kind = judgment.get("source") or "invalid"
            out.update({
                "action": "delete",
                "kind": kind,
                "reason": judgment.get("reason"),
                "alert": bool(judgment.get("alert")),
                "server_name": judgment.get("server_name"),
                "url": invite_url(code),
                "dm": _dm_reason(kind, judgment),
                "judgment": judgment,
            })
            return out
    out["kind"] = "ok"
    return out


def on_message(msg, *, api=None, fetch=None, ai=None, use_ai=True, now=None, st=None):
    """Enforcer entry point. Safe to call from a background thread. Never raises."""
    try:
        decision = evaluate_message(msg, fetch=fetch, ai=ai, use_ai=use_ai, now=now, st=st)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "self promo evaluate error", type(e).__name__, flush=True)
        return {"action": "skip", "kind": "error"}
    if decision.get("action") != "delete":
        return decision
    prod_default = api is None
    api = api or _api
    cid = str((msg or {}).get("channel_id") or "")
    mid = str((msg or {}).get("id") or "")
    uid = str(((msg or {}).get("author") or {}).get("id") or "")
    if prod_default and uid:   # 🗂️ archive the deleted message into the member's HQ case thread first
        try:
            import case_purge
            case_purge.log_filter_hit(dict(msg, content=message_text(msg) or (msg or {}).get("content") or ""),
                                      f"self-promo filter ({decision.get('reason') or 'blocked invite'})",
                                      source="Grok Enforcer self-promo filter")
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "case archive error", type(e).__name__, flush=True)
    try:
        if cid and mid:
            delete_message(cid, mid, api=api)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "self promo delete error", type(e).__name__, flush=True)
    if uid and decision.get("dm"):
        try:
            dm_user(uid, decision["dm"], api=api)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "self promo dm error", type(e).__name__, flush=True)
    if decision.get("alert"):
        try:
            alert_staff(
                decision.get("reason") or "blocked invite",
                server_name=decision.get("server_name"),
                url=decision.get("url"),
                uid=uid or None,
                api=api,
            )
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "self promo alert error", type(e).__name__, flush=True)
    return decision


def on_gateway_message(msg):
    return on_message(msg)


# ---------- channel create / pin (Grok token) ----------

def _grok_req(method, path, body=None):
    import bot_env
    bot_env.ensure_discord_tokens()
    import dapi
    return dapi.req(method, path, body)


def sync_maintenance(channel, unfrozen_overwrites, req=None):
    """If maintenance is on, save unfrozen overwrites as originals and freeze the channel.

    Never toggles maintenance mode.
    """
    req = req or _grok_req
    try:
        import maintenance as M
    except Exception:
        return "no maintenance module"
    try:
        st = M.load_state()
    except Exception:
        return "no state"
    if not M.is_frozen(st):
        return "open"
    cid = str(channel.get("id") if isinstance(channel, dict) else channel)
    st.setdefault("originals", {})
    if cid not in st["originals"]:
        st["originals"][cid] = [M.norm_ow(o) for o in (unfrozen_overwrites or [])]
        try:
            M.save_state(st)
        except Exception:
            pass
    try:
        guild = M.get_guild()
        roles_hide = M.member_role_ids(guild)
        frozen = M.frozen_overwrites(st["originals"][cid], roles_hide)
        if hasattr(M, "apply_overwrites"):
            M.apply_overwrites(cid, frozen)
        else:
            req("PATCH", f"/channels/{cid}", {"permission_overwrites": frozen})
    except Exception as e:
        print("self promo maintenance freeze failed:", type(e).__name__, flush=True)
        return "freeze failed"
    return "frozen"


def find_existing(channels=None, req=None):
    req = req or _grok_req
    channels = channels if channels is not None else (req("GET", f"/guilds/{G}/channels") or [])
    saved = channel_id()
    if saved:
        for ch in channels:
            if str(ch.get("id")) == saved:
                return ch
    for ch in channels:
        if (ch.get("name") or "") in CHANNEL_NAMES and str(ch.get("parent_id") or "") == CHAT_CAT:
            return ch
    for ch in channels:
        if (ch.get("name") or "") in CHANNEL_NAMES:
            return ch
    return None


def ensure_channel(req=None):
    """Create or update #📢│self-promo in ▬▬ CHAT ▬▬. Returns the channel dict."""
    req = req or _grok_req
    channels = req("GET", f"/guilds/{G}/channels") or []
    ows = desired_overwrites()
    topic = "Share your Discord server invite — only discord.gg links, one post every 6 hours."
    existing = find_existing(channels, req=req)
    if existing:
        body = {}
        if (existing.get("name") or "") != CHANNEL_NAME:
            body["name"] = CHANNEL_NAME
        if str(existing.get("parent_id") or "") != CHAT_CAT:
            body["parent_id"] = CHAT_CAT
        if int(existing.get("rate_limit_per_user") or 0) != SLOWMODE:
            body["rate_limit_per_user"] = SLOWMODE
        if (existing.get("topic") or "") != topic:
            body["topic"] = topic
        # Only rewrite overwrites when maintenance is off; otherwise originals stay the source of truth.
        frozen = False
        try:
            import maintenance as M
            frozen = M.is_frozen()
        except Exception:
            frozen = False
        if not frozen:
            body["permission_overwrites"] = ows
        if body:
            existing = req("PATCH", f"/channels/{existing['id']}", body) or existing
        sync_maintenance(existing, ows, req=req)
        st = load_state()
        st["channel_id"] = str(existing["id"])
        st["name"] = CHANNEL_NAME
        save_state(st)
        try:
            import verify_lock
            verify_lock.reapply_after_setup("self_promo.ensure_channel")   # keep verify lockdown / maintenance hiding after rewriting overwrites
        except Exception as e:
            print("verify lockdown reapply failed:", type(e).__name__, flush=True)
        return existing

    # Place it after #💡│suggestions and before #🤖│my-assistant when possible.
    suggestions = next((c for c in channels if str(c.get("id")) == "1572395174120656989"), None)
    pos = int((suggestions or {}).get("position") or 3) + 1
    body = {
        "name": CHANNEL_NAME,
        "type": 0,
        "parent_id": CHAT_CAT,
        "topic": topic,
        "rate_limit_per_user": SLOWMODE,
        "permission_overwrites": ows,
        "position": pos,
    }
    ch = req("POST", f"/guilds/{G}/channels", body)
    try:
        req("PATCH", f"/channels/{ch['id']}", {"parent_id": CHAT_CAT, "position": pos})
    except Exception:
        pass
    sync_maintenance(ch, ows, req=req)
    st = load_state()
    st["channel_id"] = str(ch["id"])
    st["name"] = CHANNEL_NAME
    save_state(st)
    return ch


def post_and_pin_rules(channel_id, req=None):
    """Post (or update) the pinned rules embed from Grok and delete the pin notice."""
    req = req or _grok_req
    embed = rules_embed()
    pins = []
    try:
        pins = req("GET", f"/channels/{channel_id}/pins") or []
    except Exception:
        pins = []
    existing = None
    for m in pins:
        title = ((m.get("embeds") or [{}])[0].get("title") or "")
        if title == RULES_TITLE or "Self Promo" in title:
            existing = m
            break
    if existing:
        msg = req("PATCH", f"/channels/{channel_id}/messages/{existing['id']}",
                  {"embeds": [embed], "content": ""}) or existing
        st = load_state()
        st["rules_message_id"] = str(msg.get("id") or existing["id"])
        save_state(st)
        return msg
    msg = req("POST", f"/channels/{channel_id}/messages", {"embeds": [embed]})
    req("PUT", f"/channels/{channel_id}/pins/{msg['id']}")
    try:
        import pin_clean
        pin_clean.delete_pin_notices(channel_id, msg["id"])
    except Exception as e:
        print("self promo pin-notice cleanup failed:", type(e).__name__, flush=True)
    st = load_state()
    st["rules_message_id"] = str(msg["id"])
    save_state(st)
    return msg


def render_preview(path="/workspace/self_promo_preview.png"):
    """Discord-like preview of the pinned rules embed."""
    import re as _re
    from PIL import Image, ImageDraw, ImageFont

    pop = "/data/discord/fonts/Poppins"
    emoji_path = "/data/discord/fonts/NotoColorEmoji.ttf"

    def F(sz, bold=False):
        name = "Poppins-SemiBold.ttf" if bold else "Poppins-Regular.ttf"
        try:
            return ImageFont.truetype(f"{pop}/{name}", sz)
        except Exception:
            fb = "/data/discord/fonts/dejavu/"
            return ImageFont.truetype(fb + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), sz)

    _emoji_font = ImageFont.truetype(emoji_path, 109)
    _emoji_cache = {}

    def _emoji_img(ch, px):
        key = (ch, px)
        if key in _emoji_cache:
            return _emoji_cache[key]
        canvas = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(canvas).text((8, 8), ch, font=_emoji_font, embedded_color=True)
        box = canvas.getbbox()
        if not box:
            _emoji_cache[key] = None
            return None
        crop = canvas.crop(box)
        scaled = crop.resize((px, px), Image.Resampling.LANCZOS)
        _emoji_cache[key] = scaled
        return scaled

    _EMOJI_RE = _re.compile(r"[🌀-🫿✀-➿☀-⛿️]")

    def draw_mixed(img, d, x, y, text, sz=16, bold=False, fill=(219, 222, 225), emoji_px=None):
        font = F(sz, bold)
        fb_name = "/data/discord/fonts/dejavu/" + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
        fallback = ImageFont.truetype(fb_name, sz)
        emoji_px = emoji_px or (sz + 4)
        i = 0
        cx, cy = x, y
        while i < len(text):
            if text[i] == "\ufe0f":
                i += 1
                continue
            m = _EMOJI_RE.match(text, i)
            if m:
                ch = m.group(0)
                i = m.end()
                while i < len(text) and text[i] == "\ufe0f":
                    i += 1
                im = _emoji_img(ch, emoji_px)
                if im is not None:
                    img.paste(im, (int(cx), int(cy - 1)), im)
                    cx += im.size[0] + 2
                continue
            ch = text[i]
            use = font
            # Poppins has no box-drawing │; DejaVu does.
            try:
                if ch != " " and (font.getmask(ch).size[0] < 2 or ord(ch) == 0x2502 or (0x2500 <= ord(ch) <= 0x257F)):
                    use = fallback
            except Exception:
                use = fallback
            d.text((cx, cy), ch, font=use, fill=fill)
            cx += d.textlength(ch, font=use)
            i += 1
        return cx

    W, H = 880, 520
    BG = (49, 51, 56)
    TXT = (219, 222, 225)
    MUT = (148, 155, 164)
    WHITE = (255, 255, 255)
    NAME = (88, 101, 242)
    BAR = (155, 89, 182)
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    def t(x, y, text, sz=16, bold=False, fill=TXT):
        d.text((x, y), text, font=F(sz, bold), fill=fill)

    draw_mixed(img, d, 24, 16, "#  📢│self-promo", sz=20, bold=True, fill=WHITE, emoji_px=24)
    t(24, 44, "CHAT  ·  slowmode 6 hours  ·  verified members", 13, False, MUT)
    d.line((24, 72, W - 24, 72), fill=(64, 66, 73), width=1)

    ax, ay, asz = 24, 96, 40
    avatar_path = "/workspace/grok-avatar.png"
    try:
        av = Image.open(avatar_path).convert("RGBA").resize((asz, asz), Image.Resampling.LANCZOS)
        mask = Image.new("L", (asz, asz), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, asz - 1, asz - 1), fill=255)
        img.paste(av, (ax, ay), mask)
    except Exception:
        d.ellipse((ax, ay, ax + asz, ay + asz), fill=NAME)

    t(78, 96, "Grok", 16, True, NAME)
    bx, by = 128, 98
    d.rounded_rectangle((bx, by, bx + 36, by + 16), 3, fill=(88, 101, 242))
    t(bx + 6, by + 1, "BOT", 10, True, WHITE)
    t(170, 98, "Today at 2:05 AM", 12, False, MUT)

    lines = [
        ("Share your Discord server invite here.", False),
        ("", False),
        ("Rules", True),
        ("• Only Discord server invites are allowed (discord.gg / discord.com/invite)", False),
        ("• No website links — no YouTube, TikTok, Twitch, or any other URL", False),
        ("• One post every 6 hours", False),
        ("• No scams, fake giveaways, or NSFW", False),
        ("• Invites to servers that aren't a good fit for this community will be removed", False),
    ]
    # Measure embed height
    body_h = 18 + 32  # title
    for text, bold in lines:
        body_h += 12 if not text else 26
    body_h += 44  # footer
    ex0, ey0, ex1, ey1 = 78, 128, W - 36, 128 + body_h
    d.rounded_rectangle((ex0, ey0, ex1, ey1), 8, fill=(47, 49, 54))
    d.rectangle((ex0, ey0 + 8, ex0 + 5, ey1 - 8), fill=BAR)

    px = ex0 + 22
    draw_mixed(img, d, px, ey0 + 16, "📢  Self Promo", sz=20, bold=True, fill=WHITE, emoji_px=24)
    y = ey0 + 52
    for text, bold in lines:
        if not text:
            y += 12
            continue
        t(px, y, text, 16 if bold else 15, bold, WHITE if bold else TXT)
        y += 26
    draw_mixed(img, d, px, ey1 - 32, "Ghost Squad 👻", sz=12, bold=False, fill=MUT, emoji_px=16)
    draw_mixed(img, d, 78, ey1 + 14, "📌  pinned  ·  pin notice deleted", sz=12, bold=False, fill=MUT, emoji_px=14)

    # Crop leftover canvas if the embed is shorter than H
    bottom = ey1 + 44
    if bottom < H:
        img = img.crop((0, 0, W, bottom))
    img.save(path)
    return path


def setup():
    """Create the channel, pin the rules, and write the preview PNG."""
    ch = ensure_channel()
    msg = post_and_pin_rules(ch["id"])
    preview = render_preview()
    return {"channel": ch, "rules": msg, "preview": preview}


if __name__ == "__main__":
    from bot_env import ensure_discord_tokens
    ensure_discord_tokens()
    info = setup()
    ch = info["channel"]
    print("channel", ch.get("id"), ch.get("name"), "slow", ch.get("rate_limit_per_user"),
          "parent", ch.get("parent_id"))
    print("rules", (info["rules"] or {}).get("id"))
    print("preview", info["preview"])
