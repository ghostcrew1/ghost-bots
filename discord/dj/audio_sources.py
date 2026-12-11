"""Multi-source audio resolver helpers for DJ grok.

Pure / side-effect-light helpers so they can be unit-tested without Discord:
  * is_blocked_error()   - did YouTube refuse us (bot check / sign-in / datacenter-IP block)?
  * friendly_error()     - short, user-safe text (never raw `ERROR: [youtube] ...` text)
  * clean_title()        - strip "(Official Video)", "[HD]", "ft." noise before a SoundCloud search
  * youtube_oembed_title() - public oEmbed title for a YouTube URL (no cookies / auth)
  * pick_soundcloud()    - rank scsearch results, reject 30 s Go+ previews / covers / bootlegs / variants
  * soundcloud_search()  - yt-dlp `scsearchN:` wrapper
  * soundcloud_info()    - full (non-flat) metadata so description/tags/genre can be screened
  * enrich_soundcloud()  - fill in description/tags on a flat search hit
No browser cookies, tokens or credentials are used anywhere.
"""
import json, re, urllib.parse, urllib.request

PREVIEW_MAX_SECS = 35          # SoundCloud Go+ previews are 30 s clips
SC_RESULTS = 8

_BLOCK_PATTERNS = re.compile(
    r"sign in to confirm|confirm you.?re not a bot|not a bot|http error 429|too many requests|"
    r"video unavailable|this video is (?:not available|unavailable|private)|private video|"
    r"requested format is not available|no video formats|unable to extract|po token|"
    r"this content isn.?t available|members-only|age[- ]restricted|http error 403|forbidden|"
    r"couldn.?t download|unavailable in your country|blocked it", re.I)


def is_blocked_error(text: str) -> bool:
    """True when the failure is YouTube refusing / not serving the video (=> try another source)."""
    return bool(text and _BLOCK_PATTERNS.search(text))


def is_bot_check(text: str) -> bool:
    return bool(text and re.search(r"sign in to confirm|not a bot|http error 429|too many requests", text, re.I))


def friendly_error(text: str, title: str = "") -> str:
    """Short user-facing reason; never leaks raw yt-dlp ERROR lines."""
    t = text or ""
    if re.search(r"private|members-only", t, re.I):
        return "that video is private or members-only"
    if re.search(r"age[- ]restricted", t, re.I):
        return "that video is age-restricted"
    if re.search(r"unavailable in your country|not available in your country", t, re.I):
        return "that video isn't available in this region"
    if re.search(r"preview", t, re.I):
        return "I could only find a 30-second preview, not a full-length version"
    if re.search(r"timeout|timed out", t, re.I):
        return "the download timed out"
    return "YouTube blocked the download and I couldn't find a full-length copy on another source"


_NOISE = re.compile(
    r"\(\s*(?:official|lyric|lyrics|audio|music|hd|hq|4k|remaster(?:ed)?|video|visuali[sz]er|explicit|clean|full|live)[^)]*\)|"
    r"\[\s*(?:official|lyric|lyrics|audio|music|hd|hq|4k|remaster(?:ed)?|video|visuali[sz]er|explicit|clean|full|live|from)[^\]]*\]|"
    r"\b(?:official\s+(?:music\s+)?(?:video|audio|lyric\s+video|visuali[sz]er)|lyric\s+video|lyrics?|hd|hq|4k)\b|"
    r"\b(?:ft|feat)\.?\s.*$|\(\s*(?:ft|feat)\.?[^)]*\)", re.I)


def clean_title(title: str) -> str:
    s = _NOISE.sub(" ", title or "")
    s = re.sub(r"[\[\]()|]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -–—_")


def _tokens(s: str) -> list[str]:
    s = re.sub(r"['’`]", "", (s or "").lower())
    return [w for w in re.findall(r"[a-z0-9\u00c0-\uffff]+", s) if w]


