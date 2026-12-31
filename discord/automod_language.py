"""Grok Enforcer language filter for Ghost Squad text and VC chat.

Discord's built-in AutoMod is turned off (rules are disabled, not deleted).
Grok Enforcer scans MESSAGE_CREATE in Ghost Squad, deletes profanity, sexual
content, slurs, and common obfuscated spellings, records a warning, posts a
short line to Ghost HQ, and issues a 15-minute timeout after 3 blocked
messages in 1 hour. Admin and Moderator are exempt. Bots are skipped.

The 👑 Owner is never punished. Enforcer permanently watches MESSAGE_CREATE
from the Owner (user id 1516119617980989466) in Ghost Squad only — no toggle,
no expiry. A match DMs him a 🧪 test confirmation with the exact word and why
it was caught; that DM is deleted after 1 minute (pending deletions survive a
restart). Enforcer never warns, records, times out, or deletes his server
message, and it does not post Owner tests to the HQ activity log.

sync_rules() never creates or re-enables Discord AutoMod rules; if a language
rule is found enabled, it is disabled. AUTO_MODERATION_ACTION_EXECUTION is
still handled (and deduped) in case a rule is turned back on by hand.

Never prints tokens. Load them with:
    from bot_env import ensure_discord_tokens; ensure_discord_tokens()
"""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

import profanity_words as PW
import filter_data as _FD  # private lists in state file filter_lists.json

D = "/data/discord"
G = "1465029066401779815"
HQ = "1577836105427066923"
API = "https://discord.com/api/v10"

OWNER_USER = "1516119617980989466"
OWNER_ROLE = "1577842508099100813"   # not exempt — Mark tests the filter himself
ADMIN_ROLE = "1477990595736899634"
MOD_ROLE = "1572407906169782353"     # 🛡️ Moderator (not the typo 1572406906169782353)
HELPER_ROLE = "1572407907427815599"

# Integration / bot roles on Ghost Squad (AutoMod already skips bots; exempt anyway)
BOT_ROLES = (
    "1572387840774381639",  # Grok
    "1572676899744915602",  # Grok Enforcer
    "1572668405583057082",  # Update Grok
    "1577526224954069097",  # DISBOARD.org
    "1577534749906305087",  # Discord Me
    "1577541626765770785",  # Music grok
    "1578590735593377795",  # Top.gg
    "1578616466507571262",  # Apply grok
)

EXEMPT_ROLES = (ADMIN_ROLE, MOD_ROLE) + BOT_ROLES  # never Owner, Helper, or member

ALERTS = "1577838639394721892"  # Ghost Squad #🚨│automod-alerts (same-guild only; AutoMod cannot target HQ)
PRESET_RULE = "Grok • Block bad language"
KEYWORD_RULE = "Grok • Block profanity spellings"
LANGUAGE_RULE_NAMES = frozenset({PRESET_RULE, KEYWORD_RULE})
SPAM_RULE_NAMES = frozenset({"Grok • Block spam", "Block Mention Spam",
                             "Assistance • Anti Links", "Assistance • Anti Invites"})

CUSTOM_MESSAGE = "Watch your language — Ghost Squad keeps it clean 👻"
SOURCE = "automod_language"
WINDOW_SEC = 3600
ESCALATE_AT = 3
TIMEOUT_SEC = 15 * 60
BLOCK_ACTION = 1
ALERT_ACTION = 2
TRIGGER_KEYWORD = 1
TRIGGER_PRESET = 4
PRESET_PROFANITY, PRESET_SEXUAL, PRESET_SLURS = 1, 2, 3

# Literal obfuscations the keyword-preset filter often misses (middle * is a character, not a wildcard).
PROFANITY_KEYWORDS = list(_FD.get("automod_language", "PROFANITY_KEYWORDS", []))

# Up to 10 regexes for spaced / punctuated spellings the preset may miss.
PROFANITY_REGEX = list(_FD.get("automod_language", "PROFANITY_REGEX", []))

# Local stand-in for Discord's private keyword-preset lists (profanity / sexual / slurs).
# Used only to catch the Owner's messages, which AutoMod never scans.
PROFANITY_WORDS = frozenset(_FD.get("automod_language", "PROFANITY_WORDS", []))
SEXUAL_WORDS = frozenset(_FD.get("automod_language", "SEXUAL_WORDS", []))
SLUR_WORDS = frozenset(_FD.get("automod_language", "SLUR_WORDS", []))

DM_TTL = 60  # Owner test DMs auto-delete after 1 minute
PENDING_FILE = f"{D}/owner_test_dms.json"

_seen = {}  # dedupe_key -> monotonic ts
_chan_names = {}  # channel_id -> (expires, name)
_live_keywords = None  # None = use PROFANITY_KEYWORDS
_live_regexes = None
_delete_worker_started = False
_pending_lock = threading.Lock()


