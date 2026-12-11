#!/usr/bin/env python3
"""Join alerts for The Ghost Community, posted by Update Grok.

Grok's gateway detects GUILD_MEMBER_ADD. Update Grok (DISCORD_SYSTEM_BOT_TOKEN) then:
  1. DMs Mark the join embed (that's the phone notification)
  2. Logs the same embed in Ghost HQ #👋│new-members with no ping
If the DM fails (DMs closed), fall back to pinging Mark in that channel.
Bots are logged and labeled, never DM'd and never pinged.
Runs during maintenance. Health checks stay channel-only and are unchanged.
Never prints tokens. Never toggles maintenance.
"""
import datetime
import json
import os
import urllib.error
import urllib.request

import bot_env
import ghost_hq
import quiet
import system_alert

API = "https://discord.com/api/v10"
COMMUNITY_GUILD = ghost_hq.COMMUNITY_GUILD
ADMIN_GUILD = ghost_hq.ADMIN_GUILD
OWNER = ghost_hq.OWNER
SYS_ID = "1572668063776776193"
DISCORD_EPOCH_MS = 1420070400000
NEW_ACCOUNT_DAYS = 7
COLOR_MEMBER = 0x57F287
COLOR_NEW = 0xFEE75C
COLOR_BOT = 0x99AAB5
COLOR_TEST = 0x5865F2
PUBLIC_INVITE = "9uhbTshACX"


def channel_id():
    """Ghost HQ #👋│new-members, resolved from ghost_hq.json at call time."""
    return ghost_hq.ch("new_members")


def _sys_token():
    bot_env.inherit_discord_tokens()
    t = os.environ.get("DISCORD_SYSTEM_BOT_TOKEN")
    if not t:
        raise RuntimeError(
            "DISCORD_SYSTEM_BOT_TOKEN is not set and could not be inherited from a live bot process"
        )
    return t


def snowflake_dt(snowflake):
    """UTC datetime from a Discord snowflake, or None if it is not a valid id."""
    try:
        sid = int(snowflake)
    except (TypeError, ValueError):
        return None
    if sid < 0:
        return None
    ms = (sid >> 22) + DISCORD_EPOCH_MS
    return datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)


