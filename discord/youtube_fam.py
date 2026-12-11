"""YouTube Fam invite: map invite code -> role, and attribute joins from use counts."""
import json, os

D = "/data/discord"
PATH = f"{D}/youtube_invite.json"
PENDING = f"{D}/youtube_joins_pending.json"
TEST = "1572421845968224266"


def load_config():
    try:
        with open(PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def youtube_code(cfg=None):
    cfg = load_config() if cfg is None else cfg
    return cfg.get("code")


def youtube_role(cfg=None):
    cfg = load_config() if cfg is None else cfg
    code = youtube_code(cfg)
    return cfg.get("role_id") or (cfg.get(code) if code else None)


def _uses_map(snapshot):
    """Accept {code: int} or {code: {"uses": n}}."""
    out = {}
    for k, v in (snapshot or {}).items():
        if isinstance(v, dict):
            out[str(k)] = int(v.get("uses") or 0)
        else:
            out[str(k)] = int(v or 0)
    return out


def youtube_used(prev_uses, now_uses, code=None):
    """True when the YouTube invite's use count went up between two snapshots."""
    if code is None:
        code = youtube_code()
    if not code:
        return False
    prev = _uses_map(prev_uses)
    now = _uses_map(now_uses)
    return now.get(code, 0) > prev.get(code, 0)


def uses_delta(prev_uses, now_uses, code=None):
    if code is None:
        code = youtube_code()
    if not code:
        return 0
    prev = _uses_map(prev_uses)
    now = _uses_map(now_uses)
    return max(0, now.get(code, 0) - prev.get(code, 0))


def increased_codes(prev_uses, now_uses):
    """List of (code, delta) for every invite whose uses went up."""
    prev = _uses_map(prev_uses)
    now = _uses_map(now_uses)
    out = []
    for code, n in now.items():
        d = n - prev.get(code, 0)
        if d > 0:
            out.append((code, d))
    return out


def should_grant(user_id, is_bot=False, used=True):
    """Whether this member should receive ▶️ YouTube Fam for a YouTube-attributed join."""
    if not used or is_bot:
        return False
    if user_id is None or str(user_id) == "":
        return False
    if str(user_id) == TEST:
        return False
    return True


def load_pending():
    try:
        data = json.load(open(PENDING))
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception:
        return []


def add_pending(user_id):
    pending = load_pending()
    sid = str(user_id)
    if sid not in pending:
        pending.append(sid)
        _save_pending(pending)


def pop_pending(user_id):
    sid = str(user_id)
    pending = [x for x in load_pending() if x != sid]
    _save_pending(pending)


def _save_pending(pending):
    tmp = PENDING + ".tmp"
    with open(tmp, "w") as f:
        json.dump(pending, f)
        f.write("\n")
    os.replace(tmp, PENDING)


def is_pending(user_id):
    return str(user_id) in load_pending()


def fallback_members(prev_uses, now_uses, new_member_ids, code=None):
    """Members the 15-minute job may grant the role to.

    Pending (gateway-attributed) members are always included. Snapshot
    matching only runs when the YouTube invite was already known and is
    the only invite whose uses went up.
    """
    if code is None:
        code = youtube_code()
    pending = list(load_pending())
    chosen = []
    for mid in pending:
        if mid not in chosen:
            chosen.append(mid)
    if not code:
        return chosen
    prev = _uses_map(prev_uses)
    if code not in prev:
        return chosen
    delta = uses_delta(prev, now_uses, code)
    bumps = increased_codes(prev, now_uses)
    if delta > 0 and bumps == [(code, delta)]:
        room = max(0, delta - len(chosen))
        for mid in new_member_ids or []:
            if room <= 0:
                break
            if mid not in chosen:
                chosen.append(mid)
                room -= 1
    return chosen