def mask_keyword(word):
    """Mask a matched word for logs and DMs: fuck -> f**k. Empty -> 'blocked language'."""
    w = "".join(ch for ch in str(word or "") if ch not in "\n\r\t")
    w = w.strip().strip("\"'`")
    if not w:
        return "blocked language"
    if len(w) == 1:
        return "*"
    if len(w) == 2:
        return w[0] + "*"
    return w[0] + ("*" * (len(w) - 2)) + w[-1]


def is_language_rule(name):
    return (name or "") in LANGUAGE_RULE_NAMES


def is_spam_or_other_rule(name):
    return (name or "") in SPAM_RULE_NAMES


def should_handle(event):
    """True only for a language-rule BLOCK on Ghost Squad (skips alert-only + spam rules)."""
    if not event:
        return False
    gid = str(event.get("guild_id") or "")
    if gid and gid != G:
        return False
    action = event.get("action") or {}
    if int(action.get("type") or 0) != BLOCK_ACTION:
        return False
    name = event.get("rule_name") or ""
    if name and is_spam_or_other_rule(name):
        return False
    if name and not is_language_rule(name):
        return False
    trig = int(event.get("rule_trigger_type") or 0)
    if not name and trig not in (TRIGGER_KEYWORD, TRIGGER_PRESET):
        return False
    return True


def _dedupe_key(event):
    mid = str(event.get("message_id") or "")
    if mid:
        return "m:" + mid
    return "x:" + "|".join((
        str(event.get("user_id") or ""),
        str(event.get("channel_id") or ""),
        str(event.get("rule_id") or ""),
        str(event.get("matched_keyword") or event.get("matched_content") or event.get("content") or "")[:80],
    ))


def already_seen(event, now=None, ttl=120):
    key = _dedupe_key(event)
    now = time.monotonic() if now is None else now
    # drop stale
    stale = [k for k, t in _seen.items() if now - t > ttl]
    for k in stale:
        _seen.pop(k, None)
    if key in _seen:
        return True
    _seen[key] = now
    return False


def reset():
    """Clear in-memory dedupe + channel cache. For tests. Does not touch the pending-DM file."""
    _seen.clear()
    _chan_names.clear()


def _token(kind="mod"):
    from bot_env import ensure_discord_tokens
    ensure_discord_tokens()
    if kind == "main":
        return os.environ.get("DISCORD_BOT_TOKEN") or ""
    return os.environ.get("DISCORD_MOD_BOT_TOKEN") or os.environ.get("DISCORD_BOT_TOKEN") or ""


def _api(method, path, body=None, *, kind="mod", reason=None, timeout=15):
    tok = _token(kind)
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": "Bot " + tok,
        "User-Agent": "GhostBot (local, 1.0)",
        "Content-Type": "application/json",
    }
    if reason:
        headers["X-Audit-Log-Reason"] = reason[:512]
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:400]
        return e.code, raw
    except Exception as e:
        return 0, type(e).__name__


def channel_name(channel_id, api=_api):
    """Plain channel name without the #, cached ~10 minutes. Empty if unknown."""
    cid = str(channel_id or "")
    if not cid:
        return ""
    now = time.time()
    hit = _chan_names.get(cid)
    if hit and hit[0] > now:
        return hit[1]
    code, data = api("GET", f"/channels/{cid}", kind="mod")
    name = ""
    if code == 200 and isinstance(data, dict):
        name = (data.get("name") or "").strip()
    if not name and code != 200:
        code, data = api("GET", f"/channels/{cid}", kind="main")
        if code == 200 and isinstance(data, dict):
            name = (data.get("name") or "").strip()
    _chan_names[cid] = (now + 600, name)
    return name


def _who(uid):
    try:
        import names
        return names.who(uid)
    except Exception:
        return f"<@{uid}>"


def _record(uid, kind, reason, **extra):
    import member_records as MR
    return MR.add(uid, kind, reason, "Grok Enforcer", source=SOURCE, **extra)


# Voice (voice_mod.py, source='voice') and text AutoMod share the 3-in-1-hour window both ways.
LANG_SOURCES = (SOURCE, "voice")


def language_hits(uid, now, events=None, window=WINDOW_SEC):
    """Count language-filter warnings for this user in the rolling window (text AutoMod + voice)."""
    if events is None:
        import member_records as MR
        events = MR.events(uid)
    n = 0
    for e in events or []:
        if e.get("kind") == "warning" and e.get("source") in LANG_SOURCES and now - float(e.get("ts") or 0) <= window:
            n += 1
    return n


def recent_language_timeout(uid, now, events=None, within=TIMEOUT_SEC):
    if events is None:
        import member_records as MR
        events = MR.events(uid)
    for e in events or []:
        if e.get("kind") == "timeout" and e.get("source") in LANG_SOURCES and now - float(e.get("ts") or 0) <= within:
            return True
    return False


def active_keywords():
    return list(_live_keywords if _live_keywords is not None else PROFANITY_KEYWORDS)


