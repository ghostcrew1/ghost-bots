"""Reply when someone chats with Grok in a server channel.

Rule-based (no AI API key is configured on this box). Looks up live rank /
message counts from msg_leaderboard.json and levels.py. Works in every guild
text channel. Triggers on an explicit @Grok mention, a Discord reply to one
of Grok's messages, or a same-user follow-up in that channel within 90 seconds.
Follow-ups never fire in #server-control or #🧪test-control (password / code
commands stay untouched). Also skips DMs, other bots, and @everyone/@here.
The Owner can reply to any of Grok's messages with `@Grok edit <new text>`
to update that message in place (embed cards included). In #admin-chat the
Owner can also say `@Grok generate recruiter` (optionally tagging a member)
to issue a fresh 14-day personal recruiter invite.
"""
import json, os, random, re, threading, time
import dapi, levels

D = "/data/discord"
G = "1465029066401779815"
ADMIN_GUILD = "1577836105427066923"  # Ghost HQ
GROK_ID = "1572385649699328010"
OWNER = "1516119617980989466"
LB_STATE = f"{D}/msg_leaderboard.json"


def _owner_ok(uid, inter=None):
    """Owner, a fixed-password #🧪test-control unlock, or test.ghost.community in Ghost HQ only."""
    try:
        import ghost_hq
        return ghost_hq.owner_ok(uid, inter)
    except Exception:
        return str(uid) == OWNER

COOLDOWN = 3.0
SESSION_TTL = 90.0
CONTROL = "1577838375782842378"  # #server-control
TEST_CONTROL_FALLBACK = "1573047883576643725"  # #🧪test-control

GET_ROLES = "1572406508082434078"
LEVEL_UP = "1477983522424885249"
RULES = "1535948700839575595"
START_HERE = "1572636241202258000"
NEW_VIDEOS = "1572389324677316611"
NEW_SHORTS = "1572389440079274120"
WELCOME = "1479803361657098280"
ADMIN_CHAT = "1577838392714993757"  # Ghost HQ #admin-chat

# Never appear in replies (real name, secrets, admin internals).
_BLOCK_WORDS = ("mark evans", "markevans", "discord_bot_token", "discord_mod_bot_token",
                "discord_system_bot_token", "xai_api_key", "openai_api_key")

_lock = threading.Lock()
_last = {}  # uid -> monotonic timestamp
_sessions = {}  # (uid, channel_id) -> monotonic time of last Grok reply to them

_MENTION_RE = re.compile(r"<@!?\d+>")
_OTHER_TAGS = re.compile(r"<@&\d+>|<#\d+>|<a?:\w+:\d+>")
_SPACE = re.compile(r"\s+")
_END_CHAT = re.compile(
    r"\b(bye|goodbye|cya|see ya|see you|later|ttyl|stop|please stop|"
    r"never ?mind|nvm|nm|thanks|thank you|thx|ty|tysm|appreciate it)\b"
)
# Whole-message wrap-ups / not directed at Grok (follow-up session ends, no reply).
_WRAP_UP = re.compile(
    r"^(?:(?:ok|okay|alright|k)[, ]+)?(?:bye|goodbye|cya|see ya|see you(?: later)?|"
    r"later|ttyl|stop|please stop|never ?mind|nvm|nm|"
    r"thanks|thank you|thx|ty|tysm|appreciate it|"
    r"lol+|lmao|lmfao|haha+|heh+|rofl|xd|that's all|thats all|that's it|thats it|"
    r"all good thanks|np)(?:\s+(?:bye|thanks|thank you|lol+|lmao))*[\s!.]*$"
)


def is_grok_mentioned(d):
    if any(str(m.get("id")) == GROK_ID for m in (d.get("mentions") or [])):
        return True
    content = d.get("content") or ""
    return f"<@{GROK_ID}>" in content or f"<@!{GROK_ID}>" in content


def _test_control_id():
    try:
        ch = json.load(open(f"{D}/test_access.json")).get("channel")
        if ch:
            return str(ch)
    except Exception:
        pass
    return TEST_CONTROL_FALLBACK


def is_control_channel(cid):
    """#server-control, #🧪test-control, and #🤖ask-grok — no follow-ups without an explicit @Grok."""
    cid = str(cid or "")
    if cid == CONTROL or cid == _test_control_id():
        return True
    try:
        import askgrok
        return askgrok.is_owner_channel(cid)
    except Exception:
        return False


