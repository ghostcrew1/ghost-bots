#!/usr/bin/env python3
"""Apply /data/discord/layout_plan.json.

Defaults to --dry (GET + print only). Pass --apply to make live Discord changes.
Never run before the code patches are installed.

  python3 /data/discord/apply_layout.py
  python3 /data/discord/apply_layout.py --dry
  python3 /data/discord/apply_layout.py --apply
  python3 /data/discord/apply_layout.py --apply --during-maintenance   # owner-approved: maintenance is ON on purpose

Never toggles maintenance. With --during-maintenance it holds the maintenance lock and strips deleted
channel ids from maintenance.json so the later maintenance-off restore stays valid.
"""
import sys, json, os, time

sys.path.insert(0, "/data/discord")

PLAN_PATH = "/data/discord/layout_plan.json"
ARCHIVE = "/data/discord/archive_applications_2026-12-04.json"
PATCH_MARK = "def category_core("
NOAPPS_MARK = "APPLICATIONS_REMOVED"
ASSISTANT_ID = "1578566652033900737"  # #🤖my-assistant (replaces retired ask-grok2)
MAINT_STATE = "/data/discord/maintenance.json"


def code_patches_applied():
    try:
        g = open("/data/discord/ghost_hq.py", encoding="utf-8").read()
        v = open("/data/discord/verify.py", encoding="utf-8").read()
    except OSError:
        return False, False
    return PATCH_MARK in g, (NOAPPS_MARK in v or "Applications pending/accepted/denied" not in v)