def active_regexes():
    return list(_live_regexes if _live_regexes is not None else PROFANITY_REGEX)


def _preset_words():
    """Profanity / sexual / slur sets, merged with helper_timeout lists when available."""
    prof = set(PROFANITY_WORDS)
    sexual = set(SEXUAL_WORDS)
    slurs = set(SLUR_WORDS)
    try:
        import helper_timeout as HT
        slurs |= set(getattr(HT, "STRONG_SLURS", ()) or ())
        soft = set(getattr(HT, "SOFT_PROFANITY", ()) or ())
        prof |= soft
    except Exception:
        pass
    # Prefer the more specific label when a word appears in more than one set.
    prof -= sexual
    prof -= slurs
    sexual -= slurs
    return slurs, sexual, prof


def _clean_word(word):
    """Exact word for the Owner DM only. No mentions, no newlines, capped length."""
    w = "".join(ch for ch in str(word or "") if ch not in "\n\r\t")
    w = w.strip().strip("\"'`")
    w = w.replace("@", "")
    return w[:80]


def _keyword_hit(text, pat):
    """Discord-style keyword match: * wildcards only at the start and/or end; other * are literal."""
    if not text or not pat:
        return None
    p = str(pat)
    start_wc = p.startswith("*")
    end_wc = p.endswith("*") and len(p) > 1
    core = p[1 if start_wc else 0: (-1 if end_wc else len(p))]
    if not core:
        return None
    tl, cl = text.lower(), core.lower()
    i = tl.find(cl)
    if i < 0:
        return None
    return text[i:i + len(core)]



def scan_content(text):
    """Return {'word', 'reason'} if text would trip the language filter, else None.

    Uses the shared list in profanity_words.py (same source as VC Guard), plus any
    alphanumeric live AutoMod keyword extras. Reason is 'profanity', 'sexual content',
    or 'a slur'. The 'word' is the exact surface span (for the Owner-test DM).
    """
    extras = []
    try:
        extras = [k for k in active_keywords() if k and str(k).isalpha()]
    except Exception:
        extras = []
    return PW.scan_content(text, extra=extras)


def classify_match(word=None, content=None, rule_name=""):
    """Label a match for the Owner DM (scan content first, then the matched word)."""
    for src in (content, word):
        if src:
            hit = scan_content(src)
            if hit:
                return hit
    return {"word": _clean_word(word) or "blocked language", "reason": "profanity"}


def refresh_from_rules(rules=None, api=None):
    """Load keyword_filter + regex_patterns from the live 'Grok • Block profanity spellings' rule."""
    global _live_keywords, _live_regexes
    rules = rules if rules is not None else list_rules(api)
    ids = []
    for r in rules or []:
        name = r.get("name") or ""
        if name in LANGUAGE_RULE_NAMES and r.get("id"):
            ids.append(r.get("id"))
        if name != KEYWORD_RULE:
            continue
        meta = r.get("trigger_metadata") or {}
        kws = [k for k in (meta.get("keyword_filter") or []) if k]
        rxs = [x for x in (meta.get("regex_patterns") or []) if x]
        if kws:
            _live_keywords = list(kws)
        if rxs:
            _live_regexes = list(rxs)
    if ids:
        remember_rule_ids(ids)
    return {"keywords": len(active_keywords()), "regexes": len(active_regexes()), "ids": list(ids)}


def owner_dm_text(channel, word, reason="profanity", place=None):
    """Owner-only test DM. The exact word appears only here, unmasked.

    place: optional preformatted location (e.g. '🔊 Chill VC' for voice). Default is '#channel'.
    """
    ch = place if place is not None else (f"#{channel}" if channel else "a channel")
    w = _clean_word(word) or "blocked language"
    why = reason or "profanity"
    return (f'🧪 Caught it: you said "{w}" in {ch} — that\'s blocked as {why}. '
            "As the Owner you weren't warned or timed out. This DM deletes in 1 minute.")


def _pending_load():
    try:
        with open(PENDING_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {"pending": []}
    except FileNotFoundError:
        return {"pending": []}
    except Exception:
        return {"pending": []}


def _pending_save(d):
    tmp = PENDING_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PENDING_FILE)


def schedule_dm_delete(channel_id, message_id, now=None, ttl=DM_TTL, via=None):
    """Persist a pending Owner-test DM deletion so a restart still deletes it."""
    cid, mid = str(channel_id or ""), str(message_id or "")
    if not cid or not mid:
        return False
    now = time.time() if now is None else float(now)
    with _pending_lock:
        lockf = open(PENDING_FILE + ".lock", "w")
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX)
            d = _pending_load()
            pending = [p for p in (d.get("pending") or []) if not (str(p.get("channel_id")) == cid and str(p.get("message_id")) == mid)]
            entry = {"channel_id": cid, "message_id": mid, "delete_at": now + float(ttl)}
            if via:
                entry["via"] = via
            pending.append(entry)
            d["pending"] = pending
            _pending_save(d)
        finally:
            try:
                fcntl.flock(lockf, fcntl.LOCK_UN)
            finally:
                lockf.close()
    return True


