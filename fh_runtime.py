"""Supervisor + state-sync agent for the Ghost bots on FadeHost (free plan: 256 MB, 0.25 vCPU, /data volume, no inbound).

Layout on /data (override with FH_DATA for local tests):
  /data/discord   live tree (code copied from the app dir on every start; top-level *.json = live state, seeded never overwritten)
  /data/tmp       logs, lock files (replaces /tmp), TMPDIR
  /data/bin       shims for flock / timeout / python3 (the bot code shells out to them)
State sync: private GitHub repo STATE_REPO over HTTPS (gh_state.py), token env STATE_GH_TOKEN (fine-grained, that repo only).
The runtime BLOCKS at boot until it has pulled the repo, and never starts bots unless panels_removed.json is present
(removed=true) and ctl/paused is absent in the repo (the box deletes it on `resume`): never two copies, never panel recreation."""
import fcntl, hashlib, json, os, shutil, signal, subprocess, sys, threading, time

DATA = os.environ.get("FH_DATA", "/data")
D = f"{DATA}/discord"; TMP = f"{DATA}/tmp"; BIN = f"{DATA}/bin"
APP = os.path.dirname(os.path.abspath(__file__)); SRC = f"{APP}/discord"
PAUSE = f"{D}/fh_bots_paused"
BOTS = [b for b in os.environ.get("FH_BOT_SCRIPTS", "gateway.py,mod_gateway.py,apply_gateway.py").split(",") if b]
JOB_EVERY = float(os.environ.get("FH_LOOP_SECONDS", "5"))
FLAGS = ("server_muted",)
procs = {}; started = {}; backoff = {}; next_try = {}
stop = threading.Event()

def log(*a):
    print(time.strftime("%H:%M:%S"), "[fh]", *a, flush=True)

def synced(n):  # same rule as the Railway state server
    if not n or "/" in n or n.startswith(".") or n.startswith(("railway_", "fh_")):
        return False
    return n in FLAGS or (n.endswith(".json") and ".bak" not in n and ".tmp" not in n)

def sha(p):
    try:
        return hashlib.sha256(open(p, "rb").read()).hexdigest()
    except (FileNotFoundError, IsADirectoryError):
        return None

