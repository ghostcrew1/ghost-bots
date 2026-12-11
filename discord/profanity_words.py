"""Shared English profanity list + matcher for Enforcer's text filter and VC Guard.

Used by automod_language.py (text, including the Owner-test DM) and voice_filter.py
(VC Guard / Enforcer voice). One source of truth so both stay in sync.

Matching is case-insensitive and tolerates repeated letters (fuuuck), separators
and spaces (f u c k, f.u.c.k), and common leetspeak (f*ck, sh1t, @ss, $hit).
Word-boundary checks plus a whitelist avoid Scunthorpe-style false positives
(class, assume, pass, hello, Dickens, cocktail, scrap, shoe, Phoebe).

Never prints tokens. The list itself is not logged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
import filter_data as _FD  # private word lists live in state file filter_lists.json (not in the public code repo)

# ───────────── categories ─────────────
# Keep mild words like damn/hell/crap/heck unlisted (existing "hell yeah" / "damn that's crazy" tests).

_PROFANITY_BASE = _FD.get("profanity_words", "_PROFANITY_BASE", [])

# ph- / typo variants (explicit, not a blanket ph→f substitution)
_PROFANITY_EXTRA = _FD.get("profanity_words", "_PROFANITY_EXTRA", [])

_SEXUAL_BASE = _FD.get("profanity_words", "_SEXUAL_BASE", [])

# multi-word sexual / profanity phrases (matched with flexible separators)
_PHRASES = [tuple(p) for p in _FD.get("profanity_words", "_PHRASES", [])]

_SLUR_BASE = _FD.get("profanity_words", "_SLUR_BASE", [])

# Additional well-known slurs / ableist terms (kept as whole words only).
_SLUR_EXTRA = _FD.get("profanity_words", "_SLUR_EXTRA", [])

WHITELIST = frozenset({
    "class", "classes", "classic", "classics", "classical", "classically",
    "classify", "classified", "classifying", "classification", "classifications",
    "classmate", "classmates", "classroom", "classrooms", "classy",
    "pass", "passes", "passed", "passing", "passenger", "passengers",
    "password", "passwords", "passage", "passages", "passport", "passports",
    "compass", "surpass", "surpassed", "surpassing",
    "assume", "assumes", "assumed", "assuming", "assumption", "assumptions",
    "bass", "basses", "grass", "grasses", "grassy",
    "embarrass", "embarrassed", "embarrassing", "embarrassment",
    "assassin", "assassins", "assassinate", "assassinated", "assassination",
    "asset", "assets", "assist", "assists", "assisted", "assisting",
    "assistance", "assistant", "assistants",
    "assign", "assigns", "assigned", "assigning", "assignment", "assignments",
    "associate", "associates", "associated", "association", "associations",
    "massachusetts", "scunthorpe",
    "hello", "hellos", "shell", "shells", "shelled", "shelling",
    "dickens", "dickenson", "dickinson",
    "cocktail", "cocktails", "peacock", "peacocks",
    "shuttlecock", "weathercock", "cockpit", "cockpits", "cockatoo", "cockatoos",
    "scrap", "scraps", "scrapped", "scrapping", "scrape", "scraped", "scraper", "scraping",
    "shoe", "shoes", "shoed", "shod", "shoelace", "shoelaces", "shoebox", "horseshoe", "horseshoes",
    "phoebe",
    "whoever", "however", "therapist", "therapists", "therapy",
    "shiitake", "shitake", "shiitakes",
    "raccoon", "raccoons", "racoon", "racoons",
    "hello", "assignment",
    "cockerel", "cockerels", "cocked",
    "document", "documents", "title", "titled",  # no
    "spice", "spicy", "spices",
    "channel", "channels",
    "japan", "japanese",
    "cork", "corks",
    "button", "buttons",
    "grape", "grapes",
    "plass",  # typo insurance
    "assert", "asserts", "asserted", "asserting", "assertion", "assertions",
    "assemble", "assembled", "assembling", "assembly", "assemblies",
    "assess", "assessed", "assessing", "assessment", "assessments",
    "asset", "assets",
    "bassoon", "bassoons",
    "chassis",
    "hassle", "hassles", "hassled",
    "lass", "lasses", "lasso",
    "mass", "masses", "massive",
    "morass",
    "sassy",
    "gassy",
    "tassel", "tassels",
    "watercress", "cress",
    "windlass",
    "cuirass",
    "analytics", "analytic", "analysis", "analog", "analogy",
    "scrap", "hello",
    "phoenician", "phoenix", "phone", "phones", "phonetic",
    "hope", "hopes", "hoped", "hoping", "hopeful",
    "home", "homes", "honey", "honest", "honor", "honour", "hook", "hooks", "hood", "hoods",
    "hospital", "host", "hosts", "hot", "hotel", "hotels",
    "who", "whom", "whose", "whole", "wholesome",
    "started", "start", "mustard", "custard",
    "retardant", "fire",  # "fire retardant" — retardant is technical; we dropped retardant from slurs
    "niggling", "niggle",
    "cocktail",
})
# Remove anything we accidentally put in whitelist that we actually want to flag
WHITELIST = frozenset(w for w in WHITELIST if w not in {"cocked", "no", "fire"})

# Adjacent-token exceptions (transcript / phrase contexts).
SAFE_NEXT = {k: set(v) for k, v in _FD.get("profanity_words", "SAFE_NEXT", {}).items()}
SAFE_PREV = {k: set(v) for k, v in _FD.get("profanity_words", "SAFE_PREV", {}).items()}

LEET = {
    "a": "a@4àáâä",
    "b": "b8",
    "c": "cç",
    "e": "e3€éèêë",
    "g": "g9",
    "i": "i1!|íìîï",
    "l": "l",
    "o": "o0óòôö",
    "s": "s$5z",
    "t": "t7+",
    "u": "uüùû",
}


@dataclass(frozen=True)
class Hit:
    surface: str
    canonical: str
    category: str  # "profanity" | "sexual" | "slur"


def _forms_short(base, extras=()):
    """Manual forms for short / sensitive stems (no aggressive suffixing)."""
    out = {base, *extras}
    return out


def _all_terms():
    """Return {word: category} for every listed form. Longer keys first is applied at regex build."""
    cat = {}
    def add(words, c):
        for w in words:
            w = w.strip().lower()
            if not w or not any(ch.isalpha() for ch in w):
                continue
            # first category wins unless we overwrite with more specific later
            if w not in cat:
                cat[w] = c
    add(_PROFANITY_BASE, "profanity")
    add(_PROFANITY_EXTRA, "profanity")
    add(_SEXUAL_BASE, "sexual")
    add(_SLUR_BASE, "slur")
    add(_SLUR_EXTRA, "slur")
    for phrase, c in _PHRASES:
        cat[phrase] = c
    # compounds already in bases; add common STT splits as spaced phrases
    for a, b, c in _FD.get("profanity_words", "_STT_SPLITS", []):
        cat[f"{a} {b}"] = c
    # never let a whitelist term or a leaked stopword be a bad word
    _drop = WHITELIST | {"a", "an", "as", "at", "be", "by", "for", "if", "in", "is", "it",
                         "of", "on", "or", "so", "the", "to", "too", "and", "are", "was",
                         "broad", "cripple", "slur", "only", "when", "used", "verb", "hard"}
    for w in list(cat):
        if w in _drop or (" " not in w and len(w) < 3):
            cat.pop(w, None)
    # Prefer an unspaced canonical form ("bull shit" -> list under "bullshit" if present)
    # Keep the spaced pattern as a key; find_hits remaps via CANONICAL.
    return cat


TERMS = _all_terms()  # word/phrase -> category

# Spaced STT splits map onto the unspaced listed form.
CANONICAL = {}
for _w in list(TERMS):
    if " " in _w:
        tight = _w.replace(" ", "")
        if tight in TERMS:
            CANONICAL[_w] = tight


def _char_class(ch):
    ch = ch.lower()
    vars_ = LEET.get(ch, ch)
    # unique chars, escaped for use in []
    seen, body = set(), []
    for c in vars_:
        if c not in seen:
            seen.add(c)
            body.append(c if c not in r"\]^- " else "\\" + c)
    # * or ** can stand in for this one letter (p*ssy, f*ck).
    return "(?:[" + "".join(body) + r"]+|\*+)"


# separators allowed *between* letters of a word.
# Asterisks are a letter wildcard (f*ck, p*ssy), not a separator, so they don't
# get swallowed before the next letter class.
_SEP = r"[\s.\-_|,+/\\'’~:]*"


def _word_pattern(word):
    """Pattern for one listed word/phrase, with leet, optional separators, repeated letters."""
    chunks = []
    i = 0
    w = word.lower()
    while i < len(w):
        if w[i] == " ":
            chunks.append(r"[\s\W]+")
            i += 1
            continue
        # leading f may also be written "ph"
        if w[i] == "f" and (i == 0 or w[i - 1] == " "):
            chunks.append(r"(?:ph|[f]+)")
        else:
            chunks.append(_char_class(w[i]))
        i += 1
        if i < len(w) and w[i] != " ":
            chunks.append(_SEP)
        elif i < len(w) and w[i] == " ":
            pass
    return "(?:" + "".join(chunks) + ")"


def _compile():
    items = sorted(TERMS.items(), key=lambda kv: (-len(kv[0].replace(" ", "")), -len(kv[0]), kv[0]))
    alts = []
    index = []
    for i, (word, cat) in enumerate(items):
        alts.append(f"({_word_pattern(word)})")
        index.append((word, cat))
    # Boundary: not letters/digits immediately before or after (so class/pass/shoe/Dickens are safe).
    pat = r"(?i)(?<![a-zA-Z0-9])(?:" + "|".join(alts) + r")(?![a-zA-Z0-9])"
    return re.compile(pat), index


_REGEX, _INDEX = _compile()
_TOKEN = re.compile(r"[a-zA-Z0-9]+")


def word_count():
    """Number of unique listed word/phrase forms (canonical spellings)."""
    return len(TERMS)


def category_counts():
    out = {"profanity": 0, "sexual": 0, "slur": 0}
    for c in TERMS.values():
        out[c] = out.get(c, 0) + 1
    return out


def _tokens(text):
    return [m.group(0).lower() for m in _TOKEN.finditer(text or "")]


def _token_at(text, pos, direction):
    """Alphanumeric token immediately before (direction=-1) or after (1) a character index."""
    if direction < 0:
        left = text[:pos]
        ms = list(_TOKEN.finditer(left))
        return ms[-1].group(0).lower() if ms else ""
    right = text[pos:]
    m = _TOKEN.search(right)
    return m.group(0).lower() if m else ""


def _normalized_token_span(text, start, end):
    """The full alphanumeric token(s) covering the match, lowercased, letters/digits only."""
    # expand to token boundaries
    a, b = start, end
    while a > 0 and text[a - 1].isalnum():
        a -= 1
    while b < len(text) and text[b].isalnum():
        b += 1
    return re.sub(r"[^a-z0-9]+", "", text[a:b].lower())


def _is_safe_context(text, start, end, canonical):
    prev = _token_at(text, start, -1)
    nxt = _token_at(text, end, 1)
    if nxt in SAFE_NEXT.get(canonical, ()):
        return True
    if prev in SAFE_PREV.get(canonical, ()):
        return True
    whole = _normalized_token_span(text, start, end)
    if whole in WHITELIST:
        return True
    return False


_STARRED_DEFAULTS = tuple((re.compile(p, f), w) for p, f, w in _FD.get("profanity_words", "_STARRED_DEFAULTS", []))

def _match_starred(token):
    """Map a censored token like 'f**k' or 'a**hole' to a (canonical, category) in TERMS."""
    if not token or "*" not in token:
        return None
    for rx, word in _STARRED_DEFAULTS:
        if rx.match(token):
            if word in TERMS:
                return word, TERMS[word]
    # Each * is one hidden character (f**k -> f..k). Leet in the visible letters is allowed.
    parts = []
    for c in token.lower():
        if c == "*":
            parts.append(".")
        elif c.isalnum():
            vars_ = LEET.get(c, c)
            body = "".join(ch if ch not in r"\]^- " else "\\"+ch for ch in dict.fromkeys(vars_))
            parts.append("[" + body + "]")
        else:
            return None
    try:
        rx = re.compile("^" + "".join(parts) + "$")
    except re.error:
        return None
    hits = [(w, c) for w, c in TERMS.items() if " " not in w and rx.match(w)]
    if not hits:
        return None
    hits.sort(key=lambda kv: -len(kv[0]))
    return hits[0]


def find_hits(text, extra=None):
    """Return deduped Hit objects in order of appearance.

    extra: optional iterable of additional canonical words treated as profanity
    (used for live AutoMod keyword extras like tests' 'zzunique').
    """
    if not text or not str(text).strip():
        return []
    raw = str(text)
    rx, index = _REGEX, _INDEX
    extras = [w for w in (extra or []) if w and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9' ]*", w)]
    if extras:
        # Build a small additional regex; don't mutate the global one.
        extra_alts = []
        extra_idx = []
        for w in extras:
            extra_alts.append(f"({_word_pattern(w.lower())})")
            extra_idx.append((w.lower(), "profanity"))
        extra_rx = re.compile(r"(?i)(?<![a-zA-Z0-9])(?:" + "|".join(extra_alts) + r")(?![a-zA-Z0-9])")
    else:
        extra_rx, extra_idx = None, []

    found = []
    seen_can = set()

    def add_hit(surface, canonical, cat, start, end):
        if "*" in (surface or ""):
            mapped = _match_starred(surface)
            if mapped:
                canonical, cat = mapped
        canonical = CANONICAL.get(canonical, canonical)
        cat = TERMS.get(canonical, cat)
        if canonical in seen_can:
            return
        if _is_safe_context(raw, start, end, canonical):
            return
        seen_can.add(canonical)
        found.append(Hit(surface=surface, canonical=canonical, category=cat))

    # Censored tokens (f**k, a**hole, F***): * stands for hidden letters.
    for m in re.finditer(r"(?i)(?<![a-zA-Z0-9])([a-zA-Z][a-zA-Z0-9]*\*+[a-zA-Z0-9*]*)(?![a-zA-Z0-9])", raw):
        tok = m.group(1)
        mapped = _match_starred(tok)
        if mapped:
            add_hit(tok, mapped[0], mapped[1], m.start(1), m.end(1))

    def consume(regex, idx):
        for m in regex.finditer(raw):
            # which group matched
            gi = m.lastindex
            if not gi:
                continue
            canonical, cat = idx[gi - 1]
            add_hit(raw[m.start():m.end()], canonical, cat, m.start(), m.end())

    consume(rx, index)
    if extra_rx is not None:
        consume(extra_rx, extra_idx)
    found.sort(key=lambda h: raw.lower().find(h.surface.lower()) if h.surface else 0)
    # Re-sort by actual first occurrence: consume already walked in order, but extras were second.
    # Re-scan positions:
    def pos(h):
        p = raw.lower().find(h.surface.lower())
        return p if p >= 0 else 10**9
    found.sort(key=pos)
    return found


def find_bad(text, extra=None):
    """Voice-filter shape: [(canonical, category), ...] with category profanity|sexual|slur."""
    return [(h.canonical, h.category) for h in find_hits(text, extra=extra)]


def scan_content(text, extra=None):
    """Text-filter shape: {'word': surface, 'reason': ...} or None."""
    hits = find_hits(text, extra=extra)
    if not hits:
        return None
    h = hits[0]
    reason = {"profanity": "profanity", "sexual": "sexual content", "slur": "a slur"}.get(h.category, h.category)
    return {"word": h.surface, "reason": reason, "canonical": h.canonical, "category": h.category}


# Reasonable self-check used by tests: the three words Mark named are present.
REQUIRED = tuple(_FD.get("profanity_words", "REQUIRED", []))
