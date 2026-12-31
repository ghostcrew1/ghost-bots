#!/usr/bin/env python3
"""Ghost Alerts: Mark's notifications-only bot (Dec 14, 2026).

notify_mark(text, embeds=None) DMs the Owner (1516119617980989466) from Ghost Alerts over the REST API.
Token: env GHOST_ALERTS_TOKEN, else /data/discord/.ghost_alerts_token (box only; never deployed).
On failure it logs to /data/discord/ghost_alerts.log and returns None. It NEVER falls back to Grok or
any other bot. Never logs or prints the token.

  python3 ghost_alerts.py "TEXT"      send a DM to Mark from Ghost Alerts (prints the message id)
"""
import json, os, sys, time, urllib.error, urllib.request

API = "https://discord.com/api/v10"
OWNER = "1516119617980989466"
ALERTS_ID = "1581975512366972961"
D = "/data/discord"
TOKEN_FILE = os.path.join(D, ".ghost_alerts_token")
LOG = os.path.join(D, "ghost_alerts.log")


def _token():
    t = (os.environ.get("GHOST_ALERTS_TOKEN") or "").strip()
    if not t:
        try:
            with open(TOKEN_FILE, encoding="utf-8") as f:
                t = f.read().strip()
        except Exception:
            t = ""
    return t


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " ghost_alerts: " + str(msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass


def req(method, path, body=None, timeout=20):
    """REST call as Ghost Alerts. Returns (status, json). Status 0 = no token / network error."""
    tok = _token()
    if not tok:
        return 0, {"error": "no Ghost Alerts token"}
    data = json.dumps(body).encode() if body is not None else None
    for _ in range(4):
        r = urllib.request.Request(API + path, method=method, data=data, headers={
            "Authorization": "Bot " + tok, "Content-Type": "application/json",
            "User-Agent": "DiscordBot (ghost-alerts, 1.0)"})
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                j = json.loads(raw) if raw else None
            except Exception:
                j = {"raw": raw[:200].decode("utf-8", "replace")}
            if e.code == 429:
                try:
                    time.sleep(min(float((j or {}).get("retry_after", 2)), 10) + 0.3)
                except Exception:
                    time.sleep(2)
                continue
            return e.code, j
        except Exception as e:
            return 0, {"error": type(e).__name__}
    return 429, {"error": "rate limited"}


def dm_channel():
    s, ch = req("POST", "/users/@me/channels", {"recipient_id": OWNER})
    if s in (200, 201) and isinstance(ch, dict) and ch.get("id"):
        return ch["id"], s, None
    return None, s, (ch or {}).get("code") if isinstance(ch, dict) else None


def notify_mark(text=None, embeds=None):
    """DM Mark from Ghost Alerts. Returns the sent message dict, or None on failure (logged, no fallback)."""
    import sys
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return None
    try:
        cid, s, code = dm_channel()
        if not cid:
            log(f"DM to Mark failed opening DM channel: HTTP {s} code {code}")
            return None
        body = {"allowed_mentions": {"parse": []}}
        if text:
            body["content"] = str(text)[:2000]
        if embeds:
            body["embeds"] = embeds[:10]
        if not text and not embeds:
            return None
        s, msg = req("POST", f"/channels/{cid}/messages", body)
        if s in (200, 201) and isinstance(msg, dict) and msg.get("id"):
            return msg
        code = (msg or {}).get("code") if isinstance(msg, dict) else None
        log(f"DM to Mark failed: HTTP {s} code {code}")
        return None
    except Exception as e:
        log(f"DM to Mark error: {type(e).__name__}")
        return None


def delete_dm(message_id):
    """Delete one of Ghost Alerts' own DM messages to Mark."""
    cid, s, code = dm_channel()
    if not cid:
        return s
    s, _ = req("DELETE", f"/channels/{cid}/messages/{message_id}")
    return s


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python3 ghost_alerts.py TEXT", file=sys.stderr)
        raise SystemExit(2)
    m = notify_mark(" ".join(sys.argv[1:]))
    if not m:
        raise SystemExit(1)
    print(m["id"])
