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
PANEL_JOBS_EVERY = float(os.environ.get("FH_PANEL_JOBS_SECONDS", "30"))
FLAGS = ("server_muted",)
procs = {}; started = {}; backoff = {}; next_try = {}
EXTRA = [x for x in os.environ.get("FH_EXTRA_SCRIPTS", "fh_scheduler.py,guild_guard_system.py").split(",") if x]   # Railway scheduler + Update Grok
DJ = "dj/dj_launch.py"                     # DJ grok (music): 4th process, started only when ctl/music_on is in the state repo
DJ_KILL_MB = float(os.environ.get("FH_DJ_KILL_MB", "230"))    # watchdog: kill ONLY DJ grok above this (256 MB limit)
DJ_START_MB = float(os.environ.get("FH_DJ_START_MB", "185"))  # don't (re)start DJ grok above this
music_on = False; dj_hold_until = 0.0
CODE_REPO = os.environ.get("FH_CODE_REPO", "ghostcrew1/ghost-bots")   # PUBLIC code repo (hot code updates, no redeploy)
HOT = f"{DATA}/code/current.json"
stop = threading.Event()

def console(b):
    """Console output must never block the supervisor: if FadeHost's console reader stalls, lines are dropped (they are in the log files)."""
    try:
        os.set_blocking(1, False); os.write(1, b)
    except Exception:
        pass

def log(*a):
    line = (time.strftime("%H:%M:%S") + " [fh] " + " ".join(str(x) for x in a) + "\n").encode("utf-8", "replace")
    try:
        with open(f"{TMP}/fh.log", "ab") as f: f.write(line)
    except Exception: pass
    console(line)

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
    return "dj" if script == DJ else script[:-3]

def pump(p, name):
    path = f"{TMP}/{name}.log"
    with open(path, "ab", buffering=0) as lf:
        for line in iter(p.stdout.readline, b""):
            lf.write(line)
            console(f"[{name}] ".encode() + line)

def running(script):
    p = procs.get(script)
    return p is not None and p.poll() is None

def _oom_first():
    try: open("/proc/self/oom_score_adj", "w").write("1000")
    except Exception: pass

