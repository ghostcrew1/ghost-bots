#!/usr/bin/env python3
"""Railway scheduler for Mark's recurring Discord jobs (replaces the Grok Bot routines).

Runs inside the Railway grok-bots container, started and kept alive by railway/supervisor.sh.
Tiny and lock-safe: one loop, America/New_York wall-clock slots (zoneinfo, DST-safe), every slot is
marked in railway_scheduler_state.json BEFORE its jobs start (at-most-once, never double-posts after a
restart), one run per script at a time (flock /data/tmp/sched-<script>.lock + in-process set), per-script timeout
with process-group kill, and secrets redacted from everything it logs. State lives on the Railway volume
(/data/discord/railway_scheduler_state.json; 'railway_' files are never synced to the box).

Jobs (all times America/New_York):
  quarter-hour   every 15 min, 8:00 AM-11:45 PM : welcome.py, reaction_roles.py, mod_requests.py, invite_rewards.py, youtube_post.py
  health-check   8,11,14,17,20,23 o'clock       : health_check.py
  youtube-check  5:00 AM, 5:00 PM, 10:00 PM     : youtube_post.py (skips live streams itself)
  chat-cleanup   9:00 AM, every 2 days          : chat_cleanup.py
  weekly-summary Monday 10:00 AM                : weekly_summary.py -> DM to Mark via Update Grok (kept, not auto-deleted)
Already looped by railway/supervisor.sh (NOT repeated here): maintenance.py, vc_freeze.py, msg_leaderboard.py,
code_red.py, test_access.py, music_perms.py, update_dm_cleanup.py. spam_strikes.py is retired (no-op).
One-off test trigger: a synced file scheduler_trigger.json {"jobs": ["health_check.py"], "args": ["--dry-run"]}
runs allow-listed scripts once and is deleted (args limited to --dry-run/--status)."""
import datetime as dt, fcntl, json, os, re, signal, subprocess, sys, threading, time
from zoneinfo import ZoneInfo

D = os.environ.get("SCHED_DIR", "/data/discord")
TZ = ZoneInfo("America/New_York")
STATE = os.path.join(D, "railway_scheduler_state.json")
TRIGGER = os.path.join(D, "scheduler_trigger.json")
LOG = "/data/tmp/scheduler.log"
OWNER_DM_KEEP = os.path.join(D, "dm_keep.json")
TICK = 15
M = dt.timedelta

# name -> (script, args, timeout seconds)
def S(script, *args, timeout=120):
    return (script, list(args), timeout)

JOBS = [
    {"name": "quarter-hour", "hours": range(8, 24), "minutes": (0, 15, 30, 45), "grace": M(minutes=10),
     "tasks": [S("welcome.py"), S("reaction_roles.py"), S("mod_requests.py"), S("invite_rewards.py", timeout=180),
               S("youtube_post.py", timeout=300)]},
    {"name": "health-check", "hours": (8, 11, 14, 17, 20, 23), "minutes": (0,), "grace": M(minutes=30),
     "tasks": [S("health_check.py", timeout=900)]},
    {"name": "youtube-check", "hours": (5, 17, 22), "minutes": (0,), "grace": M(minutes=30),
     "tasks": [S("youtube_post.py", timeout=300)]},
    {"name": "chat-cleanup", "hours": (9,), "minutes": (0,), "grace": M(hours=3), "every_days": 2,
     "tasks": [S("chat_cleanup.py", timeout=3000)]},
    {"name": "birthdays", "hours": (9,), "minutes": (0,), "grace": M(hours=3),
     "tasks": [S("birthdays.py", "--daily", timeout=300)]},
    {"name": "weekly-summary", "hours": (10,), "minutes": (0,), "grace": M(hours=6), "weekday": 0,
     "tasks": [], "special": "weekly"},
]
ALLOWED = {t[0] for j in JOBS for t in j["tasks"]} | {"weekly_summary.py"}
TRIGGER_ARGS = {"--dry-run", "--status"}
_running = set()
_run_lock = threading.Lock()
_stop = threading.Event()

# ---------- logging (never prints secrets) ----------
def _secrets():
    out = []
    for k, v in os.environ.items():
        if v and len(v) >= 8 and re.search(r"(TOKEN|KEY|SECRET|PASSWORD)", k):
            out.append(v)
    return sorted(out, key=len, reverse=True)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,}")

def redact(text):
    text = text or ""
    for s in _secrets():
        text = text.replace(s, "[redacted]")
    return _TOKEN_RE.sub("[redacted]", text)