def process_due_deletes(now=None, api=None):
    """Delete any Owner-test DMs whose time is up. Returns how many were removed from the queue."""
    now = time.time() if now is None else float(now)
    api = api or _api
    done = 0
    with _pending_lock:
        lockf = open(PENDING_FILE + ".lock", "w")
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX)
            d = _pending_load()
            keep = []
            for p in d.get("pending") or []:
                cid, mid = str(p.get("channel_id") or ""), str(p.get("message_id") or "")
                if not cid or not mid:
                    done += 1
                    continue
                if float(p.get("delete_at") or 0) > now:
                    keep.append(p)
                    continue
                if p.get("via") == "ghost_alerts" and api is _api:
                    import ghost_alerts  # Ghost Alerts deletes its own DM
                    code, _body = ghost_alerts.req("DELETE", f"/channels/{cid}/messages/{mid}")
                else:
                    code, _body = api("DELETE", f"/channels/{cid}/messages/{mid}", kind="mod")
                if code in (200, 204, 404):
                    done += 1
                else:
                    # Keep and retry later (rate limit, outage). 403 = drop so we don't loop forever.
                    if code in (403, 400):
                        done += 1
                    else:
                        keep.append(p)
            d["pending"] = keep
            _pending_save(d)
        finally:
            try:
                fcntl.flock(lockf, fcntl.LOCK_UN)
            finally:
                lockf.close()
    return done


def start_delete_worker():
    """Background loop: delete due Owner-test DMs every few seconds. Idempotent."""
    global _delete_worker_started
    if _delete_worker_started:
        return
    _delete_worker_started = True

    def loop():
        while True:
            try:
                process_due_deletes()
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "owner test dm cleanup error", type(e).__name__, flush=True)
            time.sleep(5)

    threading.Thread(target=loop, daemon=True).start()


def send_owner_test_dm(channel_name, word, reason, *, api=None, dm=None, now=None, place=None):
    """DM the Owner the test confirmation and schedule a 1-minute delete. Never logs the word."""
    text = owner_dm_text(channel_name, word, reason, place=place)
    scheduled = False
    info = None
    if dm is not None:
        info = dm(OWNER_USER, text)
        ok = bool(info)
        if isinstance(info, dict) and info.get("message_id"):
            scheduled = schedule_dm_delete(info.get("channel_id"), info.get("message_id"), now=now)
    elif api is None:
        # Live Owner test DM comes from Ghost Alerts (Dec 14, 2026); failures are logged, no fallback.
        # Unit tests must never DM Mark (Dec 19, 2026): they mocked the wrong sender and sent real alerts.
        import sys
        if "unittest" in sys.modules or "pytest" in sys.modules:
            return {"ok": False, "text": text, "scheduled": False, "info": None, "blocked": "test"}
        import ghost_alerts
        m = ghost_alerts.notify_mark(text)
        info = {"ok": bool(m), "channel_id": (m or {}).get("channel_id"), "message_id": (m or {}).get("id"), "via": "ghost_alerts"}
        ok = bool(m)
        if ok and info.get("message_id"):
            scheduled = schedule_dm_delete(info.get("channel_id"), info.get("message_id"), now=now, via="ghost_alerts")
    else:
        info = _dm_user(OWNER_USER, text, api=api)
        ok = bool(info and info.get("ok"))
        if ok and info.get("message_id"):
            scheduled = schedule_dm_delete(info.get("channel_id"), info.get("message_id"), now=now)
    return {"ok": ok, "text": text, "scheduled": scheduled, "info": info}


def message_content(msg, api=None):
    """Gateway content, or REST fetch (main bot as fallback) when the content intent is off."""
    if not msg:
        return ""
    content = msg.get("content") or ""
    if content:
        return content
    cid, mid = str(msg.get("channel_id") or ""), str(msg.get("id") or "")
    if not cid or not mid:
        return ""
    api = api or _api
    for kind in ("mod", "main"):
        code, data = api("GET", f"/channels/{cid}/messages/{mid}", kind=kind)
        if code == 200 and isinstance(data, dict) and data.get("content"):
            return data.get("content") or ""
    return ""


def member_is_exempt(msg):
    """True if the author is a bot/webhook or holds an exempt role (Admin, Mod, bot roles)."""
    if not msg:
        return False
    author = msg.get("author") or {}
    if author.get("bot") or msg.get("webhook_id"):
        return True
    roles = {str(r) for r in ((msg.get("member") or {}).get("roles") or [])}
    return bool(roles & set(_exempt_roles()))


