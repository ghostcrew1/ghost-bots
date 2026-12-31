"""Permanent per-role invite links. Config in role_invites.json.

Each assignable (non-bot, non-managed, non-@everyone) role except 🤝 Recruiter
has one never-expiring invite (max_age=0, max_uses=0). /invite-<slug> returns
that link. Recruiter stays on /generate-recruiter and personal_invites.py.
"""
import fcntl
import json
import os
import re
import unicodedata

D = "/data/discord"
PATH = f"{D}/role_invites.json"
LOCK = f"{D}/role_invites.json.lock"
TEST = "1572421845968224266"
OWNER = "1516119617980989466"
# Landing channel for role invites (same as the YouTube Fam / Helper / Moderator links)
INVITE_CHANNEL = "1572636241202258000"  # #👋start-here
RECRUITER = "1572411621983391764"
YOUTUBE_FAM = "1572673992370683999"
# Never auto-grant these as *extra* roles even if a config row is wrong
FORBIDDEN_ROLES = {"1477990595736899634", "1572431172133453844", "1572705372140212324"}  # Admin, Full Access, Admin View
# Helper / Mod / Admin — never give these (or Full Access) via test_control extras
STAFF_ROLES = {"1477990595736899634", "1572407906169782353", "1572407907427815599"}
FULL_ACCESS = "1572431172133453844"
TEST_ACCOUNT_ROLE = "1572425132310401125"
GHOST = "1572406494962516070"
# The permanent public Ghost Squad invite (YouTube descriptions, partner ads, spam filter, dapi.SQUAD_INVITE_URL).
# It must NEVER be tied to a role: anyone who joins through it would get that role (it once gave out Helper).
PUBLIC_CODES = frozenset({"rVfzrECPM7"})

# (command name, role id, display name) — ABC by command name. No Recruiter.
INVITE_ROLES = [
    ("invite-admin", "1477990595736899634", "👑 Admin"),
    ("invite-admin-view", "1572705372140212324", "🧪 Admin View"),
    ("invite-early-access", "1572636061778051082", "🎬 Early Access"),
    ("invite-full-access", "1572431172133453844", "🧪 Full Access"),
    ("invite-gamer", "1572406492890406932", "🎮 Gamer"),
    ("invite-ghost", "1572406494962516070", "👻 Ghost"),
    ("invite-helper", "1572407907427815599", "⭐ Helper"),
    ("invite-moderator", "1572407906169782353", "🛡️ Moderator"),
    ("invite-stream-pings", "1572406494010286150", "🔴 Stream Pings"),
    ("invite-test-account", "1572425132310401125", "🧪 Test Account"),
    ("invite-youtube-fam", "1572673992370683999", "▶️ YouTube Fam"),
    ("invite-youtube-pings", "1572397209700401267", "🔔 YouTube Pings"),
]
INVITE_COMMANDS = {name: rid for name, rid, _disp in INVITE_ROLES}
INVITE_DISPLAY = {name: disp for name, _rid, disp in INVITE_ROLES}
INVITE_DISPLAY_BY_ROLE = {rid: disp for _name, rid, disp in INVITE_ROLES}
INVITE_COMMAND_BY_ROLE = {rid: name for name, rid, _disp in INVITE_ROLES}


