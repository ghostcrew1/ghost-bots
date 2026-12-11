"""Inherit Discord bot tokens from a live same-box process when this env lacks them.

Looks up `python3 -u gateway.py`, `panel_watch.sh`, `python3 -u mod_gateway.py` and `python3 -u apply_gateway.py`
by /proc cmdline (never a hardcoded pid) and copies missing DISCORD_*_TOKEN
values from that process's /proc/<pid>/environ.

If a live gateway.py is found, its token values also replace any already-set
values that differ, so a leftover test-bot token in the environment cannot
override the running Grok bot.

Never writes tokens to disk. Never logs or prints token values. Returns and
raises only key names, pids, and status text.
"""
from __future__ import annotations

import os

TOKEN_KEYS = (
    "DISCORD_BOT_TOKEN",
    "DISCORD_SYSTEM_BOT_TOKEN",
    "DISCORD_MOD_BOT_TOKEN",
    "DISCORD_MUSIC_BOT_TOKEN",
    "DISCORD_APPLY_BOT_TOKEN",  # Apply grok (applications bot, apply_gateway.py)
)

LIVE_BOT_BASENAMES = frozenset({
    "gateway.py",
    "mod_gateway.py",
    "apply_gateway.py",
    "panel_watch.sh",
})

# Optional voice-listener tokens (VC Guard 1-8, voice_mod.py --account N). Inherited like the
# core keys when a live bot has them, but never required and never an inherit error.
OPTIONAL_TOKEN_KEYS = tuple(f"VOICE_LISTENER_TOKEN_{i}" for i in range(1, 9))


def missing_token_keys():
    """Token key names that are unset or empty in this process."""
    return [k for k in TOKEN_KEYS if not os.environ.get(k)]


def _cmdline_args(proc_root, pid):
    path = os.path.join(proc_root, str(pid), "cmdline")
    with open(path, "rb") as f:
        raw = f.read()
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def _is_live_bot(args):
    return any(os.path.basename(a) in LIVE_BOT_BASENAMES for a in args)


def _priority(args):
    bases = [os.path.basename(a) for a in args]
    if "gateway.py" in bases and "mod_gateway.py" not in bases:
        return 0
    if "panel_watch.sh" in bases:
        return 1
    if "mod_gateway.py" in bases:
        return 2
    return 3


def _parse_environ(raw):
    """Keep only Discord token keys from a /proc environ blob. Never logs values."""
    env = {}
    for item in raw.split(b"\0"):
        if not item or b"=" not in item:
            continue
        k, v = item.split(b"=", 1)
        try:
            key = k.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if key not in TOKEN_KEYS and key not in OPTIONAL_TOKEN_KEYS:
            continue
        try:
            env[key] = v.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return env


def _read_environ(proc_root, pid):
    path = os.path.join(proc_root, str(pid), "environ")
    with open(path, "rb") as f:
        return _parse_environ(f.read())


def iter_live_bot_pids(proc_root="/proc"):
    """Return live bot pids, gateway.py first, then panel_watch.sh, then mod_gateway.py."""
    try:
        names = os.listdir(proc_root)
    except OSError:
        return []
    found = []
    self_pid = str(os.getpid())
    for name in names:
        if not name.isdigit() or name == self_pid:
            continue
        try:
            args = _cmdline_args(proc_root, name)
        except (OSError, FileNotFoundError):
            continue
        if not _is_live_bot(args):
            continue
        found.append((_priority(args), int(name), name))
    found.sort()
    return [pid for _pri, _n, pid in found]


def _inherit_optional(proc_root, result):
    """Best-effort fill of OPTIONAL_TOKEN_KEYS from live bots (names only in result)."""
    want = [k for k in OPTIONAL_TOKEN_KEYS if not os.environ.get(k)]
    if not want:
        return
    for pid in iter_live_bot_pids(proc_root):
        try:
            env = _read_environ(proc_root, pid)
        except (OSError, FileNotFoundError, PermissionError):
            continue
        for key in list(want):
            if env.get(key):
                os.environ[key] = env[key]
                result["inherited"].append(key)
                want.remove(key)
        if not want:
            return


def inherit_discord_tokens(proc_root="/proc"):
    """Fill missing Discord tokens in os.environ from a confirmed live bot process.

    A live gateway.py also overwrites already-set tokens that differ from its
    own, so a leftover test-bot token cannot win. Other live bots still only
    fill keys that are empty.

    Returns a dict with inherited key names, source_pid, and error (strings only).
    Never includes token values.
    """
    result = {"inherited": [], "source_pid": None, "error": None}
    _inherit_optional(proc_root, result)
    missing = missing_token_keys()
    pids = iter_live_bot_pids(proc_root)
    if not pids:
        if missing:
            result["error"] = "no live bot process found to inherit Discord tokens"
        return result
    inherited = []
    source = None
    seen_gateway = False
    for pid in pids:
        try:
            args = _cmdline_args(proc_root, pid)
        except (OSError, FileNotFoundError):
            continue
        if not _is_live_bot(args):
            continue
        try:
            env = _read_environ(proc_root, pid)
        except (OSError, FileNotFoundError, PermissionError):
            continue
        try:
            args2 = _cmdline_args(proc_root, pid)
        except (OSError, FileNotFoundError):
            continue
        if not _is_live_bot(args2):
            continue
        source = pid
        from_gateway = _priority(args2) == 0
        if from_gateway:
            seen_gateway = True
        for key in TOKEN_KEYS:
            val = env.get(key)
            if not val:
                continue
            current = os.environ.get(key)
            if not current:
                os.environ[key] = val
                inherited.append(key)
            elif from_gateway and current != val:
                os.environ[key] = val
                inherited.append(key)
        missing = missing_token_keys()
        # After a live gateway has been applied, only keep going for still-missing keys.
        if seen_gateway and not missing:
            break
        if not missing and not seen_gateway:
            break
    result["inherited"] = inherited
    result["source_pid"] = source
    still = missing_token_keys()
    if still:
        if source is None:
            result["error"] = "no live bot process found to inherit Discord tokens"
        else:
            result["error"] = "live bot process was missing " + ", ".join(still)
    return result


def ensure_discord_tokens(proc_root="/proc", required=("DISCORD_BOT_TOKEN",)):
    """Inherit if needed; raise RuntimeError naming any required keys still missing."""
    inherit_discord_tokens(proc_root=proc_root)
    missing = [k for k in required if not os.environ.get(k)]
    if not missing:
        return
    if len(missing) == 1:
        raise RuntimeError(
            f"{missing[0]} is not set and could not be inherited from a live bot process"
        )
    raise RuntimeError(
        ", ".join(missing) + " are not set and could not be inherited from a live bot process"
    )
