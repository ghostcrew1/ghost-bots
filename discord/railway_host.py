"""Box-side view of the bots hosted on Railway (service grok-bots), for health_check.py.

Active while /data/discord/railway_hosting.json exists (and we are not on Railway itself).
- pgrep(pattern): for gateway / mod_gateway / apply_gateway patterns returns ["rw-<name>"] when the
  Railway heartbeat says that bot is running, [] when not, None for any other pattern (use the real pgrep).
- proc_start("rw-<name>"): start time of that bot, or 1.0 (= stale) when box code differs from the
  code running on Railway, so the health check's "stale -> restart" path becomes "-> deploy".
- restart(): deploys the current box code (railway_deploy.sh) and waits for the bots to come back.
Never touches tokens."""
import hashlib, json, os, subprocess, time
D = "/data/discord"
FLAG = f"{D}/railway_hosting.json"
STATUS = "/data/tmp/railway_status.json"
NAMES = {"mod_gateway": "mod_gateway", "apply_gateway": "apply_gateway", "gateway": "gateway"}

def active():
    return os.path.exists(FLAG) and not os.environ.get("RAILWAY_ENVIRONMENT_NAME")

def _bot_for(pattern):
    p = pattern.replace("[.]", ".").replace("\\", "")
    for key in ("mod_gateway", "apply_gateway"):
        if key + ".py" in p:
            return key
    if "gateway.py" in p:
        return "gateway"
    return None

def status(max_age=150):
    try:
        st = json.load(open(STATUS))
    except Exception:
        st = {}
    if time.time() - float(st.get("fetched_at") or 0) > max_age:
        try:
            subprocess.run(["python3", f"{D}/railway_sync.py", "status"], cwd=D, capture_output=True, timeout=60)
            st = json.load(open(STATUS))
        except Exception:
            pass
    return st

def _code_matches():
    try:
        build = json.load(open(f"{D}/railway/last_build.json"))
    except Exception:
        return False
    st = status()
    if st.get("build_id") and st.get("build_id") != build.get("build_id"):
        return False
    for f, h in (build.get("hashes") or {}).items():
        p = f"{D}/{f}"
        if os.path.exists(p) and hashlib.sha256(open(p, "rb").read()).hexdigest() != h:
            return False
    for f in os.listdir(D):  # new top-level .py on the box that Railway doesn't have
        if f.endswith(".py") and f not in (build.get("hashes") or {}) and not f.startswith(("music_bot", "music_guard")):
            return False
    return True

def pgrep(pattern):
    bot = _bot_for(pattern)
    if bot is None:
        return None
    st = status()
    if time.time() - float(st.get("ts") or 0) > 300:   # heartbeat too old
        return []
    info = (st.get("bots") or {}).get(bot) or {}
    return [f"rw-{bot}"] if info.get("running") else []

def proc_start(pid):
    bot = str(pid)[3:]
    st = status()
    started = ((st.get("bots") or {}).get(bot) or {}).get("started")
    if not _code_matches():
        return 1.0
    newest = max((os.path.getmtime(f"{D}/{f}") for f in os.listdir(D) if f.endswith(".py")), default=0)
    return max(float(started or 0), newest + 5)

def restart(wait=240):
    """Deploy box code to Railway and wait for all three bots to report running on the new build."""
    p = subprocess.run(["bash", f"{D}/railway_deploy.sh", "health check auto-fix"], cwd=D, capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        return False
    try:
        bid = json.load(open(f"{D}/railway/last_build.json")).get("build_id")
    except Exception:
        bid = None
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(10)
        st = status(max_age=0)
        bots = st.get("bots") or {}
        if st.get("build_id") == bid and all((bots.get(b) or {}).get("running") for b in ("gateway", "mod_gateway", "apply_gateway")):
            return True
    return False

def log_ready(bot):
    """True if the Railway copy of <bot>.log (fetched by railway_sync.py) has a ready line."""
    try:
        lines = open(f"/data/tmp/{bot}.log", errors="replace").read().splitlines()
    except FileNotFoundError:
        return False
    return any(("gateway ready" in l) if bot == "gateway" else ("ready" in l and "error" not in l.lower()) for l in lines)
