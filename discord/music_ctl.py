#!/usr/bin/env python3
"""Control Music grok from the shell.
Usage: python3 music_ctl.py play "<song or URL>" | starter | pause | resume | skip | stop | status"""
import json, socket, sys
SOCK = "/data/tmp/music_bot.sock"
if len(sys.argv) < 2 or sys.argv[1] not in ("play", "starter", "pause", "resume", "skip", "stop", "status"):
    sys.exit(__doc__)
cmd, query = sys.argv[1], " ".join(sys.argv[2:])
s = socket.socket(socket.AF_UNIX); s.settimeout(240)
try:
    s.connect(SOCK)
except OSError as e:
    sys.exit(f"music_bot.py not reachable at {SOCK}: {e}")
s.sendall((json.dumps({"cmd": cmd, "query": query}) + "\n").encode())
buf = b""
while not buf.endswith(b"\n"):
    chunk = s.recv(65536)
    if not chunk: break
    buf += chunk
out = json.loads(buf or b"{}")
print(json.dumps(out, indent=2, ensure_ascii=False))
sys.exit(0 if out.get("ok") else 1)
