"""🗂️ Case Files protection. Nothing in the HQ "📁 Case Files" category, its evidence channel or any case thread may EVER be
deleted by a script. Only Mark deletes things there, by hand.

Every cleanup / purge / repair / pin-notice script calls these checks before a DELETE. The one allowed exception is Discord's own
"X pinned a message" system notice (message type 6) inside that area."""
import json, os, time

STATE = "/data/discord/purge_cases.json"
NAME_HINTS = ("case files", "evidence-cases")      # category / channel names that are always protected, even if the state file is lost
_cache = {"t": 0.0, "ids": frozenset()}


class ProtectedError(RuntimeError):
    """Raised instead of deleting something inside Case Files."""


def protected_ids(max_age=15.0):
    now = time.time()
    if now - _cache["t"] < max_age and _cache["t"]:
        return _cache["ids"]
    ids = set()
    try:
        with open(STATE) as f: d = json.load(f)
        for k in ("category", "channel"):
            if d.get(k): ids.add(str(d[k]))
        for t in (d.get("threads") or {}).values():
            for k in ("thread", "channel"):
                if t.get(k): ids.add(str(t[k]))
    except Exception:
        pass
    _cache.update(t=now, ids=frozenset(ids))
    return _cache["ids"]


def reset_cache():
    _cache.update(t=0.0, ids=frozenset())


def is_protected(channel_id=None, name=None, parent_id=None):
    ids = protected_ids()
    if channel_id and str(channel_id) in ids: return True
    if parent_id and str(parent_id) in ids: return True
    n = (name or "").lower()
    return bool(n) and any(h in n for h in NAME_HINTS)


def check_channel_delete(channel_id, name=None, parent_id=None):
    """Call before DELETE /channels/<id>."""
    if is_protected(channel_id, name, parent_id):
        raise ProtectedError(f"{channel_id} is inside Case Files and is never deleted automatically")


def check_message_delete(channel_id, message_type=None, parent_id=None):
    """Call before deleting messages in a channel. Only the pin system notice (type 6) may go."""
    if is_protected(channel_id, None, parent_id) and message_type != 6:
        raise ProtectedError(f"messages in {channel_id} (Case Files) are never deleted automatically")


def allow_message_delete(channel_id, message_type=None, parent_id=None):
    try:
        check_message_delete(channel_id, message_type, parent_id); return True
    except ProtectedError:
        return False
