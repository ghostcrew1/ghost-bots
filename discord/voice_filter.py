"""Language filter shared by Grok Enforcer's voice moderation (voice_mod.py).

Pure functions (no Discord calls) so they can be unit-tested:
  find_bad(text)            -> list of (word, category) hits in an STT transcript
  mask(word)                -> "f**k"
  language_hits(uid, ...)   -> count of language warnings (voice + text filter) in the window
  decide(hits_in_window)    -> "warn" | "timeout"
  choose_vc(...)            -> which voice channel the single listener should be in

Shared escalation window with the text profanity filter: any member_records 'warning' with
source 'voice' or 'automod_language' (automod_language.py) or filter == 'language' counts.
"""
import re, time

LANG_TAG = "language"
LANG_SOURCES = ("voice", "automod_language")   # voice_mod.py + automod_language.py (text AutoMod filter)
WINDOW_SEC = 3600
HITS_FOR_TIMEOUT = 3
TIMEOUT_SEC = 15 * 60

# Word lists and matching live in profanity_words.py (shared with the text filter).
import sys as _s; _s.path.insert(0, "/data/discord")
import profanity_words as PW

PROFANITY = frozenset(w for w, c in PW.TERMS.items() if c == "profanity")
SEXUAL = frozenset(w for w, c in PW.TERMS.items() if c == "sexual")
SLURS = frozenset(w for w, c in PW.TERMS.items() if c == "slur")

_TOKEN = re.compile(r"[a-z*]+(?:'[a-z]+)?")


def tokens(text):
    return _TOKEN.findall((text or "").lower().replace("’", "'"))


def find_bad(text):
    """Return [(canonical, category)] for flagged words in a transcript (deduped, in order)."""
    return PW.find_bad(text)



def mask(word):
    w = str(word or "")
    if len(w) <= 2: return w[:1] + "*" * (len(w) - 1)
    return " ".join(p[0] + "*" * (len(p) - 2) + p[-1] if len(p) > 2 else p[0] + "*" for p in w.split(" "))


def is_language_event(e):
    return e.get("kind") == "warning" and (e.get("source") in LANG_SOURCES or e.get("filter") == LANG_TAG)


def is_language_timeout(e):
    return e.get("kind") == "timeout" and (e.get("source") in LANG_SOURCES or e.get("filter") == LANG_TAG)


def hits_in_window(events, now=None, window=WINDOW_SEC):
    """Language warnings in the last hour, counted only after the most recent language timeout (fresh start)."""
    now = now or time.time()
    start = now - window
    for e in events:
        if is_language_timeout(e) and e.get("ts", 0) > start:
            start = e["ts"]
    return sum(1 for e in events if is_language_event(e) and start < e.get("ts", 0) <= now + 1)


def language_hits(uid, now=None):
    import member_records
    return hits_in_window(member_records.events(uid), now)


def decide(n_hits):
    """n_hits includes the hit just recorded."""
    return "timeout" if n_hits >= HITS_FOR_TIMEOUT else "warn"


# ───────────── which VC should the single listener be in ─────────────
def choose_vc(counts, current, state, now, debounce=60, empty_grace=10):
    """counts: {channel_id: human_count} for VCs the listener may join. current: channel id or None.
    state: dict persisted between calls ({"cand": id, "since": ts}). Returns the channel id to be in, or None to leave.
    - nobody anywhere -> leave after empty_grace
    - not connected -> join the busiest VC right away
    - current VC emptied -> move to the busiest after empty_grace
    - another VC has MORE humans -> move only after it stayed busier for `debounce` seconds."""
    live = {c: n for c, n in counts.items() if n > 0}
    best = max(sorted(live), key=lambda c: live[c]) if live else None
    if current and current in live and live[current] >= live[best]:
        best = current
    if best == current:
        state.pop("cand", None); state.pop("since", None)
        return current
    if current is None:
        state.pop("cand", None); state.pop("since", None)
        return best
    wait = empty_grace if (best is None or current not in live) else debounce
    if "since" not in state or state.get("cand") != best:
        state["cand"], state["since"] = best, now
    if now - state["since"] >= wait:
        state.pop("cand", None); state.pop("since", None)
        return best
    return current


# ───────────── multi-listener plan (Enforcer + VC Guard 1-8, one per VC) ─────────────
def plan_targets(homes, alive, humans, joinable=None):
    """homes: {listener_idx: home_vc_id}; alive: set of listener idxs that are up;
    humans: {vc_id: human_count} for every joinable VC (permanent + VC Maker rooms).
    Each alive listener sits in its home VC (even when empty). Occupied VCs with no alive home listener
    (VC Maker rooms, or a permanent VC whose guard is down) are covered by FREE listeners: alive listeners whose
    home has no humans, lowest index first; busiest uncovered VC first. Returns {listener_idx: vc_id or None}."""
    joinable = set(joinable if joinable is not None else humans)
    plan = {i: (homes.get(i) if homes.get(i) in joinable else None) for i in sorted(alive)}
    homed = {plan[i] for i in plan if plan[i]}
    uncovered = sorted((c for c, n in humans.items() if n > 0 and c not in homed and c in joinable),
                       key=lambda c: (-humans[c], c))
    free = [i for i in sorted(alive) if not plan[i] or humans.get(plan[i], 0) == 0]
    for i, c in zip(free, uncovered):
        plan[i] = c
    return plan
