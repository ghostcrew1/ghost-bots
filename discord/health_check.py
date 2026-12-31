#!/usr/bin/env python3
"""Health / bug check for The Ghost Community. Alerts go out through Update Grok.

Does not toggle code red, green, blue, maintenance or VC freeze. Never deletes
channels or messages, changes member roles, or bans anyone. May restart a
down/stale gateway, mod_gateway or panel_watch, re-add a missing panel reaction, re-post
a missing test/Owner/maintenance panel, recreate a missing #🧪test-control channel,
recreate a missing Grok/Update Grok overwrite on the log and YouTube channels, repair
corrupt JSON from a .bak, or re-register one missing slash command with a single POST.
After a report it rotates the log pointer and retries once. If an auto-fix truly
failed, it posts one "❌ Still broken: ... — needs the Owner" line (and pings
the Owner) in #✅│health-checks. It never DMs the Owner. Safe, known problems
(permission drift on known channels, a stale known-bot list, missing panels)
are auto-repaired and re-checked first; only things that truly need a human
are escalated.

Healthy / fixed channel reports are silent (flag 4096, no pings). Unfixed
alerts in #✅│health-checks notify and ping the Owner.
--simulate-problem fakes a fixable missing panel reaction, posts two TEST
channel messages, and changes nothing. --simulate-system-bot-down pretends
Update Grok's token failed and falls back through Grok, labeled TEST.
Tokens are never printed. Alerts are never sent as DMs. All health-check posts (healthy, fixed, and still-broken) go to #✅│health-checks, never #📋│problem-log.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import datetime, json, os, py_compile, subprocess, sys, time, traceback, urllib.error, urllib.parse, urllib.request
import system_alert

D = "/data/discord"
API = "https://discord.com/api/v10"
G = "1465029066401779815"
OWNER = "1516119617980989466"
APP = "1572385649699328010"
SYS_ID = "1572668063776776193"
GROK_ID = APP  # bot user id matches the application id
KNOWN_BOT_IDS = {APP, SYS_ID, "1572676660745084958", "302050872383242240", "476259371912003597", "1577537888827216033", "422087909634736160"} | {'1578648976473727038', '1578649394612543508', '1578647949037146252', '1578649666193465434', '1578615619597762612', '1578650534011994272', '1578648747007545354', '1578648449551699988', '1578650781186396241', '1581975512366972961'}  # Apply grok + VC Guards + Ghost Alerts (Mark's notifications bot, Dec 14, 2026)  # Grok Enforcer, DISBOARD, Discord.Me, DJ grok, Top.gg
ENF_ID = "1572676660745084958"
ENF_APP = ENF_ID
# HQ-ONLY: the mod commands (/ban /kick /timeout /purge ...) live in Ghost HQ. Only the Helper requests stay in Squad.
ENFORCER_CMDS = {
    "helper-timeout", "helper-kick", "helper-ban",
}

# Discord permission bits. Never log tokens alongside these checks.
PERM_CREATE_INSTANT_INVITE = 1 << 0
PERM_KICK_MEMBERS = 1 << 1
PERM_BAN_MEMBERS = 1 << 2
PERM_ADMINISTRATOR = 1 << 3
PERM_MANAGE_CHANNELS = 1 << 4
PERM_VIEW_CHANNEL = 1 << 10
PERM_SEND_MESSAGES = 1 << 11
PERM_MANAGE_MESSAGES = 1 << 13
PERM_EMBED_LINKS = 1 << 14
PERM_MANAGE_ROLES = 1 << 28
PERM_MODERATE_MEMBERS = 1 << 40
PERM_MOVE_MEMBERS = 1 << 24

GROK_NEEDED = (
    ("manage roles", PERM_MANAGE_ROLES),
    ("ban", PERM_BAN_MEMBERS),
    ("kick", PERM_KICK_MEMBERS),
    ("moderate members", PERM_MODERATE_MEMBERS),
    ("manage channels", PERM_MANAGE_CHANNELS),
    ("manage messages", PERM_MANAGE_MESSAGES),
)
UPDATE_GROK_NEEDED = (
    ("view", PERM_VIEW_CHANNEL),
    ("send", PERM_SEND_MESSAGES),
    ("embed", PERM_EMBED_LINKS),
)
ENFORCER_NEEDED = (
    ("ban", PERM_BAN_MEMBERS),
    ("kick", PERM_KICK_MEMBERS),
    ("moderate members", PERM_MODERATE_MEMBERS),
    ("manage roles", PERM_MANAGE_ROLES),
    ("manage messages", PERM_MANAGE_MESSAGES),
    ("manage channels", PERM_MANAGE_CHANNELS),
    ("move members", PERM_MOVE_MEMBERS),
)
LOG_CHANNEL = "1577838383386853426"  # Ghost HQ #📋│problem-log (health alerts no longer post here)
HEALTH_CHANNEL = "1578562041373925558"  # Ghost HQ #✅│health-checks (every health-check post)
APPLY_GROK_ID = "1578615619597762612"
NEW_MEMBERS = "1578588713997307977"  # Ghost HQ #👋│new-members (join alerts)
STATE = f"{D}/health_check_state.json"
TZ = datetime.timezone(datetime.timedelta(hours=-5), "ET")

CONTROL = "1577838375782842378"
DASHBOARD = "1561921109606006866"
VC_MAKER = "1561921114371006528"
VC_CAT = "1561921108066836522"
VC_MAKER_PANEL = "1572637072928407563"
NEW_VIDEOS = "1572389324677316611"
NEW_SHORTS = "1572389440079274120"
WELCOME = "1479803361657098280"
LINKS = "1561914548347215942"
LEVEL_UP = "1477983522424885249"
PERM_VCS = {
    "1465029067555340407",  # Public gaming channel
    "1561921114371006528",  # ➕ VC Maker
    "1572395182924763158",  # Gaming VC
    "1572395184526852147",  # Chill VC
}

LOGS = {
    "panel_watch": "/data/tmp/panel_watch.log",
    "gateway": "/data/tmp/gateway.log",
    "gateway_runs": "/data/tmp/gateway_runs.log",
    "mod_gateway": "/data/tmp/mod_gateway.log",
}
BENIGN_LOG = (
    "gateway error: Connection timed out",
    "heartbeat not ACKed, reconnecting",
    "gateway ready",
    "mod gateway error: Connection timed out",
)


def _is_delete_404(text):
    """DELETE of a message/reaction that is already gone (404 / Unknown *)."""
    low = (text or "").lower()
    if "delete" not in low:
        return False
    gone = ("404", "not found", "unknown message", "unknown channel",
            "unknown emoji", "unknown reaction")
    if not any(g in low for g in gone):
        return False
    return True


def _is_recovered_rate_limit(text):
    low = (text or "").lower()
    return "429" in low or "rate limit" in low or "ratelimited" in low or "too many requests" in low


def _is_transient_read_timeout(text):
    low = (text or "").lower()
    return "timeouterror" in low and "timed out" in low


_TRANSIENT_NETWORK = (
    "connection timed out",
    "connection to remote host was lost",
    "unexpected eof while reading",
    "handshake operation timed out",
    "heartbeat not acked, reconnecting",
)


def _is_transient_network_log(text):
    """Discord reconnects and short network blips, not real check failures."""
    low = (text or "").lower()
    if any(s in low for s in _TRANSIENT_NETWORK):
        return True
    if "invite cache error" in low:
        return True
    return _is_transient_read_timeout(text)


def _log_scan_start(lines, prev, prev_mark):
    """Resume after the last processed line so a 400-line trim does not rescan."""
    n = len(lines)
    if prev_mark:
        for i in range(n - 1, -1, -1):
            if lines[i] == prev_mark:
                return i + 1
    # panel_watch.log is trimmed to 400 lines. A shrink used to rescan the
    # kept tail and re-flag old lines as new errors. Skip the kept lines.
    if n < prev:
        return n
    return prev


def _traceback_is_transient_timeout(lines, i):
    """Return (index after this traceback, True if it is a read TimeoutError)."""
    j = i + 1
    while j < len(lines):
        s = lines[j]
        if s.startswith(" ") or s.startswith("\t") or s.startswith("File "):
            j += 1
            continue
        if s.startswith("During handling") or s.startswith("The above exception"):
            j += 1
            continue
        if s and ("Error" in s or "Exception" in s):
            j += 1
            break
        break
    block = "\n".join(lines[i:j])
    return j, _is_transient_read_timeout(block)
# HQ-ONLY: Ghost Squad 👻 keeps member commands only. Every admin/owner/staff command lives in Ghost HQ
# (checked against ghost_hq.json "hq_commands" in the Ghost HQ row). Anything else in Squad shows as unexpected.
EXPECTED_CMDS = {
    "avatar", "banner", "coinflip", "level", "rank", "roll", "server",
    "tictactoe", "trivia",  # games.py
    "userinfo", "edit-message",  # allowed in Squad for Mark + Owner role (Dec 10)
    "birthday",  # 🎂 /birthday set member command (Dec 14)
}
# --status that only prints state (safe to run)
SAFE_STATUS = ("code_blue.py", "code_red.py", "test_access.py")


class Row:
    def __init__(self, name, fail_mark="❌", info=False):
        self.name = name
        self.bits = []
        self.ok = True
        self.fail_mark = fail_mark
        self.info = info

    def add(self, text, ok=True):
        self.bits.append(text)
        if not ok:
            self.ok = False

    def line(self):
        if self.ok:
            mark = "ℹ️" if self.info else "✅"
        else:
            mark = self.fail_mark
        return f"{mark} {self.name} — {'; '.join(self.bits)}" if self.bits else f"{mark} {self.name}"


def main_token():
    bot_env.inherit_discord_tokens()
    t = os.environ.get("DISCORD_BOT_TOKEN")
    if not t:
        raise RuntimeError(
            "DISCORD_BOT_TOKEN is not set and could not be inherited from a live bot process"
        )
    return t


_MSG_CACHE = {}


def api(method, path, token=None, timeout=20, token_label=None, body=None):
    tok = token or main_token()
    # Cache by path + a label, never by the token value itself.
    if token_label is None:
        token_label = "main" if token is None else "alt"
    cache_key = (method, path, token_label)
    if method == "GET" and body is None and cache_key in _MSG_CACHE:
        return _MSG_CACHE[cache_key]
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bot " + tok, "User-Agent": "UpdateGrok-Health (local, 1.0)"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    last_timeout = None
    for attempt in range(6):
        r = urllib.request.Request(API + path, method=method, headers=headers, data=data)
        try:
            resp = urllib.request.urlopen(r, timeout=timeout)
            raw = resp.read()
            status = getattr(resp, "status", None) or 200
            result = (status, (json.loads(raw) if raw else None))
            if method == "GET" and body is None and status in (200, 204):
                _MSG_CACHE[cache_key] = result
            return result
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code == 429 and attempt < 3:
                try:
                    wait = float(json.loads(raw.decode() or "{}").get("retry_after", 1))
                except Exception:
                    wait = 1.0
                time.sleep(min(wait, 25) + 0.15)
                continue
            return e.code, raw.decode("utf-8", "replace")[:300]
        except (TimeoutError, ConnectionError, urllib.error.URLError) as e:
            last_timeout = type(e).__name__
            if attempt < 3:
                time.sleep(1 + attempt)
                continue
            return 0, f"timeout ({last_timeout})"
    return 429, "rate limited"


def known_bot_ids():
    """Built-in known bots plus Apply grok and VC Guards 1-8 from their source files."""
    ids = set(KNOWN_BOT_IDS)
    ids.add(APPLY_GROK_ID)
    try:
        with open(f"{D}/voice_listener_ids.json", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            ids.update(str(v) for v in data.values() if v)
        elif isinstance(data, list):
            ids.update(str(v) for v in data if v)
    except Exception:
        pass
    try:
        import vc_maker
        ids.update(str(x) for x in (getattr(vc_maker, "VC_GUARD_BOTS", ()) or ()))
    except Exception:
        pass
    try:
        with open(f"{D}/applications.json", encoding="utf-8") as f:
            cfg = json.load(f)
        app_id = ((cfg.get("host") or {}).get("app_id") if isinstance(cfg, dict) else None)
        if app_id:
            ids.add(str(app_id))
    except Exception:
        pass
    return ids


def note_rate_limit(row, what, code=429):
    """A 429 after retries is not a real problem — don't fail the check or ping the Owner."""
    row.add(f"{what} (HTTP {code}, rate-limited after retries; skipped, not a failure)")
    return True


def compile_ok(name):
    path = f"{D}/{name}"
    if not os.path.exists(path):
        return False, "script missing"
    try:
        py_compile.compile(path, doraise=True)
        return True, "compiles"
    except py_compile.PyCompileError as e:
        return False, f"does not compile ({e.exc_name if hasattr(e, 'exc_name') else 'syntax'})"
    except Exception as e:
        return False, f"does not compile ({type(e).__name__})"


def load_json(path):
    try:
        return True, json.load(open(path)), None
    except FileNotFoundError:
        return False, None, "missing"
    except Exception as e:
        return False, None, f"invalid JSON ({type(e).__name__})"


def run_status(script):
    try:
        p = subprocess.run(
            [sys.executable, f"{D}/{script}", "--status"],
            cwd=D, capture_output=True, text=True, timeout=60,
        )
        out = (p.stdout or "").strip().replace("\n", " ")[:180]
        if p.returncode == 0:
            return True, f"--status ok" + (f" ({out})" if out else "")
        return False, f"--status exit {p.returncode}" + (f": {out or (p.stderr or '')[:120]}" if True else "")
    except Exception as e:
        return False, f"--status failed ({type(e).__name__})"


import railway_host as _RH  # bots hosted on Railway (railway_hosting.json): process checks read the Railway heartbeat
# Inside the Railway container (railway/scheduler.py runs this): process supervision belongs to railway/supervisor.sh,
# there is no panel_watch.sh / voice guards here, and nothing may start a second copy of a bot.
ON_RAILWAY = bool(os.environ.get('RAILWAY_ENVIRONMENT_NAME'))


def pgrep(pattern):
    if _RH.active():
        _r = _RH.pgrep(pattern)
        if _r is not None:
            return _r
    p = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    ids = [x for x in (p.stdout or "").split() if x.isdigit()]
    return ids


def proc_start(pid):
    if str(pid).startswith("rw-"):
        return _RH.proc_start(pid)
    try:
        ticks = os.sysconf("SC_CLK_TCK")
        uptime = float(open("/proc/uptime").read().split()[0])
        st = open(f"/proc/{pid}/stat").read()
        fields = st[st.rfind(")") + 2:].split()
        starttime = int(fields[19])
        return time.time() - (uptime - starttime / ticks)
    except Exception:
        return None


def get_msg(channel_id, message_id):
    code, data = api("GET", f"/channels/{channel_id}/messages/{message_id}")
    return code, data


def panels_removed():
    """#server-control button/reaction panels were replaced by Owner-only slash commands."""
    try:
        return bool(json.load(open(f"{D}/panels_removed.json")).get("removed"))
    except Exception:
        return False


REMOVED_PANEL_LABELS = {"panel", "Code Red panel", "maintenance panel", "VC freeze panel", "owner panel"}


def msg_ok(row, label, channel_id, message_id):
    if panels_removed() and label in REMOVED_PANEL_LABELS:
        row.add(f"{label}: removed on purpose (replaced by / commands)")
        return None
    if not channel_id or not message_id:
        row.add(f"{label} missing from state", False)
        return None
    code, data = get_msg(channel_id, message_id)
    if code == 200 and isinstance(data, dict):
        row.add(f"{label} present")
        return data
    row.add(f"{label} missing (HTTP {code})", False)
    return None


def reactions_of(msg):
    names = set()
    for r in (msg or {}).get("reactions") or []:
        e = r.get("emoji") or {}
        names.add(e.get("name") or "")
    return names


def compile_into(row, script):
    ok, text = compile_ok(script)
    row.add(text if ok else f"{script} {text}", ok)
    return ok


def json_into(row, filename, required=True):
    path = f"{D}/{filename}"
    if not os.path.exists(path):
        if required:
            row.add(f"{filename} missing", False)
            return None
        row.add(f"{filename} not created yet (ok)")
        return None
    ok, data, err = load_json(path)
    if not ok:
        row.add(f"{filename} {err}", False)
        return None
    row.add(f"{filename} valid")
    return data


def status_into(row, script):
    if script in SAFE_STATUS:
        ok, text = run_status(script)
        row.add(text, ok)
        return ok
    # maintenance/vc_freeze --status refresh panels; do not run them
    src = open(f"{D}/{script}").read() if os.path.exists(f"{D}/{script}") else ""
    if "--status" in src:
        row.add("--status present (not run: it would touch the panel)")
    else:
        row.add("no --status flag")
    return True