def on_squad_message(msg, *, api=None, record=None, who=None,
                     log_activity=None, log_ban=None, lookup_channel=None,
                     dm=None, now=None, prior_events=None):
    """Grok Enforcer language filter on Ghost Squad MESSAGE_CREATE.

    Deletes the bad message, records a warning, posts to HQ, and times out after
    3 hits in 1 hour. Admin, Moderator, and bots are exempt. The Owner is routed
    to on_owner_message (test DM only; message is never deleted).
    """
    out = {
        "handled": False, "skipped": None, "owner_test": False, "warned": False,
        "timed_out": False, "deleted": False, "dm": None, "hq": None,
        "masked": None, "uid": None,
    }
    try:
        if not msg:
            out["skipped"] = "empty"
            return out
        author = msg.get("author") or {}
        uid = str(author.get("id") or "")
        out["uid"] = uid
        gid = str(msg.get("guild_id") or "")
        # The Owner is watched in Ghost Squad AND Ghost HQ (log-only thread + 🧪 DM; never deleted or punished).
        if uid == OWNER_USER and gid in (G, HQ) and not author.get("bot") and not msg.get("webhook_id"):
            owner_out = on_owner_message(msg, api=api, dm=dm, lookup_channel=lookup_channel, now=now)
            for k, v in out.items():
                owner_out.setdefault(k, v)
            return owner_out
        if gid != G:
            out["skipped"] = "not squad"
            return out
        if author.get("bot") or msg.get("webhook_id"):
            out["skipped"] = "bot"
            return out
        if member_is_exempt(msg):
            out["skipped"] = "exempt"
            return out
        prod_default = api is None and dm is None and record is None   # real gateway call (tests inject these)
        api = api or _api
        content = message_content(msg, api=api)
        hit = scan_content(content)
        if not hit:
            out["skipped"] = "clean"
            return out
        event = {
            "message_id": msg.get("id") or "",
            "user_id": uid,
            "channel_id": msg.get("channel_id") or "",
            "content": content,
            "matched_keyword": hit["word"],
        }
        if already_seen(event):
            out["skipped"] = "duplicate"
            return out
        mid, cid = str(msg.get("id") or ""), str(msg.get("channel_id") or "")
        if prod_default:   # 🗂️ archive the caught message into the member's HQ case thread BEFORE it is deleted
            try:
                import case_purge
                case_purge.log_filter_hit(dict(msg, content=content), f"language filter ({hit['word']})",
                                          channel_name=channel_name(cid, api=api) if cid else None)
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "case archive error", type(e).__name__, flush=True)
        if mid and cid:
            code, _body = api("DELETE", f"/channels/{cid}/messages/{mid}", kind="mod")
            if code not in (200, 201, 204, 404):
                code, _body = api("DELETE", f"/channels/{cid}/messages/{mid}", kind="main")
            out["deleted"] = code in (200, 201, 204, 404)
        masked = mask_keyword(hit["word"])
        out["masked"] = masked
        lookup_channel = lookup_channel or (lambda c: channel_name(c, api=api))
        ch_name = lookup_channel(cid) if cid else ""
        notice = CUSTOM_MESSAGE
        if ch_name:
            notice = f"{CUSTOM_MESSAGE} Your message in #{ch_name} was removed."
        else:
            notice = f"{CUSTOM_MESSAGE} Your message was removed."
        if dm:
            sent_ok = bool(dm(uid, notice))
            out["dm"] = notice
            out["dm_ok"] = sent_ok
        else:
            sent = _dm_user(uid, notice, api=api)
            out["dm"] = notice
            out["dm_ok"] = sent.get("ok")

        record = record or _record
        who = who or _who
        now = time.time() if now is None else float(now)
        ev = record(uid, "warning", f"language filter ({masked})",
                    keyword=masked, channel=cid or None, rule="Grok Enforcer language filter")
        out["warned"] = True
        out["handled"] = True
        label = who(uid)
        hq = block_log_text(label, ch_name, masked)
        out["hq"] = hq
        if log_activity:
            log_activity(hq)
        else:
            _hq_activity(hq)

        events = prior_events
        if events is not None:
            events = list(events)
            if ev and isinstance(ev, dict):
                events.append(ev)
        elif record is _record:
            try:
                import member_records as MR
                events = MR.events(uid)
            except Exception:
                events = None
        hits = language_hits(uid, now, events=events) if events is not None else 0
        if hits >= ESCALATE_AT and not recent_language_timeout(uid, now, events=events):
            until = (datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
                     + datetime.timedelta(seconds=TIMEOUT_SEC)).isoformat()
            reason = "Language filter: 3 blocked messages in 1 hour"
            code, _body = api("PATCH", f"/guilds/{G}/members/{uid}",
                              {"communication_disabled_until": until},
                              kind="mod", reason=reason)
            if code not in (200, 201, 204):
                code, _body = api("PATCH", f"/guilds/{G}/members/{uid}",
                                  {"communication_disabled_until": until},
                                  kind="main", reason=reason)
            if code in (200, 201, 204):
                record(uid, "timeout", reason, duration="15m")
                out["timed_out"] = True
                tlog = timeout_log_text(label, masked)
                out["timeout_hq"] = tlog
                if log_ban:
                    log_ban(tlog)
                else:
                    _hq_ban(tlog)
        return out
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "language filter error", type(e).__name__, flush=True)
        out["skipped"] = "error"
        return out


