"""Owner-only log channels: #📋maintenance-vc-access-log (problems only), #📒activity-log (routine) and #🔨ban-kick-timeout-log. Never raises."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, threading, time, urllib.request
CFG = "/data/discord/admin_log.json"
API = "https://discord.com/api/v10"
MAINT_CHANNEL = "1577838383386853426"   # Ghost HQ #📋maintenance-vc-access-log
BAN_CHANNEL = "1577838386172002369"     # Ghost HQ #🔨ban-kick-timeout-log
ACTIVITY_CHANNEL = "1578559195521749162"  # Ghost HQ #📒activity-log (routine, non-problem logs)

def _cfg():
    try:
        d = json.load(open(CFG))
    except Exception:
        d = {}
    return d.get("channel") or MAINT_CHANNEL, d.get("ban_channel") or BAN_CHANNEL

def _channel():
    """#📋maintenance-vc-access-log (maintenance, VC freeze/access, test-control, system/health)."""
    return _cfg()[0]

def _ban_channel():
    """#🔨ban-kick-timeout-log (bans, kicks, timeouts, mod requests, spam strikes, Code Red)."""
    return _cfg()[1]

def _post(text, color, channel):
    try:
        try:
            import names
            text = names.annotate(str(text))
        except Exception:
            pass
        emb = {"description": str(text)[:4000], "color": color if color is not None else 0x5865F2,
               "footer": {"text": time.strftime("%I:%M:%S %p ET · %b %d, %Y").lstrip("0")}}
        body = json.dumps({"embeds": [emb], "allowed_mentions": {"parse": []}, "flags": 4096}).encode()
        r = urllib.request.Request(f"{API}/channels/{channel}/messages", data=body, method="POST",
            headers={"Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"], "Content-Type": "application/json",
                     "User-Agent": "GhostBot (local, 1.0)"})
        urllib.request.urlopen(r, timeout=10).read()
        return True
    except Exception as e:
        try: print("admin_log failed", type(e).__name__, flush=True)
        except Exception: pass
        return False

def log(text, color=None):
    """Post to #📋maintenance-vc-access-log now (blocking, but never raises)."""
    return _post(text, color, _channel())

def log_ban(text, color=None):
    """Post to #🔨ban-kick-timeout-log now (blocking, but never raises)."""
    return _post(text, color, _ban_channel())

def log_bg(text, color=None):
    """Post to #📋maintenance-vc-access-log from a background thread."""
    try: threading.Thread(target=_post, args=(text, color, _channel())).start()
    except Exception: pass

def log_ban_bg(text, color=None):
    """Post to #🔨ban-kick-timeout-log from a background thread."""
    try: threading.Thread(target=_post, args=(text, color, _ban_channel())).start()
    except Exception: pass

def _activity_channel():
    """#📒activity-log (maintenance on/off, test-panel access, VC freeze, code blue)."""
    try: return json.load(open(CFG)).get("activity_channel") or ACTIVITY_CHANNEL
    except Exception: return ACTIVITY_CHANNEL

def activity(text, color=None):
    """Post a routine (non-problem) entry to #📒activity-log now."""
    return _post(text, color, _activity_channel())

def activity_bg(text, color=None):
    """Post a routine (non-problem) entry to #📒activity-log from a background thread."""
    try: threading.Thread(target=_post, args=(text, color, _activity_channel())).start()
    except Exception: pass

RED, ORANGE, GREEN, BLUE, GOLD, GREY = 0xE74C3C, 0xE67E22, 0x2ECC71, 0x3498DB, 0xF1C40F, 0x99AAB5