def account_age(user_id, now=None):
    """Return (text, is_new) for a user id. is_new is True when newer than 7 days."""
    created = snowflake_dt(user_id)
    if created is None:
        return "Unknown", False
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    delta = now - created
    seconds = max(0, int(delta.total_seconds()))
    days = seconds // 86400
    is_new = delta < datetime.timedelta(days=NEW_ACCOUNT_DAYS)
    if days < 1:
        hours = max(1, seconds // 3600) if seconds >= 3600 else 0
        if hours:
            text = f"{hours} hour{'s' if hours != 1 else ''} old"
        else:
            minutes = max(1, seconds // 60) if seconds >= 60 else 0
            text = f"{minutes} minute{'s' if minutes != 1 else ''} old" if minutes else "just created"
    elif days < 30:
        text = f"{days} day{'s' if days != 1 else ''} old"
    else:
        years, rem = divmod(days, 365)
        months = rem // 30
        parts = []
        if years:
            parts.append(f"{years} year{'s' if years != 1 else ''}")
        if months and years < 2:
            parts.append(f"{months} month{'s' if months != 1 else ''}")
        if not parts:
            parts.append(f"{days} days")
        text = ", ".join(parts) + " old"
    if is_new:
        text += " ⚠️"
    return text, is_new


def avatar_url(user):
    user = user or {}
    uid = str(user.get("id") or "")
    avatar = user.get("avatar")
    if uid and avatar:
        ext = "gif" if str(avatar).startswith("a_") else "png"
        return f"https://cdn.discordapp.com/avatars/{uid}/{avatar}.{ext}?size=256"
    if uid:
        try:
            idx = (int(uid) >> 22) % 6
        except ValueError:
            idx = 0
        return f"https://cdn.discordapp.com/embed/avatars/{idx}.png"
    return None


def display_name(member):
    user = (member or {}).get("user") or {}
    return (member or {}).get("nick") or user.get("global_name") or user.get("username") or str(user.get("id") or "unknown")


def describe_invite(code):
    """Human-readable invite line. Best-effort; never raises."""
    code = str(code or "")
    if not code:
        return "Unknown"
    url = f"https://discord.gg/{code}"
    try:
        import youtube_fam
        if code == str(youtube_fam.youtube_code() or ""):
            return f"{url} (YouTube invite)"
    except Exception:
        pass
    if code == PUBLIC_INVITE:
        return f"{url} (public invite)"
    try:
        import personal_invites
        mapped = (personal_invites.by_code() or {}).get(code)
        if mapped:
            return f"{url} from <@{mapped}> (personal invite)"
    except Exception:
        pass
    try:
        import role_invites
        for entry in role_invites.load() or []:
            if str(entry.get("code") or "") == code:
                name = entry.get("role_name") or entry.get("kind") or "role"
                return f"{url} ({name} invite)"
    except Exception:
        pass
    return url


def invite_field_text(increased_invites):
    """Describe which invite was used from (code, delta) pairs, or a reason if unknown."""
    if increased_invites is None:
        return "Unknown (invite cache wasn't ready yet)"
    pairs = [(str(code), int(delta)) for code, delta in (increased_invites or []) if code and int(delta) > 0]
    if not pairs:
        return "Not detected"
    if len(pairs) == 1:
        return describe_invite(pairs[0][0])
    listed = ", ".join(f"`{code}`" for code, _d in pairs)
    return f"Several invites were used at once ({listed}); couldn't tell which one"


def build_embed(member, *, member_count=None, increased_invites=None, now=None, test=False):
    """Build the join-alert embed (no owner ping in the embed itself)."""
    member = member or {}
    user = member.get("user") or {}
    uid = str(user.get("id") or "")
    is_bot = bool(user.get("bot"))
    name = display_name(member)
    username = user.get("username") or uid or "unknown"
    age_text, is_new = account_age(uid, now=now)
    color = COLOR_TEST if test else (COLOR_BOT if is_bot else (COLOR_NEW if is_new else COLOR_MEMBER))
    if test:
        title = "TEST — join alert (not a real join)"
    elif is_bot:
        title = "Bot joined"
    else:
        title = "New member joined"
    mention = f"<@{uid}>" if uid else name
    description = f"**{name}** (@{username}) {mention}"
    if is_bot:
        description = "🤖 **Bot** — " + description
    fields = [
        {"name": "Account age", "value": age_text, "inline": True},
        {"name": "Invite", "value": invite_field_text(increased_invites), "inline": True},
    ]
    if member_count is not None:
        fields.append({"name": "Members", "value": str(member_count), "inline": True})
    embed = {
        "title": title,
        "description": description,
        "color": color,
        "fields": fields,
        "footer": {"text": "Ghost Squad 👻"},
    }
    av = avatar_url(user)
    if av:
        embed["thumbnail"] = {"url": av}
    joined = member.get("joined_at")
    if joined:
        embed["timestamp"] = joined
    else:
        stamp = (now or datetime.datetime.now(datetime.timezone.utc))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=datetime.timezone.utc)
        embed["timestamp"] = stamp.isoformat()
    return embed


def fetch_member_count():
    """Approximate member count for The Ghost Community. None if the call fails."""
    try:
        data = system_alert.req("GET", f"/guilds/{COMMUNITY_GUILD}?with_counts=true")
        n = (data or {}).get("approximate_member_count")
        return int(n) if n is not None else None
    except Exception:
        return None


def should_ping_owner(*, is_bot, test, dm_ok):
    """Ping Mark in the log channel only when a real human join's DM failed."""
    return (not is_bot) and (not test) and (not dm_ok)


def on_member_add(member, increased_invites=None, *, test=False, send_dm=None, send_channel=None, member_count=None):
    """Post the join alert as Update Grok. Returns a result dict (no secrets).

    send_dm / send_channel are injectable for tests. Live sends go through system_alert
    (Update Grok's token). test=True posts a labeled log embed only: no DM, no ping.
    Does not read or change maintenance state.
    """
    member = member or {}
    user = member.get("user") or {}
    is_bot = bool(user.get("bot"))
    gid = str(member.get("guild_id") or "")
    result = {
        "ok": False,
        "skipped": False,
        "is_bot": is_bot,
        "test": bool(test),
        "dm_ok": False,
        "dm_attempted": False,
        "channel_ok": False,
        "pinged": False,
        "channel_id": channel_id(),
        "error": None,
    }
    if gid and gid != str(COMMUNITY_GUILD):
        result["skipped"] = True
        result["ok"] = True
        result["error"] = "wrong guild"
        return result
    cid = result["channel_id"]
    if not cid:
        result["error"] = "new_members channel is not configured"
        return result
    if member_count is None and not test:
        member_count = fetch_member_count()
    embed = build_embed(
        member,
        member_count=member_count,
        increased_invites=increased_invites,
        test=test,
    )
    dm_fn = send_dm if send_dm is not None else _live_dm
    ch_fn = send_channel if send_channel is not None else _live_channel

    # Bots and test posts: log only, no DM, no ping.
    wants_dm = (not is_bot) and (not test)
    dm_ok = False
    if wants_dm:
        result["dm_attempted"] = True
        try:
            name = display_name(member)
            dm_fn(f"👋 **{name}** joined Ghost Squad 👻", [embed])
            dm_ok = True
        except Exception as e:
            dm_ok = False
            result["error"] = f"dm failed: {type(e).__name__}"
    result["dm_ok"] = dm_ok

    ping = should_ping_owner(is_bot=is_bot, test=test, dm_ok=dm_ok)
    result["pinged"] = ping
    content = "TEST — not a real join. No ping." if test else None
    try:
        ch_fn(cid, content, [embed], ping_owner=ping)
        result["channel_ok"] = True
        result["ok"] = True if (dm_ok or not wants_dm or result["channel_ok"]) else False
        # Channel log is required; a failed DM with a successful fallback ping is still ok.
        if ping and result["channel_ok"]:
            result["ok"] = True
        elif wants_dm and not dm_ok and not result["channel_ok"]:
            result["ok"] = False
        else:
            result["ok"] = result["channel_ok"]
    except Exception as e:
        result["channel_ok"] = False
        result["ok"] = dm_ok  # at least the DM went out
        err = f"channel failed: {type(e).__name__}"
        result["error"] = (result["error"] + "; " + err) if result["error"] else err
    return result


def _live_dm(text, embeds):
    return system_alert.dm(text, embeds=embeds)


def _live_channel(channel_id, text, embeds, *, ping_owner=False):
    # Fallback pings use system_alert.channel, which mentions Mark when ping_owner=True.
    # DMs already bypass the mute switch; the no-ping log may be silent if the server is muted.
    return system_alert.channel(channel_id, text=text, embeds=embeds, ping_owner=ping_owner)


def post_test_embed(member=None, increased_invites=None, member_count=None):
    """Post one clearly labeled TEST embed to #👋│new-members with no ping and no DM."""
    sample = member or {
        "guild_id": COMMUNITY_GUILD,
        "user": {
            "id": "",
            "username": "example-member",
            "global_name": "Example Member",
            "bot": False,
            "avatar": None,
        },
    }
    return on_member_add(
        sample,
        increased_invites=increased_invites,
        test=True,
        member_count=member_count,
    )


if __name__ == "__main__":
    raise SystemExit("join_alert.py is imported by gateway.py; use test_join_alert.py to test")
