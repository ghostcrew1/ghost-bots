"""⭐ Helper rules, actions and the TIMEOUT GUIDE.

One source of truth: the #📜│helper-rules posts, the welcome DM, Enforcer's review and the preview
images all read from here. Each offense has exactly one action: a timeout of a fixed length, a Kick, or a Ban.
The list is ordered from the smallest punishment to the biggest.
"""
import json, re
import filter_data as _FD  # private lists in state file filter_lists.json

CHANNELS_FILE = "/data/discord/helper_channels.json"

# action: "timeout" (seconds set), "kick", or "ban". Ordered smallest -> biggest, and by severity within an action.
GUIDE = [
    {"key": "caps_emoji",    "label": "Excessive caps or emoji spam",                "action": "timeout", "seconds": 600,   "text": "10-minute timeout"},
    {"key": "spoilers",      "label": "Spoilers without tags",                       "action": "timeout", "seconds": 600,   "text": "10-minute timeout"},
    {"key": "mild_rude",     "label": "Mild rudeness or trolling",                   "action": "timeout", "seconds": 900,   "text": "15-minute timeout"},
    {"key": "begging",       "label": "Begging (Nitro, roles, money)",               "action": "timeout", "seconds": 900,   "text": "15-minute timeout"},
    {"key": "ghost_ping",    "label": "Ghost pinging",                               "action": "timeout", "seconds": 900,   "text": "15-minute timeout"},
    {"key": "offtopic",      "label": "Off-topic or spam after a warning",           "action": "timeout", "seconds": 1200,  "text": "20-minute timeout"},
    {"key": "arguing_staff", "label": "Arguing with staff after being told to stop", "action": "timeout", "seconds": 1800,  "text": "30-minute timeout"},
    {"key": "bad_profile",   "label": "Inappropriate nickname or avatar (after being asked to change)", "action": "timeout", "seconds": 1800, "text": "30-minute timeout"},
    {"key": "vc_disrupt",    "label": "Voice chat disruption (mic spam, loud noises, soundboard spam)", "action": "timeout", "seconds": 1800, "text": "30-minute timeout"},
    {"key": "spam",          "label": "Spamming or flooding",                        "action": "timeout", "seconds": 3600,  "text": "1-hour timeout"},
    {"key": "mass_ping",     "label": "Mass pings or ping spam",                     "action": "timeout", "seconds": 3600,  "text": "1-hour timeout"},
    {"key": "ad",            "label": "Advertising or self-promo without permission","action": "timeout", "seconds": 3600,  "text": "1-hour timeout"},
    {"key": "dm_ad",         "label": "Unsolicited DM advertising",                  "action": "timeout", "seconds": 3600,  "text": "1-hour timeout"},
    {"key": "harassment",    "label": "Harassing or bullying",                       "action": "timeout", "seconds": 14400, "text": "4-hour timeout"},
    {"key": "nsfw",          "label": "NSFW content",                                "action": "timeout", "seconds": 21600, "text": "6-hour timeout"},
    {"key": "impersonate",   "label": "Impersonating staff or a bot",                "action": "timeout", "seconds": 21600, "text": "6-hour timeout"},
    {"key": "piracy",        "label": "Sharing pirated content or cheats",           "action": "timeout", "seconds": 21600, "text": "6-hour timeout"},
    {"key": "drama",         "label": "Spreading drama or leaking private chats",    "action": "timeout", "seconds": 21600, "text": "6-hour timeout"},
    {"key": "slur",          "label": "Slurs or hate speech",                        "action": "timeout", "seconds": 86400, "text": "1-day timeout"},
    {"key": "repeat",        "label": "Repeat offender (2+ past timeouts for any of the above)", "action": "kick", "text": "Kick"},
    {"key": "raid",          "label": "Raiding, or an alt / ban-evasion account",    "action": "ban", "text": "Ban"},
    {"key": "scam",          "label": "Scam or phishing links",                      "action": "ban", "text": "Ban"},
    {"key": "malware",       "label": "Malware or IP grabbers",                      "action": "ban", "text": "Ban"},
    {"key": "gore",          "label": "Gore or extreme violent content",             "action": "ban", "text": "Ban"},
    {"key": "threats",       "label": "Threats or sharing personal info (doxxing)",  "action": "ban", "text": "Ban"},
    {"key": "hate_raid",     "label": "Hate raids or coordinated harassment",        "action": "ban", "text": "Ban"},
    {"key": "selfharm",      "label": "Encouraging self-harm",                       "action": "ban", "text": "Ban"},
    {"key": "underage",      "label": "Underage user (under 13, Discord ToS)",       "action": "ban", "text": "Ban"},
]
BY_KEY = {g["key"]: g for g in GUIDE}
OFFENSE_KEYS = tuple(BY_KEY)
RANK = {"timeout": 0, "kick": 1, "ban": 2}
HELPER_MAX = 86400
HOLD_SEC = 86400          # 1-day safety hold while the Owner decides a kick or ban
EXCESS_FACTOR = 2
REPEAT_DAYS = 30
TIMEOUT_KEYS = tuple(g["key"] for g in GUIDE if g["action"] == "timeout")

