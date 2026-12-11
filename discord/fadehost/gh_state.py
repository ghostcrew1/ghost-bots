"""Two-way state sync through a PRIVATE GitHub repo, over HTTPS only (urllib; no git binary, no SFTP, no web address).
Used by BOTH sides: the FadeHost runtime (role="host") and the box (role="box", fadehost_sync.py).

Repo layout (default branch `main`):
  state/<name>      live state: top-level *.json (not .bak/.tmp/railway_*/fh_*) and the flag `server_muted`
  ctl/paused        present = bots must NOT run (FadeHost starts paused; box `resume` deletes it)
  ctl/restart       content = nonce; host restarts its bots when it changes
  status.json       host heartbeat (written by the host at most every STATUS_EVERY s and when it changes)
Each side keeps a base file (last synced blob shas). Per file, three-way:
  only local changed -> push; only remote changed -> pull; both changed -> HOST WINS
  (host pushes its copy; box pulls the host copy and keeps its own as NAME.conflict-<time>).
Pushes are compare-and-swap (ref update must fast-forward); on a race the cycle just re-runs.
Never prints or logs the token."""
import base64, hashlib, json, os, time, urllib.error, urllib.request

API = "https://api.github.com"
FLAGS = ("server_muted",)
STATUS_EVERY = 300

def synced(n):
    if not n or "/" in n or n.startswith(".") or n.startswith(("railway_", "fh_")):
        return False
    return n in FLAGS or (n.endswith(".json") and ".bak" not in n and ".tmp" not in n)