def log(*a):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + redact(" ".join(str(x) for x in a))
    print("[scheduler] " + line, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass

def tail_text(text, lines=6, chars=700):
    ls = [l.strip() for l in (text or "").strip().splitlines() if l.strip()]
    s = " | ".join(ls[-lines:])
    return s[-chars:]

# ---------- state ----------
_state_lock = threading.Lock()

def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"jobs": {}}

def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
    os.replace(tmp, STATE)

# ---------- schedule math ----------
def slots_for_day(job, day):
    """Scheduled datetimes (America/New_York) of job on calendar date day."""
    if "weekday" in job and day.weekday() != job["weekday"]:
        return []
    return [dt.datetime(day.year, day.month, day.day, h, m, tzinfo=TZ) for h in job["hours"] for m in job["minutes"]]

def latest_slot(job, now):
    """Latest slot <= now and within the job's grace window (catch-up after a deploy/restart), else None."""
    now = now.astimezone(TZ)
    best = None
    for back in (0, 1, 2):
        day = (now - M(days=back)).date()
        for s in slots_for_day(job, day):
            if s <= now and now - s <= job["grace"] and (best is None or s > best):
                best = s
    return best

def due(job, slot, jstate):
    n = job.get("every_days")
    if not n:
        return True
    last = jstate.get("last_run_date")
    if not last:
        return True  # never run on Railway: first 9:00 AM slot
    try:
        return (slot.date() - dt.date.fromisoformat(last)).days >= n
    except Exception:
        return True

# ---------- running scripts ----------
def run_script(script, args, timeout, capture=False):
    """Run D/script once (never overlapping). Returns (status, rc, stdout). status: ok|fail|timeout|busy"""
    path = os.path.join(D, script)
    if script not in ALLOWED or not os.path.exists(path):
        log(f"job {script}: not allowed or missing, skipped")
        return "fail", None, ""
    with _run_lock:
        if script in _running:
            log(f"job {script}: previous run still going, skipped")
            return "busy", None, ""
        _running.add(script)
    lk = None
    try:
        lk = open(f"/data/tmp/sched-{script}.lock", "a")
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log(f"job {script}: lock held elsewhere, skipped")
            return "busy", None, ""
        t0 = time.time()
        log(f"job {script} {' '.join(args)}: start")
        p = subprocess.Popen([sys.executable, "-u", path] + args, cwd=D, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, errors="replace", start_new_session=True, stdin=subprocess.DEVNULL)
        try:
            out, err = p.communicate(timeout=timeout)
            status = "ok" if p.returncode == 0 else "fail"
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except Exception:
                p.kill()
            out, err = p.communicate()
            status = "timeout"
        dur = time.time() - t0
        log(f"job {script}: {status} rc={p.returncode} {dur:.1f}s" + (f" out: {tail_text(out)}" if out.strip() else "")
            + (f" err: {tail_text(err)}" if err.strip() and status != "ok" else "")
            + (f" problems: {tail_text(chr(10).join(l for l in out.splitlines() if ('❌' in l or '⚠' in l)), 6, 900)}" if status != "ok" else ""))
        return status, p.returncode, out
    except Exception as e:
        log(f"job {script}: error {type(e).__name__}: {str(e)[:200]}")
        return "fail", None, ""
    finally:
        if lk:
            try:
                fcntl.flock(lk, fcntl.LOCK_UN); lk.close()
            except Exception:
                pass
        with _run_lock:
            _running.discard(script)

def _chunks(text, limit=1900):
    out, cur = [], ""
    for line in text.splitlines():
        while len(line) > limit:
            if cur:
                out.append(cur); cur = ""
            out.append(line[:limit]); line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            out.append(cur); cur = line
        else:
            cur = (cur + "\n" + line) if cur else line
    if cur:
        out.append(cur)
    return out

def keep_dm_ids(ids):
    try:
        cur = json.load(open(OWNER_DM_KEEP))
    except Exception:
        cur = []
    cur = [str(x) for x in cur]
    for i in ids:
        if str(i) not in cur:
            cur.append(str(i))
    tmp = OWNER_DM_KEEP + ".tmp-sched"
    json.dump(cur, open(tmp, "w"))
    os.replace(tmp, OWNER_DM_KEEP)

def weekly_summary():
    """weekly_summary.py prints the summary; DM it to Mark through Update Grok; keep it from the 1-hour DM cleanup."""
    status, rc, out = run_script("weekly_summary.py", [], 120, capture=True)
    if status != "ok" or not out.strip():
        return False
    sys.path.insert(0, D)
    import system_alert
    ids = []
    parts = _chunks("📊 **Weekly Discord summary**\n" + out.strip())
    for part in parts:
        msg = system_alert.dm(part)
        ids.append(msg["id"])
        time.sleep(0.6)
    keep_dm_ids(ids)
    log(f"weekly summary: DM sent to Mark via Update Grok ({len(parts)} message(s)); ids added to dm_keep.json")
    return True