# Phrases Enforcer looks for in messages (lowercase). "repeat", and a few context-only offenses, have none
# because they can't be judged from a chat message alone (the AI still knows them).
PHRASES = {k: list(v) for k, v in _FD.get("helper_rules", "PHRASES", {}).items()}

# Structural / regex checks used alongside PHRASES. Keys must exist in GUIDE.
SCAM_RE = r"(free\s*nitro|steamcommunity\.com/gift|@everyone.{0,80}https?://|(?:bit\.ly|tinyurl\.com)/\S*)"
MALWARE_RE = r"(grabify|ip\s*log(?:ger)?|ip\s*grabber|token\s*log(?:ger)?|token\s*steal|nitro\.exe)"
THREAT_RE = (
    r"(i('?ll| will) (kill|murder|shoot|stab|hurt|beat|find) (you|u)\b|"
    r"i('?m| am) going to (kill|hurt|find) you|"
    r"i know where you live|coming (over )?to your (house|address|place)|"
    r"\bdoxx?(ing)?\b|your (home )?address is|your (phone number|ssn|social))"
)
DOX_RE = (
    r"\b(\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b|"
    r"\b\d{1,5}\s+[A-Za-z0-9.'-]+\s+(street|st\.?|avenue|ave\.?|road|rd\.?|drive|dr\.?|lane|ln\.?|blvd|boulevard|court|ct\.?)\b"
)
RAID_RE = r"\b(raid(ing)? this server|join the raid|nuk(e|ing) (the )?server|ban evasion|this is an? alt|my main (got )?banned)\b"
HATE_RAID_RE = r"\b(hate\s*raid|coordinated (raid|harassment)|raid and (slur|spam))\b"
INVITE_RE = r"(discord\.gg/|discord\.com/invite/)"
SELFHARM_RE = r"\b(kys|kill yourself|kyself|go kill yourself|you should (go )?die|go die)\b"
UNDERAGE_RE = r"\b(i(?:['’]?m| am)\s*(?:1[0-2]|[1-9])\b|i(?:['’]?m| am) under\s*13)\b"
CUSTOM_EMOJI_RE = r"<a?:\w+:\d+>"



import re as _re

_EMOJI_RE = _re.compile(
    r"(?:<a?:\w+:\d+>|[\U0001F300-\U0001FAFF]|[\u2600-\u27BF]|[\uFE0F\u200d])"
)


def _phrases_hit(text, key):
    t = (text or "").lower()
    return any(p in t for p in PHRASES.get(key) or [])


def classify_text(content, mentions=0):
    """Offense keys suggested by one message. Conservative: only clear hits. Used by Enforcer's rule checks."""
    t = content or ""
    low = t.lower()
    keys = []
    letters = [c for c in t if c.isalpha()]
    if len(letters) >= 20 and sum(c.isupper() for c in letters) / len(letters) >= 0.7:
        keys.append("caps_emoji")
    emojis = _EMOJI_RE.findall(t)
    if len(emojis) >= 15 or (emojis and emojis.count(emojis[0]) >= 8 and len(emojis) >= 8):
        keys.append("caps_emoji")
    if mentions >= 6:
        keys.append("mass_ping")
    if _re.search(MALWARE_RE, low):
        keys.append("malware")
    if _re.search(SCAM_RE, low) or ("free nitro" in low):
        keys.append("scam")
    elif _re.search(INVITE_RE, low) or _phrases_hit(low, "ad"):
        keys.append("ad")
    if _re.search(SELFHARM_RE, low) or _phrases_hit(low, "selfharm"):
        keys.append("selfharm")
    if _re.search(THREAT_RE, t, _re.I) or _re.search(DOX_RE, t, _re.I) or _phrases_hit(low, "threats"):
        keys.append("threats")
    if _re.search(HATE_RAID_RE, low):
        keys.append("hate_raid")
    if _re.search(RAID_RE, low, _re.I) or _phrases_hit(low, "raid"):
        keys.append("raid")
    if _re.search(UNDERAGE_RE, low):
        keys.append("underage")
    for key in ("begging", "ghost_ping", "spoilers", "vc_disrupt", "bad_profile", "dm_ad",
                "harassment", "nsfw", "impersonate", "piracy", "drama", "gore"):
        if _phrases_hit(low, key):
            keys.append(key)
    # unique, keep order
    out = []
    for k in keys:
        if k in BY_KEY and k not in out:
            out.append(k)
    return out


