#!/usr/bin/env python3
"""Per-guild copyright-free mode for DJ grok.

When on, Ghost Squad 👻 (1465029066401779815) plays a shuffled copyright-free
auto-loop of instrumental copyright-free tracks (NCS instrumentals; no vocals) and #🎵│music is locked for requests.
Unverified members (@everyone) cannot view or connect to music; verified 👻 Ghost members still can.
Ghost HQ (1577836105427066923) is NEVER limited.

The mode starts OFF. The Owner turns it on or off with /copyright-free in
Ghost HQ. The live flag is stored in copyright_free_mode.json and mirrored
to a marked message in Ghost HQ #🎵music-control so the Railway DJ grok
process can pick it up without a redeploy.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

MAIN_GUILD = "1465029066401779815"
HQ_GUILD = "1577836105427066923"
FLAG_CHANNEL_ID = "1577838370690699304"  # Ghost HQ #🎵music-control
MARKER = "DJ_GROK_COPYRIGHT_FREE_MODE"
MUSIC_TEXT_ID = "1577539106160775188"  # Ghost Squad #🎵│music (requests)
GHOST_ROLE = "1572406494962516070"
OWNER_ID = "1516119617980989466"
VIEW_CHANNEL = 1 << 10
CONNECT = 1 << 20
# Unverified members must never see or join music. Kept on lock and on restore.
UNVERIFIED_HIDE = VIEW_CHANNEL | CONNECT
ADD_REACTIONS = 1 << 6
SEND_MESSAGES = 1 << 11
EMBED_LINKS = 1 << 14
READ_MESSAGE_HISTORY = 1 << 16
USE_APP_COMMANDS = 1 << 31
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
SEND_MESSAGES_IN_THREADS = 1 << 38
LOCK_BITS = (
    SEND_MESSAGES
    | USE_APP_COMMANDS
    | ADD_REACTIONS
    | CREATE_PUBLIC_THREADS
    | CREATE_PRIVATE_THREADS
    | SEND_MESSAGES_IN_THREADS
)
# Owner and bots keep these so they can still post while the channel is locked.
POST_ALLOW = (
    VIEW_CHANNEL
    | SEND_MESSAGES
    | EMBED_LINKS
    | READ_MESSAGE_HISTORY
    | ADD_REACTIONS
    | USE_APP_COMMANDS
    | CREATE_PUBLIC_THREADS
    | SEND_MESSAGES_IN_THREADS
)
HOUSE_BOTS = {
    "1572385649699328010",  # Grok
    "1572668063776776193",  # Update Grok
    "1572676660745084958",  # Grok Enforcer
    "1577537888827216033",  # DJ grok
}
BACKUP_PATH = Path("/data/discord/music_text_lock_backup.json")
MANUAL_LOCK_PATH = Path("/data/discord/music_text_manual_lock.json")

FLAG_PATHS = [
    Path("/data/discord/copyright_free_mode.json"),
    Path(__file__).resolve().parent / "copyright_free_mode.json",
]

FREE_UPLOADERS = (
    "nocopyrightsounds",
    "ncs release",
    "ncs lyrics",
    "ncs arcade",
    "ncs",
    "youtube audio library",
    "audio library",
    "incompetech",
    "peter moore",
    "mixkit",
    "chosic",
    "pixabay",
    "bensound",
    "epidemicsound",
    "epidemic sound",
    "soundcloud music — no copyright",
    "lofi girl",
    "lofi records",
    "chillhop music",
    "chillhop",
    "college music",
    "steezyasfuck",
    "the jazz hop cafe",
    "jazzhop cafe",
    "royalty free music",
    "copyright free music",
)

FREE_STARTERS = [
    # Official NCS instrumentals only — no sung vocals / no featured singers.
    dict(query="DEAF KEV Invincible NCS Official",
         title="DEAF KEV - Invincible | Glitch Hop | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=J2X5mJ3HDYE", duration=280, uploader="NoCopyrightSounds"),
    dict(query="Elektronomia Sky High NCS Official",
         title="Elektronomia - Sky High | Progressive House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=TW9d8vYrVFQ", duration=236, uploader="NoCopyrightSounds"),
    dict(query="Jim Yosef Firefly NCS Official",
         title="Jim Yosef - Firefly | Progressive House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=x_OwcYTNbHs", duration=225, uploader="NoCopyrightSounds"),
    dict(query="Electro-Light Symbolism NCS Official",
         title="Electro-Light - Symbolism | Trap | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=__CRWE-L45k", duration=293, uploader="NoCopyrightSounds"),
    dict(query="Lensko Cetus NCS Official",
         title="Lensko - Cetus | House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=i3vrV-WNmsc", duration=289, uploader="NoCopyrightSounds"),
    dict(query="Jim Yosef Arrow NCS Official",
         title="Jim Yosef - Arrow | House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=5LI5QZVUU98", duration=259, uploader="NoCopyrightSounds"),
    dict(query="Elektronomia Energy NCS Official",
         title="Elektronomia - Energy | Progressive House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=fzNMd3Tu1Zw", duration=199, uploader="NoCopyrightSounds"),
    dict(query="Lensko Circles NCS Official",
         title="Lensko - Circles | House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=ztvIhqVtrrw", duration=281, uploader="NoCopyrightSounds"),
    dict(query="Elektronomia Limitless NCS Official",
         title="Elektronomia - Limitless | Progressive House | NCS - Copyright Free Music",
         url="https://www.youtube.com/watch?v=cNcy3J4x62M", duration=245, uploader="NoCopyrightSounds"),
]

REFUSAL = (
    "Ghost Squad 👻 is in copyright-free mode, so I can only play no-copyright music here "
    "(for example NCS tracks, royalty-free lofi, or other copyright-free releases). "
    "Try a search like `On & On NCS` or `Sky High NCS`. "
    "Regular song requests still work as usual in Ghost HQ. "
    "The request channel is locked while this mode is on."
)

SPOTIFY_RE = re.compile(r"https?://open\.spotify\.com/|https?://spotify\.link/", re.I)
NCS_QUERY_RE = re.compile(
    r"\b(?:ncs|no[\s-]*copyright(?:[\s-]*sounds?)?|royalty[\s-]*free|copyright[\s-]*free|lofi|lo-fi)\b",
    re.I,
)
COPYRIGHTED_RELEASE_RE = re.compile(r"\bcopyrighted(?:\s+ncs)?\s+release\b", re.I)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def flag_path() -> Path:
    for p in FLAG_PATHS:
        if p.parent.is_dir():
            return p
    return FLAG_PATHS[-1]


def default_state() -> dict:
    return {
        "guilds": {MAIN_GUILD: False, HQ_GUILD: False},
        "channel_id": FLAG_CHANNEL_ID,
        "message_id": None,
        "updated_at": None,
        "note": "copyright_free_mode applies only to Ghost Squad 👻 and starts OFF; Ghost HQ is never limited",
    }


def load_state() -> dict:
    state = default_state()
    for p in FLAG_PATHS:
        try:
            if p.is_file():
                data = json.loads(p.read_text())
                if isinstance(data, dict):
                    state.update(data)
                    guilds = dict(state.get("guilds") or {})
                    guilds[HQ_GUILD] = False
                    if MAIN_GUILD not in guilds:
                        guilds[MAIN_GUILD] = False
                    state["guilds"] = guilds
                    state["channel_id"] = str(state.get("channel_id") or FLAG_CHANNEL_ID)
                    return state
        except Exception:
            continue
    return state


def save_state(state: dict) -> Path:
    state = dict(state)
    guilds = dict(state.get("guilds") or {})
    guilds[HQ_GUILD] = False
    state["guilds"] = guilds
    state["updated_at"] = datetime.now(ET).isoformat()
    path = flag_path()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    os.replace(tmp, path)
    return path


def is_on_for(guild_id) -> bool:
    """True only for Ghost Squad while its flag is on. Always False for Ghost HQ."""
    gid = str(guild_id or "")
    if gid == HQ_GUILD:
        return False
    if gid != MAIN_GUILD:
        return False
    return bool((load_state().get("guilds") or {}).get(MAIN_GUILD, False))


def set_main_mode(on: bool, *, message_id=None) -> dict:
    state = load_state()
    state["guilds"] = {MAIN_GUILD: bool(on), HQ_GUILD: False}
    if message_id:
        state["message_id"] = str(message_id)
    save_state(state)
    return state


TOPIC_BASE = (
    "DJ grok status + Owner music controls (/play /skip /queue /nowplaying). "
    "Members still listen in 🎵 Music on Ghost Squad 👻."
)
TOPIC_FLAG_RE = re.compile(rf"{re.escape(MARKER)}=(on|off)")


def topic_without_flag(current: str | None = None) -> str:
    """Staff topic only — no mode flag. Topic edits are heavily rate-limited, so toggles never write here."""
    base = (current or "").strip() or TOPIC_BASE
    base = TOPIC_FLAG_RE.sub("", base)
    base = re.sub(r"[\|\s]+$", "", base).strip()
    if not base:
        base = TOPIC_BASE
    return base[:1024]


def parse_topic(topic: str) -> bool | None:
    if not topic or MARKER not in topic:
        return None
    m = TOPIC_FLAG_RE.search(topic)
    if not m:
        return None
    return m.group(1) == "on"


FLAG_REACTION = "🔒"


def parse_reactions(msg: dict | None) -> bool | None:
    """True if the flag message has a 🔒 reaction. False if the message was read and it does not.

    Usable without the message-content intent, and not subject to channel-topic rate limits.
    """
    if not isinstance(msg, dict):
        return None
    for r in (msg.get("reactions") or []):
        name = ((r or {}).get("emoji") or {}).get("name") or ""
        if name == FLAG_REACTION and int((r or {}).get("count") or 0) > 0:
            return True
    return False


def format_flag_message(on: bool) -> str:
    mode = "on" if on else "off"
    if on:
        status = "ON — Ghost Squad 👻 is playing a copyright-free shuffle; #🎵│music is locked for requests"
    else:
        status = "OFF — Ghost Squad 👻 plays and takes song requests normally"
    return (
        f"{MARKER}\n"
        f"guild:{MAIN_GUILD}={mode}\n"
        f"guild:{HQ_GUILD}=off\n"
        f"**Copyright-free mode: {status}**\n"
        "Ghost HQ music is never limited. Toggle with `/copyright-free` in Ghost HQ (the Owner needs no password)."
    )


def parse_flag_message(content: str) -> bool | None:
    if not content or MARKER not in content:
        return None
    m = re.search(rf"guild:{MAIN_GUILD}=(on|off)", content)
    if not m:
        return None
    return m.group(1) == "on"


def _uploader_haystack(*parts: str) -> str:
    return " | ".join(_norm(p) for p in parts if p)


def uploader_is_free(*parts: str) -> bool:
    hay = _uploader_haystack(*parts)
    if not hay:
        return False
    if COPYRIGHTED_RELEASE_RE.search(hay):
        return False
    for name in FREE_UPLOADERS:
        if name in hay:
            return True
    return False


def query_asks_free(query: str) -> bool:
    return bool(NCS_QUERY_RE.search(query or ""))


def refuse_query(query: str) -> str | None:
    q = (query or "").strip()
    if SPOTIFY_RE.search(q):
        return "Spotify links can't be used in copyright-free mode. " + REFUSAL
    return None


def allow_track(query: str, title: str = "", uploader: str = "", url: str = "",
                description: str = "", tags=None) -> tuple[bool, str]:
    quick = refuse_query(query)
    if quick:
        return False, quick
    tags = tags or []
    parts = [query, title, uploader, url, description, " ".join(str(t) for t in tags)]
    hay = _uploader_haystack(*parts)
    if COPYRIGHTED_RELEASE_RE.search(hay):
        return False, REFUSAL
    if uploader_is_free(uploader, title, description, " ".join(str(t) for t in tags)):
        return True, ""
    if query_asks_free(query) and NCS_QUERY_RE.search(title or hay):
        return True, ""
    return False, REFUSAL


def allow_resolved(query: str, track) -> tuple[bool, str]:
    if track is None:
        return False, REFUSAL
    return allow_track(
        query,
        title=getattr(track, "title", "") or "",
        uploader=getattr(track, "uploader", "") or "",
        url=getattr(track, "url", "") or "",
        description=getattr(track, "description", "") or "",
        tags=getattr(track, "tags", None) or [],
    )


def status_text(on: bool | None = None) -> str:
    if on is None:
        on = is_on_for(MAIN_GUILD)
    if on:
        return (
            "Copyright-free mode is **ON** for Ghost Squad 👻. "
            "DJ grok is playing a shuffled instrumental copyright-free mix (NCS instrumentals, no vocals) in 🎵 Music, "
            "and #🎵│music is locked for requests (visible to verified members, hidden from unverified). "
            "Ghost HQ still plays any song normally."
        )
    return (
        "Copyright-free mode is **OFF**. "
        "Ghost Squad 👻 and Ghost HQ both take song requests and play normally."
    )


def clear_topic_flag() -> str | None:
    """One-shot: drop any DJ_GROK_COPYRIGHT_FREE_MODE line from the HQ music-control topic.

    Does not change copyright-free mode. Toggles never write the topic.
    """
    import sys
    sys.path.insert(0, "/data/discord")
    import dapi
    ch = dapi.req("GET", f"/channels/{FLAG_CHANNEL_ID}")
    want = topic_without_flag(ch.get("topic"))
    if (ch.get("topic") or "") == want:
        return want
    updated = dapi.req(
        "PATCH", f"/channels/{FLAG_CHANNEL_ID}",
        {"topic": want},
        reason="Remove stale copyright-free flag from channel topic",
    )
    return (updated or {}).get("topic") if isinstance(updated, dict) else want


def _dapi_sync_message(state: dict, content: str) -> str | None:
    import sys
    sys.path.insert(0, "/data/discord")
    import dapi
    cid = state.get("channel_id") or FLAG_CHANNEL_ID
    mid = state.get("message_id")
    body = {"content": content, "allowed_mentions": {"parse": []}}
    if mid:
        try:
            dapi.req("PATCH", f"/channels/{cid}/messages/{mid}", body, reason="Copyright-free mode flag")
            return str(mid)
        except Exception:
            mid = None
    if not mid:
        try:
            msgs = dapi.req("GET", f"/channels/{cid}/messages?limit=50")
            for m in msgs or []:
                if MARKER in (m.get("content") or ""):
                    mid = str(m["id"])
                    dapi.req("PATCH", f"/channels/{cid}/messages/{mid}", body, reason="Copyright-free mode flag")
                    return mid
        except Exception:
            pass
        try:
            m = dapi.req("POST", f"/channels/{cid}/messages", body, reason="Copyright-free mode flag")
            return str(m["id"])
        except Exception:
            return None
    return mid


def _dapi_sync_reaction(on: bool, message_id: str) -> None:
    import sys
    from urllib.parse import quote
    sys.path.insert(0, "/data/discord")
    import dapi
    if not message_id:
        return
    path = f"/channels/{FLAG_CHANNEL_ID}/messages/{message_id}/reactions/{quote(FLAG_REACTION)}/@me"
    try:
        if on:
            dapi.req("PUT", path)
        else:
            try:
                dapi.req("DELETE", path)
            except dapi.HTTPErr as e:
                if getattr(e, "code", None) not in (404, 10008, 10014):
                    # already gone is fine
                    if getattr(e, "code", None) != 404:
                        pass
    except Exception:
        pass


def publish_flag(on: bool) -> dict:
    """Write the local JSON and update the HQ flag (🔒 reaction + flag message). Topic is not used."""
    state = set_main_mode(on)
    # Reaction first: reliable for DJ grok (no message-content intent; not topic-rate-limited).
    mid_existing = state.get("message_id")
    if mid_existing:
        _dapi_sync_reaction(on, str(mid_existing))
    mid = _dapi_sync_message(state, format_flag_message(on))
    if mid:
        state["message_id"] = mid
        save_state(state)
        if str(mid) != str(mid_existing or ""):
            _dapi_sync_reaction(on, str(mid))
    return state


def parse_flag_message_default(content: str, default: bool = False) -> bool:
    parsed = parse_flag_message(content)
    return default if parsed is None else parsed


# ---- #🎵│music request-channel lock (hidden from @everyone; only Owner and bots can post) ----

def _norm_ow(ow) -> dict:
    return {
        "id": str(ow.get("id")),
        "type": int(ow.get("type") or 0),
        "allow": str(int(ow.get("allow") or 0)),
        "deny": str(int(ow.get("deny") or 0)),
    }


def _hide_everyone_view(overwrites) -> list[dict]:
    """Keep @everyone from viewing or connecting. Other roles are unchanged."""
    out = [_norm_ow(o) for o in (overwrites or [])]
    seen = False
    for ow in out:
        if ow["type"] == 0 and ow["id"] == MAIN_GUILD:
            allow = int(ow["allow"]) & ~UNVERIFIED_HIDE
            deny = int(ow["deny"]) | UNVERIFIED_HIDE
            ow["allow"], ow["deny"] = str(allow), str(deny)
            seen = True
    if not seen:
        out.append({
            "id": MAIN_GUILD,
            "type": 0,
            "allow": "0",
            "deny": str(UNVERIFIED_HIDE),
        })
    return out


def is_manual_lock() -> bool:
    try:
        return bool(json.loads(MANUAL_LOCK_PATH.read_text()).get("locked"))
    except Exception:
        return False


def set_manual_lock(locked: bool, **extra) -> Path:
    data = {
        "locked": bool(locked),
        "updated_at": datetime.now(ET).isoformat(),
        "note": (
            "Manual lock of #🎵│music. Automatic jobs (music_perms.py and others) must not reopen it. "
            "/copyright-free mode:off, or an explicit unlock request, clears this flag and restores the original overwrites."
        ),
        "backup": str(BACKUP_PATH),
    }
    data.update(extra)
    tmp = MANUAL_LOCK_PATH.with_suffix(MANUAL_LOCK_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, MANUAL_LOCK_PATH)
    return MANUAL_LOCK_PATH


def _looks_locked(overwrites) -> bool:
    """True if @everyone already has SEND_MESSAGES denied. Do not treat this as an unlocked original."""
    for o in overwrites or []:
        ow = _norm_ow(o)
        if ow["type"] == 0 and ow["id"] == MAIN_GUILD:
            return (int(ow["deny"]) & SEND_MESSAGES) == SEND_MESSAGES
    return False


def _guild_bot_ids(dapi) -> set[str]:
    ids = set(HOUSE_BOTS)
    try:
        members = dapi.req("GET", f"/guilds/{MAIN_GUILD}/members?limit=100")
        for m in members or []:
            user = (m or {}).get("user") or {}
            if user.get("bot") and user.get("id"):
                ids.add(str(user["id"]))
    except Exception:
        pass
    return ids


def _allowed_poster_ids(dapi) -> set[str]:
    return {OWNER_ID} | _guild_bot_ids(dapi)


def _is_text_locked(overwrites, allowed_ids: set[str] | None = None) -> bool:
    """Every non-allowed overwrite has LOCK_BITS denied; Owner and bots can send."""
    allowed_ids = set(allowed_ids or {OWNER_ID})
    locked_everyone = False
    for o in overwrites or []:
        ow = _norm_ow(o)
        allow, deny = int(ow["allow"]), int(ow["deny"])
        if ow["type"] == 1 and ow["id"] in allowed_ids:
            if (allow & SEND_MESSAGES) and not (deny & SEND_MESSAGES):
                continue
            return False
        if (deny & LOCK_BITS) != LOCK_BITS or (allow & LOCK_BITS):
            return False
        if ow["type"] == 0 and ow["id"] == MAIN_GUILD:
            locked_everyone = True
    return locked_everyone


def _locked_overwrites(originals, allowed_ids: set[str]) -> list[dict]:
    out = [_norm_ow(o) for o in (originals or [])]
    seen_members: set[str] = set()
    seen_everyone = False
    for ow in out:
        allow, deny = int(ow["allow"]), int(ow["deny"])
        if ow["type"] == 1 and ow["id"] in allowed_ids:
            allow = allow | POST_ALLOW
            deny = deny & ~LOCK_BITS
            ow["allow"], ow["deny"] = str(allow), str(deny)
            seen_members.add(ow["id"])
        else:
            allow = allow & ~LOCK_BITS
            deny = deny | LOCK_BITS
            ow["allow"], ow["deny"] = str(allow), str(deny)
            if ow["type"] == 0 and ow["id"] == MAIN_GUILD:
                seen_everyone = True
    out = _hide_everyone_view(out)
    if not seen_everyone:
        # _hide_everyone_view already added @everyone with VIEW+CONNECT denied.
        pass
    for uid in sorted(allowed_ids):
        if uid not in seen_members:
            out.append({"id": uid, "type": 1, "allow": str(POST_ALLOW), "deny": "0"})
            seen_members.add(uid)
    return out


def _save_text_backup(overwrites, *, name="🎵│music") -> Path:
    BACKUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "channel_id": MUSIC_TEXT_ID,
        "channel_name": name,
        "saved_at": datetime.now(ET).isoformat(),
        "original_overwrites": _hide_everyone_view(overwrites),
    }
    tmp = BACKUP_PATH.with_suffix(BACKUP_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, BACKUP_PATH)
    return BACKUP_PATH


def load_text_backup() -> list[dict] | None:
    try:
        data = json.loads(BACKUP_PATH.read_text())
        ows = data.get("original_overwrites")
        if isinstance(ows, list):
            return _hide_everyone_view(ows)
    except Exception:
        return None
    return None


def lock_music_text(*, manual: bool = False) -> dict:
    """Lock #🎵│music for every role, staff included.

    Deny SEND_MESSAGES, thread create/send, ADD_REACTIONS, and USE_APPLICATION_COMMANDS.
    @everyone is also denied VIEW_CHANNEL and CONNECT (unverified members cannot
    see or listen). Verified 👻 Ghost members can still view the channel.
    The music voice channel overwrites are not changed by this lock.
    Only the Owner and bots can post. Original overwrites are saved once (unlocked state,
    with @everyone still hidden) and reused if the channel is already locked.
    """
    import sys
    sys.path.insert(0, "/data/discord")
    import dapi
    ch = dapi.req("GET", f"/channels/{MUSIC_TEXT_ID}")
    current = [_norm_ow(o) for o in (ch.get("permission_overwrites") or [])]
    existing = load_text_backup()
    # Never overwrite the unlocked backup with an already-locked or partially locked state.
    if existing is not None and _looks_locked(current):
        originals = existing
    elif not _looks_locked(current):
        _save_text_backup(current, name=ch.get("name") or "🎵│music")
        originals = current
    else:
        originals = existing or current
    allowed = _allowed_poster_ids(dapi)
    locked = _locked_overwrites(originals, allowed)
    if current != locked:
        reason = (
            "Manual lock: music request channel (Owner and bots only)"
            if manual else
            "Copyright-free mode: lock music request channel for everyone except Owner and bots"
        )
        dapi.req(
            "PATCH", f"/channels/{MUSIC_TEXT_ID}",
            {"permission_overwrites": locked},
            reason=reason,
        )
    if manual:
        set_manual_lock(True)
    return {
        "ok": True,
        "locked": True,
        "manual": bool(manual) or is_manual_lock(),
        "backup": str(BACKUP_PATH),
        "allowed": sorted(allowed),
    }


def unlock_music_text() -> dict:
    """Restore #🎵│music overwrites from the unlocked backup and clear the manual-lock flag.

    /copyright-free mode:off always unlocks, which also clears a manual lock.
    The restore always keeps @everyone denied VIEW_CHANNEL and CONNECT, even if
    an older backup still granted view to unverified members.
    """
    import sys
    sys.path.insert(0, "/data/discord")
    import dapi
    originals = load_text_backup()
    if originals is None:
        set_manual_lock(False)
        return {"ok": False, "error": "no overwrite backup to restore", "manual": False}
    originals = _hide_everyone_view(originals)
    ch = dapi.req("GET", f"/channels/{MUSIC_TEXT_ID}")
    current = [_norm_ow(o) for o in (ch.get("permission_overwrites") or [])]
    if current != originals:
        dapi.req(
            "PATCH", f"/channels/{MUSIC_TEXT_ID}",
            {"permission_overwrites": originals},
            reason="Unlock music request channel: restore original overwrites (keep @everyone hidden)",
        )
    set_manual_lock(False)
    return {"ok": True, "locked": False, "manual": False, "restored": True}
