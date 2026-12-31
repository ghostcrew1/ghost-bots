#!/usr/bin/env python3
"""🎮 Fortnite leveling (Dec 23, 2026, Mark): a separate leveling system for the Fortnite chat.

- Only human messages posted in 🍎-fort-chat (1585410465511510046, category ▬▬ Fortnite ▬▬) count, and only from
  (switched Dec 23, 2026 ~4:40 PM: Mark renamed 1572395092566741042 to 🎮│fortnite-leaderboard and chats in 🍎-fort-chat)
  people who can use it: holders of the 🎮 Fortnite role (1585407006649614618) or the server owner.
- Same rules as the main leveling (levels.py): 1 message = 1 count, level N needs 5*N*(N+1)/2 messages.
- Progress lives in its own file, fortnite_levels.json. It never touches msg_leaderboard.json / levels.json,
  and msg_leaderboard.py skips 🎮│fort-chat for the main counts, so Fortnite chat never feeds the main leveling.
- Fortnite leaderboard image (same design as the public one) is posted/pinned in 🎮│fortnite-leaderboard
  (1572395092566741042), and Fortnite level-ups are announced there, so only Fortnite members see them. No DMs.
Called from msg_leaderboard.py (Railway supervisor loop); throttled to once a minute.
"""
import sys as _s; _s.path.insert(0, "/data/discord")
import json, os, time
from datetime import datetime, timezone

D = "/data/discord"
G = "1465029066401779815"
CH = os.environ.get("FORTNITE_CHANNEL", "1572395092566741042")  # 🎮│fortnite-leaderboard: where the board + level-ups are posted
COUNT_CH = os.environ.get("FORTNITE_COUNT_CHANNEL", "1585410465511510046")  # 🍎-fort-chat: messages counted here
ROLE = "1585407006649614618"
OWNER = "1516119617980989466"
STATE = os.environ.get("FORTNITE_LEVELS_STATE", f"{D}/fortnite_levels.json")
MIN_INTERVAL = 60
COLOR = 0x7B2FF7


def _snowflake_at(iso):
    dt = datetime.fromisoformat(iso)
    return str((int(dt.timestamp() * 1000) - 1420070400000) << 22)


def need(level):
    return 5 * level * (level + 1) // 2


def level_for(count):
    lv = 0
    while count >= need(lv + 1):
        lv += 1
    return lv


def load():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.replace(tmp, STATE)


def embed(uid, lv, count, avatar=None):
    hi = need(lv + 1)
    lo = need(lv)
    pct = int(100 * (count - lo) / max(1, hi - lo))
    e = {"title": "🎮⬆️ Fortnite Level Up!", "color": COLOR,
         "description": f"Congrats <@{uid}>! You've reached **Fortnite Level {lv}** 🎉",
         "fields": [{"name": "Progress to next level", "value": f"{count}/{hi} Fortnite messages ({pct}%)", "inline": True}],
         "footer": {"text": "Grok • Ghost Squad 👻 • Fortnite leveling"}}
    if avatar:
        e["thumbnail"] = {"url": avatar}
    return e


def _eligible(msg, holders):
    import msg_leaderboard as ml
    if not ml.is_human_message(msg):
        return False
    uid = str(msg["author"]["id"])
    return uid == OWNER or uid in holders or ROLE in [str(r) for r in ((msg.get("member") or {}).get("roles") or [])]


def run(force=False, ml=None, post=None):
    if ml is None:
        import msg_leaderboard as ml
    st = load()
    if not force and st.get("last_run") and time.time() - float(st["last_run"]) < MIN_INTERVAL:
        return None
    members = ml.fetch_members()
    people = [m for m in members if not m["user"].get("bot")]
    holders = {m["user"]["id"] for m in people if ROLE in (m.get("roles") or [])}
    member_ids = {m["user"]["id"] for m in people}
    names = {m["user"]["id"]: ml.display_name(m) for m in people}
    counts = {k: int(v) for k, v in (st.get("counts") or {}).items()}
    lvls = {k: int(v) for k, v in (st.get("levels") or {}).items()}
    first = "levels" not in st
    if st.get("count_channel") != COUNT_CH:
        # Switched counting to 🍎-fort-chat: the old last_seen is a snowflake from the leaderboard channel.
        # Restart from started_at so only messages since Fortnite leveling began count (Mark's 3 chat messages do).
        if not st.get("started_at"):
            st["started_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        st["last_seen"] = _snowflake_at(st["started_at"])
        st["count_channel"] = COUNT_CH
    last = st.get("last_seen")
    if not last:
        # First run: start from now, so older 🎮│gaming history in this channel is not counted.
        try:
            b = ml.req("GET", f"/channels/{CH}/messages", params={"limit": 1}) or []
            last = b[0]["id"] if b else ml.snowflake_now()
        except Exception:
            last = ml.snowflake_now()
        st["started_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    newest = last
    for msg in ml.fetch_messages_after(COUNT_CH, last):
        if int(msg["id"]) > int(newest):
            newest = msg["id"]
        if _eligible(msg, holders):
            uid = str(msg["author"]["id"])
            counts[uid] = counts.get(uid, 0) + 1
    st["last_seen"] = newest

    ups = []
    for uid, c in counts.items():
        lv = level_for(c)
        old = lvls.get(uid, 0)
        if lv > old and not first:
            ups.append((uid, lv))
        if lv > old or first:
            lvls[uid] = lv

    ranked = sorted(((u, c) for u, c in counts.items() if c > 0 and u in member_ids and (u in holders or u == OWNER)),
                    key=lambda r: (-r[1], int(r[0])))[:10]
    rows = [(i, f"{names.get(u, u)}  (Lv {level_for(c)})", c) for i, (u, c) in enumerate(ranked, 1)]
    now = datetime.now(timezone.utc)
    img = ml.render_leaderboard(rows, now, title="Fortnite Leaderboard",
                                subtitle="Fortnite members only - chat in Fortnite to climb!")
    changed = st.get("board_sig") != json.dumps(rows) or force
    if changed or not st.get("leaderboard_message_id"):
        mid, created, _ = ml.post_or_edit_image(CH, st.get("leaderboard_message_id"), img)
        st["leaderboard_message_id"] = mid
        st["board_sig"] = json.dumps(rows)
    if post is None:
        import dapi
        post = lambda uid, lv, c: dapi.req("POST", f"/channels/{CH}/messages", {
            "embeds": [embed(uid, lv, c)], "allowed_mentions": {"users": [uid]}})
    done = []
    for uid, lv in ups:
        if uid not in holders and uid != OWNER:
            continue
        try:
            post(uid, lv, counts[uid]); done.append((uid, lv))
            print(f"fortnite level-up: {names.get(uid, uid)} -> Fortnite Level {lv}")
        except Exception as e:
            print("fortnite level-up post failed", uid, type(e).__name__, str(e)[:120])
    st.update({"counts": counts, "levels": lvls, "last_run": time.time()})
    save(st)
    print(f"fortnite levels: holders={len(holders)} tracked={len(counts)} ranked={len(rows)} level_ups={len(done)}")
    return st


if __name__ == "__main__":
    import bot_env; bot_env.ensure_discord_tokens()
    run(force="--force" in sys.argv)