def is_assistant_thread(cid):
    """A member's private assistant thread (#🤖my-assistant) — always read-only Q&A, no @Grok needed."""
    try:
        import assistant
        return assistant.is_thread(cid)
    except Exception:
        return False


def mention_allowed(uid):
    """Mention only this user — never @everyone, @here, or roles."""
    return {"parse": [], "users": [str(uid)], "replied_user": True}


def mention_content(uid, text):
    text = text or ""
    return f"<@{uid}> {text}"


def is_reply_to_grok(d):
    ref = d.get("referenced_message") or {}
    return str((ref.get("author") or {}).get("id") or "") == GROK_ID


def mentions_other_person(d):
    return bool(_other_user_ids(d))


def mentions_other_role(d):
    if d.get("mention_roles"):
        return True
    return bool(re.search(r"<@&\d+>", d.get("content") or ""))


def is_reply_to_other(d):
    """True when this message is a Discord Reply to someone who is not Grok."""
    ref = d.get("referenced_message") or {}
    aid = str((ref.get("author") or {}).get("id") or "")
    if aid and aid != GROK_ID:
        return True
    # Reply/reference exists but the referenced author isn't Grok (and isn't missing).
    href = d.get("message_reference") or {}
    if href.get("message_id") and ref and aid and aid != GROK_ID:
        return True
    return False


def looks_like_command(content):
    t = (content or "").strip()
    if t.startswith("/"):
        return True
    compact = t.lower().lstrip("@").replace(" ", "").replace("-", "")
    return compact in ("codered", "codegreen", "codeblue")


def remember_session(uid, cid):
    now = time.monotonic()
    with _lock:
        # prune stale sessions so this dict stays small
        stale = [k for k, ts in _sessions.items() if now - ts > SESSION_TTL]
        for k in stale:
            _sessions.pop(k, None)
        _sessions[(str(uid), str(cid))] = now


def end_session(uid, cid):
    with _lock:
        _sessions.pop((str(uid), str(cid)), None)


def has_recent_session(uid, cid):
    now = time.monotonic()
    with _lock:
        ts = _sessions.get((str(uid), str(cid)), 0)
        return now - ts <= SESSION_TTL


def ends_chat(content):
    return bool(_END_CHAT.search(_norm(content) if content else ""))


def wraps_up(content):
    """True when a follow-up clearly wraps up or isn't directed at Grok."""
    text = _norm(content)
    if not text:
        return False
    if _WRAP_UP.match(text):
        return True
    # Short wrap-ups with a couple extra words ("ok thanks man", "nvm lol").
    if len(text) <= 40 and _END_CHAT.search(text) and not re.search(
        r"\b(how|what|why|rank|level|role|youtube|help|server)\b", text
    ):
        return True
    return False


def observe(d):
    """Clear a user's follow-up session when they step away from the Grok chat.

    Called on every guild MESSAGE_CREATE. Never starts a reply by itself.
    The 90s window only belongs to the exact user Grok last replied to in that
    channel; other people's messages are ignored and do not steal the session.
    """
    if not d or (d.get("author") or {}).get("bot"):
        return
    if not d.get("guild_id"):
        return
    uid = str((d.get("author") or {}).get("id") or "")
    cid = str(d.get("channel_id") or "")
    if not uid or not cid or not has_recent_session(uid, cid):
        return
    # An explicit @Grok keeps the session; handle() will refresh it after a reply.
    if is_grok_mentioned(d):
        return
    # Role commands may mention another user/role or reply to them — keep the session.
    try:
        import role_manage
        if role_manage.is_role_command(d):
            return
    except Exception:
        pass
    content = d.get("content") or ""
    if (
        mentions_other_person(d)
        or mentions_other_role(d)
        or is_reply_to_other(d)
        or wraps_up(content)
        or d.get("mention_everyone")
        or "@everyone" in content
        or "@here" in content
        or is_control_channel(cid)
    ):
        end_session(uid, cid)