def on_owner_message(msg, *, api=None, dm=None, lookup_channel=None, now=None):
    """Permanent Owner-only language check on Ghost Squad MESSAGE_CREATE.

    Only the Owner's user id is watched (Ghost Squad and Ghost HQ), with no toggle or expiry.
    A match DMs him and logs the exact message into his HQ case thread. It never warns,
    records, times out, or deletes the server message.
    """
    out = {"handled": False, "skipped": None, "owner_test": False, "dm": None, "uid": None}
    try:
        if not msg:
            out["skipped"] = "empty"
            return out
        gid = str(msg.get("guild_id") or "")
        if gid not in (G, HQ):
            out["skipped"] = "not squad"
            return out
        author = msg.get("author") or {}
        uid = str(author.get("id") or "")
        out["uid"] = uid
        if uid != OWNER_USER:
            out["skipped"] = "not owner"
            return out
        if author.get("bot"):
            out["skipped"] = "bot"
            return out
        event = {"message_id": msg.get("id") or "", "user_id": uid,
                 "channel_id": msg.get("channel_id") or "", "content": msg.get("content") or ""}
        if already_seen(event):
            out["skipped"] = "duplicate"
            return out
        prod_default = api is None and dm is None
        api = api or _api
        content = message_content(msg, api=api)
        hit = scan_content(content)
        if not hit:
            # Not a language hit: drop the dedupe key so a later edit isn't blocked... we don't
            # listen for edits. Clearing isn't necessary. Leave it so retries of the same id stay quiet.
            out["skipped"] = "clean"
            return out
        ch_name = ""
        if lookup_channel:
            ch_name = lookup_channel(msg.get("channel_id")) or ""
        elif msg.get("channel_id"):
            ch_name = channel_name(msg.get("channel_id"), api=api)
        if prod_default:   # 🗂️ Owner gets his own case thread: exactly what he said, channel + time. Log only.
            try:
                import case_purge
                case_purge.log_filter_hit(dict(msg, content=content), f"language filter ({hit['word']})",
                                          channel_name=ch_name or None, deleted=False)
            except Exception as e:
                print(time.strftime("%H:%M:%S"), "case archive error", type(e).__name__, flush=True)
        sent = send_owner_test_dm(ch_name, hit["word"], hit["reason"], api=api, dm=dm, now=now)
        out["handled"] = True
        out["owner_test"] = True
        out["dm"] = sent["text"]
        out["word"] = hit["word"]
        out["reason"] = hit["reason"]
        out["scheduled"] = sent["scheduled"]
        out["dm_ok"] = sent["ok"]
        return out
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "owner language test error", type(e).__name__, flush=True)
        out["skipped"] = "error"
        return out


def block_log_text(who, channel, masked):
    ch = f"#{channel}" if channel else "a channel"
    return f"🔇 Language filter blocked {who} in {ch} for `{masked}`."


def timeout_log_text(who, masked):
    return (f"⏱️ {who} got a 15-minute timeout — 3 language-filter blocks in 1 hour"
            + (f" (latest: `{masked}`)." if masked else "."))