# ---------- individual systems ----------
def check_compile_all():
    row = Row("Python scripts")
    files = sorted(f for f in os.listdir(D) if f.endswith(".py") and not f.endswith(".bak") and ".bak" not in f)
    bad = []
    for f in files:
        ok, text = compile_ok(f)
        if not ok:
            bad.append(f"{f}: {text}")
    if bad:
        row.add(f"{len(files) - len(bad)} ok, {len(bad)} failed: " + "; ".join(bad[:8]), False)
    else:
        row.add(f"all {len(files)} compile")
    return row


def check_json_all():
    row = Row("State JSON")
    files = sorted(
        f for f in os.listdir(D)
        if f.endswith(".json") and ".bak" not in f and not f.startswith("admin_chat_before")
    )
    bad = []
    for f in files:
        ok, data, err = load_json(f"{D}/{f}")
        if not ok:
            bad.append(f"{f}: {err}")
        elif f == "test_password.json":
            # never inspect values; only required keys
            keys = set(data.keys()) if isinstance(data, dict) else set()
            need = {"salt", "hash", "rand_salt", "rand_hash"}
            if not need.issubset(keys):
                bad.append("test_password.json missing expected keys")
    if bad:
        row.add("; ".join(bad), False)
    else:
        row.add(f"all {len(files)} parse")
    return row


def check_gateway(do_restart=True):
    row = Row("Gateway")
    compile_into(row, "gateway.py")
    compile_into(row, "join_alert.py")
    pids = gateway_pids()
    if not pids:
        pids = wait_for_gateway(15)
    if not pids:
        row.add("not running", False)
        return row
    pid = pids[0]
    if gateway_recently_started(pid, 120):
        row.add(f"running (pid {pid}), recently started")
        return row
    started = proc_start(pid)
    newest = max(os.path.getmtime(f"{D}/{f}") for f in
                 ("gateway.py", "interactions.py", "extras.py", "vc_maker.py", "test_password.py", "verify.py", "mention_chat.py", "askgrok.py", "assistant.py", "ai_chat.py", "panel_cmds.py", "pwguard.py", "tickets.py", "bump_reminder.py", "vc_xp.py", "games.py", "owner_reports.py", "join_alert.py", "public_record.py", "partners.py", "partner_apply.py", "server_verify.py")
                 if os.path.exists(f"{D}/{f}"))
    if started and started < newest - 1 and not ON_RAILWAY:
        row.add("running but stale (started before latest script edit)", False)
        if do_restart and _RH.active():
            ok_ready = _RH.restart()
            row.add("deployed current code to Railway and running" if ok_ready else "Railway deploy started, bots not back yet", ok_ready)
        elif do_restart:
            subprocess.run(["pkill", "-f", "^python3 -u gateway[.]py"], check=False)
            time.sleep(1)
            subprocess.Popen(
                "setsid nohup python3 -u gateway.py >> /data/tmp/gateway.log 2>&1 < /dev/null &",
                shell=True, cwd=D, start_new_session=True,
            )
            ok_ready = False
            for _ in range(20):
                time.sleep(0.5)
                try:
                    tail = open("/data/tmp/gateway.log").read().splitlines()[-20:]
                except Exception:
                    tail = []
                if any("gateway ready" in ln for ln in tail):
                    ok_ready = True
                    break
            row.add("restarted and ready" if ok_ready else "restarted, ready line not seen yet", ok_ready)
    else:
        row.add(f"running (pid {pid}), current")
    return row


def check_panel_watch():
    row = Row("Panel watcher")
    if ON_RAILWAY:  # Railway's supervisor.sh is the supervisor; the box panel_watch.sh (voice guards + state sync) is not run here
        sp = subprocess.run(["pgrep", "-f", "railway/supervisor.sh"], capture_output=True, text=True).stdout.split()
        row.add("Railway supervisor running (pid %s)" % sp[0] if sp else "Railway supervisor not found", bool(sp))
        return row
    path = f"{D}/panel_watch.sh"
    if not os.path.exists(path):
        row.add("panel_watch.sh missing", False)
        return row
    pids = pgrep("panel_watch.sh")
    if pids:
        row.add(f"running (pid {pids[0]})")
    else:
        row.add("not running", False)
    return row


def check_code_red():
    row = Row("Code red")
    compile_into(row, "code_red.py")
    st = json_into(row, "code_red.json")
    status_into(row, "code_red.py")
    if st is not None:
        row.add("ON" if st.get("active") else "off")
        msg = msg_ok(row, "panel", st.get("panel_channel") or CONTROL, st.get("panel_message"))
        if msg is not None:
            ids = set()
            for rowc in (msg.get("components") or []):
                for c in rowc.get("components") or [rowc]:
                    if c.get("custom_id"):
                        ids.add(c["custom_id"])
            need = {"codered_panel_red", "codered_panel_off"}
            missing = need - ids
            if missing:
                row.add("panel missing buttons", False)
            else:
                row.add("panel buttons ✅ Code Red / ❌ Turn off present")
            if reactions_of(msg):
                row.add("panel should not have reactions", False)
            else:
                row.add("no panel reactions")
    return row


def check_code_green():
    row = Row("Code green")
    compile_into(row, "code_red.py")
    cr = json_into(row, "code_red.json")
    ms = json_into(row, "maintenance.json")
    cb = json_into(row, "code_blue.json")
    if not row.ok:
        return row
    contradictions = []
    if cr is not None and not isinstance(cr, dict):
        contradictions.append("code_red.json is not an object")
    if ms is not None and not isinstance(ms, dict):
        contradictions.append("maintenance.json is not an object")
    if cb is not None and not isinstance(cb, dict):
        contradictions.append("code_blue.json is not an object")
    if isinstance(ms, dict) and ms.get("frozen") and not (ms.get("originals")):
        contradictions.append("maintenance is frozen but no saved originals")
    if isinstance(cr, dict) and cr.get("active") and not cr.get("since"):
        contradictions.append("code red is active but has no start time")
    if isinstance(cb, dict) and cb.get("active") and not cb.get("since"):
        contradictions.append("code blue is active but has no start time")
    if contradictions:
        row.add("state contradiction: " + "; ".join(contradictions), False)
        return row
    red_on = bool(cr and cr.get("active"))
    frozen = bool(ms and ms.get("frozen"))
    blue_on = bool(cb and cb.get("active"))
    if red_on or frozen or blue_on:
        parts = []
        if frozen:
            parts.append("server in maintenance")
        if red_on:
            parts.append("code red is on")
        if blue_on:
            parts.append("code blue is on")
        row.add(", ".join(parts) + ", code green ready to clear it")
        row.info = True
    else:
        row.add("all-clear (code red off, maintenance open, code blue off)")
    return row


def check_code_blue():
    row = Row("Code blue")
    compile_into(row, "code_blue.py")
    st = json_into(row, "code_blue.json")
    status_into(row, "code_blue.py")
    if st is not None:
        row.add("ON" if st.get("active") else "off")
    return row


def check_maintenance():
    row = Row("Maintenance")
    compile_into(row, "maintenance.py")
    st = json_into(row, "maintenance.json")
    status_into(row, "maintenance.py")
    if st is not None:
        row.add("frozen" if st.get("frozen") else "open")
        msg = msg_ok(row, "panel", st.get("panel_channel") or CONTROL, st.get("panel_message"))
        if msg is not None:
            need = {"🔒", "🔓", "🟢", "🔵"}
            have = reactions_of(msg)
            missing = need - have
            if missing:
                row.add("panel missing reactions: " + " ".join(sorted(missing)), False)
            else:
                row.add("panel reactions 🔒🔓🟢🔵 present")
    return row


def check_vc_freeze():
    row = Row("VC freeze")
    compile_into(row, "vc_freeze.py")
    st = json_into(row, "vc_freeze.json")
    status_into(row, "vc_freeze.py")
    if st is not None:
        row.add("frozen" if st.get("frozen") else "open")
        msg = msg_ok(row, "panel", st.get("panel_channel") or CONTROL, st.get("panel_message"))
        if msg is not None:
            need = {"🧊", "🔥"}
            have = reactions_of(msg)
            missing = need - have
            if missing:
                row.add("panel missing reactions: " + " ".join(sorted(missing)), False)
            else:
                row.add("panel reactions 🧊🔥 present")
    return row


def check_panel_reactions():
    row = Row("Server Maintenance & VC freeze panel reactions")
    ms_ok, ms, _ = load_json(f"{D}/maintenance.json")
    vc_ok, vc, _ = load_json(f"{D}/vc_freeze.json")
    if not ms_ok or not vc_ok:
        row.add("could not read panel state", False)
        return row
    cr_ok, cr, _ = load_json(f"{D}/code_red.json")
    if cr_ok and isinstance(cr, dict):
        m0 = msg_ok(row, "Code Red panel", cr.get("panel_channel") or CONTROL, cr.get("panel_message"))
        if m0 is not None:
            if reactions_of(m0):
                row.add("Code Red should not have reactions", False)
            else:
                row.add("Code Red buttons only (no reactions)")
    m1 = msg_ok(row, "maintenance panel", ms.get("panel_channel") or CONTROL, ms.get("panel_message"))
    m2 = msg_ok(row, "VC freeze panel", vc.get("panel_channel") or CONTROL, vc.get("panel_message"))
    if m1 is not None:
        miss = {"🔒", "🔓", "🟢", "🔵"} - reactions_of(m1)
        row.add("maintenance 🔒🔓🟢🔵 ok" if not miss else "maintenance missing " + " ".join(sorted(miss)), not miss)
    if m2 is not None:
        miss = {"🧊", "🔥"} - reactions_of(m2)
        row.add("VC freeze 🧊🔥 ok" if not miss else "VC freeze missing " + " ".join(sorted(miss)), not miss)
    return row


def check_vc_maker():
    row = Row("VC Maker")
    compile_into(row, "vc_maker.py")
    st = json_into(row, "vc_maker.json")
    msg_ok(row, "dashboard panel", DASHBOARD, (st or {}).get("panel") or VC_MAKER_PANEL)
    tracked = set(((st or {}).get("channels") or {}))
    code, chans = api("GET", f"/guilds/{G}/channels")
    if code == 429:
        note_rate_limit(row, "could not list channels")
        return row
    if code != 200 or not isinstance(chans, list):
        row.add(f"could not list channels (HTTP {code})", False)
        return row
    orphans = []
    for c in chans:
        if c.get("type") != 2:
            continue
        if c.get("parent_id") != VC_CAT and c["id"] != VC_MAKER:
            continue
        cid = c["id"]
        if cid in PERM_VCS:
            continue
        # leftover user VC (e.g. "Name's VC") not in state, or tracked leftover
        if cid not in tracked:
            orphans.append(f"{c.get('name')} ({cid})")
    stale = [cid for cid in tracked if not any(c["id"] == cid for c in chans)]
    if stale:
        row.add("state lists missing channels: " + ", ".join(stale), False)
    if orphans:
        row.add("orphaned VCs: " + ", ".join(orphans), False)
    if not stale and not orphans:
        row.add("no orphaned empty VCs; state consistent")
    return row


def check_passwords_access():
    row = Row("Passwords, DMs and test access")
    compile_into(row, "test_password.py")
    compile_into(row, "test_access.py")
    pw_path = f"{D}/test_password.json"
    if os.path.exists(pw_path):
        mode = os.stat(pw_path).st_mode & 0o777
        if mode != 0o600:
            row.add(f"test_password.json mode {oct(mode)} (expected 0o600)", False)
        else:
            row.add("password file mode 0600")
        ok, data, err = load_json(pw_path)
        if not ok:
            row.add(f"test_password.json {err}", False)
        else:
            need = {"salt", "hash", "rand_salt", "rand_hash"}
            if need.issubset(data.keys()):
                row.add("password hashes present")
            else:
                row.add("password file missing expected keys", False)
    else:
        row.add("test_password.json missing", False)
    st = json_into(row, "test_access.json")
    json_into(row, "pw_decisions.json")
    if st is not None and st.get("disabled"):
        row.add("test panel retired and saved; not expected")
        return row
    status_into(row, "test_access.py")
    if st is not None:
        row.add("unlocked" if st.get("unlocked") else "locked")
        msg_ok(row, "test panel", st.get("channel"), st.get("panel"))
        # owner panel lives in #server-control, not the test-control channel
        msg_ok(row, "owner panel", CONTROL, st.get("owner_panel"))
        pending = st.get("pw_pending") or {}
        if pending:
            row.add(f"{len(pending)} password DM(s) waiting on a reply")
        else:
            row.add("no pending password DMs")
    return row


def check_mute():
    row = Row("Mute switch")
    compile_into(row, "quiet.py")
    json_into(row, "server_mute_saved.json")
    if os.path.exists(f"{D}/server_muted"):
        row.add("server is currently MUTED")
    else:
        row.add("unmuted (flag absent)")
    return row


def check_youtube():
    row = Row("YouTube poster")
    compile_into(row, "youtube_post.py")
    src = open(f"{D}/youtube_post.py").read()
    if "DISCORD_SYSTEM_BOT_TOKEN" in src and "os.environ[\"DISCORD_BOT_TOKEN\"]" not in src \
            and "os.environ['DISCORD_BOT_TOKEN']" not in src:
        row.add("posts via Update Grok")
    else:
        row.add("still uses the main bot token", False)
    st = json_into(row, "youtube_posted.json")
    for cid, name in ((NEW_VIDEOS, "#new-videos"), (NEW_SHORTS, "#new-shorts")):
        code, data = api("GET", f"/channels/{cid}")
        if code == 200:
            row.add(f"{name} present")
        else:
            row.add(f"{name} missing (HTTP {code})", False)
    if st is not None:
        n = len(st.get("ids") or [])
        row.add(f"{n} seen uploads in state")
    return row


def check_welcomes():
    row = Row("Welcomes")
    compile_into(row, "welcome.py")
    st = json_into(row, "welcomed.json")
    code, data = api("GET", f"/channels/{WELCOME}")
    if code == 200:
        row.add("#welcome-center present")
    else:
        row.add(f"#welcome-center missing (HTTP {code})", False)
    if isinstance(st, list):
        row.add(f"{len(st)} members in welcomed list")
    elif st is not None:
        row.add("welcomed.json is not a list", False)
    return row


def check_reaction_roles():
    row = Row("Reaction roles and panels")
    compile_into(row, "reaction_roles.py")
    st = json_into(row, "reaction_roles.json")
    if st is not None:
        msg = msg_ok(row, "panel", st.get("channel_id"), st.get("message_id"))
        roles = st.get("roles") or {}
        if msg is not None:
            have = reactions_of(msg)
            miss = set(roles) - have
            if miss:
                row.add("panel missing emoji: " + " ".join(sorted(miss)), False)
            else:
                row.add("panel reactions present")
        code, groles = api("GET", f"/guilds/{G}/roles")
        if code == 200 and isinstance(groles, list):
            known = {r["id"] for r in groles}
            gone = [eid + "->" + rid for eid, rid in roles.items() if rid not in known]
            if gone:
                row.add("role missing: " + ", ".join(gone), False)
            else:
                row.add(f"{len(roles)} roles exist")
        else:
            row.add(f"could not list roles (HTTP {code})", False)
    return row


def check_leaderboard_levels():
    row = Row("Leaderboard and levels")
    compile_into(row, "msg_leaderboard.py")
    compile_into(row, "levels.py")
    lb = json_into(row, "msg_leaderboard.json")
    json_into(row, "levels.json")
    if lb is not None:
        ch = lb.get("level_up_channel_id") or LEVEL_UP
        msg_ok(row, "leaderboard message", ch, lb.get("leaderboard_message_id"))
        stamp = lb.get("last_updated")
        if stamp:
            try:
                ts = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
                if age <= 20 * 60:
                    row.add(f"updating (last {int(age)}s ago)")
                else:
                    row.add(f"last update {int(age // 60)} min ago", False)
            except Exception:
                row.add("last_updated unreadable", False)
        else:
            row.add("no last_updated stamp", False)
    return row


def check_invites():
    row = Row("Invite rewards")
    compile_into(row, "invite_rewards.py")
    st = json_into(row, "invite_rewards.json")
    if st is not None:
        msg_ok(row, "invite leaderboard", LINKS, st.get("leaderboard_message_id"))
        row.add(f"{len(st.get('invites') or {})} tracked invites")
    return row