def should_handle(d):
    """True for an explicit @Grok mention, a reply to Grok, or a short follow-up."""
    if not d:
        return False
    author = d.get("author") or {}
    if author.get("bot"):
        return False
    if not d.get("guild_id") or str(d.get("guild_id")) not in (G, ADMIN_GUILD):
        return False
    if d.get("mention_everyone"):
        return False
    content = d.get("content") or ""
    if "@everyone" in content or "@here" in content:
        return False
    # Private assistant threads: only the thread owner's own messages, no @Grok needed.
    if is_assistant_thread(d.get("channel_id")):
        try:
            import assistant
            return assistant.should_handle(d)
        except Exception:
            return False
    # Includes @Grok commands that also tag another member
    # (e.g. `@Grok generate recruiter @user`).
    if is_grok_mentioned(d):
        return True
    # Follow-ups never run in #server-control or #🧪test-control.
    if is_control_channel(d.get("channel_id")):
        return False
    typ = d.get("type")
    if typ not in (None, 0, 19):  # DEFAULT or REPLY
        return False
    # Owner (or anyone asking) role commands may mention a user/role or reply to them.
    try:
        import role_manage
        role_cmd = role_manage.is_role_command(d)
    except Exception:
        role_cmd = False
    if role_cmd:
        if is_reply_to_grok(d):
            return True
        uid = str(author.get("id") or "")
        if uid and has_recent_session(uid, d.get("channel_id")):
            return True
        return False
    if mentions_other_person(d) or mentions_other_role(d) or is_reply_to_other(d):
        return False
    if looks_like_command(content) or wraps_up(content):
        return False
    # A Discord Reply to Grok is directed at Grok — start/continue THAT user's session only.
    if is_reply_to_grok(d):
        return True
    # 90s bare follow-up: only the exact user Grok last replied to in this channel.
    uid = str(author.get("id") or "")
    if uid and has_recent_session(uid, d.get("channel_id")) and _plain(content):
        return True
    return False


def _on_cooldown(uid):
    now = time.monotonic()
    with _lock:
        last = _last.get(uid, 0)
        if now - last < COOLDOWN:
            return True
        _last[uid] = now
        return False


def _plain(content):
    text = _MENTION_RE.sub(" ", content or "")
    text = _OTHER_TAGS.sub(" ", text)
    text = _SPACE.sub(" ", text).strip()
    return text


def _norm(content):
    return _plain(content).lower()


def _other_user_ids(d):
    out = []
    for m in d.get("mentions") or []:
        mid = str(m.get("id") or "")
        if mid and mid != GROK_ID and not m.get("bot"):
            out.append(mid)
    return out


def user_stats(uid):
    """Live rank / level / message count from the leaderboard state file."""
    uid = str(uid)
    try:
        st = json.load(open(LB_STATE))
    except Exception:
        st = {}
    counts = {str(k): int(v) for k, v in (st.get("counts") or {}).items()}
    ranked = sorted(((u, c) for u, c in counts.items() if c > 0),
                    key=lambda r: (-r[1], int(r[0])))
    place = next((i for i, (u, _) in enumerate(ranked, 1) if u == uid), None)
    c = counts.get(uid, 0)
    lv = levels.level_for(c)
    nxt = levels.need(lv + 1)
    return {
        "count": c,
        "level": lv,
        "next": nxt,
        "to_go": max(0, nxt - c),
        "place": place,
        "total": len(ranked),
    }


def rank_reply(uid, theirs=False):
    s = user_stats(uid)
    who = "They're" if theirs else "You're"
    yours = "their" if theirs else "your"
    if s["count"] <= 0 or not s["place"]:
        if theirs:
            return ("They're not on the leaderboard yet — once they chat a bit in the server, "
                    f"they'll show up. Level 1 is {levels.need(1)} messages.")
        return (f"You're not on the leaderboard yet — hop into a chat and send a few messages "
                f"to get started! Level 1 unlocks at {levels.need(1)} messages, and you can "
                f"also check anytime with `/rank`.")
    return (f"{who} **Level {s['level']}** with **{s['count']}** messages — that's "
            f"**#{s['place']}** of {s['total']} on the leaderboard! "
            f"{s['count']}/{s['next']} messages to Level {s['level'] + 1} "
            f"({s['to_go']} to go). Keep chatting to climb 👻")