# milder title-only penalties (too common in real titles to hard-reject)
_VARIANT = ("remix", "cover", "karaoke", "instrumental", "sped", "slowed", "reverb", "nightcore", "mashup", "bootleg",
            "acoustic", "live", "tribal", "mix", "edit", "tutorial", "lesson", "8d", "piano", "version", "vip", "flip",
            "preview", "snippet", "teaser", "type beat", "pitched", "tribute", "amateur", "genderswap", "genderbend",
            "chipmunk")

# never a safe stand-in for the original studio track, unless the user asked for that variant
_REJECT_VARIANT = (
    "cover", "karaoke", "instrumental", "sped", "slowed", "reverb", "nightcore", "mashup", "bootleg",
    "acoustic", "live", "pitched", "tribute", "amateur", "genderswap", "genderbend", "chipmunk",
    "preview", "snippet", "teaser", "type beat", "remix", "8d",
)
_REJECT_PHRASES = (
    "pitch shift", "pitch-shift", "pitchshifted", "gender swap", "gender-swap",
    "gender bend", "gender-bend", "sped up", "slowed down", "amateur reupload",
    "night core",
)


def _meta_text(c: dict) -> str:
    """Title + uploader + description + tags + genre (flat hits may only have title/uploader)."""
    tags = c.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    return " ".join(str(x) for x in (
        c.get("title") or "", c.get("uploader") or "", c.get("description") or "",
        c.get("genre") or "", *tags,
    )).lower()


def is_unwanted_variant(c: dict, query: str) -> bool:
    """True when metadata shows a cover / bootleg / genderswap / remix / etc. the user did not ask for."""
    hay = _meta_text(c)
    qraw = (query or "").lower()
    for p in _REJECT_PHRASES:
        if p in hay and p not in qraw:
            return True
    for v in _REJECT_VARIANT:
        if re.search(rf"\b{re.escape(v)}\b", hay) and not re.search(rf"\b{re.escape(v)}\b", qraw):
            return True
    return False


def score_candidate(c: dict, query: str, want_secs: int = 0, artist: str = "") -> float:
    """Higher is better; negative means reject. `c` is a yt-dlp (flat or enriched) entry."""
    dur = float(c.get("duration") or 0)
    if dur <= PREVIEW_MAX_SECS:
        return -1.0                                  # 30 s Go+ preview / snippet
    if dur > 20 * 60:
        return -1.0
    if is_unwanted_variant(c, query):
        return -1.0                                  # cover / genderswap / pitch-shift / remix / live / etc.
    qtok = _tokens(clean_title(query) or query)
    if not qtok:
        return -1.0
    hay = _tokens(f"{c.get('title') or ''} {c.get('uploader') or ''}")
    hayset = set(hay)
    ttok = set(_tokens(c.get("title") or ""))
    cover = sum(1 for w in qtok if w in hayset) / len(qtok)
    if cover < 0.6:
        return -1.0                                  # not the requested song
    score = cover * 10
    extra = [w for w in ttok if w not in qtok]
    score -= min(len(extra), 8) * 0.25               # prefer tight titles
    qraw = (query or "").lower()
    for v in _VARIANT:
        if re.search(rf"\b{re.escape(v)}\b", (c.get("title") or "").lower()) and v not in qraw:
            score -= 4
    who = (artist or "").strip()
    if who:
        atok = [w for w in _tokens(who) if len(w) > 2]
        upset = set(_tokens(c.get("uploader") or ""))
        if atok and all(w in upset for w in atok):
            score += 3                               # official / artist / label account
        elif re.search(r"\b(?:official|vevo|records|topic)\b", (c.get("uploader") or ""), re.I):
            score += 2
    if want_secs:
        diff = abs(dur - want_secs)
        if diff <= max(8, want_secs * 0.06):
            score += 4
        elif diff <= max(20, want_secs * 0.15):
            score += 1
        elif diff > max(45, want_secs * 0.35):
            return -1.0                              # clearly a different edit / song
        else:
            score -= 2
    else:
        score += 1 if 120 <= dur <= 480 else 0
    return score


