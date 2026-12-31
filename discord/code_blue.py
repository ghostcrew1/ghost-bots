#!/usr/bin/env python3
"""CODE BLUE: Owner-only, quiet, temporary shutdown of the #🧪test-control passwords.

While code blue is on, every password typed in #🧪test-control is refused (the Owner's
fixed password, the random maintenance password and the Owner's "@person <password>"
command). Nothing is deleted, nobody's access/roles/lockouts change, and the random
password is not rotated. The only alerts are a DM to the Owner and a silent log entry.

  python3 code_blue.py           "code blue": turn on, or off again if it is already on
  python3 code_blue.py --off     turn off (does nothing if already off; code green calls this)
  python3 code_blue.py --status  print the state
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import fcntl, json, os, sys, time
D = "/data/discord"
sys.path.insert(0, D)
STATE = f"{D}/code_blue.json"
LOCK = "/data/tmp/code_blue.state.lock"
BLUE = 0x3498DB


def load():
    try: return json.load(open(STATE))
    except Exception: return {"active": False}


def active():
    return bool(load().get("active"))


def save(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=2)
    os.replace(tmp, STATE)


def _dm(text):
    try:
        import ghost_alerts  # Owner notification DMs come from Ghost Alerts (Dec 14, 2026)
        return bool(ghost_alerts.notify_mark(text))
    except Exception as e:
        print("code_blue: DM failed", type(e).__name__, file=sys.stderr)
        return False


def _log(text):
    try:
        import admin_log; admin_log.activity(text, BLUE)
    except Exception: pass


def _panel():
    try:
        import maintenance as M
        M.update_panel(M.load_state())
    except Exception as e:
        print("code_blue: panel refresh failed", type(e).__name__, file=sys.stderr)


def turn_on():
    with open(LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = load()
        if time.time() - max(st.get("since") or 0, st.get("ended") or 0) < 8:
            return "code blue: just changed, ignoring duplicate tap"
        if st.get("active"):
            toggle_off = True
        else:
            toggle_off = False
        if toggle_off:
            pass
        else:
            st.update({"active": True, "since": time.time()})
            save(st)
    if toggle_off:
        return turn_off()  # tapping/typing code blue again turns it back off
    if True:
        pass
    _dm("🔵 Code blue on — test panel passwords are off")
    _log("🔵 **CODE BLUE turned ON** by the Owner — every password in #🧪test-control (including the Owner's) is refused until code green. Nothing was deleted and nobody's access changed.")
    _panel()
    return "code blue ON"


def turn_off():
    with open(LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = load()
        if not st.get("active"):
            return None
        st.update({"active": False, "ended": time.time()})
        save(st)
    _dm("🔵 Code blue off — passwords work again")
    _log("🔵 **CODE BLUE turned OFF** by the Owner — test panel passwords work again.")
    _panel()
    return "code blue OFF"


def main():
    if "--status" in sys.argv:
        print(json.dumps(load())); return
    if "--off" in sys.argv:
        print(turn_off() or "code blue: already off, nothing to do"); return
    print(turn_on())


if __name__ == "__main__":
    main()