def _overview():
    return (
        "Here's what you can do in **Ghost Squad 👻**:\n"
        f"• Chat in the text channels and hop into a voice channel (or make one with **VC Maker**)\n"
        f"• Pick ping roles in <#{GET_ROLES}> — YouTube, streams, gaming, and more\n"
        f"• Chat to earn levels and climb the leaderboard in <#{LEVEL_UP}> "
        f"(ask me **what's my rank?** or use `/rank`)\n"
        f"• Share clips, memes, and play games with everyone\n"
        f"• Catch new uploads in <#{NEW_VIDEOS}> and <#{NEW_SHORTS}>, and jump in when we go live\n"
        f"• Stick around for perks — **Early Access** unlocks at **25** messages\n"
        f"Start in <#{START_HERE}> and peek at the rules in <#{RULES}> if you haven't yet. Glad you're here 👻"
    )


_JOKES = (
    "Why don't ghosts like the rain? It dampens their spirits. 👻",
    "I told a ghost joke in voice chat… nobody could see the punchline.",
    "What do you call a ghost in a server full of gamers? A boo-ster.",
    "Why did the Discord bot sit in VC? It wanted to feel more connected.",
    "What's a ghost's favorite game mode? Hide and shriek.",
    "I would tell you a construction joke, but I'm still working on it.",
)


def _who_are_you():
    return ("I'm **Grok**, the community bot for **Ghost Squad 👻**. "
            "Ping me for your rank, a tour of the server, roles, YouTube, or just to say hi 👻")


