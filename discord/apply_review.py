"""Answer quality, role-fit and (optional) AI review for Apply grok auto-decisions.

Deterministic rules always run. If OPENROUTER_API_KEY is set (same key the other bots use, free models only),
an extra AI verdict is requested at low temperature; any error is ignored and staff review is used instead.
Never prints or logs API keys, tokens or passwords.
"""
import json, os, re, time, urllib.error, urllib.request
import filter_data as _FD  # private lists in state file filter_lists.json

D = "/data/discord"
WORDS_PATH = f"{D}/english_words.txt"
QUALITY_DENY_REASON = "Please give real answers to the questions."
FIT_DENY_REASON = "This application doesn't look like a fit for that role right now."
QUALITY_COOLDOWN = 3600  # (unused: every denial now triggers the global 30-day lock in applications.deny_lock)

PLACEHOLDERS = frozenset({
    "test", "testing", "tester", "tests", "idk", "idc", "lol", "lmao", "lolz", "rofl", "haha", "hehe", "heheh",
    "n/a", "na", "none", "nothing", "tbd", "foo", "bar", "baz", "asdf", "qwer", "zxcv", "qwerty", "asdfgh",
    "yes", "no", "ok", "okay", "k", "kk", "yep", "nope", "meh", "whatever", "stuff", "things", "dunno", "nah",
    "abc", "abcd", "xxx", "aaa", "bbb", "...", "..", ".", "?", "!", "-", "--", "n", "y",
})
# Strong profanity and slurs (denied). Kept short on purpose; matching is on whole tokens.
PROFANITY = frozenset(_FD.get("apply_review", "PROFANITY", []))
MASHES = ("asdf", "qwer", "zxcv", "qazwsx", "qwerty", "asdfgh", "hjkl", "jkl;", "aoeu", "asdfasdf", "fdsa")
VOWELS = set("aeiouy")

# Per-form defaults (password-gated and editable in the HQ form editor).
FIT_DEFAULTS = {
    "helper": {
        "keywords": ["help", "welcome", "new", "member", "active", "community", "hours", "assist", "guide",
                     "friendly", "moderate", "staff", "chat", "support", "kind"],
        "min_days": 7, "min_messages": 25,
    },
    "gamer": {
        "keywords": ["game", "games", "gaming", "play", "playing", "pc", "xbox", "playstation", "switch", "steam",
                     "fortnite", "minecraft", "valorant", "roblox", "console", "multiplayer", "fps", "league",
                     "overwatch", "discord"],
        "min_days": 2, "min_messages": 8,
    },
    "youtube-fam": {
        "keywords": ["youtube", "video", "videos", "short", "shorts", "channel", "watch", "watching", "subscribe",
                     "content", "upload", "creator", "thumbnail"],
        "min_days": 2, "min_messages": 8,
    },
    "recruiter": {
        "keywords": ["invite", "inviting", "friend", "friends", "recruit", "grow", "people", "member", "community",
                     "share", "bring", "server"],
        "min_days": 3, "min_messages": 10,
    },
    "early-access": {
        "keywords": ["early", "sneak", "peek", "peeks", "first", "exclusive", "access", "content", "active"],
        "min_days": 3, "min_messages": 10,
    },
    "youtube-pings": {
        "keywords": ["youtube", "video", "videos", "short", "shorts", "ping", "pings", "notify", "notification",
                     "watch", "upload"],
        "min_days": 0, "min_messages": 0,
    },
    "stream-pings": {
        "keywords": ["stream", "streams", "live", "twitch", "watch", "watching", "ping", "pings", "notify", "streamer"],
        "min_days": 0, "min_messages": 0,
    },
    "staff-application": {
        "keywords": ["staff", "moderate", "moderator", "help", "community", "active", "hours", "responsible"],
        "min_days": 14, "min_messages": 50,
    },
}

_WORDS = None


def _words():
    global _WORDS
    if _WORDS is None:
        w = set()
        try:
            lines = _FD.get("apply_review", "english_words", None)
            if lines is None:
                lines = open(WORDS_PATH).read().split("\n")
            for line in lines:
                t = line.strip().lower()
                if t and t.isalpha() and len(t) >= 2:
                    w.add(t)
        except Exception:
            w = {"the", "and", "you", "to", "for", "help", "want", "because", "community", "server", "hours",
                 "week", "play", "game", "games", "watch", "video", "active", "member", "friends", "invite"}
        # also allow /usr/share/dict if present
        for p in ("/usr/share/dict/words", "/usr/share/dict/american-english"):
            try:
                with open(p) as f:
                    for line in f:
                        t = line.strip().lower()
                        if t and t.isalpha() and len(t) >= 2:
                            w.add(t)
            except Exception:
                pass
        _WORDS = w
    return _WORDS