def atomic_write(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp-fh"
    with open(tmp, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    os.replace(tmp, p)

# ---------------------------------------------------------------- setup
def make_shims():
    os.makedirs(BIN, exist_ok=True)
    py = sys.executable
    head = f"#!{py}\n" if len(py) < 110 else "#!/usr/bin/env python3\n"
    shims = {
"python3": "import os,sys\nos.execv(%r,[%r]+sys.argv[1:])\n" % (py, py),
"flock": '''import fcntl,os,sys
a=sys.argv[1:]; nb=False
if a and a[0]=="-n": nb=True; a=a[1:]
f=open(a[0],"w")
try: fcntl.flock(f, fcntl.LOCK_EX|(fcntl.LOCK_NB if nb else 0))
except BlockingIOError: sys.exit(1)
os.set_inheritable(f.fileno(), True)
os.execvp(a[1], a[1:])
''',
"timeout": '''import os,signal,subprocess,sys
a=sys.argv[1:]
secs=float(a[0].rstrip("s")); p=subprocess.Popen(a[1:], start_new_session=True)
try: sys.exit(p.wait(timeout=secs))
except subprocess.TimeoutExpired:
    try: os.killpg(p.pid, signal.SIGTERM)
    except Exception: pass
    try: p.wait(5)
    except Exception:
        try: os.killpg(p.pid, signal.SIGKILL)
        except Exception: pass
    sys.exit(124)
''',
    }
    shims["python"] = shims["python3"]
    for n, body in shims.items():
        p = f"{BIN}/{n}"
        with open(p, "w") as f:
            f.write(head + body)
        os.chmod(p, 0o755)
    os.environ["PATH"] = BIN + ":" + os.environ.get("PATH", "/usr/bin:/bin")

def seed():
    os.makedirs(D, exist_ok=True); os.makedirs(TMP, exist_ok=True)
    n_code = 0
    for root, dirs, files in os.walk(SRC):
        rel_root = os.path.relpath(root, SRC)
        os.makedirs(os.path.normpath(os.path.join(D, rel_root)), exist_ok=True)
        for f in files:
            rel = os.path.normpath(os.path.join(rel_root, f))
            dst = os.path.join(D, rel)
            if "/" not in rel and synced(rel) and os.path.exists(dst):
                continue                       # live state is never overwritten by the zip
            shutil.copyfile(os.path.join(root, f), dst); n_code += 1
    open(f"{D}/.fh_seeded", "a").close()
    for d in (D,):
        shutil.rmtree(f"{d}/__pycache__", ignore_errors=True)
    log(f"code synced: {n_code} files, build {build_id()}")

def build_id():
    try:
        return json.load(open(f"{D}/fh_build.json")).get("build_id")
    except Exception:
        return None

def fix_tz():
    if os.environ.get("TZ") in (None, "", "America/New_York") and not os.path.exists("/usr/share/zoneinfo/America/New_York"):
        os.environ["TZ"] = "EST5EDT,M3.2.0,M11.1.0"   # same clock, no zoneinfo files needed
    elif not os.environ.get("TZ"):
        os.environ["TZ"] = "America/New_York"
    try: time.tzset()
    except Exception: pass

# ---------------------------------------------------------------- bots
def name_of(script):
    return script[:-3]

def pump(p, name):
    path = f"{TMP}/{name}.log"
    with open(path, "ab", buffering=0) as lf:
        for line in iter(p.stdout.readline, b""):
            lf.write(line)
            try: sys.stdout.buffer.write(f"[{name}] ".encode() + line); sys.stdout.buffer.flush()
            except Exception: pass

def running(script):
    p = procs.get(script)
    return p is not None and p.poll() is None

def start(script):
    if time.time() < next_try.get(script, 0):
        return
    env = os.environ.copy(); env["TMPDIR"] = TMP; env["PYTHONUNBUFFERED"] = "1"
    p = subprocess.Popen([sys.executable, "-u", script], cwd=D, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    procs[script] = p; started[script] = time.time()
    threading.Thread(target=pump, args=(p, name_of(script)), daemon=True).start()
    log("started", script, "pid", p.pid)

def check_exit(script):
    p = procs.get(script)
    if p is not None and p.poll() is not None:
        up = time.time() - started.get(script, 0)
        backoff[script] = 5 if up > 120 else min(backoff.get(script, 5) * 2, 120)   # crash loop -> back off
        next_try[script] = time.time() + backoff[script]
        log(script, "exited code", p.returncode, f"after {up:.0f}s; retry in {backoff[script]}s")
        procs.pop(script, None)

def stop_bots(sig=signal.SIGTERM):
    for s, p in list(procs.items()):
        if p.poll() is None:
            try: os.killpg(p.pid, sig)
            except Exception: pass

def run_job(script, secs):
    lock = open(f"{TMP}/lock-{script}", "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: return
    try:
        env = os.environ.copy(); env["TMPDIR"] = TMP
        with open(f"{TMP}/panel_watch.log", "ab") as lf:
            try: subprocess.run([sys.executable, script], cwd=D, env=env, stdout=lf, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=secs)
            except subprocess.TimeoutExpired:
                lf.write(f"{script}: timeout {secs}s\n".encode())
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN); lock.close()

stamps = {}
def due(key, every):
    if time.time() - stamps.get(key, 0) >= every:
        stamps[key] = time.time(); return True
    return False

def rotate_logs():
    try:
        for f in os.listdir(TMP):
            p = f"{TMP}/{f}"
            if f.endswith(".log") and os.path.getsize(p) > 5_000_000:
                lines = open(p, "rb").read().splitlines(True)[-3000:]
                open(p, "wb").write(b"".join(lines))
    except Exception:
        pass

# ---------------------------------------------------------------- state sync (private GitHub repo, HTTPS only)
import gh_state
STATE_REPO = os.environ.get("STATE_REPO", "ghostcrew1/ghost-bots-state")
SYNC_EVERY = float(os.environ.get("FH_SYNC_SECONDS", "60"))
REQUIRED = ("panels_removed.json",)        # never start bots without these live "don't recreate" flags
S = None; gate_ok = False; remote_paused = True; restart_sha = None; last_status = {"sig": None, "t": 0}

def mem_mb():
    for p in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try: return round(int(open(p).read()) / 1048576, 1)
        except Exception: pass
    return None

def ready_flag(name):
    try:
        data = open(f"{TMP}/{name}.log", "rb").read()[-200000:].decode("utf-8", "replace").splitlines()
    except FileNotFoundError:
        return False
    return any(("gateway ready" in l) if name == "gateway" else ("ready" in l and "error" not in l.lower()) for l in data)

def status_dict():
    bots = {}
    for s in BOTS:
        n = name_of(s); alive = running(s)
        bots[n] = {"running": alive}
        if alive:
            bots[n]["pid"] = procs[s].pid; bots[n]["started"] = started.get(s); bots[n]["ready"] = ready_flag(n)
    return {"ts": time.time(), "build_id": build_id(), "paused": os.path.exists(PAUSE), "gate_ok": gate_ok, "bots": bots,
            "mem_mb": mem_mb(), "host": "fadehost"}

def check_gate():
    try:
        return all(bool(json.load(open(f"{D}/{n}")).get("removed")) for n in REQUIRED)
    except Exception:
        return False

def do_sync():
    """One pull+push cycle; applies ctl/paused and ctl/restart from the repo. Raises on network/auth errors."""
    global gate_ok, remote_paused, restart_sha
    res = S.sync()
    rt = S.rt
    gate_ok = check_gate()
    remote_paused = "ctl/paused" in rt
    want_pause = remote_paused or not gate_ok
    if want_pause and not os.path.exists(PAUSE): open(PAUSE, "a").close(); log("paused" + (" (ctl/paused)" if remote_paused else " (required flags missing!)"))
    if not want_pause and os.path.exists(PAUSE): os.remove(PAUSE); log("resumed (ctl/paused removed)")
    r = rt.get("ctl/restart")
    if r and r != restart_sha:
        if restart_sha is not None: log("restart requested by box"); stop_bots()
        restart_sha = r
    if res["pulled"] or res["pushed"] or res["conflicts"]:
        log(f"sync: pulled {len(res['pulled'])} pushed {len(res['pushed'])} conflicts {len(res['conflicts'])}")
    return res

def push_status(force=False):
    st = status_dict()
    sig = json.dumps({"p": st["paused"], "b": {k: (v.get("running"), v.get("ready")) for k, v in st["bots"].items()}, "id": st["build_id"], "g": gate_ok})
    if force or sig != last_status["sig"] or time.time() - last_status["t"] > gh_state.STATUS_EVERY:
        S.put_files({"status.json": json.dumps(st).encode()}, "host: status")
        last_status.update(sig=sig, t=time.time())

def boot_pull():
    """Block until the state repo has been pulled (never start on empty state). Retries forever with backoff."""
    global S
    tok = os.environ.get("STATE_GH_TOKEN")
    if not tok:
        log("STATE_GH_TOKEN is not set: staying paused and retrying every 60 s"); 
    delay = 5
    while not stop.is_set():
        try:
            if not tok: raise RuntimeError("no STATE_GH_TOKEN")
            S = gh_state.Sync("host", D, f"{D}/fh_sync_base.json", gh_state.GH(STATE_REPO, tok), log=log)
            res = do_sync()
            log(f"boot pull ok: {len(res['pulled'])} files pulled; gate_ok={gate_ok} paused={os.path.exists(PAUSE)}")
            return True
        except Exception as e:
            log("boot pull failed:", type(e).__name__, str(e)[:160], f"- retry in {delay}s")
            stop.wait(delay); delay = min(delay * 2, 60)
            tok = os.environ.get("STATE_GH_TOKEN")
    return False

# ---------------------------------------------------------------- main loop
def shutdown(*_):
    stop.set(); stop_bots()

def main():
    fix_tz(); os.makedirs(TMP, exist_ok=True)
    make_shims(); seed()
    signal.signal(signal.SIGTERM, shutdown); signal.signal(signal.SIGINT, shutdown)
    open(PAUSE, "a").close()                 # nothing runs until the first pull has succeeded
    if not boot_pull():
        return
    while not stop.is_set():
        try:
            if due("sync", SYNC_EVERY):
                try: do_sync()
                except Exception as e: log("sync error:", type(e).__name__, str(e)[:160])
            for s in BOTS: check_exit(s)
            if os.path.exists(PAUSE):
                if any(running(s) for s in BOTS): stop_bots()
            else:
                for s in BOTS:
                    if not running(s): start(s)
                if not os.environ.get("FH_NO_JOBS") and os.path.isfile(f"{D}/music_perms.py") and due("music_perms", 60): run_job("music_perms.py", 30)
                for s in (() if os.environ.get("FH_NO_JOBS") else ("code_red.py", "maintenance.py", "vc_freeze.py", "test_access.py")):
                    if os.path.isfile(f"{D}/{s}"): run_job(s, 120)
                if not os.environ.get("FH_NO_JOBS") and os.path.isfile(f"{D}/msg_leaderboard.py"): run_job("msg_leaderboard.py", 100)
                if not os.environ.get("FH_NO_JOBS") and os.path.isfile(f"{D}/update_dm_cleanup.py") and due("update_dm_cleanup", 300): run_job("update_dm_cleanup.py", 60)
            if due("status", 30):
                try: push_status()
                except Exception as e: log("status error:", type(e).__name__, str(e)[:120])
            if due("rotate", 300): rotate_logs()
            m = mem_mb()
            if m and m > 225 and due("memwarn", 300): log(f"WARNING memory {m} MB of 256")
        except Exception as e:
            log("loop error", type(e).__name__, str(e)[:200])
        stop.wait(JOB_EVERY)
    stop_bots(); time.sleep(2); stop_bots(signal.SIGKILL)

if __name__ == "__main__":
    main()