def main():
    apply = "--apply" in sys.argv
    dry = not apply
    plan = json.load(open(PLAN_PATH))
    print("plan created", plan.get("created"), "backup", plan.get("backup"))
    print("renames", sum(len(v.get("renames") or []) for v in plan["guilds"].values()),
          "position updates", sum(len(v.get("moves") or []) for v in plan["guilds"].values()),
          "deletions", sum(len(v.get("deletions") or []) for v in plan["guilds"].values()))
    cat_ok, apps_ok = code_patches_applied()
    if apply and not cat_ok:
        sys.exit("REFUSING --apply: category/channel-name code patch is not installed.\n"
                 "Run: python3 /workspace/layout/install_catrename_patch.py --apply")
    if apply and not apps_ok:
        sys.exit("REFUSING --apply: Applications-removal patch is not installed.\n"
                 "Run: python3 /workspace/layout/install_noapps_patch.py --apply")
    if apply and not os.path.exists(ARCHIVE):
        sys.exit(f"REFUSING --apply: missing applications archive {ARCHIVE}")
    try:
        frozen = bool(json.load(open(MAINT_STATE)).get("frozen"))
    except Exception:
        frozen = False
    during = "--during-maintenance" in sys.argv
    if apply and frozen and not during:
        sys.exit("REFUSING --apply: maintenance mode is ON. Re-run with --during-maintenance (owner-approved) or turn maintenance off first. This script never toggles it.")
    if frozen:
        print("NOTE: maintenance is ON" + (" — applying with --during-maintenance (maintenance state is not toggled)." if (apply and during) else " — dry run only; --apply needs --during-maintenance."))
    lock_fh = None
    if apply and frozen:
        import fcntl
        lock_fh = open("/data/tmp/lock-maintenance.py", "a")
        t0 = time.time()
        while True:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB); break
            except OSError:
                if time.time() - t0 > 90:
                    sys.exit("could not get /data/tmp/lock-maintenance.py within 90s (panel watcher busy) — retry")
                time.sleep(1)
        print("holding maintenance lock for the apply (watcher + on/off commands wait)")

    import health_check as h

    def api(method, path, body=None):
        for _ in range(6):
            code, r = h.api(method, path, body=body) if body is not None else h.api(method, path)
            if code == 429:
                wait = 2.0
                if isinstance(r, dict):
                    wait = float(r.get("retry_after") or 2)
                time.sleep(wait + 0.3)
                continue
            return code, r
        return code, r

    warnings = []
    for g, v in plan["guilds"].items():
        label = v.get("name") or g
        code, chs = api("GET", f"/guilds/{g}/channels")
        if code != 200 or not isinstance(chs, list):
            sys.exit(f"GET {g} HTTP {code}")
        by = {c["id"]: c for c in chs}
        # Bind pending channels (e.g. #my-assistant created after the backup) by name.
        for pend in plan.get("pending_channels") or []:
            if str(pend.get("guild") or g) != str(g):
                continue
            already = any((r.get("new_name") == pend.get("new_name")) for r in (v.get("renames") or []))
            if already:
                continue
            found = next((c for c in chs if str(c.get("id")) == str(pend.get("id") or ASSISTANT_ID)), None)
            if found is None:
                found = next((c for c in chs if c.get("type") == 0 and pend["match"] in (c.get("name") or "").lower()), None)
            if not found:
                warnings.append(f"{label}: #{pend['new_name']} not live yet — will bind when the other work creates it")
                continue
            v.setdefault("renames", []).append({
                "id": found["id"], "kind": "channel",
                "old_name": found["name"], "new_name": pend["new_name"], "type": found["type"],
            })
            # Keep it in Chat: add a move if missing
            if not any(m.get("id") == found["id"] for m in (v.get("moves") or [])):
                sibs = [m for m in (v.get("moves") or []) if m.get("parent_id") == pend["parent_id"]]
                pos = len(sibs)
                v.setdefault("moves", []).append({
                    "id": found["id"], "position": pos,
                    "parent_id": pend["parent_id"], "old_parent_id": found.get("parent_id"),
                    "lock_permissions": False,
                })
            print(f"  bound pending {pend['new_name']} -> {found['id']} (live {found['name']!r})")
        # Resolve my-assistant by name if the planned id is not live yet
        for r in v.get("renames") or []:
            if r["id"] not in by and "my-assistant" in (r.get("new_name") or "").lower():
                found = next((c for c in chs if c["type"] == 0 and "my-assistant" in (c.get("name") or "").lower()), None)
                if found:
                    print(f"  resolved my-assistant {r['id']} -> live {found['id']}")
                    r["id"] = found["id"]
                    for m in v.get("moves") or []:
                        if m["id"] == r["id"] or False:
                            pass
                # also fix moves that referenced the old planned id — handled below if still missing
        for r in v.get("renames") or []:
            if r["id"] not in by:
                sys.exit(f"missing {r.get('kind','channel')} {r['id']} ({r.get('old_name') or r.get('new_name')}) — re-plan / wait for live swap")
            live = by[r["id"]]["name"]
            if live not in (r["old_name"], r["new_name"]):
                sys.exit(f"{label} {r['id']} is now {live!r}, expected {r['old_name']!r} or {r['new_name']!r} — re-plan")
        for m in v.get("moves") or []:
            if m["id"] not in by:
                sys.exit(f"missing {m['id']} — re-plan")
            if "parent_id" in m:
                live_p = by[m["id"]].get("parent_id")
                allowed = {m.get("parent_id"), m.get("old_parent_id")}
                if live_p not in allowed:
                    sys.exit(f"parent changed for {m['id']} (live {live_p}, plan {m.get('parent_id')}) — re-plan")
        print(f"\n== {label} ==")
        for r in v.get("renames") or []:
            live = by[r["id"]]["name"]
            already = live == r["new_name"]
            kind = r.get("kind") or "channel"
            print(("  already " if already else "  rename  ") + f"[{kind}] {live!r} -> {r['new_name']!r}")
        parent_moves = [m for m in v.get("moves") or [] if m.get("old_parent_id")]
        print(f"  position ops: {len(v.get('moves') or [])}  parent moves: {len(parent_moves)}  (lock_permissions false)")
        for dlt in v.get("deletions") or []:
            print(f"  delete  {dlt.get('name')!r} ({dlt['id']}) type={dlt.get('type')}")
        if dry:
            continue
        # 1) renames
        for r in v.get("renames") or []:
            if by[r["id"]]["name"] == r["new_name"]:
                continue
            c2, _ = api("PATCH", f"/channels/{r['id']}", {"name": r["new_name"]})
            print(f"  PATCH name {r['id']} HTTP {c2}")
            if c2 not in (200, 204):
                sys.exit(f"rename failed for {r['id']}")
            time.sleep(0.2)
        # 2) positions / parents. Discord allows only ONE parent_id change per bulk call, so parent moves
        #    go one at a time (with lock_permissions false), then all positions are set without parent_id.
        body = v.get("moves") or []
        try:
            import partners
            kept_moves = [m for m in body if partners.is_kept(m.get("id"), (by.get(m["id"]) or {}).get("name"))]
            if kept_moves:
                for m in kept_moves:
                    print(f"  SKIP move (🤝 PARTNERS is never deleted or moved) {m['id']}")
                body = [m for m in body if m not in kept_moves]
        except Exception:
            pass
        slim = [{"id": m["id"], "position": m["position"]} for m in body]
        for m in body:
            if m.get("old_parent_id"):
                item = {"id": m["id"], "position": m["position"], "parent_id": m["parent_id"], "lock_permissions": False}
                c3, r3 = api("PATCH", f"/guilds/{g}/channels", [item])
                print(f"  PATCH parent move {m['id']} HTTP {c3}")
                if c3 not in (200, 204):
                    sys.exit(f"parent move failed for {m['id']}: {str(r3)[:200]}")
        if slim:
            c3, r3 = api("PATCH", f"/guilds/{g}/channels", slim)
            print(f"  PATCH positions HTTP {c3}")
            if c3 not in (200, 204):
                sys.exit(f"position update failed for {g}: {str(r3)[:200]}")
        # 3) deletions (channels first, then category)
        for dlt in v.get("deletions") or []:
            if dlt["id"] not in by and dlt.get("type") != 4:
                print(f"  already gone {dlt['id']}")
                continue
            import case_guard
            if case_guard.is_protected(dlt["id"], dlt.get("name"), (by.get(dlt["id"]) or {}).get("parent_id")):
                print(f"  SKIP (📁 Case Files is never deleted) {dlt.get('name')} {dlt['id']}")
                continue
            try:
                import partners
                if partners.is_kept(dlt["id"], dlt.get("name")):
                    print(f"  SKIP (🤝 PARTNERS is never deleted or moved) {dlt.get('name')} {dlt['id']}")
                    continue
            except Exception:
                pass
            c4, _ = api("DELETE", f"/channels/{dlt['id']}")
            print(f"  DELETE {dlt.get('name')} {dlt['id']} HTTP {c4}")
            if c4 not in (200, 204, 404):
                sys.exit(f"delete failed for {dlt['id']}")
            time.sleep(0.35)
        # 4) drop deleted ids from maintenance.json so a later restore doesn't 404
        if v.get("deletions"):
            _strip_maintenance({d["id"] for d in v["deletions"]})
            if slim:
                c5, _ = api("PATCH", f"/guilds/{g}/channels", slim)
                print(f"  PATCH positions (settle after deletions) HTTP {c5}")
    for w in warnings:
        print("WARNING:", w)
    print("\nDRY RUN only — nothing changed." if dry else "\nApply finished.")


def _strip_maintenance(ids):
    """Remove deleted channel ids from maintenance.json originals (keyed by channel id). Atomic write."""
    path = "/data/discord/maintenance.json"
    try:
        st = json.load(open(path))
    except Exception as e:
        print("  maintenance.json not updated:", type(e).__name__)
        return
    orig = st.get("originals")
    gone = [i for i in list(orig or {}) if i in ids] if isinstance(orig, dict) else []
    for i in gone:
        orig.pop(i, None)
    if not gone:
        print("  maintenance.json had no Applications keys")
        return
    tmp = path + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    print(f"  stripped {len(gone)} deleted ids from maintenance.json originals")


if __name__ == "__main__":
    main()
