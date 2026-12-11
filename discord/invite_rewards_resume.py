#!/usr/bin/env python3
"""Restore invite-rewards channel overwrites and turn rewards back on.

Reads /data/discord/invite_rewards_pause.json (written when the system was
hidden for Top.gg review) and PATCHes each saved channel's original permission
overwrites, then sets paused=false. Does not delete channels or messages.

Also lists the in-place message texts to put back from
/data/discord/topgg_pause_text_backup.json (#👋│start-here and
#📊│video-polls). Those should be edited in place with Grok; do not delete
or repost them. This script prints that list and does not auto-edit the posts.

Usage:
  python3 /data/discord/invite_rewards_resume.py
"""
import sys
sys.path.insert(0, "/data/discord")
import quiet  # noqa: F401  — server-wide mute switch

import bot_env
bot_env.ensure_discord_tokens()

import json
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import dapi

PAUSE_PATH = "/data/discord/invite_rewards_pause.json"
TEXT_BACKUP = "/data/discord/topgg_pause_text_backup.json"
ET = ZoneInfo("America/New_York")


def _get(path):
    last = None
    for _ in range(8):
        try:
            return dapi.req("GET", path, max_wait=25.0, timeout=30)
        except dapi.HTTPErr as e:
            last = e
            if e.code == 429:
                time.sleep(float(e.retry_after or 2) + 0.3)
                continue
            raise
    raise last


def _patch(path, body):
    last = None
    for _ in range(8):
        try:
            return dapi.req("PATCH", path, body, max_wait=25.0, timeout=30, reason="Resume invite rewards after Top.gg review")
        except dapi.HTTPErr as e:
            last = e
            if e.code == 429:
                time.sleep(float(e.retry_after or 2) + 0.3)
                continue
            raise
    raise last


def _norm_ow(ow):
    return {
        "id": str(ow.get("id")),
        "type": int(ow.get("type") or 0),
        "allow": str(int(ow.get("allow") or 0)),
        "deny": str(int(ow.get("deny") or 0)),
    }


def list_text_restores():
    """Print which posts to edit back from topgg_pause_text_backup.json."""
    print()
    print("Text to put back (edit in place with Grok; do not delete or repost):")
    try:
        with open(TEXT_BACKUP) as f:
            data = json.load(f)
    except FileNotFoundError:
        print(f"  no backup at {TEXT_BACKUP}")
        return
    messages = data.get("messages") or []
    if not messages:
        print(f"  {TEXT_BACKUP} has no saved messages")
        return
    print(f"  backup: {TEXT_BACKUP}")
    if data.get("saved_at"):
        print(f"  saved_at: {data.get('saved_at')}")
    for item in messages:
        name = item.get("channel_name") or item.get("channel_id")
        mid = item.get("message_id")
        cid = item.get("channel_id")
        author = item.get("author_name") or "Grok"
        print(f"  #{name}  message {mid}  (channel {cid}, authored by {author})")
        embeds = ((item.get("original") or {}).get("embeds") or [])
        for e in embeds:
            title = e.get("title") or "(no title)"
            desc = (e.get("description") or "").strip().replace("\n", " / ")
            if len(desc) > 180:
                desc = desc[:177] + "..."
            print(f"    embed {title!r}: {desc}")
    print("  Restore by PATCHing each message's original content and embeds from that file.")


def main():
    with open(PAUSE_PATH) as f:
        data = json.load(f)
    channels = data.get("channels") or {}
    if not channels:
        print("no saved channel overwrites in invite_rewards_pause.json")
    restored = 0
    for cid, info in channels.items():
        originals = [_norm_ow(o) for o in (info.get("original_overwrites") or [])]
        name = (info or {}).get("name") or cid
        ch = _get(f"/channels/{cid}")
        current = [_norm_ow(o) for o in (ch.get("permission_overwrites") or [])]
        if current == originals:
            print(f"already restored #{name} ({cid})")
        else:
            _patch(f"/channels/{cid}", {"permission_overwrites": originals})
            print(f"restored overwrites on #{name} ({cid})")
        restored += 1
    data["paused"] = False
    data["resumed_at"] = datetime.now(ET).isoformat()
    tmp = PAUSE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    import os
    os.replace(tmp, PAUSE_PATH)
    print(f"invite rewards unpaused; restored {restored} channel(s)")
    list_text_restores()


if __name__ == "__main__":
    main()