def compose(d):
    """Return reply text for a mention message, or None to stay quiet."""
    raw = d.get("content") or ""
    text = _norm(raw)
    others = _other_user_ids(d)

    # Rank / level / messages — live lookup.
    if re.search(r"\b(rank|level|lvl|xp|leaderboard|how many messages|message count|my place|my stats)\b", text) \
            or re.search(r"\b(what'?s|whats|what is|wheres|where'?s|show|check|tell)\b.{0,24}\b(rank|level|lvl|xp|place|stats)\b", text):
        if others:
            return rank_reply(others[0], theirs=True)
        return rank_reply((d.get("author") or {}).get("id"))

    # Server tour / what can I do.
    if re.search(r"\b(what can i do|what do i do|what is there to do|what'?s there to do|what to do( in here)?|"
                 r"what is this (server|place)|whats this (server|place)|tour|how does (this|the server) work|"
                 r"what happens in here|what do people do)\b", text) \
            or re.search(r"\b(about (the )?server|server (info|overview|guide)|getting started)\b", text):
        return _overview()

    # Roles (live list + verified explanations; never change roles).
    try:
        import ai_chat
        role_txt = ai_chat.fallback_role_reply((d.get("author") or {}).get("id"), d.get("content") or "", hide_internal=True)
        if role_txt:
            return role_txt
    except Exception:
        pass
    if re.search(r"\b(roles?|get[- ]roles?|self[- ]roles?|ping roles?|reaction roles?)\b", text):
        return (f"Grab your roles in <#{GET_ROLES}> — just tap the reactions for YouTube pings, "
                f"stream pings, gamer, and more. Some lounge categories (like YouTube Fam, Gamer, "
                f"Ghost, Recruiter) are for people who already have that role.")

    # YouTube / streams.
    if re.search(r"\b(youtube|yt|stream|streaming|live|upload|video|videos|shorts?|channel)\b", text):
        return (f"New uploads land in <#{NEW_VIDEOS}> and <#{NEW_SHORTS}>. "
                f"Want a ping when something drops or when we go live? Pick up the YouTube and "
                f"stream ping roles in <#{GET_ROLES}>.")

    # Rules.
    if re.search(r"\b(rules?|guidelines|what are the rules)\b", text):
        return f"The server rules are in <#{RULES}>. Give them a quick read, then come hang out 👻"

    # Help / commands / who are you.
    if re.search(r"\b(help|commands?|what can you do|who are you|what are you|your name|how do you work)\b", text) \
            or text in ("?", "??", "hello?", "help?"):
        return (_who_are_you() +
                " You can also use `/rank` (or `/level`) to see your stats anytime.")

    # Owner — never use the real name.
    if re.search(r"\b(who('?s| is) (the )?(owner|admin|server owner)|who (owns|runs|made) (this|the server)|owner'?s name)\b", text):
        return "I just call them **the Owner**. They're the one who runs Ghost Squad 👻."

    # Early access / perks / leveling how-to.
    if re.search(r"\b(early access|perks?|how do (i|you) (level|rank)|how (levels?|ranking|xp) work)\b", text):
        return (f"Chat in the public channels to earn message counts and levels — "
                f"Level 1 is {levels.need(1)} messages, and **Early Access** unlocks at **25**. "
                f"The live board lives in <#{LEVEL_UP}>. Ask me **what's my rank?** or use `/rank` to check yours.")

    # Voice / VC.
    if re.search(r"\b(voice|vc maker|join vc|voice chat|how do i (make|create) (a )?(vc|voice))\b", text):
        return ("Hop into any open voice channel, or use **VC Maker** to spin up your own. "
                "Role lounges (Gamer, YouTube Fam, Ghost, Recruiter) have their own VCs if you have that role.")

    # Thanks.
    if re.search(r"\b(thanks|thank you|thx|ty|tysm|appreciate it)\b", text):
        return random.choice((
            "Anytime! Happy to help 👻",
            "You got it! Ping me anytime.",
            "Glad I could help — see you around!",
        ))

    # Jokes.
    if re.search(r"\b(joke|jokes|funny|make me laugh|tell me a joke)\b", text):
        return random.choice(_JOKES)

    # How are you / greetings (including typos like "hi are yo").
    if re.search(r"\b(how are (you|ya|u|yo)|how r (you|ya|u|yo)|how're you|howve you been|"
                 r"how'?s it going|hows it going|how you doing|how ya doing|hru)\b", text) \
            or re.search(r"\b(hi|hey|hello|yo)\b.{0,24}\b(are (you|ya|u|yo)|how are)\b", text):
        return random.choice((
            "I'm doing great — thanks for asking! How about you? 👻",
            "I'm good! Hanging out in Ghost Squad 👻. How are you?",
            "All good on my end! Hope you're having a solid day.",
        ))

    if re.search(r"\b(good (morning|afternoon|evening|night)|gm|gn)\b", text):
        if re.search(r"\b(good night|gn)\b", text):
            return "Good night! Rest up — see you back in the community 👻"
        return random.choice((
            "Good morning! Hope you have a great day 👻",
            "Hey, good to see you! How's it going?",
        ))

    if re.search(r"\b(hi|hey|hello|yo|sup|what'?s up|whats up|howdy|hiya|heya|hai|hola|yo+)\b", text) or not text:
        if not text:
            return "Hey! I'm Grok — ping me for your rank, a tour of the server, or just to chat 👻"
        return random.choice((
            "Hey! Good to see you. How's it going?",
            "Hi! I'm Grok — need your rank, a server tour, or just want to chat?",
            "Hey hey! What's up? 👻",
            "Hello! Glad you pinged me. What can I help with?",
        ))

    # Mood follow-ups after "How's it going?" ("good", "tired", "just chilling", ...)
    if re.search(
        r"^(?:well,? )?(?:i(?:'?m| am)? |doing |feeling |pretty |really |super |just |all )*"
        r"(good|great|awesome|amazing|fantastic|wonderful|excellent|perfect|happy|pumped|excited)"
        r"(?:[!. ]*)?$",
        text,
    ):
        return random.choice((
            "Nice! Glad to hear it 👻 What are you up to?",
            "That's awesome! Hope the rest of your day stays that way.",
            "Love to hear it! Anything fun going on?",
        ))
    if re.search(
        r"^(?:well,? )?(?:i(?:'?m| am)? |doing |feeling |it'?s |its |pretty |just )*"
        r"(not bad|alright|all right|okay|ok|fine|decent)"
        r"(?:[!. ]*)?$",
        text,
    ):
        return random.choice((
            "Solid! Glad you're doing alright. What's up?",
            "Nice, nice. What are you hanging around for today?",
        ))
    if re.search(
        r"^(?:well,? )?(?:i(?:'?m| am)? |feeling |so |pretty |really |just )*"
        r"(tired|exhausted|sleepy|worn out|drained|beat)"
        r"(?:[!. ]*)?$",
        text,
    ):
        return random.choice((
            "Get some rest when you can — I'll be here 👻",
            "Sounds like a nap wouldn't hurt. Hope you can take it easy.",
        ))
    if re.search(
        r"^(?:well,? )?(?:i(?:'?m| am)? |feeling |just |pretty |so )*"
        r"(bored|boring|nothing to do)"
        r"(?:[!. ]*)?$",
        text,
    ):
        return random.choice((
            "Hmm, wanna hop in VC, check the leaderboard, or catch a new video?",
            "Fair. You could grab roles in the server, chat in VC, or ask me for a tour 👻",
        ))
    if re.search(
        r"^(?:just |i(?:'?m| am)? )?(chill(?:ing|in'?|in)?|hanging out|hangin'? out|"
        r"relaxing|nothing much|vibing)(?:[!. ]*)?$",
        text,
    ):
        return random.choice((
            "Nice, same here — just hanging out in Ghost Squad 👻",
            "Chilling is a solid plan. I'm around if you need anything.",
        ))
    if re.search(
        r"^(?:well,? )?(?:i(?:'?m| am)? |feeling |pretty |not so |not )*"
        r"(bad|not great|not good|sad|rough|meh)"
        r"(?:[!. ]*)?$",
        text,
    ):
        return random.choice((
            "Sorry you're feeling that way. Hope things look up — I'm here if you want to chat.",
            "That's rough. Take it easy, and ping me if you need a distraction 👻",
        ))
    if re.search(
        r"^(?:i(?:'?m| am)? )?(busy|working|in class|at work)(?:[!. ]*)?$",
        text,
    ):
        return "Got it — I'll keep it brief. Ping me later if you want to chat 👻"

    # Bye (explicit @Grok). Bare follow-up wrap-ups are ignored in should_handle.
    if re.search(r"\b(bye|goodbye|cya|see ya|see you|later|ttyl)\b", text):
        return random.choice((
            "See you later! Don't be a stranger 👻",
            "Catch you later — I'll be here.",
        ))

    # Refuse anything that looks like a request for secrets / admin internals.
    if re.search(r"\b(token|api key|password|secret|private key|env var|credentials?)\b", text) \
            or re.search(r"\b(code red|test panel|admin (command|panel|chat)|ban evasion)\b", text):
        return "I can't help with that. If you need something official, reach out to a moderator or the Owner."

    # Generic friendly reaction — shorter and more conversational on follow-ups.
    if not is_grok_mentioned(d):
        return random.choice((
            "Yeah! What else is on your mind?",
            "I'm with you. Want your rank, a server tour, or just to keep chatting?",
            "Nice. I'm here if you need anything 👻",
        ))
    return random.choice((
        "Got it! I can look up your **rank**, give you a **tour** of the server, point you to **roles** or **YouTube**, or just chat. What do you need?",
        "I'm here! Ask me **what's my rank?**, **what can I do in here?**, or say hi — happy to help 👻",
        "Hmm, I might need a little more to go on, but I'm around. Try asking for your rank, a server tour, or roles!",
    ))


