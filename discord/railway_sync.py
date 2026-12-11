"""Two-way state sync between the box (/data/discord) and the Railway grok-bots volume.

Railway hosts Grok, Grok Enforcer and Apply grok, so the volume copy of the JSON state is the live one.
Box tools (health_check.py, routines, voice guards) keep reading/writing their local copies;
this script reconciles them (run every ~60 s by panel_watch.sh, or by hand):

  python3 railway_sync.py            # sync state + fetch status/logs
  python3 railway_sync.py status     # only refresh /data/tmp/railway_status.json + Railway logs
  python3 railway_sync.py pause|resume   # stop/start the bots on Railway (flag file on the volume)

Three-way per file against the last synced hash (.railway_sync_base.json):
  only box changed -> pushed; only Railway changed -> pulled; both changed -> Railway wins,
  the box copy is kept as NAME.conflict-<time>. Synced: top-level *.json (no .bak/.tmp, not railway_*), server_muted.
Never prints tokens."""
import base64, hashlib, io, json, os, sys, tarfile, time, urllib.request
D = "/data/discord"
URL = "https://grok-bots-production.up.railway.app"
KEYFILE = "/home/box/.config/grok-railway-sync/key"  # shared secret (also Railway var STATE_SYNC_KEY); kept outside /data/discord so backups never include it
BASE = f"{D}/.railway_sync_base.json"
LOG = "/data/tmp/railway_sync.log"
FLAGS = ("server_muted",)
CHUNK = 2000000

def log(*a):
    with open(LOG, "a") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a) + "\n")

def synced(name):
    if "/" in name or name.startswith(".") or name.startswith("railway_"):
        return False
    if name in FLAGS:
        return True
    return name.endswith(".json") and ".bak" not in name and ".tmp" not in name

def sha(path):
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except FileNotFoundError:
        return None

def _key():
    return open(KEYFILE).read().strip()

def http(method, path, body=None, timeout=60):
    req = urllib.request.Request(URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Sync-Key": _key(), "Content-Type": "application/json", "User-Agent": "grok-box-sync"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())

def local_manifest():
    return {n: sha(os.path.join(D, n)) for n in os.listdir(D) if synced(n) and os.path.isfile(os.path.join(D, n))}

PRIVATE = ("test_password.json", "pw_pending.json", "pw_decisions.json")

def write_atomic(path, data):
    tmp = path + ".tmp-sync"
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o600 if os.path.basename(path) in PRIVATE else 0o644
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)

def fetch_status_and_logs(man=None):
    if man is None:
        man = http("GET", "/manifest")
    st = man.get("status") or {}
    st["fetched_at"] = time.time()
    write_atomic("/data/tmp/railway_status.json", json.dumps(st).encode())
    try:
        raw = base64.b64decode(http("GET", "/logs")["b64"])
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
            for m in t.getmembers():
                data = t.extractfile(m).read()
                # box keeps its own panel_watch.log; Railway's goes next to it
                name = "railway_panel_watch.log" if m.name == "panel_watch.log" else m.name
                write_atomic(f"/data/tmp/{name}", data)
    except Exception as e:
        log("logs fetch failed", type(e).__name__, str(e)[:200])
    return man

