"""Loads private moderation word lists / filter data from the state file filter_lists.json.

The lists were moved out of the public code repo into state (private ghost-bots-state repo, synced to
/data/discord). Behaviour is identical to the old inline lists. Never logs list contents."""
import json, os
D = "/data/discord" if os.path.isdir("/data/discord") else "/data/discord"
PATH = os.environ.get("FILTER_LISTS_PATH", f"{D}/filter_lists.json")
_cache = {"mtime": None, "data": None}

def _load():
    try:
        m = os.path.getmtime(PATH)
    except OSError:
        m = None
    if _cache["data"] is None or m != _cache["mtime"]:
        try:
            with open(PATH) as f:
                _cache["data"] = json.load(f)
        except Exception:
            if _cache["data"] is None:
                _cache["data"] = {}
        _cache["mtime"] = m
    return _cache["data"]

def get(section, key, default=None):
    try:
        return _load()[section][key]["value"]
    except Exception:
        return default
