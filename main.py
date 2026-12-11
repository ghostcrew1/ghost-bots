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
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":
    try:
        import fh_runtime
        fh_runtime.main()
    except BaseException:
        import traceback; traceback.print_exc(); sys.stderr.flush(); raise