def invite_command_name(role_name, used=None):
    """Discord-valid /invite-<slug> name: ascii [a-z0-9-], collapsed, max 32, unique."""
    used = set(used or [])
    s = unicodedata.normalize("NFKD", role_name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    base = f"invite-{s}" if s else "invite-role"
    if len(base) > 32:
        base = base[:32].rstrip("-")
    name = base
    n = 2
    while name in used:
        suffix = f"-{n}"
        name = (base[: 32 - len(suffix)].rstrip("-") + suffix)
        n += 1
    return name


def assignable_invite_roles(guild_roles, everyone_id, recruiter_id=RECRUITER):
    """Build (command, role_id, display) for every non-managed, non-@everyone role except Recruiter."""
    used = set()
    out = []
    # Stable ABC by eventual command name: slug first, then sort.
    candidates = []
    for r in guild_roles or []:
        rid = str(r.get("id") or "")
        if not rid or rid == str(everyone_id) or r.get("managed"):
            continue
        if rid == str(recruiter_id):
            continue
        candidates.append(r)
    # Temporary slugs to sort ABC, then assign unique names in that order.
    tagged = []
    for r in candidates:
        tagged.append((invite_command_name(r.get("name") or ""), r))
    tagged.sort(key=lambda t: t[0])
    used = set()
    for _hint, r in tagged:
        name = invite_command_name(r.get("name") or "", used)
        used.add(name)
        out.append((name, str(r["id"]), r.get("name") or name))
    return out


def invite_url(code):
    return f"https://discord.gg/{code}"


def _plain_name(display):
    """ASCII-only label for Discord audit-log reason headers."""
    s = unicodedata.normalize("NFKD", display or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.encode("ascii", "ignore").decode("ascii").strip() or "role"
    return s


def _lock():
    return open(LOCK, "a")


def _load_unlocked():
    try:
        with open(PATH) as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("invites") or data.get("links") or []
        return [e for e in (data or []) if isinstance(e, dict) and e.get("code") and e.get("role_id")]
    except Exception:
        return []


def load():
    try:
        with _lock() as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return _load_unlocked()
    except Exception:
        return _load_unlocked()


def save(entries):
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(entries, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PATH)


def entry_for_role(role_id, entries=None):
    rid = str(role_id or "")
    if not rid:
        return None
    for e in (entries if entries is not None else load()):
        if str(e.get("role_id") or "") == rid:
            return e
    return None


def entry_for_code(code, entries=None):
    code = str(code or "")
    if not code:
        return None
    for e in (entries if entries is not None else load()):
        if str(e.get("code") or "") == code:
            return e
    return None


def should_grant(user_id, role_id, is_bot=False, used=True, entry=None):
    """Whether this member should receive the role tied to a used role-invite.

    The primary role on a stored invite is granted as-is (including Admin /
    Full Access / Admin View when that is the invite's role). Bots, unused
    invites, the Owner, and the test account are skipped. test_control extras
    still never include staff / Full Access / Admin View.
    """
    if not used or is_bot:
        return False
    if not user_id or not role_id:
        return False
    sid, rid = str(user_id), str(role_id)
    entry = entry or {}
    if str(entry.get("code") or "") in PUBLIC_CODES:
        return False  # public Squad invite: never grants a role
    if entry.get("kind") == "test_control":
        # Anyone who uses the link may get Test Account + Ghost. Never staff or Full Access.
        if rid in STAFF_ROLES or rid in FORBIDDEN_ROLES or rid == FULL_ACCESS:
            return False
        return True
    # Other private invites: never the test account or Owner
    if sid in (TEST, OWNER):
        return False
    return True


def _invite_exists(code):
    import dapi
    try:
        dapi.req("GET", f"/invites/{code}")
        return True
    except dapi.HTTPErr as e:
        if e.code in (404, 410) or "10006" in str(e):
            return False
        raise


def _create_invite(display):
    import dapi
    inv = dapi.req(
        "POST",
        f"/channels/{INVITE_CHANNEL}/invites",
        {"max_age": 0, "max_uses": 0, "unique": True, "temporary": False},
        reason=f"Permanent {_plain_name(display)} role invite",
    )
    code = str((inv or {}).get("code") or "")
    if not code:
        raise RuntimeError("Discord created an invite without a code")
    return code


def _youtube_existing_code():
    try:
        import youtube_fam
        return youtube_fam.youtube_code() or None
    except Exception:
        return None


def _sync_youtube_config(code, url, role_name):
    """Keep youtube_invite.json pointed at the one YouTube Fam invite (no second link)."""
    import youtube_fam
    cfg = youtube_fam.load_config() or {}
    old = cfg.get("code")
    cfg["code"] = code
    cfg["url"] = url
    cfg["role_id"] = YOUTUBE_FAM
    cfg["channel_id"] = INVITE_CHANNEL
    cfg["channel_name"] = "👋│start-here"
    cfg["role_name"] = role_name
    if old and old != code:
        cfg.pop(old, None)
    cfg[code] = YOUTUBE_FAM
    tmp = youtube_fam.PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, youtube_fam.PATH)


def _upsert_entry(entries, role_id, **fields):
    role_id = str(role_id)
    for e in entries:
        if str(e.get("role_id") or "") == role_id:
            e.update({k: v for k, v in fields.items() if v is not None})
            e["role_id"] = role_id
            return e
    e = {"role_id": role_id}
    e.update({k: v for k, v in fields.items() if v is not None})
    entries.append(e)
    return e


def get_or_create_role_invite(role_id):
    """Return the permanent https://discord.gg/<code> for this role, creating it once.

    Reuses a still-valid stored invite (and the existing YouTube Fam invite).
    Recreates only if the stored code was deleted or is invalid. Recruiter is refused.
    """
    role_id = str(role_id or "")
    if not role_id:
        raise ValueError("role_id is required")
    if role_id == RECRUITER:
        raise ValueError("Recruiter invites stay on /generate-recruiter")
    display = INVITE_DISPLAY_BY_ROLE.get(role_id) or role_id
    command = INVITE_COMMAND_BY_ROLE.get(role_id)
    slug = (command or "").replace("invite-", "", 1) or None

    preferred = None
    if role_id == YOUTUBE_FAM:
        preferred = _youtube_existing_code()

    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        entries = _load_unlocked()
        entry = entry_for_role(role_id, entries)
        stored = (entry or {}).get("code") or None
        if stored in PUBLIC_CODES:
            stored = None  # never hand out the public Squad invite as a role link
        if preferred:
            code = preferred
        else:
            code = stored

    if code:
        try:
            if _invite_exists(code):
                url = invite_url(code)
                with _lock() as lk:
                    fcntl.flock(lk, fcntl.LOCK_EX)
                    entries = _load_unlocked()
                    _upsert_entry(
                        entries,
                        role_id,
                        name=(entry or {}).get("name") or slug,
                        code=code,
                        url=url,
                        role_name=display,
                        channel_id=INVITE_CHANNEL,
                        command=command,
                    )
                    save(entries)
                return url
        except Exception:
            # Network/rate-limit during verify: keep the known mapping if we have one.
            if code:
                return invite_url(code)

    new_code = _create_invite(display)
    url = invite_url(new_code)
    with _lock() as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        entries = _load_unlocked()
        existing = entry_for_role(role_id, entries)
        # Another writer may have stored a different live code; prefer that if we can.
        existing_code = (existing or {}).get("code")
        if existing_code and existing_code != new_code and existing_code != (code or None):
            url = invite_url(existing_code)
            return url
        _upsert_entry(
            entries,
            role_id,
            name=(existing or {}).get("name") or slug,
            code=new_code,
            url=url,
            role_name=display,
            channel_id=INVITE_CHANNEL,
            command=command,
        )
        save(entries)
    if role_id == YOUTUBE_FAM:
        try:
            _sync_youtube_config(new_code, url, display)
        except Exception as e:
            print(f"youtube invite config sync failed {type(e).__name__}: {e}", flush=True)
    return url


def ensure_all_invites():
    """Create or reuse the one permanent invite for every /invite-<role> role."""
    out = []
    for name, rid, display in INVITE_ROLES:
        url = get_or_create_role_invite(rid)
        out.append((name, display, rid, url))
    return out
