"""Server-wide mute: while /data/discord/server_muted exists, every bot message to the
server is sent silently (no notification) and pings nobody. The Owner's DMs are left alone."""
import json, os, urllib.request
FLAG = "/data/discord/server_muted"
OWNER_DM = "1572411871670182020"
_orig = urllib.request.urlopen
def _quiet(req, *a, **k):
    try:
        if os.path.exists(FLAG) and isinstance(req, urllib.request.Request) and req.get_method() in ("POST", "PATCH") \
           and "/messages" in req.full_url and "/reactions" not in req.full_url and OWNER_DM not in req.full_url and req.data:
            b = json.loads(req.data)
            if isinstance(b, dict):
                b["flags"] = int(b.get("flags") or 0) | 4096
                b["allowed_mentions"] = {"parse": []}
                req.data = json.dumps(b).encode()
                req.remove_header("Content-length")
    except Exception:
        pass
    return _orig(req, *a, **k)
urllib.request.urlopen = _quiet