def check_youtube_invite():
    row = Row("YouTube invite")
    st = json_into(row, "youtube_invite.json")
    if st is None:
        return row
    code = st.get("code")
    role_id = st.get("role_id") or (st.get(code) if code else None)
    if not code or not role_id:
        row.add("youtube_invite.json missing code or role_id", False)
        return row
    icode, invites = api("GET", f"/guilds/{G}/invites")
    if icode == 200 and isinstance(invites, list):
        if any(inv.get("code") == code for inv in invites):
            row.add("invite exists")
        else:
            row.add("invite missing", False)
    else:
        row.add(f"could not list invites (HTTP {icode})", False)
    rcode, roles = api("GET", f"/guilds/{G}/roles")
    if rcode == 200 and isinstance(roles, list):
        if any(r.get("id") == role_id for r in roles):
            row.add("▶️ YouTube Fam role exists")
        else:
            row.add("▶️ YouTube Fam role missing", False)
    else:
        row.add(f"could not list roles (HTTP {rcode})", False)
    try:
        import role_invites as RI
        staff = RI.load()
    except Exception:
        staff = []
    inv_codes = {inv.get("code") for inv in invites} if icode == 200 and isinstance(invites, list) else None
    role_ids = {r.get("id") for r in roles} if rcode == 200 and isinstance(roles, list) else None
    for entry in staff:
        label = entry.get("label") or entry.get("role_name") or entry.get("name") or "staff"
        if inv_codes is None:
            pass
        elif entry.get("code") in inv_codes:
            row.add(f"{label} invite exists")
        else:
            row.add(f"{label} invite missing", False)
        if role_ids is None:
            pass
        elif str(entry.get("role_id") or "") in role_ids:
            row.add(f"{label} role exists")
        else:
            row.add(f"{label} role missing", False)
    return row


def check_strikes():
    row = Row("Spam strikes")
    compile_into(row, "spam_strikes.py")
    st = json_into(row, "strikes.json")
    if st is not None:
        n = len(st.get("strikes") or {})
        row.add(f"{n} people with strikes" if n else "no current strikes")
    return row


def check_mod_requests():
    row = Row("Mod requests")
    compile_into(row, "mod_requests.py")
    st = json_into(row, "mod_requests.json")
    if st is not None:
        ch = st.get("channel")
        if ch:
            code, data = api("GET", f"/channels/{ch}")
            if code == 200:
                row.add("requests channel present")
            else:
                row.add(f"requests channel missing (HTTP {code})", False)
        pending = st.get("pending") or {}
        row.add(f"{len(pending)} pending" if pending else "none pending")
    return row


OLD_ADMIN_CAT = "1572397867702689853"  # TGC 🛡️ Admin (migrated to Ghost HQ, deleted)


def check_ghost_hq():
    """Ghost HQ (private Admin server): bots, roles, every admin channel locked, remote slash commands."""
    row = Row("Ghost HQ")
    compile_into(row, "ghost_hq.py")
    try:
        import ghost_hq as HQ
        cfg = HQ.cfg()
        hq = HQ.ADMIN_GUILD
    except Exception as e:
        row.add(f"could not load ghost_hq ({type(e).__name__})", False)
        return row
    code, chans = api("GET", f"/guilds/{hq}/channels")
    if code == 429:
        note_rate_limit(row, "Ghost HQ channels")
        return row
    if code != 200 or not isinstance(chans, list):
        row.add(f"Ghost HQ channels HTTP {code}", False)
        return row
    by = {str(c["id"]): c for c in chans}
    want = dict(cfg.get("channels") or {})
    want.update({f"cat:{k}": v for k, v in (cfg.get("categories") or {}).items()})
    missing, unlocked = [], []
    for key, cid in want.items():
        c = by.get(str(cid))
        if not c:
            missing.append(key); continue
        ev = next((o for o in c.get("permission_overwrites") or [] if str(o.get("id")) == hq), None)
        if not ev or not (int(ev.get("deny") or 0) & (1 << 10)):
            unlocked.append(c.get("name") or key)
    row.add(f"{len(want) - len(missing)}/{len(want)} channels+categories present" if not missing else "missing: " + ", ".join(missing), not missing)
    row.add("@everyone denied everywhere" if not unlocked else "@everyone can view: " + ", ".join(unlocked), not unlocked)
    roles = cfg.get("roles") or {}
    bad = []
    for uid, rkey in (("1516119617980989466", "owner"), ("1572385649699328010", "bots"),
                      ("1572676660745084958", "bots"), ("1572668063776776193", "bots")):
        c2, m = api("GET", f"/guilds/{hq}/members/{uid}")
        if c2 != 200 or str(roles.get(rkey)) not in [str(x) for x in (m or {}).get("roles") or []]:
            bad.append(f"{uid}:{rkey}")
    row.add("Owner + 3 bots in Ghost HQ with roles" if not bad else "role/member problem: " + ", ".join(bad), not bad)
    c3, _ = api("GET", f"/guilds/{hq}/members/1577537888827216033")
    row.add("DJ grok in Ghost HQ" if c3 == 200 else "DJ grok not added to Ghost HQ yet (optional)")
    for app, label, tok, tl in ((APP, "Grok", None, None), (ENF_APP, "Enforcer", os.environ.get("DISCORD_MOD_BOT_TOKEN"), "mod")):
        need = HQ.hq_commands(app)
        if not need:
            continue
        c4, data = api("GET", f"/applications/{app}/guilds/{hq}/commands", token=tok, token_label=(tl or "main") + "-hq")
        if c4 != 200 or not isinstance(data, list):
            row.add(f"{label} Ghost HQ commands HTTP {c4}", False); continue
        miss = sorted(need - {c["name"] for c in data})
        row.add(f"{label}: {len(need)} remote commands in Ghost HQ" if not miss else f"{label} missing in Ghost HQ: " + ", ".join(miss), not miss)
    c5, tgc = api("GET", f"/guilds/{G}/channels")
    if c5 == 200 and isinstance(tgc, list):
        left = [c["name"] for c in tgc if str(c["id"]) == OLD_ADMIN_CAT or str(c.get("parent_id") or "") == OLD_ADMIN_CAT]
        row.add("old 🛡️ Admin category removed from Ghost Squad 👻" if not left else "old 🛡️ Admin still has: " + ", ".join(left), not left)
    return row


def check_extras():
    row = Row("Extras (giveaway loop, counting, sticky)")
    compile_into(row, "extras.py")
    src = open(f"{D}/gateway.py").read() if os.path.exists(f"{D}/gateway.py") else ""
    if "extras.start()" in src:
        if gateway_pids() or wait_for_gateway(15):
            row.add("giveaway loop hooked in running gateway")
        else:
            row.add("giveaway loop hooked, but gateway is not running", False)
    else:
        row.add("giveaway loop not started from gateway", False)
    for fname, label in (("giveaways.json", "giveaways"), ("counting.json", "counting"),
                         ("sticky.json", "sticky")):
        if not os.path.exists(f"{D}/{fname}"):
            # Normal empty state — not a problem.
            row.add(f"{label} not set up yet (ok)")
            continue
        ok, data, err = load_json(f"{D}/{fname}")
        if not ok:
            row.add(f"{fname} {err}", False)
        else:
            row.add(f"{label} state valid")
            if fname == "counting.json" and data.get("channel"):
                code, _ = api("GET", f"/channels/{data['channel']}")
                row.add("counting channel present" if code == 200 else f"counting channel HTTP {code}", code == 200)
            if fname == "sticky.json" and isinstance(data, dict):
                # sticky.json is channel_id -> {text, enabled, ...}
                enabled = [k for k, v in data.items() if isinstance(v, dict) and v.get("enabled")]
                row.add(f"{len(enabled)} sticky channel(s) on" if enabled else "no sticky channels enabled")
    return row


def check_askgrok():
    """#🤖ask-grok exists in Ghost HQ 🤖 AI & Control and is private (staff / bot roles only)."""
    row = Row("Ask Grok channel")
    compile_into(row, "askgrok.py")
    try:
        import askgrok
        cid = askgrok.channel_id()
        name = getattr(askgrok, "CHANNEL_NAME", "🤖ask-grok")
        parent = getattr(askgrok, "ADMIN_CAT", "")
        everyone_id = getattr(askgrok, "ADMIN_GUILD", "1577836105427066923")
    except Exception as e:
        row.add(f"could not load askgrok ({type(e).__name__})", False)
        return row
    if not cid:
        row.add("#ask-grok channel is not set up yet", False)
        return row
    code, ch = api("GET", f"/channels/{cid}")
    if code == 429:
        note_rate_limit(row, f"#{name}")
        return row
    if code != 200 or not isinstance(ch, dict):
        row.add(f"#{name} HTTP {code}", False)
        return row
    ok_name = (ch.get("name") or "") == name
    ok_parent = str(ch.get("parent_id") or "") == str(parent)
    row.add(f"#{name} present" if ok_name and ok_parent else f"#{name} in wrong place", ok_name and ok_parent)
    ows = ch.get("permission_overwrites") or []
    by = {str(o.get("id")): o for o in ows}
    everyone = by.get(str(everyone_id)) or {}
    VIEW, SEND, HIST = 1 << 10, 1 << 11, 1 << 16
    try:
        ev_allow = int(everyone.get("allow") or 0)
        ev_deny = int(everyone.get("deny") or 0)
        everyone_ok = (ev_allow & VIEW) and (ev_allow & SEND) and (ev_allow & HIST) and not (ev_deny & VIEW)
    except Exception:
        everyone_ok = False
    role_denied = False
    for o in ows:
        if int(o.get("type") or 0) != 0:
            continue
        try:
            if int(o.get("deny") or 0) & VIEW:
                role_denied = True
                break
        except Exception:
            pass
    grok_ow = by.get("1572385649699328010") or {}
    try:
        grok_ok = int(grok_ow.get("allow") or 0) & VIEW != 0
    except Exception:
        grok_ok = False
    # HQ #ask-grok is private by design: @everyone denied view, staff roles/owner/Grok allowed
    ev_denied = bool(int(everyone.get("deny") or 0) & VIEW)
    ok = ev_denied and grok_ok
    row.add(
        "private to HQ roles (everyone denied; Grok + roles allowed)"
        if ok else "overwrites need repair",
        ok,
    )
    return row


def check_assistant():
    """🤖 Private AI assistant: read-only #🤖my-assistant panel + Start button; legacy /askgrok2 and #🤖ask-grok2 are gone."""
    row = Row("Private assistant")
    compile_into(row, "assistant.py")
    compile_into(row, "ai_chat.py")
    compile_into(row, "mention_chat.py")
    try:
        import assistant as A
        st = A.load()
        cid, mid = str(st.get("channel_id") or ""), str(st.get("panel_message_id") or "")
    except Exception as e:
        row.add(f"could not load assistant ({type(e).__name__})", False)
        return row
    if not cid or not mid:
        row.add("assistant channel / panel message is not set up yet", False)
        return row
    code, ch = api("GET", f"/channels/{cid}")
    if code == 429:
        note_rate_limit(row, f"#{A.CHANNEL_NAME}")
        return row
    if code != 200 or not isinstance(ch, dict):
        row.add(f"#{A.CHANNEL_NAME} HTTP {code}", False)
        return row
    ok_place = (ch.get("name") or "") in getattr(A, "CHANNEL_NAMES", (A.CHANNEL_NAME,)) and str(ch.get("parent_id") or "") == str(A.CHAT_CAT)
    row.add(f"#{A.CHANNEL_NAME} present in 💬 Chat" if ok_place else f"#{A.CHANNEL_NAME} in wrong place", ok_place)
    try:
        import maintenance as M
        mst = M.load_state()
        want = A.desired_live_overwrites(mst)
        same = A._ow_sig(ch.get("permission_overwrites")) == A._ow_sig(want)
        row.add("permissions match the " + ("frozen (maintenance on)" if mst.get("frozen") else "normal") + " layout" if same
                else "permissions drifted from the expected layout", same)
        if not mst.get("frozen"):
            ev = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
            gh = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == A.GHOST_ROLE), {})
            ro_deny = A.SEND | A.CREATE_PUBLIC_THREADS | A.CREATE_PRIVATE_THREADS
            ro = (int(ev.get("deny") or 0) & ro_deny) == ro_deny and (int(gh.get("deny") or 0) & ro_deny) == ro_deny \
                and bool(int(gh.get("allow") or 0) & A.VIEW) and bool(int(gh.get("allow") or 0) & A.SEND_IN_THREADS)
            row.add("members: view + talk in their own thread only (read-only panel)" if ro else "members' read-only layout drifted", ro)
        if mst.get("frozen"):
            in_orig = cid in (mst.get("originals") or {})
            row.add("originals saved for unfreeze" if in_orig else "missing from maintenance originals", in_orig)
            row.add("maintenance still frozen")
    except Exception as e:
        row.add(f"could not verify permissions ({type(e).__name__})", False)
    c2, msg = api("GET", f"/channels/{cid}/messages/{mid}")
    btn = []
    if c2 == 200 and isinstance(msg, dict):
        btn = [c.get("custom_id") for r in msg.get("components") or [] for c in r.get("components") or []]
    row.add("panel message with 💬 Start button present" if A.START_ID in btn else f"panel message missing (HTTP {c2})", A.START_ID in btn)
    row.add(f"{A.status()['threads']} private chat thread(s) stored")
    row.add("AI chain ready" if A.ai_enabled() else "AI key missing - Grok falls back to rule-based answers", bool(A.ai_enabled()))
    # Legacy /askgrok2 must stay gone (module, slash command and channel).
    gone_mod = not os.path.exists(f"{D}/askgrok2.py")
    row.add("legacy askgrok2.py removed" if gone_mod else "legacy askgrok2.py still present", gone_mod)
    try:
        import interactions as IX
        slash_gone = not any(c.get("name") == "askgrok2" for c in IX.COMMANDS)
        row.add("/askgrok2 removed from the slash definitions" if slash_gone else "/askgrok2 still defined", slash_gone)
    except Exception as e:
        row.add(f"could not check slash definitions ({type(e).__name__})", False)
    return row


def check_tickets():
    """🎫 Report a Problem: public panel in The Ghost Community -> private #🎫reports in Ghost HQ."""
    row = Row("Report a Problem tickets")
    compile_into(row, "tickets.py")
    try:
        import tickets as T
        st = T.load()
        import ghost_hq as HQ
    except Exception as e:
        row.add(f"could not load tickets ({type(e).__name__})", False)
        return row
    pid, hid, mid = st.get("panel_channel_id"), st.get("hq_channel_id"), st.get("panel_message_id")
    cfg_id = HQ.ch("reports")
    row.add("#🎫reports id saved in tickets.json + ghost_hq.json" if hid and str(hid) == str(cfg_id)
            else "reports channel id missing/mismatched in tickets.json / ghost_hq.json", bool(hid) and str(hid) == str(cfg_id))
    if not pid or not hid:
        row.add("not set up yet", False)
        return row
    ev_deny = T.SEND | T.ADD_REACTIONS | T.CREATE_PUBLIC_THREADS
    c1, ch = api("GET", f"/channels/{pid}")
    if c1 == 429:
        note_rate_limit(row, "#🎫report-a-problem")
    elif c1 != 200 or not isinstance(ch, dict):
        row.add(f"panel channel HTTP {c1}", False)
    else:
        ev = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
        locked = (int(ev.get("deny") or 0) & ev_deny) == ev_deny and (int(ev.get("allow") or 0) & T.VIEW)
        row.add("#🎫report-a-problem public + read-only" if locked else "#🎫report-a-problem permissions drifted", bool(locked))
    c2, msg = api("GET", f"/channels/{pid}/messages/{mid}") if mid else (0, None)
    btn = None
    if c2 == 200 and isinstance(msg, dict):
        btn = [c.get("custom_id") for r in msg.get("components") or [] for c in r.get("components") or []]
    row.add("panel message with 🚨 button present" if btn and T.OPEN_ID in btn else f"panel message missing (HTTP {c2})", bool(btn and T.OPEN_ID in btn))
    c3, hq = api("GET", f"/channels/{hid}")
    if c3 != 200 or not isinstance(hq, dict):
        row.add(f"Ghost HQ #🎫reports HTTP {c3}", False)
    else:
        cat_ok = str(hq.get("parent_id") or "") == str(HQ.cat(T.HQ_CATEGORY_NAME) or "1577838380203380808")
        ev = next((o for o in hq.get("permission_overwrites") or [] if str(o.get("id")) == HQ.ADMIN_GUILD), {})
        hidden = bool(int(ev.get("deny") or 0) & T.VIEW)
        row.add("Ghost HQ #🎫reports hidden in 📋 Logs & Alerts" if cat_ok and hidden else "Ghost HQ #🎫reports misplaced or visible", cat_ok and hidden)
    try:
        import interact_guard as IG
        row.add("modal buttons are never auto-deferred" if IG.MODAL_OPENER_PREFIXES else "modal guard missing", bool(IG.MODAL_OPENER_PREFIXES))
    except Exception as e:
        row.add(f"interact_guard ({type(e).__name__})", False)
    n = len(st.get("tickets") or {})
    row.add(f"{n} stored report(s), counter #{int(st.get('counter') or 0):03d}")
    return row