def tokens(text):
    return re.findall(r"[a-zA-Z]+(?:'[a-zA-Z]+)?|\d+", text or "")


def _alnum_ratio_vowels(letters):
    if not letters:
        return 0.0
    return sum(1 for c in letters if c in VOWELS) / len(letters)


def _longest_cons_run(letters):
    n = m = 0
    for c in letters:
        if c not in VOWELS and c.isalpha():
            n += 1; m = max(m, n)
        else:
            n = 0
    return m


def is_why(question):
    q = (question or "").lower()
    return bool(re.search(r"\bwhy\b|\bhow would\b|\btell us\b|\bdescribe\b|\bexplain\b", q))


def is_numeric_q(question):
    q = (question or "").lower()
    return bool(re.search(r"\bhour|\bage\b|timezone|\bold\b|\bweek|\bhow many\b|\bhow often\b", q))


def _placeholder(toks):
    low = [t.lower() for t in toks]
    if not low:
        return True
    return all(t in PLACEHOLDERS or not re.search(r"[a-z]", t) and t not in set("0123456789") for t in low) and not any(t.isdigit() for t in low)


def grade_answer(question, answer, style=2, required=True):
    """Return (tag, note) where tag is 'pass', 'borderline', or 'fail'."""
    a = (answer or "").strip()
    q = question or ""
    if not a:
        return ("fail" if required else "pass", "empty" if required else "skipped (optional)")
    if len(set(a)) == 1 and len(a) >= 2:
        return "fail", "repeated character"
    compact = re.sub(r"\s+", "", a).lower()
    if compact.isdigit() and not is_numeric_q(q):
        return "fail", "digits only"
    if compact in PLACEHOLDERS or a.strip().lower() in PLACEHOLDERS:
        return "fail", "placeholder text"
    letters = re.sub(r"[^a-z]", "", a.lower())
    toks = tokens(a)
    low = [t.lower() for t in toks]
    if any(t in PROFANITY for t in low):
        return "fail", "profanity or slur"
    if any(m in compact for m in MASHES) or re.search(r"(.)\1{4,}", compact):
        return "fail", "keyboard mash or repeated characters"
    if letters and _longest_cons_run(letters) >= 6:
        return "fail", "long consonant run (looks like keyboard mashing)"
    if letters and len(letters) >= 6 and _alnum_ratio_vowels(letters) < 0.15:
        return "fail", "almost no vowels"
    words = _words()
    real = [t for t in low if t in words or (t.isdigit() and is_numeric_q(q))]
    # "10", "17" ok on numeric questions; very short numeric otherwise already caught
    share = (len(real) / len(low)) if low else 0.0
    if low and share < 0.25 and not (is_numeric_q(q) and any(t.isdigit() for t in low)):
        return "fail", "few real English words"
    # length
    why = is_why(q) or int(style or 2) == 2
    if is_numeric_q(q) and any(t.isdigit() for t in low) and len(a) <= 40:
        return ("pass" if real or any(t.isdigit() for t in low) else "fail"), "numeric answer"
    if why and len(a) < 15:
        # short but maybe real words
        if len(real) >= 3 and share >= 0.6:
            return "borderline", "short for a 'why' question, but the words look real"
        return "fail", "too short for this question"
    if not why and len(real) < 2 and not (is_numeric_q(q) and any(t.isdigit() for t in low)):
        if len(real) == 1 and share == 1 and len(a) >= 4:
            return "borderline", "only one real word"
        return "fail", "needs at least two real words"
    if share < 0.5:
        return "borderline", "mix of real words and odd text"
    return "pass", "looks like a real answer"


