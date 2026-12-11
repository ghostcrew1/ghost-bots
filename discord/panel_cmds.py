"""Server Control Panel actions as Owner-only guild slash commands (replaces the #server-control panel buttons).

Every command is hidden from everyone but Administrators and the server Owner in The Ghost Community
(default_member_permissions "0") AND re-checked here: Mark, anyone with the 👑 Owner role in the
server where they ran the command, or test.ghost.community when the command was run in
Ghost HQ (the test-account fixed unlock does NOT count). Mark and 👑 Owner role holders need no
password; everyone else gets a pop-up. Replies are ephemeral.
The work runs in the same scripts the panel buttons used, so behaviour is identical.
"""
import json, subprocess, threading, time
import dapi
from dapi import OWNER

D = "/data/discord"
ADMIN = "0"


def _cmd(name, desc):
    import pwguard
    return pwguard.add_password({"name": name, "type": 1, "description": desc, "default_member_permissions": ADMIN, "dm_permission": False})


COMMANDS = [  # ABC order
    _cmd("code-blue", "Owner only: Code Blue - turn off every #test-control password (run again to turn off)"),
    _cmd("code-green", "Owner only: Code Green - end Code Red/Blue and unfreeze maintenance if on"),
    _cmd("code-red", "Owner only: Code Red - emergency kick; sends you a confirmation DM first"),
    _cmd("code-red-off", "Owner only: turn Code Red off (same as Code Green)"),
    _cmd("maintenance-off", "Owner only: unfreeze the server (end maintenance)"),
    _cmd("maintenance-on", "Owner only: freeze the whole server for maintenance"),
    _cmd("test-access-off", "Owner only: lock the test account's Full Access panel again"),
    _cmd("test-access-on", "Owner only: let the test account use its Full Access panel"),
    _cmd("vc-freeze", "Owner only: freeze all voice channels"),
    _cmd("vc-unfreeze", "Owner only: unfreeze all voice channels"),
]
NAMES = {c["name"] for c in COMMANDS}

# name -> (argv, done text). Same commands the panel buttons / gateway ran.
RUN = {
    "code-blue": (["flock", "/data/tmp/lock-code_blue.py", "timeout", "120", "python3", "code_blue.py"], "🔵 Code Blue toggled."),
    "code-green": (["flock", "/data/tmp/lock-code_red.py", "timeout", "600", "python3", "code_red.py", "--green"], "🟢 Code Green done."),
    "code-red-off": (["flock", "/data/tmp/lock-code_red.py", "timeout", "600", "python3", "code_red.py", "--green"], "❌ Code Red turned off."),
    "code-red": (["flock", "/data/tmp/lock-code_red.py", "timeout", "600", "python3", "code_red.py", "--request"],
                 "🚨 Confirmation DM sent. Nobody is kicked unless you tap **✅ Confirm Code Red** in that DM (expires in 5 minutes)."),
    "maintenance-on": (["flock", "/data/tmp/lock-maintenance.py", "timeout", "200", "python3", "maintenance.py", "--freeze"], "🔒 Maintenance ON."),
    "maintenance-off": (["flock", "/data/tmp/lock-maintenance.py", "timeout", "200", "python3", "maintenance.py", "--unfreeze"], "🔓 Maintenance OFF."),
    "vc-freeze": (["flock", "/data/tmp/lock-vc_freeze.py", "timeout", "120", "python3", "vc_freeze.py", "--freeze"], "🧊 Voice freeze."),
    "vc-unfreeze": (["flock", "/data/tmp/lock-vc_freeze.py", "timeout", "120", "python3", "vc_freeze.py", "--unfreeze"], "🔥 Voice unfreeze."),
}


def _test_access(on):
    """Same as the Owner's ✅ / ❌ on the 'Test Account Panel Access' panel."""
    import test_access as T
    ta = json.load(open(f"{D}/test_access.json"))
    if ta.get("disabled"):
        return "⚠️ The test-account panel is switched off."
    test = getattr(T, "TEST", None) or ta.get("test_user")
    if on:
        ta["unlocked"] = True
        ta["unlock_how"] = "owner"
        json.dump(ta, open(f"{D}/test_access.json", "w"), indent=2)
        with open(f"{D}/ta_pending.jsonl", "a") as f:
            f.write(json.dumps({"type": "owner_unlock"}) + "\n")
        try: T.show_panels(ta)
        except Exception as e: print("panel update failed", type(e).__name__, flush=True)
        return "✅ Test account Full Access panel unlocked."
    import dapi as d
    role = ta.get("role"); view = ta.get("view_role") or "1572705372140212324"
    for who in set((ta.get("granted") or []) + (ta.get("pw_users") or []) + (ta.get("view_users") or []) + ([test] if test else [])):
        if str(who) == OWNER: continue
        for r in (role, view):
            if r:
                try: d.req("DELETE", f"/guilds/{d.G}/members/{who}/roles/{r}")
                except Exception: pass
    ta.update({"unlocked": False, "unlock_how": None, "granted": [], "pw_users": [], "view_users": []})
    json.dump(ta, open(f"{D}/test_access.json", "w"), indent=2)
    try: T.show_panels(ta)
    except Exception as e: print("panel update failed", type(e).__name__, flush=True)
    return "❌ Test account locked again (back to a regular member)."


def handle(inter, reply, uid, name):
    """Returns after replying. Defers first (3 s window), then edits the reply with the result."""
    eph = lambda t: {"content": t, "flags": 64, "allowed_mentions": {"parse": []}}
    import pwguard
    import ghost_hq
    if not ghost_hq.is_hq_owner(uid, inter):
        print(time.strftime("%H:%M:%S"), "panel cmd refused: not owner", name, flush=True)
        return reply(inter, eph("Only the server Owner can use this command."))
    if not pwguard.guard(inter, reply, name):  # replies with the refusal itself
        return
    reply(inter, {"flags": 64}, typ=5)

    def go():
        try:
            if name in ("test-access-on", "test-access-off"):
                txt = _test_access(name.endswith("on"))
            else:
                argv, done = RUN[name]
                if name == "code-red":
                    argv = list(argv) + ["--request-for", str(uid)]
                r = subprocess.run(argv, cwd=D, capture_output=True, text=True, timeout=620)
                out = [l for l in (r.stdout or "").strip().splitlines() if l.strip()]
                with open("/data/tmp/gateway_runs.log", "a") as f:
                    f.write(f"[/{name}] exit={r.returncode}\n" + (r.stdout or "")[-500:] + (r.stderr or "")[-500:])
                if r.returncode != 0:
                    txt = f"⚠️ /{name} failed (exit {r.returncode}). Check #system logs."
                else:
                    detail = out[0] if out else ""
                    txt = f"{done}\n`{detail[:300]}`" if detail else done
        except Exception as e:
            txt = f"⚠️ /{name} failed: {type(e).__name__}"
        try: dapi.edit_original(inter, {"content": txt, "allowed_mentions": {"parse": []}})
        except Exception as e: print("interaction edit failed", type(e).__name__, flush=True)
    threading.Thread(target=go, daemon=True).start()