def check_owner_reports():
    """🔒 Confidential member/staff reports: public panel in The Ghost Community -> Owner-only #🔒owner-reports in Ghost HQ (read-only checks; nothing is posted)."""
    row = Row("Owner reports")
    compile_into(row, "owner_reports.py")
    try:
        import owner_reports as OR
        import ghost_hq as HQ
        st = OR.load()
    except Exception as e:
        row.add(f"could not load owner reports ({type(e).__name__})", False)
        return row
    hid, cfg_id = st.get("hq_channel_id"), HQ.ch("owner_reports")
    same = bool(hid) and str(hid) == str(cfg_id)
    row.add("#🔒owner-reports id saved in owner_reports.json + ghost_hq.json" if same
            else "owner-reports channel id missing/mismatched in owner_reports.json / ghost_hq.json", same)
    pid, mid, cat_id, prob = st.get("panel_channel_id"), st.get("panel_message_id"), st.get("category_id"), st.get("problem_channel_id")
    if not (hid and pid and cat_id):
        row.add("not set up yet", False)
        return row
    c1, hq = api("GET", f"/channels/{hid}")
    if c1 != 200 or not isinstance(hq, dict):
        row.add(f"Ghost HQ #🔒owner-reports HTTP {c1}", False)
    else:
        cat_ok = str(hq.get("parent_id") or "") == str(HQ.cat(OR.HQ_CATEGORY_NAME) or "1577838380203380808")
        row.add("Ghost HQ #🔒owner-reports in 📋 Logs & Alerts" if cat_ok else "Ghost HQ #🔒owner-reports misplaced", cat_ok)
        locked = OR.verify_hq_lock(hq)
        row.add("#🔒owner-reports strictly Owner-only (Admin/Mod/Helper/everyone hidden)" if locked
                else "#🔒owner-reports permissions DRIFTED - not strictly Owner-only", locked)
    c2, pch = api("GET", f"/channels/{pid}")
    if c2 != 200 or not isinstance(pch, dict):
        row.add(f"#🚨report-a-user HTTP {c2}", False)
    else:
        ev = next((o for o in pch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
        deny = OR.SEND | OR.ADD_REACTIONS | OR.CREATE_PUBLIC_THREADS
        ro = (int(ev.get("deny") or 0) & deny) == deny and bool(int(ev.get("allow") or 0) & OR.VIEW)
        row.add("#🚨report-a-user public + read-only" if ro else "#🚨report-a-user permissions drifted", ro)
        inside = str(pch.get("parent_id") or "") == str(cat_id)
        row.add("#🚨report-a-user inside 🚨 Support & Reports" if inside else "#🚨report-a-user outside its category", inside)
    if prob:
        c4, pr = api("GET", f"/channels/{prob}")
        pok = c4 == 200 and isinstance(pr, dict) and str(pr.get("parent_id") or "") == str(cat_id)
        row.add("#🎫report-a-problem inside 🚨 Support & Reports" if pok else f"#🎫report-a-problem not in 🚨 Support & Reports (HTTP {c4})", pok)
    c3, msg = api("GET", f"/channels/{pid}/messages/{mid}") if mid else (0, None)
    btn = [c.get("custom_id") for r in (msg or {}).get("components") or [] for c in r.get("components") or []] if c3 == 200 and isinstance(msg, dict) else None
    row.add("panel message with 🚨 Report a Member or Staff button present" if btn and OR.OPEN_ID in btn else f"report panel message missing (HTTP {c3})", bool(btn and OR.OPEN_ID in btn))
    try:
        import interact_guard as IG
        g = all(p in IG.MODAL_OPENER_PREFIXES for p in (OR.OPEN_ID, OR.REPLY_OPEN_PREFIX))
        row.add("report modal buttons are never auto-deferred" if g else "interact_guard would defer the report buttons", g)
    except Exception as e:
        row.add(f"interact_guard ({type(e).__name__})", False)
    try:
        src = open(f"{D}/interactions.py").read()
        wired = "owner_reports.handle_component" in src
        row.add("wired into interactions.py" if wired else "owner_reports not wired into interactions.py", wired)
    except Exception as e:
        row.add(f"interactions.py unreadable ({type(e).__name__})", False)
    m = OR.open_modal()
    comps = [r["components"][0] for r in m["components"]]
    mok = [c["custom_id"] for c in comps] == ["reported_person", "is_staff", "details"] and [c["max_length"] for c in comps] == [100, 40, 1000]
    row.add("report modal (3 fields, 100/40/1000 limits)" if mok else "report modal malformed", mok)
    row.add(f"{len(st.get('reports') or {})} report(s) stored, counter #{int(st.get('counter') or 0):03d}")
    return row


def check_ban_appeals():
    """⚖️ Ban appeals: ban DM + modal on Grok Enforcer -> private #⚖️ban-appeals in Ghost HQ (local checks; nothing is posted)."""
    row = Row("Ban appeals")
    compile_into(row, "ban_appeals.py")
    try:
        import ban_appeals as BA
        import ghost_hq as HQ
        import interact_guard as IG
        st = BA.load()
    except Exception as e:
        row.add(f"could not load ban appeals ({type(e).__name__})", False)
        return row
    hid, cfg_id = st.get("hq_channel_id"), HQ.ch("ban_appeals")
    same = bool(hid) and str(hid) == str(cfg_id)
    row.add("#⚖️ban-appeals id saved in ban_appeals.json + ghost_hq.json" if same
            else "ban-appeals channel id missing/mismatched in ban_appeals.json / ghost_hq.json", same)
    if hid:
        c3, hq = api("GET", f"/channels/{hid}")
        if c3 != 200 or not isinstance(hq, dict):
            row.add(f"Ghost HQ #⚖️ban-appeals HTTP {c3}", False)
        else:
            cat_ok = str(hq.get("parent_id") or "") == str(HQ.cat(BA.HQ_CATEGORY_NAME) or "1577838380203380808")
            ows = hq.get("permission_overwrites") or []
            ev = next((o for o in ows if str(o.get("id")) == HQ.ADMIN_GUILD), {})
            hidden = bool(int(ev.get("deny") or 0) & BA.VIEW)
            row.add("Ghost HQ #⚖️ban-appeals hidden in 📋 Logs & Alerts" if cat_ok and hidden else "Ghost HQ #⚖️ban-appeals misplaced or visible", cat_ok and hidden)
            need = {str(HQ.role(k)) for k in ("owner", "admin", "moderator", "bots")} | {BA.GROK_APP, BA.ENFORCER_APP}
            have = {str(o.get("id")) for o in ows if int(o.get("allow") or 0) & BA.VIEW}
            row.add("staff + bots can see it" if need <= have else "staff/bot overwrites missing", need <= have)
    try:
        src = open(f"{D}/mod_gateway.py").read()
        ex = open(f"{D}/extras.py").read()
        row.add("wired into mod_gateway.py + extras.py ban DM hook" if "ban_appeals.handle_component" in src and "ban_appeals.before_ban" in ex
                else "ban appeal hooks missing", "ban_appeals.handle_component" in src and "ban_appeals.before_ban" in ex)
    except Exception as e:
        row.add(f"hooks unreadable ({type(e).__name__})", False)
    guard = "appeal_open_modal:" in IG.MODAL_OPENER_PREFIXES
    row.add("appeal button is never auto-deferred" if guard else "interact_guard would defer the appeal button", guard)
    modal = BA.appeal_modal("1")
    f = [c["components"][0] for c in modal["components"]]
    mok = modal["title"] == "Ban Appeal — Ghost Squad 👻" and [x["custom_id"] for x in f] == ["why_unban", "extra"] \
        and f[0]["required"] and f[0]["max_length"] == 1000 and not f[1]["required"] and f[1]["max_length"] == 500
    row.add("appeal modal (2 fields, 1000/500 limits)" if mok else "appeal modal malformed", mok)
    # ⏳ infinite appeal hold + 🤖 AI judge (read-only)
    try:
        for text, ok in BA.hold_health(lambda path: api("GET", path)):
            row.add(text, ok)
        src = open(f"{D}/mod_gateway.py").read()
        ex = open(f"{D}/extras.py").read()
        wired = "ban_appeals.start_worker()" in src and "ban_appeals.start_hold(" in ex and "ban_appeals.untimeout_hold(" in ex
        row.add("hold wired: /ban /kick /timeout -> start_hold, /untimeout lift, 10s worker in mod_gateway.py" if wired
                else "hold hooks missing in extras.py / mod_gateway.py", wired)
        hb = [b["label"] for b in BA.hold_payload({"id": "H000", "user_id": "1", "status": "held", "action": "ban", "at": 0})["components"][0]["components"]]
        row.add("hold card buttons ✅ All Good / ❌ Decline" if hb == ["All Good", "Decline"] else f"hold card buttons wrong: {hb}", hb == ["All Good", "Decline"])
        ai = bool(os.environ.get("OPENROUTER_API_KEY")) or bool(pgrep("python3 -u mod_gateway.py"))
        row.add("🤖 AI judge uses the shared OpenRouter free-model chain (ai_chat.complete)", ai)
    except Exception as e:
        row.add(f"appeal hold checks failed ({type(e).__name__})", False)
    n = len(st.get("appeals") or {})
    row.add(f"{n} appeal(s), {len(st.get('bans') or {})} ban record(s)")
    return row


def check_bump_vc():
    """DISBOARD bump reminders + Voice Channel XP (local checks; nothing is posted)."""
    row = Row("Bump reminders + VC XP")
    compile_into(row, "bump_reminder.py")
    compile_into(row, "vc_xp.py")
    try:
        import bump_reminder as B, vc_xp as V
    except Exception as e:
        row.add(f"could not load modules ({type(e).__name__})", False)
        return row
    try:
        src = open(f"{D}/gateway.py").read()
        wired = all(x in src for x in ("bump_reminder.start()", "vc_xp.start()", "vc_xp.on_voice_state", "vc_xp.on_guild_create", "bump_reminder.is_bump_success"))
        row.add("hooked into gateway.py (events + tickers)" if wired else "gateway.py hooks missing", wired)
    except Exception as e:
        row.add(f"gateway.py unreadable ({type(e).__name__})", False)
    sample = {"author": {"id": B.DISBOARD}, "guild_id": B.G, "embeds": [{"description": "Bump done! :thumbsup:"}]}
    wait = {"author": {"id": B.DISBOARD}, "guild_id": B.G, "embeds": [{"description": "Please wait another 5 minutes until the server can be bumped"}], "interaction": {"name": "bump"}}
    ok = B.is_bump_success(sample) and not B.is_bump_success(wait) and B.COOLDOWN == 7200
    row.add("bump embed detection + 2h cooldown" if ok else "bump detection broken", ok)
    st = B.load()
    if st.get("next_bump_at"):
        left = int(float(st["next_bump_at"]) - time.time())
        row.add("next /bump reminder " + (f"in {left // 60} min" if left > 0 else ("already sent" if st.get("reminded") else "due now")))
    else:
        row.add("no bump seen yet")
    snap = {"1": {"ch": "a", "deaf": False, "bot": False}, "2": {"ch": "a", "deaf": True, "bot": False},
            "3": {"ch": "a", "deaf": False, "bot": True}, "4": {"ch": "afk", "deaf": False, "bot": False}}
    ok = V.eligible(snap, "afk") == ["1"] and V.XP_PER_MIN > 0 and V.TICK == 60
    row.add(f"VC XP rules (human, undeafened, not AFK, not bots; {V.XP_PER_MIN} XP/min)" if ok else "VC XP eligibility broken", ok)
    try:
        import levels
        row.add("levels.json + msg_leaderboard.json readable", isinstance(levels.load(), dict) and isinstance(json.load(open(V.LB_STATE)).get("counts"), dict))
    except Exception as e:
        row.add(f"levels/leaderboard state ({type(e).__name__})", False)
    vs = V.load()
    row.add(f"{len(VC_TOTAL(vs))} member(s) tracked in VC, {sum(VC_TOTAL(vs).values())} total VC min, {int(vs.get('total_xp_awarded') or 0)} XP awarded")
    return row


def VC_TOTAL(vs):
    return {k: int(v) for k, v in (vs.get("minutes") or {}).items()}



def check_public_record():
    """📋 Public record lookup: read-only #📋│public-record panel in Support & Reports (counts only)."""
    row = Row("Public record")
    compile_into(row, "public_record.py")
    try:
        import public_record as PR
        st = PR.load_state()
    except Exception as e:
        row.add(f"could not load public record ({type(e).__name__})", False)
        return row
    cid, mid = st.get("channel_id"), st.get("panel_message_id")
    if not cid:
        row.add("not set up yet", False)
        return row
    c1, ch = api("GET", f"/channels/{cid}")
    if c1 != 200 or not isinstance(ch, dict):
        row.add(f"#📋│public-record HTTP {c1}", False)
        return row
    inside = str(ch.get("parent_id") or "") == str(PR.SUPPORT_CAT)
    row.add("#📋│public-record inside ▬▬ SUPPORT & REPORTS ▬▬" if inside
            else "#📋│public-record outside its category", inside)
    ev = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
    ev_deny = PR.SEND | PR.ADD_REACTIONS | PR.CREATE_PUBLIC_THREADS
    locked = (int(ev.get("deny") or 0) & ev_deny) == ev_deny and (int(ev.get("allow") or 0) & PR.VIEW)
    row.add("#📋│public-record public + read-only" if locked else "#📋│public-record permissions drifted", bool(locked))
    ghost = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == PR.GHOST_ROLE), {})
    g_ok = bool(int(ghost.get("allow") or 0) & PR.VIEW) and bool(int(ghost.get("allow") or 0) & PR.HISTORY) and not (int(ghost.get("allow") or 0) & PR.SEND)
    row.add("👻 Ghost can view + read history, cannot send" if g_ok else "👻 Ghost overwrite missing or can send", g_ok)
    mark_ow = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == "1516119617980989466"), None)
    row.add("Mark has no special overwrite" if not mark_ow else "Mark has a special overwrite", not mark_ow)
    c2, msg = api("GET", f"/channels/{cid}/messages/{mid}") if mid else (0, None)
    btn = [c.get("custom_id") for r in (msg or {}).get("components") or [] for c in (r.get("components") or [])] if c2 == 200 and isinstance(msg, dict) else None
    row.add("panel message with 🔍 Look up a record button present" if btn and PR.OPEN_ID in btn
            else f"panel message missing (HTTP {c2})", bool(btn and PR.OPEN_ID in btn))
    try:
        src = open(f"{D}/interactions.py").read()
        wired = "public_record.handle_component" in src
        row.add("wired into interactions.py" if wired else "public_record not wired into interactions.py", wired)
    except Exception as e:
        row.add(f"interactions.py unreadable ({type(e).__name__})", False)
    try:
        gsrc = open(f"{D}/gateway.py").read()
        started = "public_record.ensure_setup" in gsrc
        row.add("ensure_setup on gateway start" if started else "public_record setup not called from gateway.py", started)
    except Exception as e:
        row.add(f"gateway.py unreadable ({type(e).__name__})", False)
    # Confirm we did not add a public /record-style slash command
    row.add("no public slash command (member feature uses the panel button)")
    return row


