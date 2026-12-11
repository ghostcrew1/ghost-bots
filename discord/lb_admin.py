#!/usr/bin/env python3
"""Owner-only leaderboard data changes (used by /reset-leaderboard and /leaderboard-remove).
Usage: lb_admin.py reset | remove <user_id> | set <user_id> <count> | sub <user_id> <count>   [--state FILE] [--levels FILE] [--no-refresh]
Takes the msg_leaderboard lock, keeps a timestamped backup, updates level state, then redraws the leaderboard."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import fcntl, json, os, shutil, subprocess, sys, time

D = "/data/discord"
LOCK = "/data/tmp/lock-msg_leaderboard.py"


def arg(name, default):
    if name in sys.argv:
        i = sys.argv.index(name); v = sys.argv[i + 1]; del sys.argv[i:i + 2]; return v
    return default


def main():
    state = arg("--state", f"{D}/msg_leaderboard.json")
    lvpath = arg("--levels", f"{D}/levels.json")
    refresh = "--no-refresh" not in sys.argv
    args = [a for a in sys.argv[1:] if a != "--no-refresh"]
    if not args or args[0] not in ("reset", "remove", "set", "sub") or (args[0] == "remove" and len(args) < 2) \
            or (args[0] in ("set", "sub") and (len(args) < 3 or not args[2].isdigit())):
        print("usage: lb_admin.py reset | remove <user_id> | set <user_id> <count> | sub <user_id> <count>"); return 2
    import levels
    with open(LOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)  # same lock msg_leaderboard.py runs under: no half-written counts
        st = json.load(open(state))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = f"{state}.bak-{stamp}"
        n = 2
        while os.path.exists(bak) or os.path.exists(f"{lvpath}.bak-{stamp}"):
            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{n}"; bak = f"{state}.bak-{stamp}"; n += 1
        shutil.copy2(state, bak)
        if os.path.exists(lvpath): shutil.copy2(lvpath, f"{lvpath}.bak-{stamp}")
        counts = st.get("counts") or {}
        if args[0] == "reset":
            n = len(counts); total = sum(int(v) for v in counts.values())
            st["counts"] = {}  # last_seen stays, so old messages are never counted again
            # Zero per-role counters too; keep role_since so current holders stay on those boards at 0.
            if isinstance(st.get("role_xp"), dict):
                st["role_xp"] = {rid: {} for rid in st.get("role_xp")}
            levels.reset_users(None, lvpath)
            msg = f"reset {n} people ({total} messages) to zero"
        elif args[0] in ("set", "sub"):
            uid = str(args[1]); old = int(counts.get(uid, 0))
            new = int(args[2]) if args[0] == "set" else max(0, old - int(args[2]))
            if new > 0: counts[uid] = new
            else: counts.pop(uid, None)
            st["counts"] = counts
            levels.set_user(uid, levels.level_for(new), lvpath)  # silent: no Level Up post for a manual change
            msg = f"{uid}: {old} -> {new} messages (level {levels.level_for(new)})"
        else:
            uid = str(args[1]); old = int(counts.pop(uid, 0)); st["counts"] = counts
            for mapping in (st.get("role_xp"), st.get("role_since")):
                if isinstance(mapping, dict):
                    for rid in list(mapping):
                        if isinstance(mapping[rid], dict):
                            mapping[rid].pop(uid, None)
            levels.reset_users([uid], lvpath)
            msg = f"removed {uid} (had {old} messages)"
        st["last_updated"] = None
        tmp = state + ".tmp"; json.dump(st, open(tmp, "w"), indent=2); os.replace(tmp, state)
    print(f"{msg}; backup {os.path.basename(bak)}", flush=True)
    if refresh and state == f"{D}/msg_leaderboard.json":
        subprocess.run(["flock", LOCK, "timeout", "100", "python3", f"{D}/msg_leaderboard.py", "--force"],
                       cwd=D, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("leaderboard refreshed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
