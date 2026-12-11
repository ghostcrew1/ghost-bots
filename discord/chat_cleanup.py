#!/usr/bin/env python3
"""Delete messages at least 48 hours old in The Ghost Community regular chat channels.

Skips pinned messages and any sticky-message IDs recorded in sticky.json.
Use --dry-run to inspect and count without deleting.
"""
import sys as _s
_s.path.insert(0, "/data/discord")
import quiet  # noqa: F401  — server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import datetime
import json
import time

import dapi

GUILD = "1465029066401779815"
# Confirmed regular chat channels only (ABC order). Never includes #admin-chat,
# panels, info, rules, verify, roles, leaderboard, logs, or YouTube feeds.
CHANNELS = {
    "🎬│clips": "1572395091547656242",
    "🎮│gamer-chat": "1575702111814164613",
    "🎮│gaming": "1572395092566741042",
    "👻│ghost-lounge": "1575702117769814047",
    "😂│memes": "1572395090050023524",
    "🤝│recruiter-chat": "1575702097872289883",
    "💡│suggestions": "1572395174120656989",
    "💬│text-chat": "1465047758410088701",
    "▶️│youtube-fam": "1575702102980694208",
}
STICKY_PATH = "/data/discord/sticky.json"
MIN_AGE = datetime.timedelta(hours=48)
# Bulk-delete rejects messages >= 14 days old; leave a 2-minute buffer.
BULK_MAX_AGE = datetime.timedelta(days=14) - datetime.timedelta(seconds=120)
PAUSE = 1.1
REASON = "Auto cleanup: messages older than 2 days"


def load_sticky_ids():
    """Return last_msg IDs from extras.py sticky.json, if that file exists."""
    ids = set()
    try:
        data = json.load(open(STICKY_PATH))
    except Exception:
        return ids
    if not isinstance(data, dict):
        return ids
    for rec in data.values():
        if isinstance(rec, dict) and rec.get("last_msg"):
            ids.add(str(rec["last_msg"]))
    return ids


def msg_time(m):
    t = m.get("timestamp") or ""
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.datetime.fromisoformat(t)


def api(method, path, body=None, retries=8):
    """Call dapi.req, waiting out longer 429s than the default 5s cap."""
    last = None
    for _ in range(retries):
        try:
            return dapi.req(method, path, body, max_wait=25.0, reason=REASON if method in ("DELETE", "POST") else None)
        except dapi.HTTPErr as e:
            last = e
            if e.code == 429:
                time.sleep(float(e.retry_after or 2) + 0.25)
                continue
            if e.code in (404, 10008):
                return None
            raise
    if last:
        raise last
    return None


def collect_channel(ch, now, sticky):
    cutoff = now - MIN_AGE
    bulk_floor = now - BULK_MAX_AGE
    bulk, single = [], []
    skipped_pinned = skipped_sticky = skipped_newer = skipped_bad = inspected = 0
    before = None
    while True:
        path = f"/channels/{ch}/messages?limit=100"
        if before:
            path += f"&before={before}"
        msgs = api("GET", path) or []
        if not msgs:
            break
        for m in msgs:
            inspected += 1
            mid = str(m.get("id") or "")
            if m.get("pinned") is True:
                skipped_pinned += 1
                continue
            if mid and mid in sticky:
                skipped_sticky += 1
                continue
            try:
                ts = msg_time(m)
            except Exception:
                skipped_bad += 1
                continue
            if now - ts < MIN_AGE or ts > cutoff:
                skipped_newer += 1
                continue
            if ts > bulk_floor:
                bulk.append(mid)
            else:
                single.append(mid)
        before = msgs[-1]["id"]
        if len(msgs) < 100:
            break
        time.sleep(0.25)
    return {
        "bulk": bulk,
        "single": single,
        "skipped_pinned": skipped_pinned,
        "skipped_sticky": skipped_sticky,
        "skipped_newer": skipped_newer,
        "skipped_bad": skipped_bad,
        "inspected": inspected,
    }


def delete_one(ch, mid):
    import case_guard; case_guard.check_message_delete(ch)   # never touch 📁 Case Files
    api("DELETE", f"/channels/{ch}/messages/{mid}")
    time.sleep(PAUSE)