def grade_answers(questions, answers):
    """questions: [{text, style, required}], answers: [{q, a}] or list of strings.
    Returns {action: fail|borderline|pass, flags: [{n, tag, note, a}], reasons, copy_paste}."""
    rows = []
    texts = []
    for i, ans in enumerate(answers or []):
        if isinstance(ans, dict):
            qtext, a = ans.get("q") or "", ans.get("a") or ""
            q = (questions[i] if i < len(questions) else None) or {"text": qtext, "style": 2, "required": True}
        else:
            a = ans or ""
            q = questions[i] if i < len(questions) else {"text": "", "style": 2, "required": True}
            qtext = q.get("text") or ""
        tag, note = grade_answer(q.get("text") or qtext, a, q.get("style", 2), q.get("required", True))
        rows.append({"n": i + 1, "tag": tag, "note": note, "a": (a or "")[:80], "q": (q.get("text") or qtext)[:80]})
        if (a or "").strip():
            texts.append(re.sub(r"\s+", " ", a.strip()).lower())
    copy_paste = len(texts) >= 2 and len(set(texts)) == 1 and texts[0] not in {""}
    if copy_paste:
        for r in rows:
            if r["tag"] != "fail":
                r["tag"] = "fail"; r["note"] = "same answer pasted into every question"
    tags = [r["tag"] for r in rows]
    if "fail" in tags or copy_paste:
        action = "fail"
    elif "borderline" in tags:
        action = "borderline"
    else:
        action = "pass"
    reasons = []
    if copy_paste:
        reasons.append("the same answer was pasted into every question")
    reasons += [f"Q{r['n']}: {r['note']}" for r in rows if r["tag"] != "pass"]
    return {"action": action, "flags": rows, "reasons": reasons, "copy_paste": copy_paste}


# ───────────────────────── role fit ─────────────────────────
def fit_settings(form, fid=None):
    base = dict(FIT_DEFAULTS.get(fid or "", FIT_DEFAULTS.get((form or {}).get("id") or "", {"keywords": [], "min_days": 0, "min_messages": 0})))
    raw = (form or {}).get("fit") or {}
    kws = raw.get("keywords")
    if isinstance(kws, str):
        kws = [x.strip().lower() for x in re.split(r"[,;\n]+", kws) if x.strip()]
    if kws:
        base["keywords"] = [str(x).lower().strip() for x in kws if str(x).strip()]
    for key in ("min_days", "min_messages"):
        if raw.get(key) is not None:
            try: base[key] = max(0, int(raw[key]))
            except Exception: pass
    return base


def activity_for(uid, member=None, now=None):
    now = now or time.time()
    messages = 0; minutes = 0; days = None
    try:
        messages = int((__import__("json").load(open(f"{D}/msg_leaderboard.json")).get("counts") or {}).get(str(uid)) or 0)
    except Exception:
        messages = None
    try:
        minutes = int((__import__("json").load(open(f"{D}/vc_xp.json")).get("minutes") or {}).get(str(uid)) or 0)
    except Exception:
        minutes = None
    j = (member or {}).get("joined_at")
    if j:
        try:
            import datetime
            days = (now - datetime.datetime.fromisoformat(j.replace("Z", "+00:00")).timestamp()) / 86400.0
        except Exception:
            days = None
    return {"messages": messages, "vc_minutes": minutes, "days": days}


def _hits(text, keywords):
    blob = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
    found = []
    for k in keywords or []:
        k = k.lower().strip()
        if k and re.search(r"\b" + re.escape(k) + r"\b", blob):
            found.append(k)
    return found


def grade_fit(form, answers, activity, fid=None):
    """{action: pass|borderline|fail, reasons, hits, activity}."""
    s = fit_settings(form, fid)
    kws = s.get("keywords") or []
    blob = " ".join((a.get("a") if isinstance(a, dict) else str(a or "")) for a in (answers or []))
    hits = _hits(blob, kws)
    reasons = []
    light = (s.get("min_days", 0) == 0 and s.get("min_messages", 0) == 0)
    # activity
    act_ok, act_border = True, False
    days, msgs = activity.get("days"), activity.get("messages")
    if s.get("min_days") and days is None:
        reasons.append("couldn't read how long they've been in the server"); act_border = True
    elif s.get("min_days") and days is not None and days < s["min_days"]:
        reasons.append(f"been in the server {days:.1f} days (role asks for {s['min_days']}+)"); act_ok = False; act_border = True
    if s.get("min_messages") and msgs is None:
        reasons.append("couldn't read their message count"); act_border = True
    elif s.get("min_messages") and msgs is not None and msgs < s["min_messages"]:
        reasons.append(f"{msgs} messages (role asks for {s['min_messages']}+)"); act_ok = False; act_border = True
    # topic
    if not kws:
        topic = "pass"
    elif hits:
        topic = "pass"
    elif light:
        topic = "pass"  # ping roles: keywords help but aren't required
        if blob.strip():
            reasons.append("no role keywords, but this is a light (ping) role")
    elif len(blob.strip()) >= 40:
        topic = "fail"
        reasons.append("answers don't mention this role's area")
    else:
        topic = "borderline"
        reasons.append("not enough on-topic detail for this role")
    if topic == "fail":
        action = "fail"
    elif topic == "borderline" or act_border:
        action = "borderline"
        if not act_ok and topic == "pass":
            reasons.append("activity is below this role's usual minimum, so staff should decide")
    else:
        action = "pass"
    return {"action": action, "reasons": reasons, "hits": hits, "activity": activity, "settings": s}