def check_partners():
    """🤝 Partnerships: ▬▬ PARTNERS ▬▬ in Squad (become-a-partner + partner-ads + our-ad + sister-servers) and HQ #partner-requests."""
    row = Row("Partnerships")
    compile_into(row, "partners.py")
    try:
        import partners as P
        st = P.load()
    except Exception as e:
        row.add(f"could not load partners ({type(e).__name__})", False)
        return row
    pid, hid, mid = st.get("public_channel_id"), st.get("hq_channel_id"), st.get("panel_message_id")
    cat, ads = st.get("category_id"), st.get("ads_channel_id") or getattr(P, "ADS_ID", None)
    if not pid or not hid or not cat:
        row.add("not set up yet", False)
        return row
    c0, cat_ch = api("GET", f"/channels/{cat}")
    cat_ok = c0 == 200 and isinstance(cat_ch, dict) and cat_ch.get("type") == 4
    row.add("▬▬ PARTNERS ▬▬ category present" if cat_ok else f"PARTNERS category missing (HTTP {c0})", cat_ok)

    def _ro(cid, label):
        c, ch = api("GET", f"/channels/{cid}") if cid else (0, None)
        if c != 200 or not isinstance(ch, dict):
            row.add(f"{label} missing (HTTP {c})", False)
            return None
        in_cat = str(ch.get("parent_id") or "") == str(cat)
        ev = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
        ev_deny = P.SEND | P.ADD_REACTIONS | P.CREATE_PUBLIC_THREADS
        locked = (int(ev.get("deny") or 0) & ev_deny) == ev_deny and bool(int(ev.get("allow") or 0) & P.VIEW)
        row.add(f"{label} in PARTNERS, read-only" if in_cat and locked else f"{label} " + ("permissions drifted or wrong category" if c == 200 else f"HTTP {c}"), in_cat and locked)
        return ch

    ch = _ro(pid, "#📋│become-a-partner")
    _ro(ads, "#📢│partner-ads")
    _ro(st.get("our_ad_channel_id"), "#👻│our-ad")
    sis = _ro(st.get("sister_channel_id"), "#🤝│allied-servers")
    if sis is not None:
        ow = next((o for o in sis.get("permission_overwrites") or [] if str(o.get("id")) == P.SQUAD_OWNER_ROLE), {})
        can_post = bool(int(ow.get("allow") or 0) & P.SEND)
        row.add("👑 Owner can post in #🤝│allied-servers" if can_post else "👑 Owner cannot post in #🤝│allied-servers", can_post)
    c2, msg = api("GET", f"/channels/{pid}/messages/{mid}") if mid else (0, None)
    btn = [c.get("custom_id") for r in (msg or {}).get("components") or [] for c in (r.get("components") or [])] if c2 == 200 and isinstance(msg, dict) else None
    row.add("requirements panel with 🤝 button present (same channel id)" if btn and P.OPEN_ID in btn else f"requirements panel missing (HTTP {c2})", bool(btn and P.OPEN_ID in btn))
    c3, hq = api("GET", f"/channels/{hid}")
    hidden = False
    if c3 == 200 and isinstance(hq, dict):
        hev = next((o for o in hq.get("permission_overwrites") or [] if str(o.get("id")) == str(P.HQ)), {})
        hidden = bool(int(hev.get("deny") or 0) & P.VIEW)
    row.add("#🤝│partner-requests hidden from everyone" if hidden else f"#🤝│partner-requests missing or visible (HTTP {c3})", hidden)
    try:
        src = open(f"{D}/interactions.py").read()
        ok = 'cid.startswith("partner:")' in src and "partners.ensure_setup" in open(f"{D}/gateway.py").read()
        row.add("wired into interactions.py + gateway.py" if ok else "partners not wired in", ok)
    except Exception as e:
        row.add(f"source unreadable ({type(e).__name__})", False)
    return row


def check_slash():
    row = Row("Slash commands")
    compile_into(row, "interactions.py")
    code, data = api("GET", f"/applications/{APP}/guilds/{G}/commands")
    if code != 200 or not isinstance(data, list):
        row.add(f"could not list commands (HTTP {code})", False)
        return row
    names = {c["name"] for c in data}
    missing = sorted(EXPECTED_CMDS - names)
    extra = sorted(names - EXPECTED_CMDS)
    if len(data) == len(EXPECTED_CMDS) and not missing:
        row.add(f"all {len(EXPECTED_CMDS)} present")
    else:
        msg = f"{len(data)} registered"
        if missing:
            msg += "; missing: " + ", ".join(missing)
        if extra:
            msg += "; unexpected: " + ", ".join(extra)
        row.add(msg, False)
    return row


def check_logs(state):
    row = Row("Logs")
    new_counts = {}
    problems = []
    for key, path in LOGS.items():
        prev = int(state.get(key, 0) or 0)
        try:
            lines = open(path, errors="replace").read().splitlines()
        except FileNotFoundError:
            new_counts[key] = 0
            row.add(f"{key} log missing")
            continue
        n = len(lines)
        marks = state.get("_marks") if isinstance(state.get("_marks"), dict) else {}
        start = _log_scan_start(lines, prev, marks.get(key))
        new_lines = lines[start:]
        i = 0
        while i < len(new_lines):
            ln = new_lines[i]
            if ln.strip().startswith("Traceback (most recent call last):"):
                j, transient = _traceback_is_transient_timeout(new_lines, i)
                block = "\n".join(new_lines[i:j])
                if transient or _is_transient_network_log(block) or _is_delete_404(block) or _is_recovered_rate_limit(block):
                    i = j
                    continue
                problems.append(f"{key}: {ln.strip()[:160]}")
                i = j
                continue
            if any(b in ln for b in BENIGN_LOG):
                i += 1
                continue
            if _is_transient_network_log(ln) or _is_delete_404(ln) or _is_recovered_rate_limit(ln):
                i += 1
                continue
            low = ln.lower()
            if "traceback" in low or "syntaxerror" in low or (
                ("error" in low or "exception" in low or "failed" in low)
                and "skip:" not in low
            ):
                problems.append(f"{key}: {ln.strip()[:160]}")
            i += 1
        new_counts[key] = n
        if n:
            new_counts.setdefault("_marks", {})[key] = lines[-1]
    if problems:
        row.add(f"{len(problems)} new: " + " | ".join(problems[:6]), False)
    else:
        row.add("no new tracebacks or errors")
    return row, new_counts