def delete_bulk(ch, ids, dry):
    import case_guard; case_guard.check_message_delete(ch)   # never touch 📁 Case Files
    deleted, errors = 0, []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        if dry:
            deleted += len(chunk)
            continue
        if len(chunk) == 1:
            try:
                delete_one(ch, chunk[0])
                deleted += 1
            except Exception as e:
                errors.append(f"single {chunk[0]}: {type(e).__name__}: {str(e)[:160]}")
            continue
        try:
            api("POST", f"/channels/{ch}/messages/bulk-delete", {"messages": chunk})
            deleted += len(chunk)
            time.sleep(PAUSE)
        except Exception as e:
            # Fall back to individual deletes if a chunk is rejected (e.g. one too-old id).
            errors.append(f"bulk {len(chunk)} ids: {type(e).__name__}: {str(e)[:160]}; falling back")
            for mid in chunk:
                try:
                    delete_one(ch, mid)
                    deleted += 1
                except Exception as e2:
                    errors.append(f"single {mid}: {type(e2).__name__}: {str(e2)[:160]}")
    return deleted, errors


def delete_single(ch, ids, dry):
    deleted, errors = 0, []
    for mid in ids:
        if dry:
            deleted += 1
            continue
        try:
            delete_one(ch, mid)
            deleted += 1
        except Exception as e:
            errors.append(f"single {mid}: {type(e).__name__}: {str(e)[:160]}")
    return deleted, errors


def main():
    dry = "--dry-run" in _s.argv
    now = datetime.datetime.now(datetime.timezone.utc)
    sticky = load_sticky_ids()
    mode = "DRY-RUN" if dry else "LIVE"
    print(f"chat_cleanup: {mode} guild={GUILD} cutoff={now - MIN_AGE}Z sticky_ids={len(sticky)}")
    totals = {
        "deleted": 0,
        "would_delete": 0,
        "skipped_pinned": 0,
        "skipped_sticky": 0,
        "skipped_newer": 0,
        "skipped_bad": 0,
        "inspected": 0,
        "errors": 0,
    }
    per = []
    for name, ch in CHANNELS.items():
        try:
            info = collect_channel(ch, now, sticky)
        except Exception as e:
            msg = f"#{name} collect failed: {type(e).__name__}: {str(e)[:200]}"
            print(msg)
            per.append((name, None, [msg]))
            totals["errors"] += 1
            continue
        bulk_n = len(info["bulk"])
        single_n = len(info["single"])
        target = bulk_n + single_n
        errors = []
        deleted_bulk, err_b = delete_bulk(ch, info["bulk"], dry)
        deleted_single, err_s = delete_single(ch, info["single"], dry)
        errors.extend(err_b)
        errors.extend(err_s)
        deleted = deleted_bulk + deleted_single
        totals["inspected"] += info["inspected"]
        totals["skipped_pinned"] += info["skipped_pinned"]
        totals["skipped_sticky"] += info["skipped_sticky"]
        totals["skipped_newer"] += info["skipped_newer"]
        totals["skipped_bad"] += info["skipped_bad"]
        totals["errors"] += len(errors)
        if dry:
            totals["would_delete"] += target
        else:
            totals["deleted"] += deleted
        line = (
            f"#{name}: inspected={info['inspected']} "
            f"{'would_delete' if dry else 'deleted'}={deleted} "
            f"(bulk={bulk_n}, older_than_14d={single_n}) "
            f"skipped_pinned={info['skipped_pinned']} "
            f"skipped_sticky={info['skipped_sticky']} "
            f"skipped_newer={info['skipped_newer']}"
        )
        if info["skipped_bad"]:
            line += f" skipped_bad_timestamp={info['skipped_bad']}"
        if errors:
            line += f" errors={len(errors)}"
        print(line)
        for err in errors:
            print(f"  error: {err}")
        per.append((name, info, errors))
    verb = "would_delete" if dry else "deleted"
    print(
        f"chat_cleanup: done {mode} {verb}={totals['would_delete'] if dry else totals['deleted']} "
        f"skipped_pinned={totals['skipped_pinned']} skipped_sticky={totals['skipped_sticky']} "
        f"skipped_newer={totals['skipped_newer']} inspected={totals['inspected']} "
        f"errors={totals['errors']}"
    )
    return 1 if totals["errors"] and not dry and (totals["deleted"] == 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
