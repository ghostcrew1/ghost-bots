"""/edit-message in Ghost HQ (Owner only): edit a message one of Mark's bots sent.

Paste a Discord message link (any channel in Ghost Squad 👻 or Ghost HQ). If the message was sent by Grok (or by Grok
Enforcer / Apply grok / Update Grok / DJ grok, when that bot's token is in this environment and it wrote the message) a
pop-up opens prefilled with the current text (capped at the 4000-character pop-up limit). On submit the new text is saved
with a PATCH: only the text changes, embeds and buttons stay. Embed-only messages edit the embed description instead.
Mark and anyone holding 👑 Owner skip the password; everyone else gets the usual password pop-up first (pwguard).
Works in Ghost HQ and (Mark's Dec 10, 2026 exception) in Ghost Squad 👻. In Ghost Squad only Mark and 👑 Owner may use it; everyone else
gets an ephemeral "not allowed" with no password option. In HQ behavior is unchanged. Replies are ephemeral.
Never reads, logs or prints a token.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import json, os, re, secrets, threading, time, urllib.error, urllib.request
import dapi

SQUAD = dapi.G
HQ = dapi.ADMIN_GUILD
API = "https://discord.com/api/v10"
CID_PREFIX = "editmsg:"
MODAL_MAX = 4000
CONTENT_MAX = 2000
EMBED_DESC_MAX = 4096
TTL = 1800
CMD = {"name": "edit-message", "type": 1, "dm_permission": False, "default_member_permissions": "0",
       "description": "Owner only: edit a message my bots sent (paste the message link)",
       "options": [{"type": 3, "name": "link", "description": "Message link (right-click the message > Copy Message Link)",
                    "required": True, "max_length": 200}]}
NAMES = {"edit-message"}
_LINK = re.compile(r"discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)", re.I)
# env var -> which bot. Tokens are only ever used as request headers.
_TOKEN_VARS = ("DISCORD_BOT_TOKEN", "DISCORD_MOD_BOT_TOKEN", "DISCORD_APPLY_BOT_TOKEN",
               "DISCORD_SYSTEM_BOT_TOKEN", "DISCORD_MUSIC_BOT_TOKEN")
_lock = threading.Lock()
_pending = {}      # nonce -> {uid, exp}: this person got the pop-up through the Owner/password gate
_bot_ids = {}      # env var -> bot user id (or None)


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}; d.update(kw); return d


def _new_nonce(uid):
    nonce = secrets.token_hex(6)
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if v["exp"] < now]:
            _pending.pop(k, None)
        _pending[nonce] = {"uid": str(uid), "exp": now + TTL}
    return nonce


def _is_squad_origin(inter):
    """True when the interaction was run in Ghost Squad 👻 (not retargeted from Ghost HQ)."""
    try:
        import ghost_hq
        return not ghost_hq.from_hq(inter) and str(inter.get("guild_id") or "") == SQUAD
    except Exception:
        return str(inter.get("guild_id") or "") == SQUAD


def _mark_or_owner_role(uid, inter):
    """Strict Owner check for Ghost Squad: Mark, or someone holding the 👑 Owner role. No test-account / unlock bypass."""
    if str(uid or "") == dapi.OWNER:
        return True
    try:
        import ghost_hq
        return bool(ghost_hq.has_owner_role(inter))
    except Exception:
        return False


def _owner_ok(uid, inter):
    try:
        import ghost_hq
        return ghost_hq.owner_ok(uid, inter)
    except Exception:
        return str(uid) == dapi.OWNER


def _http(token, method, path, body=None, timeout=10):
    """Raw call with one bot token. Returns (status, json_or_None). Retries once on a 429."""
    for attempt in (0, 1):
        r = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (ghost, 1.0)",
                                            "Content-Type": "application/json"})
        try:
            raw = urllib.request.urlopen(r, timeout=timeout).read()
            return 200, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            try: data = json.loads(e.read() or b"{}")
            except Exception: data = {}
            if e.code == 429 and attempt == 0:
                time.sleep(min(float(data.get("retry_after") or 1), 5)); continue
            return e.code, data
        except Exception:
            return 0, None
    return 0, None


def _tokens():
    """[(var, token)] for every bot token present in this environment (deduplicated)."""
    out, seen = [], set()
    for v in _TOKEN_VARS:
        t = os.environ.get(v) or ""
        if t and t not in seen:
            seen.add(t); out.append((v, t))
    return out


def _bot_id(var, token):
    with _lock:
        if var in _bot_ids:
            return _bot_ids[var]
    code, d = _http(token, "GET", "/users/@me")
    bid = str((d or {}).get("id") or "") or None if code == 200 else None
    with _lock:
        if bid: _bot_ids[var] = bid
    return bid


def parse_link(text):
    m = _LINK.search(str(text or ""))
    return (m.group(1), m.group(2), m.group(3)) if m else None


def locate(link):
    """-> (message, token, None) when one of our bots wrote it, else (None, None, error text)."""
    p = parse_link(link)
    if not p:
        return None, None, "That doesn't look like a Discord message link. Right-click a message > Copy Message Link."
    gid, cid, mid = p
    if gid not in (SQUAD, HQ):
        return None, None, "I can only edit messages in Ghost Squad 👻 or Ghost HQ."
    toks = _tokens()
    msg = None
    for var, t in toks:   # any of our bots may be the only one that can see that channel
        code, d = _http(t, "GET", f"/channels/{cid}/messages/{mid}")
        if code == 200 and d:
            msg = d; break
    if not msg:
        return None, None, "I couldn't read that message. Check the link, and that my bots can see that channel."
    author = str((msg.get("author") or {}).get("id") or "")
    for var, t in toks:
        if _bot_id(var, t) == author:
            return msg, t, None
    if (msg.get("author") or {}).get("bot"):
        return None, None, "That message is from a bot I can't edit as (its token isn't available here)."
    return None, None, "I can only edit messages my bots sent, not messages from people."


def _plan(msg):
    """-> (mode, text, error). mode 'content' or 'embed'."""
    content = msg.get("content") or ""
    if content:
        if len(content) > MODAL_MAX:
            return None, None, f"That message is {len(content)} characters, more than the {MODAL_MAX}-character edit box holds."
        return "content", content, None
    for e in msg.get("embeds") or []:
        if "description" in e or not e.get("fields"):
            desc = e.get("description") or ""
            if len(desc) > MODAL_MAX:
                return None, None, f"That embed text is {len(desc)} characters, more than the {MODAL_MAX}-character edit box holds, so I won't risk cutting it."
            return "embed", desc, None
    if msg.get("embeds"):
        return "embed", "", None
    return None, None, "That message has no text I can edit."


def _modal(mode, cid, mid, nonce, text, has_embeds):
    field = {"type": 4, "custom_id": "text", "label": "Message text" if mode == "content" else "Embed text",
             "style": 2, "required": not (mode == "content" and has_embeds),
             "max_length": MODAL_MAX if mode == "embed" else CONTENT_MAX}
    if text:
        field["value"] = text[:field["max_length"]]
    return {"custom_id": f"{CID_PREFIX}{mode}:{cid}:{mid}:{nonce}", "title": "Edit bot message",
            "components": [{"type": 1, "components": [field]}]}


def handle_squad_command(inter, reply, uid):
    """/edit-message run in Ghost Squad 👻: only Mark and 👑 Owner; everyone else gets an ephemeral "not allowed" and no password option."""
    if not _mark_or_owner_role(uid, inter):
        return reply(inter, eph("🚫 Only the Owner can use `/edit-message` in Ghost Squad 👻."))
    return _open(inter, reply, uid)


def _open(inter, reply, uid):
    """Find the message and open the edit pop-up immediately (type 9)."""
    opts = {o["name"]: o.get("value") for o in (inter.get("data") or {}).get("options") or []}
    msg, token, err = locate(opts.get("link"))
    if err:
        return reply(inter, eph("⚠️ " + err))
    mode, text, err = _plan(msg)
    if err:
        return reply(inter, eph("⚠️ " + err))
    return reply(inter, _modal(mode, msg["channel_id"], msg["id"], _new_nonce(uid), text, bool(msg.get("embeds"))), typ=9)


def handle_command(inter, reply, uid):
    """Slash command. pwguard has already run (Mark / 👑 Owner skip the password). Opens the modal immediately (type 9)."""
    if _is_squad_origin(inter):   # Dec 10 exception: also works in Ghost Squad, Mark / 👑 Owner only, no password
        return handle_squad_command(inter, reply, uid)
    try:
        import ghost_hq
        if not ghost_hq.from_hq(inter):
            return reply(inter, eph("🔒 That command only works in Ghost HQ or Ghost Squad 👻."))
    except Exception:
        return reply(inter, eph("🔒 That command only works in Ghost HQ or Ghost Squad 👻."))
    if not _owner_ok(uid, inter):
        return reply(inter, eph("Only the server Owner can use this command."))
    return _open(inter, reply, uid)


def _strip_ro(o):
    """Drop read-only keys Discord adds to embeds so the embed can be sent back."""
    if isinstance(o, dict):
        return {k: _strip_ro(v) for k, v in o.items() if k not in ("proxy_url", "proxy_icon_url", "width", "height", "type", "content_type", "flags")}
    if isinstance(o, list):
        return [_strip_ro(x) for x in o]
    return o


def is_submit(inter):
    return inter.get("type") == 5 and str((inter.get("data") or {}).get("custom_id") or "").startswith(CID_PREFIX)


def _value(inter):
    for row in (inter.get("data") or {}).get("components") or []:
        for c in row.get("components") or []:
            if c.get("custom_id") == "text":
                return c.get("value") or ""
    return ""


def handle_submit(inter, reply, uid):
    """Modal submit: PATCH the text (content mode) or the first embed's description (embed mode). Ephemeral confirm/error."""
    cid_full = str((inter.get("data") or {}).get("custom_id") or "")
    try:
        _, mode, cid, mid, nonce = cid_full.split(":", 4)
    except ValueError:
        return reply(inter, eph("⚠️ That edit window is no longer valid. Run `/edit-message` again."))
    with _lock:
        known = (_pending.get(nonce) or {}).get("uid") == str(uid)
    if _is_squad_origin(inter) and not _mark_or_owner_role(uid, inter):
        return reply(inter, eph("🚫 Only the Owner can edit bot messages in Ghost Squad 👻."))
    if not (known or _owner_ok(uid, inter)):
        return reply(inter, eph("⚠️ That edit window expired. Run `/edit-message` again."))
    reply(inter, {"flags": 64}, typ=5)

    def done(text):
        try: dapi.edit_original(inter, {"content": text, "allowed_mentions": {"parse": []}})
        except Exception as e: print(time.strftime("%H:%M:%S"), "edit-message follow-up failed", type(e).__name__, flush=True)

    msg, token, err = None, None, None
    for gid in (HQ, SQUAD):
        msg, token, err = locate(f"https://discord.com/channels/{gid}/{cid}/{mid}")
        if msg: break
    if not msg:
        return done("⚠️ " + (err or "I couldn't find that message any more."))
    gid = HQ if _is_hq_channel(cid) else SQUAD
    new = _value(inter)
    if mode == "content":
        if len(new) > CONTENT_MAX:
            return done(f"⚠️ A message can hold {CONTENT_MAX} characters; that is {len(new)}. Nothing was changed.")
        if not new.strip() and not msg.get("embeds"):
            return done("⚠️ The message would be empty. Nothing was changed.")
        body = {"content": new, "allowed_mentions": {"parse": []}}   # embeds + buttons are left alone
    else:
        embeds = _strip_ro(msg.get("embeds") or [])
        idx = next((i for i, e in enumerate(msg.get("embeds") or []) if "description" in e or not e.get("fields")), 0)
        if not embeds:
            return done("⚠️ That message no longer has an embed. Nothing was changed.")
        if len(new) > EMBED_DESC_MAX:
            return done(f"⚠️ Embed text can hold {EMBED_DESC_MAX} characters; that is {len(new)}. Nothing was changed.")
        embeds[idx]["description"] = new
        body = {"embeds": embeds, "allowed_mentions": {"parse": []}}   # content + buttons are left alone
    code, d = _http(token, "PATCH", f"/channels/{cid}/messages/{mid}", body)
    url = f"https://discord.com/channels/{gid}/{cid}/{mid}"
    if code != 200:
        return done(f"⚠️ Discord wouldn't take the edit (HTTP {code}). Nothing was changed.")
    with _lock:
        _pending.pop(nonce, None)
    try:
        import admin_log
        who = "the Owner" if str(uid) == dapi.OWNER else f"<@{uid}>"
        admin_log.activity(f"✏️ {who} edited a bot message in <#{cid}>: {url}", admin_log.ORANGE)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "edit-message log failed", type(e).__name__, flush=True)
    return done(f"✅ Edited. {url}")


def _is_hq_channel(cid):
    try:
        import names
        return names.is_hq_channel(cid)
    except Exception:
        return False