def run_job(job, key, tasks):
    t0 = time.time()
    log(f"slot {job['name']} {key}: running {len(tasks)} script(s)" if tasks else f"slot {job['name']} {key}: running")
    ok = True
    if job.get("special") == "weekly":
        try:
            ok = weekly_summary()
        except Exception as e:
            log(f"weekly summary: error {type(e).__name__}: {str(e)[:200]}")
            ok = False
        with _state_lock:
            st = load_state(); js = st["jobs"].setdefault(job["name"], {})
            if ok:
                js["last_ok"] = key; js["attempts"] = 0
            else:
                js["attempts"] = int(js.get("attempts", 0)) + 1
                if js["attempts"] < 3:
                    js.pop("last_slot", None)  # retry on the next tick (max 3 tries)
                    log("weekly summary: failed, will retry")
                else:
                    log("weekly summary: failed 3 times, giving up for this week")
            save_state(st)
    else:
        for script, args, timeout in tasks:
            st_, _, _ = run_script(script, args, timeout)
            ok = ok and st_ in ("ok", "busy")
    log(f"slot {job['name']} {key}: done in {time.time()-t0:.1f}s")

def tick(now=None, spawn=True):
    """One scheduler pass. Returns list of (job name, slot key) started."""
    now = now or dt.datetime.now(TZ)
    started, claimed_scripts = [], set()
    if os.path.exists(os.path.join(D, "railway_bots_paused")):
        return []  # Railway hosting is paused (box cutover): run nothing
    if os.path.exists(os.path.join(D, "fh_bots_paused")):
        return []  # FadeHost copy is paused (ctl/paused): run nothing
    with _state_lock:
        st = load_state()
        for job in JOBS:
            slot = latest_slot(job, now)
            if not slot:
                continue
            key = slot.isoformat()
            js = st["jobs"].setdefault(job["name"], {})
            if js.get("last_slot") == key:
                continue
            if not due(job, slot, js):
                continue
            js["last_slot"] = key
            js["last_started"] = now.isoformat()
            if job.get("every_days"):
                js["last_run_date"] = slot.date().isoformat()
            tasks = []
            for t in job["tasks"]:  # one run per script per tick (youtube_post is in two jobs)
                if (t[0], tuple(t[1])) in claimed_scripts:
                    continue
                claimed_scripts.add((t[0], tuple(t[1])))
                tasks.append(t)
            started.append((job, key, tasks))
        if started:
            save_state(st)
    if spawn:
        for job, key, tasks in started:
            threading.Thread(target=run_job, args=(job, key, tasks), daemon=True, name=job["name"]).start()
    return [(j["name"], k) for j, k, _ in started]

def handle_trigger():
    if not os.path.exists(TRIGGER):
        return
    try:
        req = json.load(open(TRIGGER))
        os.remove(TRIGGER)
    except Exception as e:
        log(f"trigger file unreadable ({type(e).__name__}); removing")
        try: os.remove(TRIGGER)
        except Exception: pass
        return
    jobs = [j for j in (req.get("jobs") or []) if j in ALLOWED]
    args = [a for a in (req.get("args") or []) if a in TRIGGER_ARGS]
    log(f"trigger: running {jobs} {args} once")
    def go():
        for j in jobs:
            run_script(j, args, 900)
    threading.Thread(target=go, daemon=True, name="trigger").start()

def next_runs(now):
    out = {}
    for job in JOBS:
        for add in range(0, 9):
            day = (now + M(days=add)).date()
            c = [s for s in slots_for_day(job, day) if s > now]
            if c:
                out[job["name"]] = min(c).strftime("%a %b %d %I:%M %p %Z"); break
    return out

def main():
    # one scheduler per container
    lk = open("/data/tmp/scheduler.main.lock", "a")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("scheduler already running", flush=True); return
    signal.signal(signal.SIGTERM, lambda *a: _stop.set())
    now = dt.datetime.now(TZ)
    log(f"started (tz America/New_York, now {now.strftime('%a %b %d %I:%M %p %Z')}); jobs: "
        + ", ".join(j["name"] for j in JOBS))
    log("next runs: " + json.dumps(next_runs(now)))
    last_alive = time.time()
    while not _stop.is_set():
        try:
            tick()
            handle_trigger()
        except Exception as e:
            log(f"tick error {type(e).__name__}: {str(e)[:200]}")
        if time.time() - last_alive >= 3600:
            last_alive = time.time()
            log("alive; next runs: " + json.dumps(next_runs(dt.datetime.now(TZ))))
        _stop.wait(TICK)
    log("stopping")

if __name__ == "__main__":
    main()