def handle_execution(event, *, now=None, api=None, record=None, who=None,
                     log_activity=None, log_ban=None, lookup_channel=None, dm=None,
                     prior_events=None):
    """Process one AUTO_MODERATION_ACTION_EXECUTION payload. Returns a result dict. Never raises.

    prior_events: optional list of member-record events (tests, or a caller that already loaded them).
    When provided, escalation is computed from this list plus the warning just recorded.
    """
    api = api or _api
    record = record or _record
    who = who or _who
    lookup_channel = lookup_channel or (lambda cid: channel_name(cid, api=api))
    now = time.time() if now is None else float(now)
    out = {
        "handled": False, "skipped": None, "owner_test": False, "warned": False,
        "timed_out": False, "dm": None, "hq": None, "masked": None, "uid": None,
    }
    try:
        if not should_handle(event):
            out["skipped"] = "not a language block"
            return out
        # Known language rule ids are optional; if rule_name is missing, only accept our trigger types
        # when the caller already filtered, or when rule_id was recorded. should_handle already
        # rejects spam trigger types.
        name = event.get("rule_name") or ""
        if not name:
            # Without a name, require the rule_id to have been seen as a language rule, or
            # trigger_type keyword/preset. To avoid counting random keyword rules (anti-links /
            # anti-invites are trigger 1 too), require rule_name OR rule_id in known set.
            rid = str(event.get("rule_id") or "")
            if rid and rid in known_language_rule_ids():
                pass
            else:
                out["skipped"] = "unknown language rule"
                return out
        uid = str(event.get("user_id") or "")
        out["uid"] = uid
        if not uid:
            out["skipped"] = "no user"
            return out
        if already_seen(event):
            out["skipped"] = "duplicate"
            return out
        raw = event.get("matched_keyword") or event.get("matched_content") or ""
        masked = mask_keyword(raw)
        out["masked"] = masked
        ch_name = lookup_channel(event.get("channel_id")) if event.get("channel_id") else ""

        if uid == OWNER_USER:
            hit = classify_match(raw, content=event.get("content") or "", rule_name=name)
            sent = send_owner_test_dm(ch_name, hit["word"], hit["reason"], api=api, dm=dm, now=now)
            out["handled"] = True
            out["owner_test"] = True
            out["dm"] = sent["text"]
            out["dm_ok"] = sent["ok"]
            out["scheduled"] = sent["scheduled"]
            out["word"] = hit["word"]
            out["reason"] = hit["reason"]
            # Never warn, record, time out, delete his message, or post an HQ log for the Owner.
            return out

        ev = record(uid, "warning", f"language filter ({masked})",
                    keyword=masked, channel=str(event.get("channel_id") or "") or None,
                    rule=name or None)
        out["warned"] = True
        out["handled"] = True
        label = who(uid)
        hq = block_log_text(label, ch_name, masked)
        out["hq"] = hq
        if log_activity:
            log_activity(hq)
        else:
            _hq_activity(hq)

        events = prior_events
        if events is not None:
            events = list(events)
            if ev and isinstance(ev, dict):
                events.append(ev)
        elif record is _record:
            try:
                import member_records as MR
                events = MR.events(uid)
            except Exception:
                events = None
        hits = language_hits(uid, now, events=events) if events is not None else 0
        if hits >= ESCALATE_AT and not recent_language_timeout(uid, now, events=events):
            until = (datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
                     + datetime.timedelta(seconds=TIMEOUT_SEC)).isoformat()
            reason = "Language filter: 3 blocked messages in 1 hour"
            code, _body = api("PATCH", f"/guilds/{G}/members/{uid}",
                              {"communication_disabled_until": until},
                              kind="mod", reason=reason)
            if code not in (200, 201, 204):
                code, _body = api("PATCH", f"/guilds/{G}/members/{uid}",
                                  {"communication_disabled_until": until},
                                  kind="main", reason=reason)
            if code in (200, 201, 204):
                record(uid, "timeout", reason, duration="15m")
                out["timed_out"] = True
                tlog = timeout_log_text(label, masked)
                out["timeout_hq"] = tlog
                if log_ban:
                    log_ban(tlog)
                else:
                    _hq_ban(tlog)
        return out
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "automod language error", type(e).__name__, flush=True)
        out["skipped"] = "error"
        return out


_KNOWN_IDS = set()


def known_language_rule_ids():
    return set(_KNOWN_IDS)


def remember_rule_ids(ids):
    _KNOWN_IDS.clear()
    _KNOWN_IDS.update(str(i) for i in ids if i)


def _dm_user(uid, text, api=_api):
    code, ch = api("POST", "/users/@me/channels", {"recipient_id": str(uid)}, kind="mod")
    if not (code in (200, 201) and isinstance(ch, dict) and ch.get("id")):
        return {"ok": False}
    c2, msg = api("POST", f"/channels/{ch['id']}/messages",
                  {"content": text, "allowed_mentions": {"parse": []}}, kind="mod")
    mid = msg.get("id") if isinstance(msg, dict) else None
    return {"ok": c2 in (200, 201), "channel_id": ch["id"], "message_id": mid}


def _hq_activity(text):
    try:
        import admin_log
        admin_log.activity_bg(text, admin_log.ORANGE)
    except Exception:
        pass


def _hq_ban(text):
    try:
        import admin_log
        admin_log.log_ban_bg(text, admin_log.ORANGE)
    except Exception:
        pass


def on_gateway_event(event):
    """Entry point from mod_gateway.py. Safe to call from a background thread."""
    try:
        return handle_execution(event)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "automod language error", type(e).__name__, flush=True)
        return {"handled": False, "skipped": "error"}


def _actions():
    return [
        {"type": BLOCK_ACTION, "metadata": {"custom_message": CUSTOM_MESSAGE}},
        {"type": ALERT_ACTION, "metadata": {"channel_id": ALERTS}},
    ]


def _exempt_roles():
    # Defensive: never put Owner or Helper in the list even if a caller mutates EXEMPT_ROLES.
    out = []
    for rid in EXEMPT_ROLES:
        if str(rid) in (OWNER_ROLE, HELPER_ROLE, OWNER_USER):
            continue
        out.append(str(rid))
    return out


def _same_roles(have, want):
    return set(str(x) for x in (have or [])) == set(str(x) for x in (want or []))