def blob_sha(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

class GH:
    def __init__(self, repo, token, branch="main"):
        self.repo, self.branch, self._tok = repo, branch, token
        self._etag = {}          # path -> (etag, body)
    def call(self, method, path, body=None, raw=False, etag=False):
        h = {"Authorization": "Bearer " + self._tok, "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ghost-bots-state"}
        if etag and path in self._etag:
            h["If-None-Match"] = self._etag[path][0]
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + f"/repos/{self.repo}" + path, method=method, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                b = r.read()
                out = b if raw else (json.loads(b) if b else None)
                if etag and r.headers.get("ETag"):
                    self._etag[path] = (r.headers["ETag"], out)
                return out
        except urllib.error.HTTPError as e:
            if e.code == 304 and path in self._etag:
                return self._etag[path][1]
            msg = e.read()[:200].decode("utf-8", "replace")
            raise RuntimeError(f"GitHub {method} {path.split('?')[0]} -> HTTP {e.code} {msg}") from None

    def tip(self):
        return self.call("GET", f"/git/ref/heads/{self.branch}", etag=True)["object"]["sha"]
    def tree(self, commit):
        t = self.call("GET", f"/git/trees/{commit}?recursive=1")
        if t.get("truncated"):
            raise RuntimeError("state tree truncated")
        return {e["path"]: e["sha"] for e in t["tree"] if e["type"] == "blob"}
    def blob(self, sha):
        return self.call("GET", f"/git/blobs/{sha}", raw=True)
    def commit(self, tip, changes, message):
        """changes: {path: bytes | None(delete)}; fast-forward only."""
        base_tree = self.call("GET", f"/git/commits/{tip}")["tree"]["sha"]
        ents = []
        for p, data in changes.items():
            if data is None:
                ents.append({"path": p, "mode": "100644", "type": "blob", "sha": None})
            else:
                b = self.call("POST", "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
                ents.append({"path": p, "mode": "100644", "type": "blob", "sha": b["sha"]})
        t = self.call("POST", "/git/trees", {"base_tree": base_tree, "tree": ents})
        c = self.call("POST", "/git/commits", {"message": message, "tree": t["sha"], "parents": [tip]})
        self.call("PATCH", f"/git/refs/heads/{self.branch}", {"sha": c["sha"], "force": False})
        return c["sha"]

class Sync:
    def __init__(self, role, local_dir, base_path, gh, log=print):
        self.role, self.D, self.base_path, self.gh, self.log = role, local_dir, base_path, gh, log
    # -- local helpers
    def local(self):
        out = {}
        for n in os.listdir(self.D):
            p = os.path.join(self.D, n)
            if synced(n) and os.path.isfile(p):
                out[n] = blob_sha(open(p, "rb").read())
        return out
    def base(self):
        try: return json.load(open(self.base_path))
        except Exception: return {}
    def save_base(self, b):
        tmp = self.base_path + ".tmp"; json.dump(b, open(tmp, "w")); os.replace(tmp, self.base_path)
    def write_local(self, n, data):
        p = os.path.join(self.D, n); tmp = p + ".tmp-sync"
        try: mode = os.stat(p).st_mode & 0o777
        except FileNotFoundError: mode = 0o600 if n in ("test_password.json", "pw_pending.json", "pw_decisions.json") else 0o644
        with open(tmp, "wb") as f: f.write(data)
        os.chmod(tmp, mode); os.replace(tmp, p)

    def fetch(self):
        tip = self.gh.tip(); return tip, self.gh.tree(tip)

    def sync(self, tries=4):
        """One cycle. Returns dict(pulled, pushed, conflicts, tip, remote). Host-wins on conflicts."""
        for attempt in range(tries):
            tip, rt = self.fetch()
            self.rt = rt
            remote = {p[6:]: s for p, s in rt.items() if p.startswith("state/") and synced(p[6:])}
            loc, base = self.local(), self.base()
            pull, push, rm_remote, rm_local, conflicts = [], [], [], [], []
            for n in sorted(set(remote) | set(loc)):
                L, R, B = loc.get(n), remote.get(n), base.get(n)
                if L == R: continue
                if R == B:                                   # only local changed
                    (rm_remote if L is None else push).append(n)
                elif L == B:                                 # only remote changed
                    (rm_local if R is None else pull).append(n)
                else:                                        # both changed (or no base) -> host wins
                    conflicts.append(n)
                    if self.role == "host": (rm_remote if L is None else push).append(n)
                    else: (rm_local if R is None else pull).append(n)
            for n in pull:
                data = self.gh.blob(remote[n]); p = os.path.join(self.D, n)
                if n in conflicts and os.path.exists(p):
                    os.replace(p, f"{p}.conflict-{time.strftime('%Y%m%d-%H%M%S')}")
                    self.log("conflict: host copy kept, box copy saved:", n)
                elif os.path.exists(p) and blob_sha(open(p, "rb").read()) != loc.get(n):
                    self.log("skip pull (local changed meanwhile):", n); continue
                self.write_local(n, data)
            for n in rm_local:
                p = os.path.join(self.D, n)
                if os.path.exists(p) and blob_sha(open(p, "rb").read()) == loc.get(n): os.remove(p)
            changes = {f"state/{n}": open(os.path.join(self.D, n), "rb").read() for n in push}
            changes.update({f"state/{n}": None for n in rm_remote})
            new_tip = tip
            if changes:
                try:
                    new_tip = self.gh.commit(tip, changes, f"{self.role}: {len(push)} updated, {len(rm_remote)} removed")
                except RuntimeError as e:
                    if "HTTP 422" in str(e) or "HTTP 409" in str(e):
                        self.log("push raced; retrying"); time.sleep(1 + attempt); continue
                    raise
            loc2 = self.local()
            nb = {n: h for n, h in loc2.items() if n in remote and remote[n] == h}
            for n in push: nb[n] = loc2.get(n)
            for n in pull: nb[n] = remote[n]
            self.save_base({n: h for n, h in nb.items() if h})
            return {"pulled": pull, "pushed": push, "removed_remote": rm_remote, "removed_local": rm_local,
                    "conflicts": conflicts, "tip": new_tip}
        raise RuntimeError("sync kept racing; try again")

    def push_all(self, message="box: seed state (box wins)"):
        """CUTOVER ONLY: make the repo's state/ equal the local state exactly."""
        for attempt in range(4):
            tip, rt = self.fetch()
            loc = self.local()
            remote = {p[6:]: s for p, s in rt.items() if p.startswith("state/")}
            changes = {f"state/{n}": open(os.path.join(self.D, n), "rb").read() for n, h in loc.items() if remote.get(n) != h}
            changes.update({f"state/{n}": None for n in remote if n not in loc})
            try:
                if changes: self.gh.commit(tip, changes, message)
            except RuntimeError as e:
                if "HTTP 422" in str(e): time.sleep(1); continue
                raise
            self.save_base(loc)
            return {"pushed": len([c for c in changes.values() if c is not None]), "removed": len([c for c in changes.values() if c is None]), "files": len(loc)}
        raise RuntimeError("push-all kept racing")

    # -- control / status files (outside state/)
    def get_file(self, path):
        tip, rt = self.fetch()
        return (self.gh.blob(rt[path]) if path in rt else None), tip
    def put_files(self, files, message):
        """files: {path: bytes|None} committed in one fast-forward commit."""
        for attempt in range(4):
            tip = self.gh.tip()
            try: return self.gh.commit(tip, files, message)
            except RuntimeError as e:
                if "HTTP 422" in str(e): time.sleep(1); continue
                raise
        raise RuntimeError("commit raced")