def start(script):
    if time.time() < next_try.get(script, 0):
        return
    env = os.environ.copy(); env["TMPDIR"] = TMP; env["PYTHONUNBUFFERED"] = "1"
    if script == DJ:
        env["MALLOC_ARENA_MAX"] = "2"; env["MUSIC_CACHE_DIR"] = f"{DATA}/music_cache"
    pre = _oom_first if script == DJ else None          # DJ grok (and its yt-dlp/ffmpeg children) die first on OOM
    p = subprocess.Popen([sys.executable, "-u", script], cwd=D, env=env, stdin=subprocess.DEVNULL, preexec_fn=pre,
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

def stop_bots(sig=signal.SIGTERM, only=None):
    for s, p in list(procs.items()):
        if only and s != only: continue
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

def mem_ws():
    """Working set (what the OOM killer counts): memory.current minus reclaimable inactive file cache."""
    cur = mem_mb()
    try:
        st = dict(l.split() for l in open("/sys/fs/cgroup/memory.stat"))
        return round(cur - int(st.get("inactive_file", 0)) / 1048576, 1) if cur else cur
    except Exception:
        return cur

def rss_mb(pid):
    try:
        for l in open(f"/proc/{pid}/status"):
            if l.startswith("VmRSS:"): return round(int(l.split()[1]) / 1024, 1)
    except Exception: pass
    return None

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
    if name == "dj":
        return any("READY" in l for l in data)
    return any(("gateway ready" in l) if name == "gateway" else ("ready" in l and "error" not in l.lower()) for l in data)

def status_dict():
    bots = {}
    for s in BOTS + [DJ]:
        n = name_of(s); alive = running(s)
        bots[n] = {"running": alive}
        if alive:
            bots[n]["pid"] = procs[s].pid; bots[n]["started"] = started.get(s); bots[n]["ready"] = ready_flag(n)
            bots[n]["rss_mb"] = rss_mb(procs[s].pid)
    return {"ts": time.time(), "build_id": build_id(), "paused": os.path.exists(PAUSE), "gate_ok": gate_ok, "bots": bots,
            "mem_mb": mem_mb(), "mem_ws_mb": mem_ws(), "music_on": music_on, "dj_hold_until": dj_hold_until,
            "code_sha": os.environ.get("FH_CODE_SHA"), "jobs_beat": job_beat[0], "host": "fadehost"}

def check_gate():
    try:
        return all(bool(json.load(open(f"{D}/{n}")).get("removed")) for n in REQUIRED)
    except Exception:
        return False

def do_sync():
    """One pull+push cycle; applies ctl/paused and ctl/restart from the repo. Raises on network/auth errors."""
    global gate_ok, remote_paused, restart_sha, music_on
    res = S.sync()
    rt = S.rt
    music_on = "ctl/music_on" in rt
    if music_on:                          # DJ grok is excluded on FadeHost (free tier rejects the compiled libopus; DJ stays on Railway)
        log("DJ grok is excluded on FadeHost: ignoring ctl/music_on")
    music_on = False
    c = rt.get("ctl/code")
    if c:
        try: want = S.gh.blob(c); want = (want.decode() if isinstance(want, bytes) else want).strip()
        except Exception: want = None
        if want and want != os.environ.get("FH_CODE_SHA") and want not in hot_bad(): apply_code(want)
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
    sig = json.dumps({"p": st["paused"], "b": {k: (v.get("running"), v.get("ready")) for k, v in st["bots"].items()}, "id": st["build_id"], "g": gate_ok, "m": music_on, "h": dj_hold_until})
    if force or sig != last_status["sig"] or time.time() - last_status["t"] > gh_state.STATUS_EVERY:
        S.put_files({"status.json": json.dumps(st).encode()}, "host: status")
        last_status.update(sig=sig, t=time.time())

def hot_read():
    try: return json.load(open(HOT))
    except Exception: return {}

def hot_bad():
    return hot_read().get("bad", [])

def apply_code(sha):
    """Hot code update from the PUBLIC code repo (no FadeHost redeploy): download, verify, then re-exec main.py from it.
    requirements.txt changes still need a redeploy. A hot build that fails to boot 3x is discarded by main.py."""
    import io, tarfile, urllib.request, py_compile
    if not all(ch in "0123456789abcdef" for ch in sha) or len(sha) < 7:
        log("ctl/code: bad sha", sha[:12]); return
    dst = f"{DATA}/code/{sha}"
    try:
        if not os.path.isfile(f"{dst}/main.py"):
            req = urllib.request.Request(f"https://codeload.github.com/{CODE_REPO}/tar.gz/{sha}", headers={"User-Agent": "fh-runtime"})
            raw = urllib.request.urlopen(req, timeout=120).read()
            tmp = dst + ".part"; shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
            with tarfile.open(fileobj=io.BytesIO(raw)) as t:
                for m in t.getmembers():
                    parts = m.name.split("/", 1)
                    if len(parts) < 2 or not parts[1] or ".." in parts[1].split("/") or not (m.isfile() or m.isdir()): continue
                    m.name = parts[1]; t.extract(m, tmp)
            for f in ("main.py", "fh_runtime.py", "gh_state.py"):
                py_compile.compile(f"{tmp}/{f}", doraise=True)
            shutil.rmtree(dst, ignore_errors=True); os.replace(tmp, dst)
        h = hot_read(); h.update(sha=sha, dir=dst, base=os.environ.get("FH_BASE"), tries=0, ok=False)
        atomic_write(HOT, json.dumps(h))
        log("hot code", sha[:8], "ready: restarting runtime")
        stop_bots(); time.sleep(3); stop_bots(signal.SIGKILL)
        os.environ.pop("FH_HOT_ACTIVE", None)
        os.execv(sys.executable, [sys.executable, "-u", f"{dst}/main.py"])
    except Exception as e:
        log("hot code failed:", type(e).__name__, str(e)[:160])
        h = hot_read(); h.setdefault("bad", []).append(sha); atomic_write(HOT, json.dumps(h))

def hot_ok():
    h = hot_read()
    if h.get("sha") and h.get("sha") == os.environ.get("FH_CODE_SHA") and not h.get("ok"):
        h["ok"] = True; atomic_write(HOT, json.dumps(h))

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
            log(f"boot pull ok: {len(res['pulled'])} files pulled; gate_ok={gate_ok} paused={os.path.exists(PAUSE)} music_on={music_on} code={os.environ.get('FH_CODE_SHA')}")
            hot_ok()
            return True
        except Exception as e:
            log("boot pull failed:", type(e).__name__, str(e)[:160], f"- retry in {delay}s")
            stop.wait(delay); delay = min(delay * 2, 60)
            tok = os.environ.get("STATE_GH_TOKEN")
    return False

# ---------------------------------------------------------------- main loop
def jobs_loop():
    """Periodic panel jobs, one at a time, in their own thread so a slow job never blocks sync/status/restarts/watchdog."""
    while not stop.is_set():
        try:
            if not os.path.exists(PAUSE) and not os.environ.get("FH_NO_JOBS"):
                if os.path.isfile(f"{D}/music_perms.py") and due("music_perms", 60): run_job("music_perms.py", 30)
                # Dec 30, 2026: panel jobs every 30 s instead of every 5 s loop (fewer Discord requests on the free plan).
                # vc_freeze.py still picks up !freeze/!unfreeze within ~30 s; the others only watch removed panels.
                if due("panel_jobs", PANEL_JOBS_EVERY):
                    for s in ("code_red.py", "maintenance.py", "vc_freeze.py", "test_access.py"):
                        if os.path.isfile(f"{D}/{s}") and not os.path.exists(PAUSE): run_job(s, 120)
                if os.path.isfile(f"{D}/msg_leaderboard.py"): run_job("msg_leaderboard.py", 100)
                # Same as Railway supervisor.sh: server stats channel names at most every 10 minutes.
                if os.path.isfile(f"{D}/server_stats.py") and due("server_stats", 600) and not os.path.exists(PAUSE): run_job("server_stats.py", 60)
                if os.path.isfile(f"{D}/update_dm_cleanup.py") and due("update_dm_cleanup", 300): run_job("update_dm_cleanup.py", 60)
            job_beat[0] = time.time()
        except Exception as e:
            log("jobs error", type(e).__name__, str(e)[:160])
        stop.wait(JOB_EVERY)

job_beat = [0.0]

def shutdown(*_):
    stop.set(); stop_bots()

def main():
    global dj_hold_until
    fix_tz(); os.makedirs(TMP, exist_ok=True)
    make_shims(); seed()
    signal.signal(signal.SIGTERM, shutdown); signal.signal(signal.SIGINT, shutdown)
    open(PAUSE, "a").close()                 # nothing runs until the first pull has succeeded
    if not boot_pull():
        return
    threading.Thread(target=jobs_loop, daemon=True).start()
    while not stop.is_set():
        try:
            if due("sync", SYNC_EVERY):
                try: do_sync()
                except Exception as e: log("sync error:", type(e).__name__, str(e)[:160])
            for s in BOTS + EXTRA + [DJ]: check_exit(s)
            if os.path.exists(PAUSE):
                if any(running(s) for s in BOTS + EXTRA + [DJ]): stop_bots()
            else:
                for s in BOTS + EXTRA:
                    if not running(s) and os.path.isfile(f"{D}/{s}"): start(s)
                ws = mem_ws() or 0
                if running(DJ) and (not music_on or ws > DJ_KILL_MB):
                    if music_on:
                        dj_hold_until = time.time() + 600; log(f"WATCHDOG: memory {ws} MB > {DJ_KILL_MB}: killing DJ grok only, retry in 10 min")
                    else: log("ctl/music_on removed: stopping DJ grok")
                    stop_bots(signal.SIGKILL if ws > DJ_KILL_MB else signal.SIGTERM, only=DJ)
                elif music_on and not running(DJ) and os.path.isfile(f"{D}/{DJ}") and time.time() > dj_hold_until and ws < DJ_START_MB:
                    start(DJ)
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