def _rule_needs_update(rule, want):
    if (rule.get("name") != want["name"]
            or not rule.get("enabled")
            or int(rule.get("event_type") or 0) != 1
            or int(rule.get("trigger_type") or 0) != want["trigger_type"]
            or not _same_roles(rule.get("exempt_roles"), want["exempt_roles"])
            or list(rule.get("exempt_channels") or []) != list(want.get("exempt_channels") or [])):
        return True
    actions = rule.get("actions") or []
    want_actions = want["actions"]
    if len(actions) != len(want_actions):
        return True
    for a, b in zip(actions, want_actions):
        if int(a.get("type") or 0) != int(b["type"]):
            return True
        am, bm = a.get("metadata") or {}, b.get("metadata") or {}
        if b["type"] == BLOCK_ACTION and (am.get("custom_message") or "") != (bm.get("custom_message") or ""):
            return True
        if b["type"] == ALERT_ACTION and str(am.get("channel_id") or "") != str(bm.get("channel_id") or ""):
            return True
    meta = rule.get("trigger_metadata") or {}
    wmeta = want.get("trigger_metadata") or {}
    if want["trigger_type"] == TRIGGER_PRESET:
        if sorted(meta.get("presets") or []) != sorted(wmeta.get("presets") or []):
            return True
    if want["trigger_type"] == TRIGGER_KEYWORD:
        if sorted(meta.get("keyword_filter") or []) != sorted(wmeta.get("keyword_filter") or []):
            return True
        if sorted(meta.get("regex_patterns") or []) != sorted(wmeta.get("regex_patterns") or []):
            return True
    return False


def preset_body():
    return {
        "name": PRESET_RULE,
        "event_type": 1,
        "trigger_type": TRIGGER_PRESET,
        "enabled": False,
        "exempt_roles": _exempt_roles(),
        "exempt_channels": [],
        "trigger_metadata": {"presets": [PRESET_PROFANITY, PRESET_SEXUAL, PRESET_SLURS], "allow_list": []},
        "actions": _actions(),
    }


def keyword_body():
    return {
        "name": KEYWORD_RULE,
        "event_type": 1,
        "trigger_type": TRIGGER_KEYWORD,
        "enabled": False,
        "exempt_roles": _exempt_roles(),
        "exempt_channels": [],
        "trigger_metadata": {
            "keyword_filter": list(PROFANITY_KEYWORDS),
            "regex_patterns": list(PROFANITY_REGEX),
            "allow_list": [],
        },
        "actions": _actions(),
    }


def list_rules(api=None):
    api = api or _api
    code, data = api("GET", f"/guilds/{G}/auto-moderation/rules", kind="main")
    if code != 200 or not isinstance(data, list):
        return []
    return data


def sync_rules(api=None):
    """Never create or enable Discord AutoMod rules.

    Language filtering is done by Grok Enforcer. If either language rule still
    exists and is enabled, disable it. Spam/link/invite rules are not created
    or modified here. Uses the main Grok token (needs MANAGE_GUILD).

    Returns a dict of actions taken (disabled / unchanged / absent).
    """
    api = api or _api
    existing = list_rules(api)
    by_name = {r.get("name"): r for r in existing if r.get("name")}
    results = []
    ids = []
    for name in (PRESET_RULE, KEYWORD_RULE):
        have = by_name.get(name)
        if not have:
            results.append({"name": name, "id": None, "action": "absent"})
            continue
        rid = have.get("id")
        if rid:
            ids.append(rid)
        if have.get("enabled"):
            code, data = api("PATCH", f"/guilds/{G}/auto-moderation/rules/{rid}",
                             {"enabled": False}, kind="main")
            action = "disabled" if code in (200, 201) else f"disable_failed:{code}"
            results.append({"name": name, "id": rid, "action": action, "code": code})
        else:
            results.append({"name": name, "id": rid, "action": "unchanged"})
    remember_rule_ids(ids)
    return {"rules": results, "exempt_roles": _exempt_roles(), "owner_role_exempt": False,
            "helper_role_exempt": False, "alert_channel": ALERTS}


def on_startup():
    """Cache language rule ids + live keyword/regex lists; resume Owner-test DM deletions."""
    try:
        info = refresh_from_rules()
        print("automod language rules cached", len(info.get("ids") or []), flush=True)
    except Exception as e:
        print("automod language startup failed", type(e).__name__, flush=True)
    try:
        process_due_deletes()
        start_delete_worker()
    except Exception as e:
        print("owner test dm cleanup start failed", type(e).__name__, flush=True)


if __name__ == "__main__":
    from bot_env import ensure_discord_tokens
    ensure_discord_tokens()
    out = sync_rules()
    # Print a token-free summary only.
    for r in out["rules"]:
        err = r.get("error")
        if isinstance(err, str):
            err = err[:300]
        elif isinstance(err, dict):
            err = {k: err[k] for k in list(err)[:8]}
        print(r["action"], r["name"], "id=" + str(r.get("id")), "code=" + str(r.get("code", "")), err or "")
    print("exempt_count", len(out["exempt_roles"]),
          "owner_exempt", out["owner_role_exempt"],
          "helper_exempt", out["helper_role_exempt"],
          "alert", out["alert_channel"])