# ───────────────────────── AI reviewer (optional, free OpenRouter models only) ─────────────────────────
def ai_available():
    try:
        import ai_chat
        return ai_chat.available()
    except Exception:
        return bool(os.environ.get("OPENROUTER_API_KEY"))


def _ai_post(messages, timeout=8):
    """Low-temperature JSON call. Never logs the key. Returns text or None."""
    import ai_chat
    if not ai_chat.available():
        return None
    order = []
    try:
        order = (ai_chat.refresh_models() or {}).get("text") or list(ai_chat.TEXT_PREFERRED)
    except Exception:
        order = list(ai_chat.TEXT_PREFERRED)
    deadline = time.monotonic() + 12
    for model in order:
        if time.monotonic() > deadline:
            break
        try:
            body = json.dumps({"model": model, "messages": messages, "max_tokens": 400,
                               "temperature": 0.1, "response_format": {"type": "json_object"}}).encode()
            r = urllib.request.Request(ai_chat.API + "/chat/completions", data=body, headers=ai_chat._headers(), method="POST")
            data = json.loads(urllib.request.urlopen(r, timeout=timeout).read())
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if text.strip():
                return text
        except Exception:
            # any error (timeout, 429, bad json mode): try the next free model
            continue
    return None


def _parse_ai(text):
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:
        return None
    v = str(d.get("verdict") or d.get("action") or "").strip().lower()
    if v in ("accepted", "yes", "approve"): v = "accept"
    if v in ("denied", "no", "reject"): v = "deny"
    if v in ("staff", "maybe", "unsure"): v = "review"
    if v not in ("accept", "deny", "review"):
        return None
    notes = d.get("answers") or d.get("notes") or []
    reason = str(d.get("reason") or d.get("summary") or "").strip()[:400]
    return {"verdict": v, "reason": reason, "answers": notes}


def ai_review(form, answers, record_summary, activity, timeout=8):
    """Returns {verdict, reason, answers} or {error, verdict:'review'}."""
    if not ai_available():
        return {"verdict": "review", "error": "no LLM key on this box", "reason": "AI reviewer not available"}
    qa = "\n".join(f"Q{i}. {a.get('q')}\nA{i}. {a.get('a')}" for i, a in enumerate(answers or [], 1))
    sys = (
        "You are reviewing a Discord role application for Ghost Squad. "
        "Decide if the answers are genuine, on-topic for the role, and show the person fits that area. "
        "Reply with JSON only, no markdown: "
        '{"verdict":"accept"|"deny"|"review","reason":"short reason","answers":[{"n":1,"ok":true,"note":"short"}]} . '
        "accept = real, on-topic answers that fit the role. "
        "deny = gibberish, empty, copy-paste, slurs, or clearly off-topic. "
        "review = mixed, thin, or you are unsure. Never invent facts about the person."
    )
    user = (
        f"Role: {form.get('name')}\nDescription: {form.get('description') or '(none)'}\n\n"
        f"Answers:\n{qa}\n\n"
        f"Moderation record (short): {record_summary}\n"
        f"Activity: {activity.get('days')} days in server, {activity.get('messages')} messages, "
        f"{activity.get('vc_minutes')} voice minutes."
    )
    try:
        text = _ai_post([{"role": "system", "content": sys}, {"role": "user", "content": user}], timeout=timeout)
    except Exception:
        return {"verdict": "review", "error": "AI request failed", "reason": "AI reviewer error"}
    parsed = _parse_ai(text)
    if not parsed:
        return {"verdict": "review", "error": "AI returned nothing usable", "reason": "AI reviewer error"}
    return parsed


