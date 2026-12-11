#!/usr/bin/env python3
"""Track invite uses, award 🤝 Recruiter at 2 real-member invites, and keep a pinned leaderboard."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, sys, urllib.error, urllib.request
import youtube_fam, role_invites, personal_invites

G = "1465029066401779815"
TEXT = "1465047758410088701"
LINKS = "1561914548347215942"
RECRUITER = "1572411621983391764"
EARLY_ACCESS = "1572636061778051082"
PUBLIC_INVITE = "9uhbTshACX"
THRESHOLD = 2
STATE = "/data/discord/invite_rewards.json"
H = {
    "Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
    "Content-Type": "application/json",
    "User-Agent": "GhostBot (local, 1.0)",
}

def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(
        "https://discord.com/api/v10" + path, method=method, headers=H, data=data
    )
    try:
        with urllib.request.urlopen(r) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        err = e.read().decode()
        if e.code == 403 and path.endswith("/invites") and method == "GET":
            print("error: bot is missing MANAGE_GUILD, cannot list invites")
            sys.exit(1)
        raise RuntimeError(f"HTTP {e.code} {method} {path}: {err[:1000]}") from e

def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f:
            return json.load(f)
    return {}

def save_state(st):
    with open(STATE, "w") as f:
        json.dump(st, f, indent=2, sort_keys=True)
        f.write("\n")

def fetch_members():
    out = []
    after = None
    while True:
        q = f"/guilds/{G}/members?limit=1000"
        if after:
            q += f"&after={after}"
        batch = req("GET", q) or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 1000:
            break
        after = batch[-1]["user"]["id"]
    return out

def fetch_invites():
    try:
        return req("GET", f"/guilds/{G}/invites") or []
    except RuntimeError as e:
        if "HTTP 403" in str(e):
            print("error: bot is missing MANAGE_GUILD, cannot list invites")
            sys.exit(1)
        raise

def display_name(member):
    user = member["user"]
    return member.get("nick") or user.get("global_name") or user.get("username") or user["id"]

def totals_for(inviter_id, credited, unattributed, member_ids):
    kept = [mid for mid in credited.get(inviter_id, []) if mid in member_ids]
    return len(kept) + int(unattributed.get(inviter_id, 0))


def annotate_invite(code, inviter, uses=0, max_age=None, max_uses=None, by_code=None):
    """Resolve who should be credited for an invite code.

    Bot-created personal invites report the bot as inviter; by_code maps those
    codes to the human member who owns the link. The public invite is always skipped.
    """
    inviter = inviter or {}
    by_code = by_code or {}
    code = str(code)
    inviter_id = inviter.get("id")
    inviter_bot = bool(inviter.get("bot"))
    mapped = by_code.get(code)
    if mapped:
        inviter_id = str(mapped)
        inviter_bot = False
    skip = code == PUBLIC_INVITE or not inviter_id or inviter_bot
    return {
        "uses": int(uses or 0),
        "inviter_id": inviter_id,
        "inviter_bot": inviter_bot,
        "max_age": max_age,
        "max_uses": max_uses,
        "skip": skip,
    }


def collect_deltas(current, old_invites):
    """Positive use deltas for creditable invites.

    Newly seen codes are treated as prev=0, so a first snapshot with uses>0
    (e.g. a personal invite used before the next scheduled run) still counts.
    """
    deltas = []
    for code, info in current.items():
        if info.get("skip") or not info.get("inviter_id") or info.get("inviter_bot"):
            continue
        prev = int((old_invites.get(code) or {}).get("uses") or 0)
        delta = int(info.get("uses") or 0) - prev
        if delta > 0:
            deltas.append((info["inviter_id"], delta, code))
    return deltas


def grant_role_invites(old_invites, current, new_member_ids, members_raw):
    """Fallback: grant a private role invite (e.g. Helper) if the gateway missed the join."""
    have = {}
    for m in members_raw or []:
        u = (m.get("user") or {})
        have[str(u.get("id"))] = (m.get("roles") or [], bool(u.get("bot")))
    granted = 0
    yt_code = youtube_fam.youtube_code()
    for entry in role_invites.load():
        code, role_id = entry.get("code"), str(entry.get("role_id") or "")
        if not code or not role_id:
            continue
        # YouTube Fam keeps its own grant path (pending list + should_grant).
        if yt_code and str(code) == str(yt_code):
            continue
        for mid in youtube_fam.fallback_members(old_invites, current, new_member_ids, code):
            roles, is_bot = have.get(str(mid), ([], False))
            if not role_invites.should_grant(mid, role_id, is_bot=is_bot, used=True, entry=entry):
                continue
            if role_id not in roles:
                req("PUT", f"/guilds/{G}/members/{mid}/roles/{role_id}")
            for extra in entry.get("extra_roles") or []:
                ex = str(extra)
                if ex not in role_invites.STAFF_ROLES | role_invites.FORBIDDEN_ROLES | {role_invites.FULL_ACCESS} and ex not in roles:
                    req("PUT", f"/guilds/{G}/members/{mid}/roles/{ex}")
            if entry.get("kind") == "test_control":
                try:
                    import test_access
                    test_access.start_locked(mid)
                except Exception:
                    pass
            granted += 1
    return granted


def grant_youtube_fam(old_invites, current, new_member_ids, members_raw):
    """Fallback: grant ▶️ YouTube Fam if the gateway missed a YouTube join."""
    cfg = youtube_fam.load_config()
    role_id = youtube_fam.youtube_role(cfg)
    code = youtube_fam.youtube_code(cfg)
    if not role_id:
        return 0
    have = {}
    for m in members_raw or []:
        u = (m.get("user") or {})
        have[str(u.get("id"))] = (m.get("roles") or [], bool(u.get("bot")))
    granted = 0
    for mid in youtube_fam.fallback_members(old_invites, current, new_member_ids, code):
        roles, is_bot = have.get(str(mid), ([], False))
        if not youtube_fam.should_grant(mid, is_bot=is_bot, used=True):
            continue
        if role_id in roles:
            youtube_fam.pop_pending(mid)
            continue
        req("PUT", f"/guilds/{G}/members/{mid}/roles/{role_id}")
        youtube_fam.pop_pending(mid)
        granted += 1
    return granted


def main():
    st = load_state()
    old_invites = st.get("invites") or {}
    old_members = set(st.get("members") or [])
    credited = {k: list(v) for k, v in (st.get("credited") or {}).items()}
    unattributed = {k: int(v) for k, v in (st.get("unattributed") or {}).items()}
    congratulated = set(st.get("congratulated") or [])
    lb_msg = st.get("leaderboard_message_id")
    first_run = not old_invites and not old_members and not credited and not unattributed

    members_raw = fetch_members()
    people = [m for m in members_raw if not m["user"].get("bot")]
    member_ids = {m["user"]["id"] for m in people}
    names = {m["user"]["id"]: display_name(m) for m in people}
    already_credited = {mid for ids in credited.values() for mid in ids}

    # Drop people who left from credited lists
    for inviter, ids in list(credited.items()):
        credited[inviter] = [mid for mid in ids if mid in member_ids]

    by_code = personal_invites.by_code()
    invites = fetch_invites()
    current = {}
    for inv in invites:
        current[inv["code"]] = annotate_invite(
            inv["code"],
            inv.get("inviter") or {},
            uses=inv.get("uses") or 0,
            max_age=inv.get("max_age"),
            max_uses=inv.get("max_uses"),
            by_code=by_code,
        )

    if first_run:
        # Seed historical uses as unattributed credit. Congrats still fire once
        # for anyone who already meets the threshold.
        for info in current.values():
            inviter_id = info["inviter_id"]
            if info.get("skip") or not inviter_id or info["inviter_bot"] or info["uses"] <= 0:
                continue
            unattributed[inviter_id] = unattributed.get(inviter_id, 0) + info["uses"]
    else:
        deltas = collect_deltas(current, old_invites)
        # Invites Discord dropped: keep last known uses only if already reflected
        # in credited/unattributed; do not re-add them.

        new_members = [
            mid for mid in member_ids
            if mid not in old_members and mid not in already_credited
        ]
        if len(deltas) == 1:
            inviter_id, delta, _code = deltas[0]
            take = new_members[:delta]
            credited.setdefault(inviter_id, [])
            for mid in take:
                if mid != inviter_id and mid not in credited[inviter_id]:
                    credited[inviter_id].append(mid)
            # Extra uses with no remaining members likely left already; do not count.
        elif len(deltas) > 1:
            # Cannot tell who joined which invite. Credit only as many uses as
            # there are unmatched new real members, split in delta order.
            remaining = list(new_members)
            for inviter_id, delta, _code in deltas:
                give = min(delta, len(remaining))
                if give <= 0:
                    continue
                unattributed[inviter_id] = unattributed.get(inviter_id, 0) + give
                remaining = remaining[give:]

    new_for_yt = [
        mid for mid in member_ids
        if mid not in old_members
    ]
    yt_granted = grant_youtube_fam(old_invites, current, new_for_yt, members_raw)

    paused = personal_invites.rewards_paused()
    awarded = 0
    congratulated_now = 0
    if paused:
        inviter_iter = []
    else:
        inviter_iter = set(list(credited.keys()) + list(unattributed.keys()))
    for inviter_id in inviter_iter:
        if inviter_id not in member_ids:
            continue
        total = totals_for(inviter_id, credited, unattributed, member_ids)
        if total < THRESHOLD:
            continue
        member = next(m for m in people if m["user"]["id"] == inviter_id)
        if RECRUITER not in (member.get("roles") or []):
            req("PUT", f"/guilds/{G}/members/{inviter_id}/roles/{RECRUITER}")
            awarded += 1
        if EARLY_ACCESS not in (member.get("roles") or []):
            req("PUT", f"/guilds/{G}/members/{inviter_id}/roles/{EARLY_ACCESS}")
            member.setdefault("roles", []).append(EARLY_ACCESS)
        if inviter_id not in congratulated:
            req(
                "POST",
                f"/channels/{TEXT}/messages",
                {
                    "content": (
                        f"🎉 <@{inviter_id}> brought {total} friend"
                        f"{'s' if total != 1 else ''} to Ghost Squad 👻 "
                        f"and earned 🤝 Recruiter. Thanks for helping us grow!"
                    ),
                    "allowed_mentions": {"parse": [], "users": [inviter_id]},
                },
            )
            congratulated.add(inviter_id)
            congratulated_now += 1

    # Leaderboard among current non-bot members with at least 1 counted invite
    scores = []
    seen = set(list(credited.keys()) + list(unattributed.keys()))
    for inviter_id in seen:
        if inviter_id not in member_ids:
            continue
        total = totals_for(inviter_id, credited, unattributed, member_ids)
        if total <= 0:
            continue
        scores.append((total, names.get(inviter_id, inviter_id), inviter_id))
    scores.sort(key=lambda row: (-row[0], row[1].lower()))

    if not paused:
        if scores:
            lines = []
            for i, (total, name, inviter_id) in enumerate(scores[:15], start=1):
                medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"`{i}.`")
                lines.append(f"{medal} <@{inviter_id}> — **{total}** invite{'s' if total != 1 else ''}")
            body = "\n".join(lines)
        else:
            body = "Nobody has a counted invite yet. Share the personal invite link Grok DM'd you to start climbing!"

        embed = {
            "title": "🏆 Top Inviters",
            "description": (
                "Invite **2** friends who stay in the server to unlock 🤝 Recruiter.\n"
                "Grok DMs every new member their own personal invite link (good for **14 days**) — share yours so your invites count automatically.\n\n"
                f"{body}"
            ),
            "color": 15844367,
        }
        payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}
        if lb_msg:
            try:
                req("PATCH", f"/channels/{LINKS}/messages/{lb_msg}", payload)
            except RuntimeError as e:
                if "HTTP 404" not in str(e):
                    raise
                lb_msg = None
        if not lb_msg:
            msg = req("POST", f"/channels/{LINKS}/messages", payload)
            lb_msg = msg["id"]
            req("PUT", f"/channels/{LINKS}/pins/{lb_msg}")
            try:
                import pin_clean
                pin_clean.delete_pin_notices(LINKS, lb_msg)
            except Exception:
                pass

    st = {
        "congratulated": sorted(congratulated),
        "credited": {k: v for k, v in credited.items() if v},
        "invites": {
            code: {k: v for k, v in info.items() if k != "skip"}
            for code, info in current.items()
        },
        "leaderboard_message_id": lb_msg,
        "members": sorted(member_ids),
        "unattributed": {k: v for k, v in unattributed.items() if v},
    }
    save_state(st)
    # Prune after uses are tallied and saved, so a last join before expiry still counts.
    try:
        pruned = personal_invites.prune_expired(max_age_days=14)
    except Exception as e:
        pruned = 0
        print(f"personal invite prune failed {type(e).__name__}: {e}")
    print(
        f"first_run={first_run} paused={paused} members={len(member_ids)} invites={len(current)} "
        f"awarded={awarded} congrats={congratulated_now} leaderboard={lb_msg} "
        f"youtube_fam={yt_granted} pruned={pruned}"
    )

if __name__ == "__main__":
    main()