def severity(key):
    g = BY_KEY[key]
    return (RANK[g["action"]], g.get("seconds") or 0)


def guide_line(g):
    return f"**{g['label']}**: {g['text']}"


def channel_ids():
    try: return json.load(open(CHANNELS_FILE))
    except Exception: return {}


def rules_embed():
    return {
        "title": "⭐ Helper Rules",
        "color": 0xF1C40F,
        "description": (
            "Being a Helper means the community trusts you. Read this, then the Actions and the Punishment Guide, before you use a command.\n\n"
            "**1. Be fair.** Treat everyone the same, whether they're new or a friend of a friend.\n"
            "**2. Give a real reason.** Every request needs a true, specific reason, like \"spamming ads in #text-chat\".\n"
            "**3. No grudges.** Never punish someone because of an argument with you or because you don't like them.\n"
            "**4. Don't punish friends or other staff.** Helpers, Moderators, Admins and the Owner are off limits. Ask a Moderator instead.\n"
            "**5. Use only the Helper commands.** `/helper-timeout`, `/helper-kick` and `/helper-ban` are your only tools. "
            "You don't have Discord's own timeout, kick or ban powers, and you can't delete messages. Don't ask someone else to do it for you.\n"
            "**6. Pick the action the guide says, and never go heavier.** A lighter action is fine if you're unsure. Going heavier is misuse.\n"
            "**7. Send the serious stuff up.** Even when the guide says Ban, tell the Owner. Grok Enforcer will also DM the Owner when a ban goes through.\n\n"
            "**Every request is checked first.** Grok Enforcer reads the member's recent messages, your reason and their record *before* anything happens. "
            "If it holds up, it goes through. If Enforcer isn't sure about a timeout, the Owner decides and nothing happens yet. "
            "If Enforcer isn't sure about a kick or a ban, the member gets a 1-day timeout as a safety hold and the Owner decides.\n\n"
            "**What happens if you break the rules** ⚠️\n"
            "• A made-up or unfair request means you **lose Helper right away** and the Owner is told.\n"
            "• Going a little heavier than the guide (a timeout under double the listed length, or a kick where a timeout was due) "
            "gets cut down to the guide's action and you get a warning.\n"
            "• Going two steps heavier (a ban where a timeout was due), more than double a listed timeout, or doing it twice within 30 days "
            "means you **lose Helper right away** and the Owner is told. The guide's action is still applied if the offense was real."
        ),
        "footer": {"text": "Grok Enforcer • Ghost Squad 👻"},
    }


def actions_embed():
    return {
        "title": "⚖️ Actions",
        "color": 0x3498DB,
        "description": (
            "Helpers can request three things, from lightest to heaviest. Grok Enforcer checks every one before it happens.\n\n"
            "**Timeout** — The member stays in the server but can't talk for a set time.\n"
            "Use `/helper-timeout user:@member duration:15m reason:…`\n"
            "Pick the exact length the guide lists for that offense.\n\n"
            "**Kick** — The member is removed and **can rejoin**.\n"
            "Use `/helper-kick user:@member reason:…`\n"
            "This is for repeat offenders who already have two or more timeouts on their record.\n\n"
            "**Ban** — The member is permanently removed. They can't come back unless the Owner unbans them.\n"
            "Use `/helper-ban user:@member reason:…`\n"
            "This is for the Ban items in the Punishment Guide: raiding or ban-evasion, scams, malware or IP grabbers, "
            "gore, threats or doxxing, hate raids, encouraging self-harm, and underage users (under 13, Discord's ToS).\n\n"
            "Always pick the action the guide says. Never go heavier. A lighter action is allowed, and Enforcer will apply what you asked for once it checks out."
        ),
        "footer": {"text": "Grok Enforcer • Ghost Squad 👻"},
    }


def guide_embed():
    lines = "\n".join(f"• {guide_line(g)}" for g in GUIDE)
    return {
        "title": "⚖️ Punishment Guide (Timeout, Kick, Ban)",
        "color": 0xE67E22,
        "description": (
            "Ordered from the **smallest punishment to the biggest**. Pick the offense that fits and use **this action**, no heavier. "
            "1 day is the longest timeout a Helper can give.\n\n"
            f"{lines}\n\n"
            "**Not on the list?** Don't guess. Ask a Moderator or the Owner.\n"
            "**Repeat offender** means two or more timeouts already on their record. That is a Kick, even if this time the offense would only be a timeout.\n"
            "**Warn first** when it's a small thing (off-topic, mild rudeness). Timeouts are for people who keep going."
        ),
        "footer": {"text": "Grok Enforcer • Ghost Squad 👻"},
    }


def rules_embeds():
    """The three #📜│helper-rules posts, in the order they should appear and be pinned."""
    return [rules_embed(), actions_embed(), guide_embed()]