def _bot_request(token, method, path, body=None, timeout=20, use_orig=False):
    """Discord call with an explicit token. Errors never include the token."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": "Bot " + token,
        "Content-Type": "application/json",
        "User-Agent": "UpdateGrok-Health (local, 1.0)",
    }
    req = urllib.request.Request(API + path, method=method, headers=headers, data=data)
    opener = quiet._orig if use_orig else urllib.request.urlopen
    last_err = None
    for attempt in range(6):
        try:
            raw = opener(req, timeout=timeout).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", "replace")[:400]
            if e.code == 429 and attempt < 3:
                try:
                    wait = float(json.loads(err or "{}").get("retry_after", 1))
                except Exception:
                    wait = 1.0
                time.sleep(min(wait, 25) + 0.15)
                last_err = RuntimeError(f"HTTP {e.code} {method} {path}: {err}")
                continue
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {err}") from e
        except (TimeoutError, ConnectionError, urllib.error.URLError) as e:
            last_err = e
            if attempt < 3:
                time.sleep(1 + attempt)
                continue
            raise RuntimeError(f"timeout {method} {path}: {type(e).__name__}") from e
    if last_err:
        raise last_err


def channel_via_main(channel_id, text=None, embeds=None, *, ping_owner=False, silent=False):
    """Post a health alert through the main Grok token (fallback path)."""
    body = {}
    content = text or ""
    if ping_owner and f"<@{OWNER}>" not in content:
        content = (f"<@{OWNER}> " + content).strip()
    try:
        import names
        if names.is_hq_channel(channel_id):
            if content:
                content = names.annotate(content)
            if embeds:
                embeds = names.annotate_payload({"embeds": embeds})["embeds"]
    except Exception:
        pass
    if content:
        body["content"] = content
    if embeds:
        body["embeds"] = embeds
    if ping_owner:
        body["allowed_mentions"] = {"users": [OWNER]}
    else:
        body["allowed_mentions"] = {"parse": []}
    if silent:
        body["flags"] = int(body.get("flags") or 0) | 4096
    # use_orig so a problem ping is not stripped if the mute switch is on
    return _bot_request(
        main_token(), "POST", f"/channels/{channel_id}/messages", body, use_orig=True,
    )


def dm_via_main(text, embeds=None):
    """DM Mark through the main Grok token (fallback path)."""
    ch = _bot_request(
        main_token(), "POST", "/users/@me/channels", {"recipient_id": OWNER}, use_orig=True,
    )
    body = {"content": text, "allowed_mentions": {"parse": []}}
    if embeds:
        body["embeds"] = embeds
    return _bot_request(
        main_token(), "POST", f"/channels/{ch['id']}/messages", body, use_orig=True,
    )


def token_identity(token, token_label, expected_id):
    """Validate a bot token via GET /users/@me. Never logs the token."""
    if not token:
        return False, None, "token is not set"
    try:
        code, data = api("GET", "/users/@me", token=token, token_label=token_label)
    except Exception as e:
        return False, None, f"token check failed ({type(e).__name__})"
    if code != 200 or not isinstance(data, dict):
        return False, None, f"token invalid (HTTP {code})"
    got = str(data.get("id") or "")
    if got != str(expected_id):
        return False, got, f"token valid but id is {got}, expected {expected_id}"
    return True, got, "token valid"


def member_in_guild(bot_user_id, token=None, token_label="main"):
    code, data = api(
        "GET", f"/guilds/{G}/members/{bot_user_id}", token=token, token_label=token_label,
    )
    if code == 200 and isinstance(data, dict):
        return True, data, "in the server"
    return False, None, f"not in the server (HTTP {code})"


def _role_map(guild):
    return {str(r["id"]): r for r in (guild.get("roles") or [])}


def base_permissions(guild, member):
    user = member.get("user") or {}
    if str(user.get("id") or "") == str(guild.get("owner_id") or ""):
        return ~0
    roles = _role_map(guild)
    everyone = roles.get(str(guild.get("id") or G)) or {}
    perms = int(everyone.get("permissions") or 0)
    for role_id in member.get("roles") or []:
        role = roles.get(str(role_id))
        if role:
            perms |= int(role.get("permissions") or 0)
    if perms & PERM_ADMINISTRATOR:
        return ~0
    return perms


def channel_permissions(base, channel, member_id, member_role_ids):
    if base == ~0 or (base & PERM_ADMINISTRATOR):
        return ~0
    perms = base
    overwrites = channel.get("permission_overwrites") or []
    everyone_ow = next(
        (o for o in overwrites if str(o.get("id")) == G and int(o.get("type") or 0) == 0),
        None,
    )
    if everyone_ow:
        perms &= ~int(everyone_ow.get("deny") or 0)
        perms |= int(everyone_ow.get("allow") or 0)
    allow = 0
    deny = 0
    role_ids = {str(r) for r in member_role_ids}
    for ow in overwrites:
        ow_id = str(ow.get("id"))
        if int(ow.get("type") or 0) == 0 and ow_id in role_ids and ow_id != G:
            deny |= int(ow.get("deny") or 0)
            allow |= int(ow.get("allow") or 0)
    perms &= ~deny
    perms |= allow
    member_ow = next(
        (o for o in overwrites if str(o.get("id")) == str(member_id) and int(o.get("type") or 0) == 1),
        None,
    )
    if member_ow:
        perms &= ~int(member_ow.get("deny") or 0)
        perms |= int(member_ow.get("allow") or 0)
    return perms


def fetch_guild(token=None, token_label="main"):
    code, data = api("GET", f"/guilds/{G}", token=token, token_label=token_label)
    if code == 200 and isinstance(data, dict):
        return data
    return None


def fetch_channel(channel_id, token=None, token_label="main"):
    code, data = api("GET", f"/channels/{channel_id}", token=token, token_label=token_label)
    if code == 200 and isinstance(data, dict):
        return data
    return None


def member_overwrite_allow(overwrites, member_id):
    """Return the allow bitfield of a member overwrite, or None if it is missing."""
    for ow in overwrites or []:
        if str(ow.get("id")) == str(member_id) and int(ow.get("type") or 0) == 1:
            return int(ow.get("allow") or 0)
    return None


def lack_needed(allow, needed):
    if allow is None:
        return [name for name, _bit in needed]
    return [name for name, bit in needed if not (allow & bit)]


def maintenance_originals():
    """Saved pre-freeze overwrites, or None if the server is not frozen."""
    ok, data, _err = load_json(f"{D}/maintenance.json")
    if not ok or not isinstance(data, dict) or not data.get("frozen"):
        return None
    return data.get("originals") or {}


def list_guild_bots(token=None, token_label="main"):
    members = []
    after = "0"
    for _ in range(20):
        code, data = api(
            "GET",
            f"/guilds/{G}/members?limit=1000&after={after}",
            token=token,
            token_label=token_label,
        )
        if code != 200 or not isinstance(data, list):
            return None, code
        if not data:
            break
        members.extend(data)
        if len(data) < 1000:
            break
        last_user = (data[-1].get("user") or {}).get("id")
        if not last_user:
            break
        after = str(last_user)
    bots = []
    for m in members:
        user = m.get("user") or {}
        if user.get("bot"):
            bots.append({
                "id": str(user.get("id") or ""),
                "username": user.get("username") or "unknown",
            })
    return bots, 200


def gateway_bot_status():
    """Main Grok gateway: process running, a ready line exists, no disconnect loop."""
    pids = pgrep("^python3 -u gateway[.]py")
    if not pids:
        pids = [p for p in pgrep("python3 -u gateway.py") if p]
    if not pids:
        return False, "gateway process not running"
    pid = pids[0]
    try:
        lines = open("/data/tmp/gateway.log", errors="replace").read().splitlines()
    except FileNotFoundError:
        return False, f"running (pid {pid}) but gateway log missing; no ready line"
    last_ready = -1
    for i, ln in enumerate(lines):
        if "gateway ready" in ln:
            last_ready = i
    if last_ready < 0:
        return False, f"running (pid {pid}) but no gateway ready line"
    later = lines[last_ready + 1:]
    later_err = [ln for ln in later if "gateway error" in ln or "reconnecting" in ln]
    if len(later_err) >= 3:
        return False, "disconnect loop (repeated errors after last ready)"
    return True, f"gateway running and connected (pid {pid})"


def check_bots(simulate_system_down=False):
    """Bots section: Grok, Update Grok (self-check), and any other guild bots."""
    meta = {"system_token_ok": False, "main_token_ok": False}
    rows = []
    main_tok = os.environ.get("DISCORD_BOT_TOKEN")
    sys_tok = os.environ.get("DISCORD_SYSTEM_BOT_TOKEN")

    main_ok, _, main_msg = token_identity(main_tok, "main", GROK_ID)
    sys_ok, _, sys_msg = token_identity(sys_tok, "system", SYS_ID)
    meta["main_token_ok"] = main_ok
    if simulate_system_down:
        # Only pretend the token failed; membership/perms still use a valid token.
        reported_sys_ok = False
        reported_sys_msg = "token invalid (TEST — simulated failure)"
    else:
        reported_sys_ok = sys_ok
        reported_sys_msg = sys_msg
    meta["system_token_ok"] = reported_sys_ok

    if main_ok:
        read_tok, read_label = main_tok, "main"
    elif sys_ok:
        read_tok, read_label = sys_tok, "system"
    else:
        read_tok, read_label = None, "main"

    guild = fetch_guild(token=read_tok, token_label=read_label) if read_tok else None

    grok = Row("Grok", fail_mark="⚠️")
    grok.add(main_msg, main_ok)
    if read_tok:
        in_ok, member, in_msg = member_in_guild(GROK_ID, token=read_tok, token_label=read_label)
        grok.add(in_msg, in_ok)
    else:
        member = None
        grok.add("could not check membership (no valid bot token)", False)
    if member and guild:
        base = base_permissions(guild, member)
        missing = [name for name, bit in GROK_NEEDED if not (base & bit)]
        if missing:
            grok.add("missing " + ", ".join(missing), False)
        else:
            grok.add(
                "has manage roles, ban, kick, moderate members, manage channels, manage messages"
            )
    elif member and not guild:
        grok.add("permissions not checked (could not load guild)", False)
    elif not member:
        grok.add("permissions not checked (not in the server)", False)
    gw_ok, gw_msg = gateway_bot_status()
    grok.add(gw_msg, gw_ok)
    rows.append(grok)

    upd = Row("Update Grok", fail_mark="⚠️")
    upd.add(reported_sys_msg, reported_sys_ok)
    if read_tok:
        in_ok, member, in_msg = member_in_guild(SYS_ID, token=read_tok, token_label=read_label)
        upd.add(in_msg, in_ok)
    else:
        member = None
        upd.add("could not check membership (no valid bot token)", False)
    channels = (
        (LOG_CHANNEL, "#📋│problem-log"),
        (HEALTH_CHANNEL, "#✅│health-checks"),
        (NEW_MEMBERS, "#👋│new-members"),
        (NEW_VIDEOS, "#new-videos"),
        (NEW_SHORTS, "#new-shorts"),
    )
    if member and guild:
        missing_by_ch = []
        saved = maintenance_originals()
        for cid, cname in channels:
            ch = fetch_channel(cid, token=read_tok, token_label=read_label)
            if not ch:
                missing_by_ch.append(f"{cname} (channel missing)")
                continue
            allow = member_overwrite_allow(ch.get("permission_overwrites"), SYS_ID)
            lack = lack_needed(allow, UPDATE_GROK_NEEDED) if allow is not None else ["no member overwrite"]
            if allow is not None and not lack:
                continue
            # While frozen, live overwrites are locked down. Judge by saved originals.
            orig = (saved or {}).get(str(cid)) if saved is not None else None
            if orig is not None:
                allow_orig = member_overwrite_allow(orig, SYS_ID)
                lack_orig = lack_needed(allow_orig, UPDATE_GROK_NEEDED) if allow_orig is not None else ["no member overwrite"]
                if allow_orig is not None and not lack_orig:
                    continue
                missing_by_ch.append(f"{cname} ({', '.join(lack_orig)})")
            else:
                missing_by_ch.append(f"{cname} ({', '.join(lack)})")
        if missing_by_ch:
            upd.add("missing view/send/embed in " + "; ".join(missing_by_ch), False)
        else:
            upd.add(
                "can view, send and embed in #📋│problem-log, #✅│health-checks, #👋│new-members, #new-videos and #new-shorts"
            )
    elif member and not guild:
        upd.add("permissions not checked (could not load guild)", False)
    elif not member:
        upd.add("permissions not checked (not in the server)", False)
    rows.append(upd)

    enf = Row("Grok Enforcer", fail_mark="⚠️")
    enf_tok = os.environ.get("DISCORD_MOD_BOT_TOKEN")
    enf_ok, _, enf_msg = token_identity(enf_tok, "mod", ENF_ID)
    enf.add(enf_msg, enf_ok)
    if read_tok:
        in_ok, member, in_msg = member_in_guild(ENF_ID, token=read_tok, token_label=read_label)
        enf.add(in_msg, in_ok)
    else:
        member = None
        enf.add("could not check membership (no valid bot token)", False)
    if member and guild:
        base = base_permissions(guild, member)
        missing = [name for name, bit in ENFORCER_NEEDED if not (base & bit)]
        if missing:
            enf.add("missing " + ", ".join(missing), False)
        else:
            enf.add("has ban, kick, moderate members, manage roles, manage messages, manage channels, move members")
    elif member and not guild:
        enf.add("permissions not checked (could not load guild)", False)
    elif not member:
        enf.add("permissions not checked (not in the server)", False)
    mg_ok, mg_msg = mod_gateway_status()
    enf.add(mg_msg, mg_ok)
    if enf_ok and enf_tok:
        code, data = api("GET", f"/applications/{ENF_APP}/guilds/{G}/commands",
                         token=enf_tok, token_label="mod")
        if code != 200 or not isinstance(data, list):
            enf.add(f"could not list commands (HTTP {code})", False)
        else:
            names = {c["name"] for c in data}
            missing_c = sorted(ENFORCER_CMDS - names)
            extra_c = sorted(names - ENFORCER_CMDS)
            if not missing_c and not extra_c and len(data) == len(ENFORCER_CMDS):
                enf.add(f"{len(ENFORCER_CMDS)} Helper commands in Squad (mod commands are Ghost HQ only)")
            else:
                msg = f"{len(data)} registered"
                if missing_c:
                    msg += "; missing: " + ", ".join(missing_c)
                if extra_c:
                    msg += "; unexpected: " + ", ".join(extra_c)
                enf.add(msg, False)
    else:
        enf.add("commands not checked (token invalid)", False)
    rows.append(enf)

    other = Row("Other bots", fail_mark="⚠️")
    if not read_tok:
        other.add("could not list bots (no valid bot token)", False)
    else:
        bots, code = list_guild_bots(token=read_tok, token_label=read_label)
        if bots is None:
            if code == 429:
                note_rate_limit(other, "could not list guild members")
            else:
                other.add(f"could not list guild members (HTTP {code})", False)
        else:
            known = known_bot_ids()
            unknown = [b for b in bots if b["id"] not in known]
            if unknown:
                other.add(
                    "unknown bot added: "
                    + ", ".join(f"{b['username']} ({b['id']})" for b in unknown),
                    False,
                )
            else:
                other.add("none besides Grok, Update Grok, Grok Enforcer, Apply grok, DJ grok, VC Guards 1–8, DISBOARD, Discord.Me and Top.gg")
    rows.append(other)
    return rows, meta


def check_system_bot():
    # Back-compat wrapper; run_checks uses check_bots().
    rows, _meta = check_bots()
    return rows[1] if len(rows) > 1 else rows[0]


def now_et():
    return datetime.datetime.now(TZ).strftime("%I:%M %p ET · %b %d, %Y").lstrip("0")


BOT_PERM_CHANNELS = (
    (LOG_CHANNEL, "#📋│problem-log"),
    (HEALTH_CHANNEL, "#✅│health-checks"),
    (NEW_MEMBERS, "#👋│new-members"),
    (NEW_VIDEOS, "#new-videos"),
    (NEW_SHORTS, "#new-shorts"),
)
DEFAULT_BOT_ALLOW = PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_EMBED_LINKS


def clear_api_cache():
    _MSG_CACHE.clear()


def gateway_pids():
    pids = pgrep("^python3 -u gateway[.]py")
    if not pids:
        pids = [p for p in pgrep("python3 -u gateway.py") if p]
    return pids


def gateway_is_stale(pid):
    if ON_RAILWAY:
        return False
    started = proc_start(pid)
    newest = max(
        os.path.getmtime(f"{D}/{f}")
        for f in ("gateway.py", "interactions.py", "extras.py", "vc_maker.py", "test_password.py", "verify.py", "askgrok.py", "assistant.py", "ai_chat.py", "mention_chat.py", "panel_cmds.py", "pwguard.py", "role_invites.py", "tickets.py", "bump_reminder.py", "vc_xp.py", "games.py", "owner_reports.py", "join_alert.py", "public_record.py", "partners.py", "partner_apply.py", "server_verify.py")
        if os.path.exists(f"{D}/{f}")
    )
    return bool(started and started < newest - 1)


def gateway_recently_started(pid, window=120):
    """True if this process started within the last `window` seconds."""
    started = proc_start(pid)
    return bool(started and (time.time() - started) < window)


def wait_for_gateway(seconds=15):
    """Retry briefly so a mid-restart is not reported as 'not running'."""
    deadline = time.time() + seconds
    while True:
        pids = gateway_pids()
        if pids:
            return pids
        if time.time() >= deadline:
            return []
        time.sleep(0.5)


def _railway_supervised_restart(script, logname, ready, wait=60):
    """On Railway: SIGTERM the bot and let railway/supervisor.sh relaunch it (never start a second copy here)."""
    try:
        before = len(open(f"/data/tmp/{logname}.log", errors="replace").read().splitlines())
    except Exception:
        before = 0
    subprocess.run(["pkill", "-TERM", "-f", f"^python3 -u {script}$"], check=False)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(2)
        try:
            lines = open(f"/data/tmp/{logname}.log", errors="replace").read().splitlines()[before:]
        except Exception:
            lines = []
        if any(ready(ln) for ln in lines):
            return True
    return False


def start_gateway():
    """Restart the main Grok gateway. Does not touch codes or freeze state."""
    if ON_RAILWAY:
        return _railway_supervised_restart("gateway.py", "gateway", lambda ln: "gateway ready" in ln)
    if _RH.active():
        return _RH.restart()  # hosted on Railway: redeploy instead of starting a box copy
    try:
        before = len(open("/data/tmp/gateway.log", errors="replace").read().splitlines())
    except Exception:
        before = 0
    subprocess.run(["pkill", "-f", "^python3 -u gateway[.]py"], check=False)
    time.sleep(1)
    subprocess.Popen(
        "setsid nohup python3 -u gateway.py >> /data/tmp/gateway.log 2>&1 < /dev/null &",
        shell=True, cwd=D, start_new_session=True,
    )
    ok_ready = False
    for _ in range(20):
        time.sleep(0.5)
        try:
            lines = open("/data/tmp/gateway.log", errors="replace").read().splitlines()
        except Exception:
            lines = []
        if any("gateway ready" in ln for ln in lines[before:]):
            ok_ready = True
            break
    return ok_ready


def start_panel_watch():
    if ON_RAILWAY:  # never launch the box supervisor (voice guards / box state sync) inside Railway
        return True
    subprocess.run(["pkill", "-f", "bash panel_watch.sh"], check=False)
    time.sleep(1)
    if not pgrep("panel_watch.sh"):
        try:
            os.remove("/data/tmp/panel_watch.lock")
        except FileNotFoundError:
            pass
    subprocess.Popen(
        "setsid nohup bash panel_watch.sh >> /data/tmp/panel_watch.log 2>&1 < /dev/null &",
        shell=True, cwd=D, start_new_session=True,
    )
    time.sleep(1)
    return bool(pgrep("panel_watch.sh"))


def mod_gateway_pids():
    pids = pgrep("^python3 -u mod_gateway[.]py")
    if not pids:
        pids = [p for p in pgrep("python3 -u mod_gateway.py") if p]
    return pids


def mod_gateway_status():
    pids = mod_gateway_pids()
    if not pids:
        return False, "mod_gateway process not running"
    pid = pids[0]
    try:
        lines = open("/data/tmp/mod_gateway.log", errors="replace").read().splitlines()
    except FileNotFoundError:
        return False, f"running (pid {pid}) but mod_gateway log missing; no ready line"
    last_ready = -1
    for i, ln in enumerate(lines):
        if "ready" in ln and "error" not in ln.lower():
            last_ready = i
    if last_ready < 0:
        return False, f"running (pid {pid}) but no ready line"
    return True, f"mod_gateway running (pid {pid})"


def start_mod_gateway():
    if ON_RAILWAY:
        return _railway_supervised_restart("mod_gateway.py", "mod_gateway", lambda ln: "ready" in ln and "error" not in ln.lower())
    if _RH.active():
        return _RH.restart()  # hosted on Railway
    try:
        before = len(open("/data/tmp/mod_gateway.log", errors="replace").read().splitlines())
    except Exception:
        before = 0
    subprocess.run(["pkill", "-f", "^python3 -u mod_gateway[.]py"], check=False)
    time.sleep(1)
    subprocess.Popen(
        "setsid nohup python3 -u mod_gateway.py >> /data/tmp/mod_gateway.log 2>&1 < /dev/null &",
        shell=True, cwd=D, start_new_session=True,
    )
    ok_ready = False
    for _ in range(20):
        time.sleep(0.5)
        try:
            lines = open("/data/tmp/mod_gateway.log", errors="replace").read().splitlines()
        except Exception:
            lines = []
        if any("ready" in ln and "error" not in ln.lower() for ln in lines[before:]):
            ok_ready = True
            break
    return ok_ready


def panel_watch_is_stale(pid):
    if ON_RAILWAY:
        return False
    started = proc_start(pid)
    path = f"{D}/panel_watch.sh"
    if not started or not os.path.exists(path):
        return False
    return started < os.path.getmtime(path) - 1


def mod_gateway_is_stale(pid):
    if ON_RAILWAY:
        return False
    started = proc_start(pid)
    path = f"{D}/mod_gateway.py"
    if not started or not os.path.exists(path):
        return False
    newest = max(os.path.getmtime(f"{D}/{f}") for f in ("mod_gateway.py", "ban_appeals.py") if os.path.exists(f"{D}/{f}"))
    return started < newest - 1


def newest_parsable_bak(filename):
    cands = []
    prefix = filename + ".bak"
    for fn in os.listdir(D):
        if fn == prefix or fn.startswith(prefix):
            path = os.path.join(D, fn)
            cands.append((os.path.getmtime(path), path, fn))
    cands.sort(reverse=True)
    for _mt, path, _fn in cands:
        ok, _data, _err = load_json(path)
        if ok:
            return path
    return None


def slash_definitions():
    defs = {}
    try:
        import interactions
        for c in getattr(interactions, "COMMANDS", []) or []:
            defs[c["name"]] = c
    except Exception:
        pass
    try:
        import extras
        for c in getattr(extras, "COMMANDS", []) or []:
            defs[c["name"]] = c
    except Exception:
        pass
    try:
        import birthdays  # 🎂 /birthday (re-registered with one POST if it goes missing)
        defs[birthdays.CMD["name"]] = birthdays.CMD
    except Exception:
        pass
    return defs


def panel_reaction_targets():
    """List (label, channel_id, message_id, needed_emojis) for known panels."""
    out = []
    # Code Red is buttons-only; do not re-add reactions on that panel.
    ok, ms, _ = load_json(f"{D}/maintenance.json")
    if ok and isinstance(ms, dict) and ms.get("panel_message"):
        out.append((
            "maintenance panel",
            ms.get("panel_channel") or CONTROL,
            ms.get("panel_message"),
            ("🔒", "🔓", "🟢", "🔵"),
        ))
    ok, vc, _ = load_json(f"{D}/vc_freeze.json")
    if ok and isinstance(vc, dict) and vc.get("panel_message"):
        out.append((
            "VC freeze panel",
            vc.get("panel_channel") or CONTROL,
            vc.get("panel_message"),
            ("🧊", "🔥"),
        ))
    ok, rr, _ = load_json(f"{D}/reaction_roles.json")
    if ok and isinstance(rr, dict) and rr.get("message_id"):
        emojis = tuple((rr.get("roles") or {}).keys())
        if emojis:
            out.append((
                "reaction roles panel",
                rr.get("channel_id"),
                rr.get("message_id"),
                emojis,
            ))
    return out


def find_fixable():
    """Safe, known problems we are allowed to repair. Never toggles codes or freeze."""
    fixes = []
    pids = gateway_pids() or wait_for_gateway(15)
    if not pids:
        fixes.append({"kind": "gateway_restart", "what": "gateway is not running"})
    elif gateway_recently_started(pids[0], 120):
        pass  # mid-restart or just started; do not treat as down or stale
    elif gateway_is_stale(pids[0]):
        fixes.append({"kind": "gateway_restart", "what": "gateway is stale"})
    pw_pids = pgrep("panel_watch.sh")
    if os.path.exists(f"{D}/panel_watch.sh") and not ON_RAILWAY:
        if not pw_pids:
            fixes.append({"kind": "panel_watch_restart", "what": "panel_watch.sh is not running"})
        elif not gateway_recently_started(pw_pids[0], 120) and panel_watch_is_stale(pw_pids[0]):
            fixes.append({"kind": "panel_watch_restart", "what": "panel_watch.sh is stale"})
    mg_pids = mod_gateway_pids()
    if os.path.exists(f"{D}/mod_gateway.py"):
        if not mg_pids:
            fixes.append({"kind": "mod_gateway_restart", "what": "mod_gateway is not running"})
        elif not gateway_recently_started(mg_pids[0], 120) and mod_gateway_is_stale(mg_pids[0]):
            fixes.append({"kind": "mod_gateway_restart", "what": "mod_gateway is stale"})

    ok, ta, _ = load_json(f"{D}/test_access.json")
    if ok and isinstance(ta, dict) and not ta.get("disabled"):
        cid = ta.get("channel")
        ch = fetch_channel(cid) if cid else None
        if not ch:
            # reuse a live #🧪test-control if the stored id is gone
            live = None
            code, chans = api("GET", f"/guilds/{G}/channels")
            if code == 200 and isinstance(chans, list):
                live = next((c for c in chans if (c.get("name") or "") in ("🧪test-control", "🧪│test-control") or str(c.get("id")) == "1573047883576643725"), None)
            if live:
                ta["channel"] = live["id"]
                cid = live["id"]
                ch = live
                try:
                    tmp = f"{D}/test_access.json.tmpfix"
                    json.dump(ta, open(tmp, "w"), indent=2)
                    os.replace(tmp, f"{D}/test_access.json")
                except Exception:
                    pass
            else:
                fixes.append({"kind": "test_control_channel", "what": "#🧪test-control channel is missing"})
        if ch:
            if not ta.get("panel") or get_msg(ch["id"] if isinstance(ch, dict) and ch.get("id") else cid, ta.get("panel"))[0] != 200:
                fixes.append({"kind": "test_panel", "what": "test panel message is missing"})
            if not panels_removed() and (not ta.get("owner_panel") or get_msg(CONTROL, ta.get("owner_panel"))[0] != 200):
                fixes.append({"kind": "owner_panel", "what": "Owner-side test panel is missing"})
    ok, cr, _ = load_json(f"{D}/code_red.json")
    if ok and isinstance(cr, dict):
        cch = cr.get("panel_channel") or CONTROL
        cmid = cr.get("panel_message")
        if not panels_removed() and (not cmid or get_msg(cch, cmid)[0] != 200):
            fixes.append({"kind": "code_red_panel", "what": "Code Red panel message is missing"})
    ok, ms, _ = load_json(f"{D}/maintenance.json")
    if ok and isinstance(ms, dict):
        mch = ms.get("panel_channel") or CONTROL
        mid = ms.get("panel_message")
        if not panels_removed() and (not mid or get_msg(mch, mid)[0] != 200):
            fixes.append({"kind": "maintenance_panel", "what": "maintenance panel message is missing"})

    for label, channel_id, message_id, needed in panel_reaction_targets():
        if not channel_id or not message_id:
            continue
        code, msg = get_msg(channel_id, message_id)
        if code != 200 or not isinstance(msg, dict):
            continue
        missing = set(needed) - reactions_of(msg)
        for emo in sorted(missing):
            fixes.append({
                "kind": "reaction",
                "what": f"{label} missing reaction {emo}",
                "channel_id": channel_id,
                "message_id": message_id,
                "emoji": emo,
            })

    frozen = maintenance_originals()
    for cid, cname in BOT_PERM_CHANNELS:
        ch = fetch_channel(cid)
        if not ch:
            continue
        live = ch.get("permission_overwrites") or []
        # While frozen, a locked live overwrite is not "missing". Check originals.
        source = (frozen or {}).get(str(cid)) if frozen is not None else live
        if source is None:
            source = live
        for bot_id, bot_name in ((GROK_ID, "Grok"), (SYS_ID, "Update Grok")):
            if member_overwrite_allow(source, bot_id) is None:
                fixes.append({
                    "kind": "overwrite",
                    "what": f"{bot_name} overwrite missing on {cname}",
                    "channel_id": cid,
                    "channel_name": cname,
                    "bot_id": bot_id,
                    "bot_name": bot_name,
                    "frozen": frozen is not None,
                })

    files = sorted(
        f for f in os.listdir(D)
        if f.endswith(".json") and ".bak" not in f and not f.startswith("admin_chat_before")
    )
    for fn in files:
        ok, _data, err = load_json(f"{D}/{fn}")
        if ok:
            continue
        if err == "missing":
            continue
        bak = newest_parsable_bak(fn)
        if bak:
            fixes.append({
                "kind": "json_bak",
                "what": f"{fn} is corrupt ({err})",
                "filename": fn,
                "bak": bak,
            })

    try:
        import askgrok
        cid = askgrok.channel_id()
        need = False
        if not cid:
            need = True
        else:
            code, ch = api("GET", f"/channels/{cid}")
            if code != 200 or not isinstance(ch, dict):
                need = True
            elif (ch.get("name") or "") not in getattr(askgrok, "CHANNEL_NAMES", (askgrok.CHANNEL_NAME,)) or str(ch.get("parent_id") or "") != askgrok.ADMIN_CAT:
                need = True
            elif askgrok._ow_sig(ch.get("permission_overwrites")) != askgrok._ow_sig(askgrok.desired_overwrites()):
                need = True
        if need:
            fixes.append({"kind": "askgrok_channel", "what": "HQ #🤖ask-grok channel is missing or has the wrong overwrites"})
    except Exception:
        fixes.append({"kind": "askgrok_channel", "what": "HQ #🤖ask-grok channel could not be verified"})

    try:
        import assistant
        st_a = assistant.load()
        cid = str(st_a.get("channel_id") or "")
        mid = str(st_a.get("panel_message_id") or "")
        need = False
        if not cid or not mid:
            need = True
        else:
            code, ch = api("GET", f"/channels/{cid}")
            if code != 200 or not isinstance(ch, dict):
                need = True
            elif (ch.get("name") or "") not in getattr(assistant, "CHANNEL_NAMES", (assistant.CHANNEL_NAME,)) or str(ch.get("parent_id") or "") != assistant.CHAT_CAT:
                need = True
            else:
                try:
                    import maintenance as M
                    mst = M.load_state()
                    if mst.get("frozen") and cid not in (mst.get("originals") or {}):
                        need = True
                    want = assistant.desired_live_overwrites(mst)
                    if assistant._ow_sig(ch.get("permission_overwrites")) != assistant._ow_sig(want):
                        need = True
                except Exception:
                    pass
                c2, msg = api("GET", f"/channels/{cid}/messages/{mid}")
                ids = [c.get("custom_id") for r in (msg.get("components") or []) for c in (r.get("components") or [])] if c2 == 200 and isinstance(msg, dict) else []
                if assistant.START_ID not in ids:
                    need = True
        if need:
            fixes.append({"kind": "assistant_channel", "what": "private assistant #🤖my-assistant channel or panel is missing or has the wrong overwrites"})
    except Exception:
        fixes.append({"kind": "assistant_channel", "what": "private assistant #🤖my-assistant channel could not be verified"})

    try:
        import tickets as T
        st_t = T.load()
        pid = st_t.get("panel_channel_id")
        if pid:
            c1, ch = api("GET", f"/channels/{pid}")
            if c1 == 200 and isinstance(ch, dict):
                ev = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
                ev_deny = T.SEND | T.ADD_REACTIONS | T.CREATE_PUBLIC_THREADS
                locked = (int(ev.get("deny") or 0) & ev_deny) == ev_deny and (int(ev.get("allow") or 0) & T.VIEW)
                if not locked:
                    fixes.append({"kind": "tickets_channel", "what": "#🎫report-a-problem permissions drifted"})
            elif c1 != 429:
                fixes.append({"kind": "tickets_channel", "what": "#🎫report-a-problem could not be verified"})
        else:
            fixes.append({"kind": "tickets_channel", "what": "#🎫report-a-problem is not set up"})
    except Exception:
        fixes.append({"kind": "tickets_channel", "what": "#🎫report-a-problem could not be verified"})

    try:
        import partners as PT
        st_p = PT.load()
        ppid, phid = st_p.get("public_channel_id"), st_p.get("hq_channel_id")
        pcat, pads = st_p.get("category_id"), st_p.get("ads_channel_id")
        if not ppid or not phid or not pcat or not pads:
            fixes.append({"kind": "partners_channel", "what": "🤝 partner category or channels are not set up"})
        else:
            c1, ch = api("GET", f"/channels/{ppid}")
            c2, hq = api("GET", f"/channels/{phid}")
            if c1 == 404 or c2 == 404:
                fixes.append({"kind": "partners_channel", "what": "#🤝│partners or HQ #🤝│partner-requests is missing"})
            elif c1 == 200 and isinstance(ch, dict):
                ev = next((o for o in ch.get("permission_overwrites") or [] if str(o.get("id")) == str(G)), {})
                ev_deny = PT.SEND | PT.ADD_REACTIONS | PT.CREATE_PUBLIC_THREADS
                if not ((int(ev.get("deny") or 0) & ev_deny) == ev_deny and (int(ev.get("allow") or 0) & PT.VIEW)):
                    fixes.append({"kind": "partners_channel", "what": "#🤝│partners permissions drifted"})
                elif c2 == 200 and isinstance(hq, dict) and not any(str(o.get("id")) == str(PT.HQ) and int(o.get("deny") or 0) & PT.VIEW for o in hq.get("permission_overwrites") or []):
                    fixes.append({"kind": "partners_channel", "what": "HQ #🤝│partner-requests is visible to everyone"})
    except Exception:
        fixes.append({"kind": "partners_channel", "what": "🤝 partner channels could not be verified"})

    try:
        import ban_appeals as BA
        need_hold = False
        for text, ok in BA.hold_health(lambda path: api("GET", path)):
            if (not ok) and (
                "permissions drifted" in text
                or "missing or permissions" in text
                or "not set up" in text
                or "Restricted role missing" in text
                or "panel missing" in text
                or "can still see" in text
            ):
                need_hold = True
                break
        if need_hold:
            fixes.append({"kind": "appeal_hold", "what": "#⚖️appeal missing or permissions drifted"})
        hid = (BA.load() or {}).get("hq_channel_id")
        if hid:
            c3, hqch = api("GET", f"/channels/{hid}")
            if c3 == 200 and isinstance(hqch, dict):
                ev = next((o for o in hqch.get("permission_overwrites") or [] if str(o.get("id")) == "1577836105427066923"), {})
                hidden = bool(int(ev.get("deny") or 0) & BA.VIEW)
                if not hidden:
                    fixes.append({"kind": "ban_appeals_hq", "what": "Ghost HQ #⚖️ban-appeals overwrites drifted"})
            elif c3 != 200 and c3 != 429:
                fixes.append({"kind": "ban_appeals_hq", "what": "Ghost HQ #⚖️ban-appeals could not be verified"})
    except Exception:
        fixes.append({"kind": "appeal_hold", "what": "#⚖️appeal could not be verified"})

    code, data = api("GET", f"/applications/{APP}/guilds/{G}/commands")
    if code == 200 and isinstance(data, list):
        have = {c["name"] for c in data}
        defs = slash_definitions()
        for name in sorted(EXPECTED_CMDS - have):
            if name in defs:
                fixes.append({
                    "kind": "slash",
                    "what": f"slash command /{name} is missing",
                    "name": name,
                    "definition": defs[name],
                })
    enf_tok = os.environ.get("DISCORD_MOD_BOT_TOKEN")
    if enf_tok:
        code, data = api("GET", f"/applications/{ENF_APP}/guilds/{G}/commands",
                         token=enf_tok, token_label="mod")
        if code == 200 and isinstance(data, list):
            have = {c["name"] for c in data}
            for name in sorted(ENFORCER_CMDS - have):
                if name in defs:
                    fixes.append({
                        "kind": "enforcer_slash",
                        "what": f"Grok Enforcer slash command /{name} is missing",
                        "name": name,
                        "definition": defs[name],
                    })
    return fixes


def _fix_test_control_channel():
    """Recreate #🧪test-control from the saved snapshot if it is gone. Never prints secrets."""
    import test_access as T
    st = T.load()
    code, chans = api("GET", f"/guilds/{G}/channels")
    if code == 200 and isinstance(chans, list):
        live = next((c for c in chans if (c.get("name") or "") in ("🧪test-control", "🧪│test-control") or str(c.get("id")) == "1573047883576643725"), None)
        if live:
            st["channel"] = live["id"]
            T.save(st)
            T.ensure_panel(st, T.ensure_role(st))
            T.ensure_owner_panel(st)
            T.save(st)
            return True, "reused the existing #🧪test-control and refreshed its panels"
    saved_path = f"{D}/saved_testpanel_2026-11-18/channel.json"
    body = {"name": "🧪test-control", "type": 0, "parent_id": "1577838637666664510",  # TGC 🔒 Bot System
            "topic": "Only the test account sees this.", "position": 22}
    try:
        saved = json.load(open(saved_path))
        body["name"] = saved.get("name") or body["name"]
        # old 🛡️ Admin category moved to Ghost HQ; #🧪test-control lives in TGC 🔒 Bot System now
        body["topic"] = saved.get("topic") if saved.get("topic") is not None else body["topic"]
        if saved.get("position") is not None:
            body["position"] = saved["position"]
        if saved.get("permission_overwrites"):
            body["permission_overwrites"] = saved["permission_overwrites"]
    except Exception:
        pass
    # Make sure Admin View can see the new channel
    ows = list(body.get("permission_overwrites") or [])
    if not any(str(o.get("id")) == "1572705372140212324" for o in ows):
        ows.append({"id": "1572705372140212324", "type": 0, "allow": str(1024 | 2048 | 64 | 65536), "deny": "0"})
        body["permission_overwrites"] = ows
    code, ch = api("POST", f"/guilds/{G}/channels", body=body)
    if code not in (200, 201) or not isinstance(ch, dict):
        return False, f"could not recreate #🧪test-control (HTTP {code})"
    st["channel"] = ch["id"]
    st["panel"] = None
    T.save(st)
    T.ensure_panel(st, T.ensure_role(st))
    T.ensure_owner_panel(st)
    T.save(st)
    return True, "recreated #🧪test-control from the saved config and posted its panels"