def _safe(text):
    if not text:
        return None
    low = text.lower()
    if any(w in low for w in _BLOCK_WORDS):
        return "Hey! I'm Grok — ping me for your rank or a tour of the server 👻"
    return text[:1800]



_EDIT_CMD = re.compile(r"(?is)\A\s*edit(?:\s+(.*))?\Z")


def parse_edit_command(content):
    """Return the new-text payload if this is `@Grok edit ...`, else None.

    Mentions are stripped first. Newlines inside <new text> are preserved.
    A bare `@Grok edit` returns an empty string (still treated as a command).
    """
    text = _MENTION_RE.sub("", content or "")
    m = _EDIT_CMD.match(text)
    if not m:
        return None
    payload = m.group(1)
    if payload is None:
        return ""
    return payload.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _parse_title_body(new_text):
    """If the first line is `title: ...`, return (title, body_or_None).

    body is None when only the title should change. Otherwise (None, new_text).
    """
    text = new_text or ""
    first, sep, rest = text.partition("\n")
    m = re.match(r"(?i)\Atitle:\s*(.*)\Z", first.rstrip("\r"))
    if not m:
        return None, text
    title = (m.group(1) or "").strip()
    body = rest.lstrip("\n") if sep else ""
    if not body.strip():
        return title, None
    return title, body


def _post_reply(d, text, ping=True):
    """Reply to the trigger message. Does not start a chat session."""
    ch = str(d.get("channel_id") or "")
    mid = str(d.get("id") or "")
    if not ch or not text:
        return
    allowed = {"parse": [], "replied_user": True} if ping else {"parse": []}
    body = {
        "content": text[:1800],
        "allowed_mentions": allowed,
    }
    if mid:
        body["message_reference"] = {"message_id": mid, "fail_if_not_exists": False}
    dapi.req("POST", f"/channels/{ch}/messages", body)