# ───────────────────────── combine ─────────────────────────
def decide(record, quality, fit, ai=None):
    """Combine the four signals. record/quality/fit are {action: accept|deny|staff|pass|fail|borderline, reasons}.
    Accept only if the record is clean, quality passes, fit passes, and (if AI ran) AI says accept."""
    reasons = []
    def add(label, obj):
        if obj and obj.get("reasons"):
            reasons.append(label + ": " + "; ".join(obj["reasons"][:6]))

    rec_act = (record or {}).get("action") or "staff"
    q_act = (quality or {}).get("action") or "borderline"
    f_act = (fit or {}).get("action") or "borderline"
    ai_v = (ai or {}).get("verdict") if ai and not ai.get("error") else None

    if rec_act == "staff" and (record or {}).get("watched"):
        add("record", record); return {"action": "staff", "reasons": reasons or record.get("reasons") or ["watchlist"], "deny_kind": None}
    if q_act == "fail":
        add("answers", quality)
        return {"action": "deny", "reasons": reasons or quality.get("reasons"), "deny_kind": "quality",
                "reason_to_user": QUALITY_DENY_REASON}
    if rec_act == "deny":
        add("record", record)
        return {"action": "deny", "reasons": reasons or record.get("reasons"), "deny_kind": "record"}
    if q_act == "borderline" or rec_act == "staff" or f_act == "borderline":
        add("answers", quality if q_act != "pass" else None)
        add("record", record if rec_act != "accept" else None)
        add("fit", fit if f_act != "pass" else None)
        if ai_v:
            reasons.append("AI: " + (ai.get("reason") or ai_v))
        return {"action": "staff", "reasons": [r for r in reasons if r], "deny_kind": None}
    if f_act == "fail":
        add("fit", fit)
        return {"action": "deny", "reasons": reasons or fit.get("reasons"), "deny_kind": "fit",
                "reason_to_user": FIT_DENY_REASON}
    # rules all passed
    if ai and ai.get("error"):
        return {"action": "staff", "reasons": ["AI reviewer error — sent to staff", ai.get("error")], "deny_kind": None}
    if ai_v == "accept" or ai is None:
        return {"action": "accept", "reasons": (record or {}).get("reasons") or ["clean record, real on-topic answers"], "deny_kind": None}
    if ai_v == "deny":
        # AI alone does not auto-deny unless the rules already failed (they didn't). Staff decide.
        return {"action": "staff", "reasons": ["AI recommended deny: " + (ai.get("reason") or "no reason"), "rules passed, so staff should decide"], "deny_kind": None}
    return {"action": "staff", "reasons": ["AI asked for staff review: " + (ai.get("reason") or "unsure")], "deny_kind": None}


def format_for_card(quality, fit, ai):
    """Short markdown blocks for the HQ review card (each stays under ~1000 chars)."""
    fields = []
    if quality:
        flags = "; ".join(f"Q{r['n']} {r['tag']}: {r['note']}" for r in quality.get("flags") or [] if r["tag"] != "pass") or "all answers passed"
        fields.append(("✍️ Answer quality", f"**{quality['action']}** — {flags}"[:1000]))
    if fit:
        hits = ", ".join(fit.get("hits") or []) or "none"
        act = fit.get("activity") or {}
        days = act.get("days"); days_s = f"{days:.0f}d" if isinstance(days, (int, float)) else "unknown"
        extra = "; ".join(fit.get("reasons") or []) or "on-topic"
        fields.append(("🎯 Role fit", f"**{fit['action']}** — keywords hit: {hits}. Activity: {days_s}, {act.get('messages')} messages. {extra}"[:1000]))
    if ai:
        if ai.get("error") and not ai.get("reason"):
            fields.append(("🧠 AI reviewer", f"unavailable ({ai['error']})"[:1000]))
        else:
            notes = ""
            for n in (ai.get("answers") or [])[:8]:
                if isinstance(n, dict):
                    notes += f"\nQ{n.get('n')}: {n.get('note') or ('ok' if n.get('ok') else 'flagged')}"
            fields.append(("🧠 AI reviewer", f"**{ai.get('verdict') or 'review'}** — {ai.get('reason') or ai.get('error') or ''}{notes}"[:1000]))
    return fields