def pick_soundcloud(entries: list[dict], query: str, want_secs: int = 0, artist: str = "") -> dict | None:
    best, best_s = None, 0.0
    for e in entries or []:
        if not e:
            continue
        s = score_candidate(e, query, want_secs, artist)
        if s > best_s:
            best, best_s = e, s
    return best


def has_only_previews(entries: list[dict]) -> bool:
    ents = [e for e in entries or [] if e]
    return bool(ents) and all(float(e.get("duration") or 0) <= PREVIEW_MAX_SECS for e in ents)


def youtube_oembed_title(url: str, timeout: float = 6.0) -> str:
    """Public oEmbed title for a YouTube URL; '' on any failure."""
    try:
        api = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0 (DJgrok oEmbed)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        return str(d.get("title") or "").strip()
    except Exception:
        return ""


def oembed_author(url: str, timeout: float = 6.0) -> str:
    try:
        api = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0 (DJgrok oEmbed)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(json.loads(r.read().decode("utf-8", "replace")).get("author_name") or "")
    except Exception:
        return ""


def soundcloud_search(query: str, n: int = SC_RESULTS, timeout: float = 10.0) -> list[dict]:
    """yt-dlp scsearchN: (flat). Returns entries with id/title/duration/uploader/url."""
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": True,
            "socket_timeout": timeout, "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"scsearch{n}:{query}", download=False) or {}
    return [e for e in (info.get("entries") or []) if e]


def soundcloud_info(url: str, timeout: float = 10.0) -> dict:
    """Full (non-flat) SoundCloud metadata for one URL. Used to screen description/tags/genre."""
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "skip_download": True,
            "socket_timeout": timeout, "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False) or {}


def enrich_soundcloud(e: dict, timeout: float = 10.0) -> dict:
    """Fill description/tags/genre on a flat search hit so bootlegs can be rejected."""
    if not e:
        return e
    if e.get("description") or e.get("tags") or e.get("genre"):
        return e
    url = e.get("webpage_url") or e.get("url") or ""
    if not url or str(url).startswith("scsearch") or "soundcloud.com" not in str(url) and "sndcdn.com" not in str(url) and "api.soundcloud.com" not in str(url):
        # still try http(s) soundcloud-ish urls; skip obviously empty
        if not re.search(r"soundcloud|sndcdn", str(url), re.I):
            return e
    try:
        info = soundcloud_info(url, timeout)
    except Exception:
        return e
    out = dict(e)
    for k in ("description", "tags", "genre", "title", "uploader", "duration", "webpage_url", "id"):
        if info.get(k) not in (None, "", []):
            out[k] = info[k]
    if info.get("url"):
        out["url"] = info["url"]
    return out


def find_soundcloud(title: str, want_secs: int = 0, artist: str = "") -> dict | None:
    """Best full-length SoundCloud match for a YouTube-style title, or None.

    Flat scsearch often omits description/tags (the only place a genderswap/cover is labeled),
    so the top duration-matching hits are enriched before the final pick.
    """
    q = clean_title(title) or title
    tried = []
    for query in dict.fromkeys([q, f"{artist} {q}".strip() if artist and artist.lower() not in q.lower() else q]):
        ents = soundcloud_search(query)
        tried.extend(ents)
        # enrich the most title/duration-plausible hits (variants often look perfect until metadata loads)
        ranked = sorted(
            [e for e in ents if e and float(e.get("duration") or 0) > PREVIEW_MAX_SECS],
            key=lambda e: score_candidate({k: e.get(k) for k in e if k not in ("description", "tags", "genre")}, q, want_secs, artist),
            reverse=True,
        )
        enriched = [enrich_soundcloud(e) for e in ranked[:5]]
        rest = [e for e in ents if e not in ranked[:5]]
        pick = pick_soundcloud(enriched + rest, q, want_secs, artist)
        if pick:
            return pick
    if tried and has_only_previews(tried):
        raise RuntimeError("only a 30-second preview exists on SoundCloud (full-length not available)")
    return None