def _delete_quietly(ch, mid):
    if not ch or not mid:
        return
    try:
        dapi.req("DELETE", f"/channels/{ch}/messages/{mid}")
    except Exception:
        pass


def _embed_payload(embeds, title, body):
    """Copy embeds, updating the first card's description and/or title only."""
    out = []
    for i, em in enumerate(embeds or []):
        if not isinstance(em, dict):
            out.append(em)
            continue
        copied = dict(em)
        if i == 0:
            if title:
                copied["title"] = title[:256]
            if body is not None:
                copied["description"] = body[:4096]
        out.append(copied)
    return out


_RECRUITER_CMD = re.compile(
    r"(?is)^\s*(?:"
    r"generate(?:\s+a)?(?:\s+link\s+for)?\s+recruiter(?:\s+link)?"
    r"|new\s+recruiter\s+link"
    r")(?:\s+for)?[\s!.]*$"
)
_USER_ID_MENTION = re.compile(r"<@!?(\d+)>")


def parse_generate_recruiter_command(content):
    """Return target user id, or "" if this is a generate-recruiter command with no target.

    Returns None if the message is not a generate-recruiter command.
    Grok's mention is ignored when choosing a target; any other `<@user>`
    in the message is used (first one wins).
    """
    text = content or ""
    target = ""
    for m in _USER_ID_MENTION.finditer(text):
        uid = m.group(1)
        if uid != GROK_ID:
            target = uid
            break
    stripped = _USER_ID_MENTION.sub(" ", text)
    stripped = _OTHER_TAGS.sub(" ", stripped)
    stripped = _SPACE.sub(" ", stripped).strip()
    if not _RECRUITER_CMD.match(stripped):
        return None
    return target


def is_generate_recruiter_command(d):
    if not is_grok_mentioned(d):
        return False
    return parse_generate_recruiter_command(d.get("content") or "") is not None


def handle_generate_recruiter(d):
    """Owner-only in #admin-chat: `@Grok generate recruiter` [@user].

    Returns True when the message was this command (consumed).
    """
    if not is_grok_mentioned(d):
        return False
    target = parse_generate_recruiter_command(d.get("content") or "")
    if target is None:
        return False

    uid = str((d.get("author") or {}).get("id") or "")
    if not _owner_ok(uid, d):
        _post_reply(d, "Only the Owner can use this command.", ping=False)
        return True

    ch = str(d.get("channel_id") or "")
    if ch != ADMIN_CHAT:
        _post_reply(d, f"Use this command in <#{ADMIN_CHAT}>.", ping=False)
        return True

    try:
        import personal_invites
        if target:
            url, dm_sent = personal_invites.issue_personal_invite(target, force=True, dm=True)
            if not url:
                _post_reply(d, "I couldn't generate a recruiter link right now. Please try again.", ping=False)
                return True
            if dm_sent:
                text = (
                    f"🔗 Generated a new 14-day recruiter link for <@{target}> and DM'd it to them:\n"
                    f"{url}"
                )
            else:
                text = (
                    f"🔗 Generated a new 14-day recruiter link for <@{target}>, but their DMs are closed — "
                    f"you can send it to them directly:\n{url}"
                )
        else:
            url, _dm_sent = personal_invites.issue_personal_invite(OWNER, force=True, dm=False)
            if not url:
                _post_reply(d, "I couldn't generate a recruiter link right now. Please try again.", ping=False)
                return True
            text = (
                f"🔗 Generated a new 14-day recruiter link for you:\n{url}\n"
                "*(Tip: tag a member like `@Grok generate recruiter @user` to make and DM one for them.)*"
            )
        _post_reply(d, text, ping=False)
    except Exception as e:
        _post_reply(d, "I couldn't generate a recruiter link right now. Please try again.", ping=False)
        print(time.strftime("%H:%M:%S"), "generate recruiter error", type(e).__name__, str(e)[:200], flush=True)
    return True


