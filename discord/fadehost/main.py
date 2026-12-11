"""FadeHost entry point (start command: python main.py). Runs Grok (gateway.py), Grok Enforcer (mod_gateway.py),
Apply grok (apply_gateway.py) and the periodic panel jobs in ONE process tree, within the free 256 MB.
Code ships in ./discord (read-only app dir); live state + code copy live on the persistent /data volume.
Never prints environment values."""
import os, sys, time
for _s in (sys.stdout, sys.stderr):          # unbuffered console: every line shows up immediately
    try: _s.reconfigure(line_buffering=True)
    except Exception: pass
print(time.strftime("%H:%M:%S"), "[fh] main.py starting, python", sys.version.split()[0], "cwd", os.getcwd(),
      "STATE_GH_TOKEN", "set" if os.environ.get("STATE_GH_TOKEN") else "MISSING", flush=True)
_APP = os.path.dirname(os.path.abspath(__file__))
_DATA = os.environ.get("FH_DATA", "/data")
def _hot():
    """Boot a hot code update (written by fh_runtime.apply_code) if it belongs to this deploy; discard it after 3 failed boots."""
    import json, hashlib
    if os.environ.get("FH_HOT_ACTIVE"):
        return
    try: base = hashlib.sha256(open(f"{_APP}/discord/fh_build.json", "rb").read()).hexdigest()[:16]
    except Exception: base = "none"
    os.environ.setdefault("FH_BASE", base); os.environ.setdefault("FH_CODE_SHA", "deploy")
    hp = f"{_DATA}/code/current.json"
    try: h = json.load(open(hp))
    except Exception: return
    if not h.get("sha") or h.get("base") != os.environ["FH_BASE"] or not os.path.isfile(f"{h.get('dir')}/main.py"):
        return
    if not h.get("ok") and h.get("tries", 0) >= 3:
        print("[fh] hot code", h["sha"][:8], "failed 3 boots: discarded", flush=True)
        h.setdefault("bad", []).append(h["sha"]); h["sha"] = None
        json.dump(h, open(hp, "w")); return
    h["tries"] = h.get("tries", 0) + 1; json.dump(h, open(hp, "w"))
    os.environ["FH_HOT_ACTIVE"] = "1"; os.environ["FH_CODE_SHA"] = h["sha"]
    print("[fh] booting hot code", h["sha"][:8], flush=True)
    os.execv(sys.executable, [sys.executable, "-u", f"{h['dir']}/main.py"])
if __name__ == "__main__":
    _hot()
sys.path.insert(0, _APP)
if __name__ == "__main__":
    try:
        import fh_runtime
        fh_runtime.main()
    except BaseException:
        import traceback; traceback.print_exc(); sys.stderr.flush(); raise