def sync():
    man = http("GET", "/manifest")
    rem = man.get("files") or {}
    loc = local_manifest()
    try:
        base = json.load(open(BASE))
    except Exception:
        base = {}
    pull, push, rm_remote, rm_local, conflicts = [], {}, [], [], []
    for n in sorted(set(rem) | set(loc)):
        L, Rh, B = loc.get(n), rem.get(n), base.get(n, "<none>")
        if L == Rh:
            continue
        if Rh == B:                      # only box changed
            if L is None: rm_remote.append(f"{n}:{Rh}")
            else: push[n] = Rh
        elif L == B or L is None:        # only Railway changed (or new on Railway)
            if Rh is None: rm_local.append(n)
            else: pull.append(n)
        elif Rh is None:                 # new on box, never on Railway
            push[n] = None
        else:                            # both changed -> Railway wins
            conflicts.append(n); pull.append(n)
    # pull
    if pull:
        for i in range(0, len(pull), 40):
            names = pull[i:i + 40]
            raw = base64.b64decode(http("POST", "/get", {"names": names})["b64"])
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
                for m in t.getmembers():
                    n = m.name
                    if not synced(n):
                        continue
                    p = os.path.join(D, n)
                    if n in conflicts and os.path.exists(p):
                        os.replace(p, f"{p}.conflict-{time.strftime('%Y%m%d-%H%M%S')}")
                        log("conflict, Railway copy kept; box copy saved:", n)
                    elif sha(p) != loc.get(n):
                        log("skip pull (box changed meanwhile):", n); continue
                    write_atomic(p, t.extractfile(m).read())
    for n in rm_local:
        p = os.path.join(D, n)
        if sha(p) == loc.get(n):
            os.remove(p)
    # push (chunked by size)
    if push:
        batch, size = [], 0
        def flush(batch):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as t:
                for n in batch:
                    t.add(os.path.join(D, n), arcname=n)
            b64 = base64.b64encode(buf.getvalue()).decode()
            res = http("POST", "/put", {"b64": b64, "expect": {n: push[n] for n in batch}})
            if res.get("skipped"):
                log("push skipped (Railway changed meanwhile, next sync resolves):", res["skipped"])
        for n in push:
            sz = os.path.getsize(os.path.join(D, n))
            if batch and size + sz > CHUNK:
                flush(batch); batch, size = [], 0
            batch.append(n); size += sz
        if batch:
            flush(batch)
    if rm_remote:
        http("POST", "/rm", {"items": dict(x.rsplit(":", 1) for x in rm_remote)})
    # new base = what both sides should now hold
    man2 = http("GET", "/manifest")
    rem2, loc2 = man2.get("files") or {}, local_manifest()
    json.dump({n: h for n, h in rem2.items() if loc2.get(n) == h}, open(BASE, "w"))
    if pull or push or rm_local or rm_remote:
        log(f"pulled {len(pull)} pushed {len(push)} rm_local {len(rm_local)} rm_remote {len(rm_remote)} conflicts {conflicts}",
            ("pulled: " + ",".join(pull[:15])) if pull else "", ("pushed: " + ",".join(list(push)[:15])) if push else "")
    fetch_status_and_logs(man2)

def push_all():
    """Cutover only: make Railway's state equal the box's (box wins), then record the base."""
    rem = http("GET", "/manifest").get("files") or {}
    loc = local_manifest()
    diff = [n for n in loc if loc[n] != rem.get(n)]
    for i in range(0, len(diff), 20):
        batch = diff[i:i + 20]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for n in batch:
                t.add(os.path.join(D, n), arcname=n)
        res = http("POST", "/put", {"b64": base64.b64encode(buf.getvalue()).decode(), "expect": {n: rem.get(n) for n in batch}})
        if res.get("skipped"):
            print("skipped", res["skipped"])
    extra = {n: h for n, h in rem.items() if n not in loc}
    if extra:
        http("POST", "/rm", {"items": extra})
    rem2 = http("GET", "/manifest").get("files") or {}
    loc2 = local_manifest()
    json.dump({n: h for n, h in rem2.items() if loc2.get(n) == h}, open(BASE, "w"))
    print(json.dumps({"pushed": len(diff), "removed_on_railway": len(extra), "in_sync": sum(1 for n in loc2 if rem2.get(n) == loc2[n]), "box_files": len(loc2)}))

def flag(on):
    print(json.dumps(http("POST", "/pause" if on else "/resume", {})))

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    try:
        if cmd == "sync": sync()
        elif cmd == "status": fetch_status_and_logs(); print(open("/data/tmp/railway_status.json").read())
        elif cmd == "push-all": push_all()
        elif cmd == "pause": flag(True)
        elif cmd == "resume": flag(False)
    except Exception as e:
        log("error", type(e).__name__, str(e)[:300]); print("error", type(e).__name__, str(e)[:300]); sys.exit(1)