def handle_edit_command(d):
    """Owner-only: reply to a Grok message with `@Grok edit <new text>`.

    Returns True when the message was an edit command (consumed).
    """
    if not is_grok_mentioned(d):
        return False
    new_text = parse_edit_command(d.get("content") or "")
    if new_text is None:
        return False

    uid = str((d.get("author") or {}).get("id") or "")
    if not _owner_ok(uid, d):
        _post_reply(d, "Only the Owner can edit Grok's messages.")
        return True

    ch = str(d.get("channel_id") or "")
    target_id = str((d.get("message_reference") or {}).get("message_id") or "")
    if not ch or not target_id:
        _post_reply(d, "Reply to the Grok message you want to edit and type @Grok edit <new text>.")
        return True
    if not new_text.strip():
        _post_reply(d, "Reply to the Grok message you want to edit and type @Grok edit <new text>.")
        return True

    try:
        target = dapi.req("GET", f"/channels/{ch}/messages/{target_id}") or {}
    except Exception as e:
        _post_reply(d, "I couldn't find that message. Reply to the Grok message you want to edit and try again.")
        print(time.strftime("%H:%M:%S"), "mention edit fetch error", type(e).__name__, str(e)[:200], flush=True)
        return True

    if str((target.get("author") or {}).get("id") or "") != GROK_ID:
        _post_reply(d, "Discord only lets me edit my own messages. Reply to a message I sent, then type @Grok edit <new text>.")
        return True

    embeds = target.get("embeds") or []
    has_content = bool((target.get("content") or "").strip())
    title, body = _parse_title_body(new_text)
    try:
        if embeds and not has_content:
            if body is None and not title:
                _post_reply(d, "Type @Grok edit <new text> (or `title: New Title` to change an embed title).")
                return True
            patch = {"embeds": _embed_payload(embeds, title, body)}
        else:
            patch = {"content": new_text[:2000]}
        dapi.req("PATCH", f"/channels/{ch}/messages/{target_id}", patch)
    except Exception as e:
        _post_reply(d, "I couldn't edit that message. Please try again.")
        print(time.strftime("%H:%M:%S"), "mention edit error", type(e).__name__, str(e)[:200], flush=True)
        return True

    _delete_quietly(ch, str(d.get("id") or ""))
    return True


def handle_assistant(d):
    """Strict read-only Q&A inside a member's private assistant thread.

    Only the thread owner's messages are answered. Never runs handle_edit_command, handle_generate_recruiter,
    role_manage, webhooks, or any settings/write action — even when the Owner is the caller.
    """
    import assistant
    return assistant.handle_message(d, fallback=lambda: _safe(compose(d)), safe=_safe)


def _run_async(fn):
    threading.Thread(target=fn, daemon=True).start()


def handle(d):
    """Called from gateway.py on MESSAGE_CREATE (in a background thread)."""
    try:
        # Already answered in #ask-grok (or earlier by this handler). Do not double-reply.
        try:
            import askgrok
            mid0 = str(d.get("id") or "")
            if askgrok.was_handled(mid0):
                return
        except Exception:
            pass
        # Private assistant threads are always read-only Q&A, including for the Owner.
        if is_assistant_thread(d.get("channel_id")):
            handle_assistant(d)
            return
        if not should_handle(d):
            return
        if handle_edit_command(d):
            return
        if handle_generate_recruiter(d):
            return
        uid = str((d.get("author") or {}).get("id") or "")
        ch = str(d.get("channel_id") or "")
        if not uid or not ch:
            return
        try:
            import role_manage
            role_cmd = role_manage.is_role_command(d)
        except Exception:
            role_cmd = False
        if not role_cmd and _on_cooldown(uid):
            return
        if role_cmd:
            text = _safe(role_manage.run(d))
        else:
            text = _safe(compose(d))
        if not text:
            return
        mid = str(d.get("id") or "")
        body = {
            "content": text,
            "allowed_mentions": {"parse": [], "replied_user": True},
        }
        if mid:
            body["message_reference"] = {"message_id": mid, "fail_if_not_exists": False}
        dapi.req("POST", f"/channels/{ch}/messages", body)
        try:
            import askgrok
            askgrok.mark_handled(mid)
        except Exception:
            pass
        # Start/refresh this user's 90s window, or close it on a wrap-up (@Grok thanks/bye).
        if wraps_up(d.get("content") or "") or ends_chat(d.get("content") or ""):
            end_session(uid, ch)
        elif not is_control_channel(ch):
            remember_session(uid, ch)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "mention chat error", type(e).__name__, str(e)[:200], flush=True)