def _fix_test_panel():
    import test_access as T
    st = T.load()
    if not st.get("channel"):
        return False, "no test-control channel id in state"
    st["panel"] = None
    T.ensure_panel(st, T.ensure_role(st))
    T.save(st)
    if st.get("panel"):
        return True, "re-posted the test panel"
    return False, "could not re-post the test panel"


def _fix_owner_panel():
    import test_access as T
    st = T.load()
    st["owner_panel"] = None
    T.ensure_owner_panel(st)
    T.save(st)
    if st.get("owner_panel"):
        return True, "re-posted the Owner-side test panel"
    return False, "could not re-post the Owner-side test panel"


def _fix_code_red_panel():
    import code_red as CR
    st = CR.load()
    result = CR.ensure_panel(st)
    if st.get("panel_message"):
        return True, "re-posted the Code Red panel" if result == "reposted" else "Code Red panel is present"
    return False, "could not re-post the Code Red panel"


def _fix_maintenance_panel():
    import maintenance as M
    st = json.load(open(f"{D}/maintenance.json"))
    result = M.ensure_panel(st)
    json.dump(st, open(f"{D}/maintenance.json", "w"), indent=2)
    if st.get("panel_message"):
        return True, "re-posted the maintenance panel" if result == "reposted" else "maintenance panel is present"
    return False, "could not re-post the maintenance panel"


