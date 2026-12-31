#!/usr/bin/env python3
"""Restore Ghost Squad roles from backups/reverify_roles_2026-12-14.json (the Dec 14 2026 re-verify sweep).

Puts back, for every backed-up member still in the server, any role from the backup they no longer have
(mainly the 👻 Ghost verify role). Never removes roles. Skips bots and managed (bot/integration) roles.
  python3 restore_reverify_roles.py            # dry run: shows what would be restored
  python3 restore_reverify_roles.py --apply    # restore (slow, rate-limit friendly)
  add --all-members to restore everyone instead of only the re-verify targets
  --all            use backups/reverify_roles_2026-12-14_all.json (everyone, before the all-members re-verify)
  --backup PATH    use another backup file
"""
import sys, json, time
sys.path.insert(0, "/data/discord")
import dapi

G = "1465029066401779815"
BACKUP = "/data/discord/backups/reverify_roles_2026-12-14.json"
BACKUP_ALL = "/data/discord/backups/reverify_roles_2026-12-14_all.json"   # use with --all


def main():
    apply = "--apply" in sys.argv
    path = BACKUP
    if "--all" in sys.argv:
        path = BACKUP_ALL
    if "--backup" in sys.argv:
        path = sys.argv[sys.argv.index("--backup") + 1]
    print("backup:", path)
    bk = json.load(open(path))
    ids = None if ("--all-members" in sys.argv or "--all" in sys.argv or not bk.get("reverify_targets")) else set(bk["reverify_targets"])
    roles = {r["id"]: r for r in dapi.req("GET", f"/guilds/{G}/roles", max_wait=60)}
    live = {m["user"]["id"]: m for m in dapi.req("GET", f"/guilds/{G}/members?limit=1000", max_wait=60)}
    n = 0
    for m in bk["members"]:
        uid = m["id"]
        if m.get("bot") or (ids is not None and uid not in ids) or uid not in live:
            continue
        have = set(live[uid]["roles"])
        for rid in m["roles"]:
            if rid in have or rid not in roles or roles[rid].get("managed"):
                continue
            print(("restore" if apply else "would restore"), m.get("global_name") or m.get("username"), uid, roles[rid]["name"])
            n += 1
            if apply:
                for attempt in range(5):
                    try:
                        dapi.req("PUT", f"/guilds/{G}/members/{uid}/roles/{rid}", reason="Restore roles after re-verify sweep", max_wait=60)
                        break
                    except dapi.HTTPErr as e:
                        if e.code == 429:
                            time.sleep(min(float(getattr(e, "retry_after", 5) or 5), 60) + 0.5); continue
                        print("  failed", e.code); break
                time.sleep(1.2)
    print(("restored" if apply else "would restore"), n, "role(s)")


if __name__ == "__main__":
    main()
