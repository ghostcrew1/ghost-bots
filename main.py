"""FadeHost entry point (start command: python main.py). Runs Grok (gateway.py), Grok Enforcer (mod_gateway.py),
Apply grok (apply_gateway.py) and the periodic panel jobs in ONE process tree, within the free 256 MB.
Code ships in ./discord (read-only app dir); live state + code copy live on the persistent /data volume.
Never prints environment values."""
import os, runpy, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fh_runtime
if __name__ == "__main__":
    fh_runtime.main()