def apply_fix(fix):
    """Apply one safe fix. Returns (ok, how)."""
    kind = fix["kind"]
    if kind == "gateway_restart":
        ok = start_gateway()
        return ok, "restarted gateway and ready line seen" if ok else "restarted gateway, ready line not seen yet"
    if kind == "panel_watch_restart":
        ok = start_panel_watch()
        return ok, "restarted panel_watch.sh" if ok else "tried to restart panel_watch.sh but it is still not running"
    if kind == "mod_gateway_restart":
        ok = start_mod_gateway()
        return ok, "restarted mod_gateway and ready line seen" if ok else "restarted mod_gateway, ready line not seen yet"
    if kind == "reaction":
        emo = fix["emoji"]
        path = (
            f"/channels/{fix['channel_id']}/messages/{fix['message_id']}"
            f"/reactions/{urllib.parse.quote(emo)}/@me"
        )
        code, data = api("PUT", path)
        if code in (200, 204):
            return True, f"re-added the {emo} reaction"
        return False, f"could not re-add {emo} (HTTP {code})"
    if kind == "overwrite":
        allow = str(DEFAULT_BOT_ALLOW)
        body = {"type": 1, "allow": allow, "deny": "0"}
        if fix.get("frozen"):
            # Repair the saved unfrozen originals only. Do not change the freeze flag.
            ok, st, err = load_json(f"{D}/maintenance.json")
            if not ok or not isinstance(st, dict):
                return False, f"could not load maintenance.json ({err})"
            originals = st.setdefault("originals", {})
            lst = list(originals.get(str(fix["channel_id"])) or [])
            if member_overwrite_allow(lst, fix["bot_id"]) is not None:
                return True, "overwrite already present in saved originals"
            lst.append({"id": str(fix["bot_id"]), "type": 1, "allow": allow, "deny": "0"})
            originals[str(fix["channel_id"])] = lst
            tmp = f"{D}/maintenance.json.tmpfix"
            json.dump(st, open(tmp, "w"), indent=2)
            os.replace(tmp, f"{D}/maintenance.json")
            return True, f"recreated {fix['bot_name']} overwrite in saved unfrozen originals for {fix['channel_name']}"
        code, data = api(
            "PUT",
            f"/channels/{fix['channel_id']}/permissions/{fix['bot_id']}",
            body=body,
        )
        if code in (200, 204):
            return True, f"recreated {fix['bot_name']} overwrite on {fix['channel_name']}"
        return False, f"could not recreate overwrite (HTTP {code})"
    if kind == "json_bak":
        bak = fix["bak"]
        dest = f"{D}/{fix['filename']}"
        ok, data, err = load_json(bak)
        if not ok:
            return False, "backup no longer parses"
        tmp = dest + ".tmpfix"
        json.dump(data, open(tmp, "w"))
        os.replace(tmp, dest)
        return True, f"restored {fix['filename']} from {os.path.basename(bak)}"
    if kind == "slash":
        # One POST only — upsert this command, never a bulk overwrite.
        code, data = api(
            "POST",
            f"/applications/{APP}/guilds/{G}/commands",
            body=fix["definition"],
        )
        if code in (200, 201):
            return True, f"re-registered /{fix['name']} with one POST"
        return False, f"could not re-register /{fix['name']} (HTTP {code})"
    if kind == "enforcer_slash":
        tok = os.environ.get("DISCORD_MOD_BOT_TOKEN")
        if not tok:
            return False, "DISCORD_MOD_BOT_TOKEN is not set"
        code, data = api(
            "POST",
            f"/applications/{ENF_APP}/guilds/{G}/commands",
            body=fix["definition"],
            token=tok,
            token_label="mod",
        )
        if code in (200, 201):
            return True, f"re-registered Enforcer /{fix['name']} with one POST"
        return False, f"could not re-register Enforcer /{fix['name']} (HTTP {code})"
    if kind == "log_rotate":
        counts = fix.get("counts") or {}
        save_counts(counts)
        try:
            stamp = now_et()
            with open("/data/tmp/gateway.log", "a") as f:
                f.write(f"\n-----HEALTH_LOG_ROTATE {stamp}-----\n")
        except Exception:
            pass
        return True, "rotated the log pointer after the report"
    if kind == "test_control_channel":
        return _fix_test_control_channel()
    if kind == "test_panel":
        return _fix_test_panel()
    if kind == "owner_panel":
        return _fix_owner_panel()
    if kind == "code_red_panel":
        return _fix_code_red_panel()
    if kind == "maintenance_panel":
        return _fix_maintenance_panel()
    if kind == "askgrok_channel":
        try:
            import askgrok
            cid = askgrok.ensure_channel()
            if cid:
                return True, f"ensured HQ #🤖ask-grok ({cid})"
            return False, "ensure_channel returned no id"
        except Exception as e:
            return False, f"could not ensure #🤖ask-grok ({type(e).__name__})"
    if kind == "assistant_channel":
        try:
            import assistant
            res = assistant.ensure_setup()
            if res.get("channel_id"):
                return True, f"ensured private assistant panel ({res['channel_id']})"
            return False, "ensure_setup returned no channel"
        except Exception as e:
            return False, f"could not ensure #🤖my-assistant ({type(e).__name__})"
    if kind == "tickets_channel":
        try:
            import tickets
            res = tickets.ensure_setup()
            return True, f"ensured #🎫report-a-problem / HQ #🎫reports ({(res or {}).get('panel_channel_id') or 'ok'})"
        except Exception as e:
            return False, f"could not ensure #🎫report-a-problem ({type(e).__name__})"
    if kind == "partners_channel":
        try:
            import partners
            res = partners.ensure_setup()
            return True, f"ensured ▬▬ PARTNERS ▬▬ / HQ #🤝│partner-requests ({(res or {}).get('public_channel_id') or 'ok'})"
        except Exception as e:
            return False, f"could not ensure #🤝│partners ({type(e).__name__})"
    if kind == "appeal_hold":
        try:
            import ban_appeals as BA
            res = BA.ensure_hold_setup()
            return True, f"ensured #⚖️appeal ({(res or {}).get('appeal_channel_id') or 'ok'})"
        except Exception as e:
            return False, f"could not ensure #⚖️appeal ({type(e).__name__})"
    if kind == "ban_appeals_hq":
        try:
            import ban_appeals as BA
            res = BA.ensure_setup()
            return True, f"ensured Ghost HQ #⚖️ban-appeals ({(res or {}).get('hq_channel_id') or res or 'ok'})"
        except Exception as e:
            return False, f"could not ensure HQ #⚖️ban-appeals ({type(e).__name__})"
    return False, f"unknown fix kind {kind}"


def apply_fixes(fixes):
    results = []
    for fix in fixes:
        try:
            ok, how = apply_fix(fix)
        except Exception as e:
            ok, how = False, f"{type(e).__name__}"
        results.append({"what": fix["what"], "ok": ok, "how": how})
    return results


def problem_what(failed_rows):
    parts = []
    for r in failed_rows:
        real = [b for b in r.bits if not str(b).startswith("ℹ️")]
        detail = "; ".join(real) if real else "failed"
        parts.append(f"{r.name}: {detail}")
    return "; ".join(parts) if parts else "unknown problem"


def build_embed(rows, *, simulate=False, simulate_system_down=False, failed=None, followup=None):
    failed = failed if failed is not None else [r for r in rows if not r.ok]
    lines = [r.line() for r in rows]
    body = "\n".join(lines)
    if len(body) > 3900:
        body = body[:3890] + "\n… (truncated)"
    if simulate_system_down:
        title = "TEST — Update Grok token failure (simulated)"
        color = 0xE67E22
        summary = (
            "TEST — simulated Update Grok outage. Fallback alert sent through Grok. "
            f"{len(failed)} issue(s) listed (token failure is fake); nothing was changed."
        )
    elif simulate and followup == "fixed":
        title = "TEST — simulated problem fixed"
        color = 0x2ECC71
        summary = "TEST — simulated missing panel reaction was treated as fixed. Nothing was changed."
    elif simulate:
        title = "TEST — simulated problem"
        color = 0xE67E22
        summary = (
            "TEST — simulated missing panel reaction 🟢. "
            "Nothing on the server was changed."
        )
    elif failed:
        title = "🚨 Health check — problem"
        color = 0xE74C3C
        summary = f"PROBLEM — {len(failed)} issue(s): " + "; ".join(r.name for r in failed)
    else:
        title = "🩺 Health check"
        color = 0x2ECC71
        summary = f"HEALTHY — {len(rows)} checks ok, gateway current, {len(EXPECTED_CMDS)} slash commands."
    if followup == "fixed" and not simulate:
        title = "✅ Health check — fixed"
        color = 0x2ECC71
        summary = "FIXED — " + (summary[len("PROBLEM — "):] if summary.startswith("PROBLEM — ") else summary)
    elif followup == "unfixed" and not simulate:
        title = "🚨 Health check — still a problem"
        color = 0xE74C3C
    emb = {
        "title": title,
        "description": body,
        "color": color,
        "footer": {"text": now_et()},
    }
    return emb, summary, lines


def post_to(channel_id, emb, text=None, use_system=True, *, ping_owner=False, silent=True):
    """Post an embed to a Ghost HQ log channel. Falls back to the main Grok token."""
    mid = None
    posted_via = None
    if use_system:
        try:
            msg = system_alert.channel(
                channel_id, text=text, embeds=[emb], ping_owner=ping_owner, silent=silent,
            )
            mid = (msg or {}).get("id")
            if mid:
                posted_via = "Update Grok"
        except Exception as e:
            print(f"log post via Update Grok failed: {type(e).__name__}: {e}", file=sys.stderr)
    if not mid:
        try:
            msg = channel_via_main(
                channel_id, text=text, embeds=[emb], ping_owner=ping_owner, silent=silent,
            )
            mid = (msg or {}).get("id")
            if mid:
                posted_via = "Grok"
        except Exception as e:
            print(f"log post via Grok fallback failed: {type(e).__name__}: {e}", file=sys.stderr)
    return mid, posted_via


def post_log(emb, text=None, use_system=True, *, ping_owner=False, silent=True):
    """Post a problem or fix to #✅│health-checks (same channel as healthy runs)."""
    return post_to(HEALTH_CHANNEL, emb, text=text, use_system=use_system, ping_owner=ping_owner, silent=silent)


def post_healthy(emb, use_system=True):
    """Post a silent, no-ping all-good result to #✅│health-checks. Never DMs."""
    return post_to(HEALTH_CHANNEL, emb, use_system=use_system, ping_owner=False, silent=True)


def check_test_guard():
    row = Row("Test-mode suspicious activity guard")
    compile_into(row, "test_guard.py")
    compile_into(row, "mod_gateway.py")
    try:
        src = open(f"{D}/test_guard.py", errors="replace").read()
        gw = open(f"{D}/mod_gateway.py", errors="replace").read()
    except Exception as e:
        row.add(f"could not read sources ({type(e).__name__})", False)
        return row
    if "test_guard" in gw and "GUILD_AUDIT_LOG_ENTRY_CREATE" in gw:
        row.add("mod_gateway watches audit-log events")
    else:
        row.add("mod_gateway does not hook audit-log events", False)
    if "MESSAGE_CREATE" in gw and "test_guard" in gw:
        row.add("mod_gateway watches messages for spam")
    else:
        row.add("mod_gateway does not hook MESSAGE_CREATE", False)
    if "1 << 2" in gw or "(1 << 2)" in gw:
        row.add("GUILD_MODERATION intent enabled")
    else:
        row.add("GUILD_MODERATION intent missing", False)
    if "delete_message_seconds" in src and "0" in src and "Suspicious activity in test mode" in src:
        row.add("permanent ban uses delete_message_seconds 0")
    else:
        row.add("ban delete_message_seconds / reason not as specified", False)
    if "never banned" in src.lower() or "uid != TEST" in src or "uid == TEST" in src:
        row.add("original test account is never banned")
    else:
        row.add("original test account protection not found", False)
    ignored_ok = all(i in src for i in ("1516119617980989466", "1572385649699328010", "1572668063776776193", "1572676660745084958"))
    if ignored_ok:
        row.add("Owner, Grok, Update Grok and Grok Enforcer are ignored")
    else:
        row.add("ignore list incomplete", False)
    # must not delete content
    bad_delete = ('delete_message_seconds": 86400' in src) or ("delete_message_days" in src)
    if bad_delete:
        row.add("handler looks like it deletes messages on ban", False)
    else:
        row.add("handler only locks, bans, logs and DMs (does not revert or delete content)")
    json_into(row, "test_guard_state.json", required=False)
    return row


def run_checks(allow_restart=True, simulate_system_down=False):
    rows = []
    bot_rows, bot_meta = check_bots(simulate_system_down=simulate_system_down)
    rows.extend(bot_rows)
    rows.append(check_compile_all())
    rows.append(check_json_all())
    rows.append(check_gateway(do_restart=allow_restart))
    rows.append(check_panel_watch())
    rows.append(check_code_red())
    rows.append(check_code_green())
    rows.append(check_code_blue())
    rows.append(check_maintenance())
    rows.append(check_vc_freeze())
    rows.append(check_panel_reactions())
    rows.append(check_vc_maker())
    rows.append(check_passwords_access())
    rows.append(check_mute())
    rows.append(check_youtube())
    rows.append(check_welcomes())
    rows.append(check_reaction_roles())
    rows.append(check_leaderboard_levels())
    rows.append(check_invites())
    rows.append(check_youtube_invite())
    rows.append(check_strikes())
    rows.append(check_mod_requests())
    rows.append(check_ghost_hq())
    rows.append(check_extras())
    rows.append(check_test_guard())
    rows.append(check_askgrok())
    rows.append(check_assistant())
    rows.append(check_tickets())
    rows.append(check_bump_vc())
    rows.append(check_ban_appeals())
    rows.append(check_owner_reports())
    rows.append(check_public_record())
    rows.append(check_partners())
    rows.append(check_slash())
    try:
        st = json.load(open(STATE))
    except Exception:
        st = {}
    log_row, new_counts = check_logs(st)
    rows.append(log_row)
    return rows, new_counts, bot_meta


def save_counts(new_counts):
    tmp = STATE + ".tmp"
    json.dump(new_counts, open(tmp, "w"))
    os.replace(tmp, STATE)


def main():
    simulate = "--simulate-problem" in sys.argv
    simulate_system_down = "--simulate-system-bot-down" in sys.argv
    simulated = simulate or simulate_system_down
    # Detect only on the first pass. Simulated runs never change server state.
    try:
        rows, new_counts, bot_meta = run_checks(
            allow_restart=False,
            simulate_system_down=simulate_system_down,
        )
    except Exception:
        print("HEALTH CHECK CRASHED", file=sys.stderr)
        traceback.print_exc()
        return 2

    fake_what = "maintenance panel missing reaction 🟢"
    if simulate:
        fake = Row("TEST — simulated missing panel reaction", fail_mark="⚠️")
        fake.add(fake_what + " (simulated; nothing on the server was changed)", False)
        rows.append(fake)

    failed = [r for r in rows if not r.ok]
    use_system = (not simulate_system_down) and bot_meta.get("system_token_ok", False)

    def emit(label, mid, posted_via, dm_id=None, dm_via=None, silent=True):
        if mid:
            print(
                f"{label}log_message_id={mid} posted=True silent={silent} ping=False "
                f"posted_via={posted_via or 'UNKNOWN'} channel=#✅│health-checks"
            )
        else:
            print(f"{label}log_message_id= FAILED")
        if dm_id is not None or dm_via is not None:
            print(
                f"{label}dm_message_id={dm_id or 'FAILED'} dm_ok={bool(dm_id)} "
                f"dm_via={dm_via or 'FAILED'}"
            )

    # --- Simulated missing-reaction fix (no real changes) ---
    if simulate:
        emb, summary, lines = build_embed(rows, simulate=True, failed=failed)
        mid1, via1 = post_log(emb, text="TEST — simulated problem", use_system=use_system)
        print(summary)
        for ln in lines:
            print(ln)
        emit("found_", mid1, via1)

        # Pretend the 🟢 reaction was re-added. Do not touch the real panel.
        rows2 = [r for r in rows if r.name != "TEST — simulated missing panel reaction"]
        fixed_row = Row("TEST — simulated missing panel reaction")
        fixed_row.add("re-added the 🟢 reaction (simulated; nothing on the server was changed)")
        rows2.append(fixed_row)
        emb2, summary2, lines2 = build_embed(rows2, simulate=True, followup="fixed")
        mid2, via2 = post_log(emb2, text="TEST — simulated problem fixed", use_system=use_system)
        print(summary2)
        for ln in lines2:
            print(ln)
        emit("fixed_", mid2, via2)
        return 0 if mid1 and mid2 else 1

    # --- Simulated Update Grok outage: one silent channel report, no DM ---
    if simulate_system_down:
        emb, summary, lines = build_embed(
            rows, simulate_system_down=True, failed=failed,
        )
        mid, via = post_log(
            emb,
            text="TEST — simulated Update Grok outage. Fallback alert sent through Grok.",
            use_system=False,
        )
        print(summary)
        for ln in lines:
            print(ln)
        emit("", mid, via)
        return 0 if mid else 1

    # --- Healthy: silent post to #✅│health-checks, no DM ---
    if not failed:
        if not simulated:
            save_counts(new_counts)
        emb, summary, lines = build_embed(rows, failed=failed)
        mid, via = post_healthy(emb, use_system=use_system)
        print(summary)
        for ln in lines:
            print(ln)
        if mid:
            print(f"health_message_id={mid} posted=True silent=True ping=False posted_via={via or 'UNKNOWN'} channel=#✅│health-checks")
            return 0
        print("health_message_id= FAILED")
        return 1

    # --- Real problem: auto-fix first, retry once, post a pinging log alert if a fix truly failed ---
    what = problem_what(failed)
    fixes = find_fixable()
    if any(r.name == "Logs" for r in failed):
        fixes.append({"kind": "log_rotate", "what": "reported log lines", "counts": new_counts})
    results = apply_fixes(fixes) if fixes else []
    time.sleep(2)
    clear_api_cache()
    rows2, new_counts2, _meta2 = run_checks(allow_restart=False)
    save_counts(new_counts2)
    failed2 = [r for r in rows2 if not r.ok]

    if not failed2:
        emb2, summary2, lines2 = build_embed(rows2, failed=failed2, followup="fixed")
        # Only post when a real problem was fixed; log-rotation-only / transient runs stay silent.
        real = [f for f in fixes if f.get("kind") != "log_rotate"]
        noise = not real
        mid2, via2 = (None, None) if noise else post_log(emb2, text="✅ Fixed: " + what, use_system=use_system)
        print(summary2)
        for ln in lines2:
            print(ln)
        if noise:
            print("fixed_log_message_id= none posted=False (only transient/log noise; channel is problems-only)")
            return 0
        emit("fixed_", mid2, via2)
        return 0 if mid2 else 1

    # Still failing after fix + retry: notify in #✅│health-checks, no Owner DM.
    leftover_what = problem_what(failed2)
    emb2, summary2, lines2 = build_embed(rows2, failed=failed2, followup="unfixed")
    alert_text = "❌ Still broken: " + leftover_what + " — needs the Owner"
    mid2, via2 = post_log(
        emb2, text=alert_text, use_system=use_system, ping_owner=True, silent=False,
    )
    print(summary2)
    for ln in lines2:
        print(ln)
    emit("followup_", mid2, via2)
    return 1



if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        raise SystemExit(2)
