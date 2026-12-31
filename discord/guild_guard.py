"""Guild guard: every Ghost bot automatically leaves any Discord server that is not Mark's.

Allowed guilds (hardcoded, never left):
  1465029066401779815  Ghost Squad
  1577836105427066923  Ghost HQ
  1578669236707139704  Ghost's Server (test)
  1582283065160499283  Test server (added Dec 15, 2026)
Any other guild is left with DELETE /users/@me/guilds/{id}:
  - on READY: every guild in the READY payload that is not allowed
  - on GUILD_CREATE: right away if the new guild is not allowed
Fail safe: if the allowlist cannot be loaded/validated, nothing is left.
After a successful leave, Update Grok posts a short note to Ghost HQ #health-checks (best effort).
Auto commands (Dec 15, 2026): when a bot is in an allowed guild that is not Ghost Squad / Ghost HQ, it copies its
Ghost Squad (member-facing) slash commands into that guild (bulk PUT, idempotent) on GUILD_CREATE / READY.
Admin/owner commands only exist in Ghost HQ, so they are never copied. Never registers in a non-allowed guild.
Never logs tokens. Added Dec 14, 2026 (Mark: bots must not stay in other people's servers).
"""
import json, os, threading, time, urllib.error, urllib.request

API = "https://discord.com/api/v10"
HQ_HEALTH_CHECKS = "1578562041373925558"  # Ghost HQ #health-checks
_BUILTIN_ALLOWED = ("1465029066401779815", "1577836105427066923", "1578669236707139704", "1582283065160499283")
ALLOWED = frozenset(_BUILTIN_ALLOWED)  # tests may override; empty/None disables leaving (fail safe)


def allowed_guilds():
    """Validated allowlist, or None if unusable (callers must then do nothing)."""
    try:
        a = ALLOWED
        if not a:
            return None
        s = frozenset(str(x) for x in a)
        if not set(_BUILTIN_ALLOWED) <= s:  # all three of Mark's servers must be present
            return None
        if not all(x.isdigit() for x in s):
            return None
        return s
    except Exception:
        return None


def _log(*a):
    try:
        print(time.strftime("%H:%M:%S"), "guild_guard:", *a, flush=True)
    except Exception:
        pass


def _req(method, path, token, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    for _ in range(3):
        r = urllib.request.Request(API + path, method=method, data=data, headers={
            "Authorization": "Bot " + token, "Content-Type": "application/json",
            "User-Agent": "DiscordBot (ghost-guild-guard, 1.0)"})
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    time.sleep(min(float(json.loads(e.read()).get("retry_after", 2)), 10) + 0.2)
                except Exception:
                    time.sleep(2)
                continue
            if e.code == 404 and method == "DELETE":
                return 204  # already gone
            return e.code
        except Exception:
            return 0
    return 429


def post_alert(bot_name, guild_id, guild_name, status):
    """Best effort: Update Grok posts to Ghost HQ #health-checks. Never raises."""
    try:
        tok = os.environ.get("DISCORD_SYSTEM_BOT_TOKEN")
        if not tok:
            try:
                import bot_env; bot_env.inherit_discord_tokens()
                tok = os.environ.get("DISCORD_SYSTEM_BOT_TOKEN")
            except Exception:
                tok = None
        if not tok:
            return False
        if status in (200, 204):
            what = "left"
        else:
            what = "tried to leave (failed, HTTP %s)" % status
        txt = ("👻 **Guild guard:** %s %s a server that isn't ours: **%s** (%s)."
               % (bot_name, what, guild_name or "unknown", guild_id))
        return _req("POST", "/channels/%s/messages" % HQ_HEALTH_CHECKS, tok,
                    {"content": txt, "allowed_mentions": {"parse": []}, "flags": 4096}) in (200, 201)
    except Exception:
        return False


SQUAD = "1465029066401779815"
HQ = "1577836105427066923"
# Commands that genuinely work outside Ghost Squad / HQ (guild-agnostic). Anything not listed per bot app id
# (level/rank/server/userinfo/birthday/edit-message, /apply, music, helper mod commands) needs Squad data, channels or roles.
EXTRA_GUILD_COMMANDS = {"1572385649699328010": frozenset({"avatar", "banner", "coinflip", "roll", "tictactoe", "trivia"})}  # Grok
_CMD_KEYS = ("name", "name_localizations", "description", "description_localizations", "options",
             "default_member_permissions", "dm_permission", "nsfw", "type", "contexts", "integration_types")


def _json(method, path, token, body=None, timeout=20):
    """Like _req but returns (status, parsed_json_or_None)."""
    data = json.dumps(body).encode() if body is not None else None
    for _ in range(4):
        r = urllib.request.Request(API + path, method=method, data=data, headers={
            "Authorization": "Bot " + token, "Content-Type": "application/json",
            "User-Agent": "DiscordBot (ghost-guild-guard, 1.0)"})
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    time.sleep(min(float(json.loads(e.read()).get("retry_after", 2)), 15) + 0.2)
                except Exception:
                    time.sleep(2)
                continue
            return e.code, None
        except Exception:
            return 0, None
    return 429, None


def _clean(cmds):
    out = []
    for c in cmds or []:
        out.append({k: c[k] for k in _CMD_KEYS if k in c and c[k] is not None})
    return sorted(out, key=lambda c: c.get("name", ""))


def ensure_commands(guild_id, token, bot_name):
    """If guild_id is allowed (and not Squad/HQ), copy this bot's Ghost Squad commands there. Never raises.
    Returns "put", "same", "skip" or "error"."""
    try:
        allowed = allowed_guilds()
        gid = str(guild_id or "")
        if allowed is None or not token or gid not in allowed or gid in (SQUAD, HQ):
            return "skip"
        st, me = _json("GET", "/users/@me", token)
        app = (me or {}).get("id")
        if st != 200 or not app:
            return "error"
        st, squad = _json("GET", "/applications/%s/guilds/%s/commands" % (app, SQUAD), token)
        if st != 200 or not squad:
            return "skip"  # nothing member-facing for this bot (or not in Squad): nothing to copy
        ok = EXTRA_GUILD_COMMANDS.get(str(app))
        if not ok:
            return "skip"  # this bot has no commands that work outside Squad/HQ
        want = _clean([c for c in squad if c.get("name") in ok])
        if not want:
            return "skip"
        st, have = _json("GET", "/applications/%s/guilds/%s/commands" % (app, gid), token)
        if st != 200:
            return "error"
        if _clean(have) == want:
            return "same"
        st, _r = _json("PUT", "/applications/%s/guilds/%s/commands" % (app, gid), token, want)
        _log(bot_name, "auto-registered %d commands in" % len(want), gid, "HTTP", st)
        return "put" if st == 200 else "error"
    except Exception as e:
        _log(bot_name, "ensure_commands error", type(e).__name__)
        return "error"


def leave_if_foreign(guild_id, guild_name, token, bot_name, alert=True):
    """Leave guild_id if it is not allowed. Returns True only if a leave was attempted."""
    try:
        allowed = allowed_guilds()
        if allowed is None:
            _log(bot_name, "allowlist unavailable; doing nothing")
            return False
        gid = str(guild_id or "")
        if gid in allowed and token:
            ensure_commands(gid, token, bot_name)  # allowed server: make sure its commands exist
            return False
        if not gid.isdigit() or gid in allowed or not token:
            return False
        st = _req("DELETE", "/users/@me/guilds/" + gid, token)
        _log(bot_name, "left non-allowed guild", repr(guild_name), gid, "HTTP", st)
        if alert:
            post_alert(bot_name, gid, guild_name, st)
        return True
    except Exception as e:
        _log(bot_name, "error", type(e).__name__)
        return False


def check_ready(d, token, bot_name):
    for g in (d or {}).get("guilds") or []:
        if isinstance(g, dict):
            leave_if_foreign(g.get("id"), g.get("name"), token, bot_name)


def on_gateway_event(t, d, token, bot_name, background=True):
    """Hook for raw-websocket gateways: call for every dispatch; acts only on READY / GUILD_CREATE."""
    try:
        if t == "READY":
            fn, args = check_ready, (d, token, bot_name)
        elif t == "GUILD_CREATE":
            d = d or {}
            fn, args = leave_if_foreign, (d.get("id"), d.get("name"), token, bot_name)
        else:
            return
        if background:
            threading.Thread(target=fn, args=args, daemon=True).start()
        else:
            fn(*args)
    except Exception:
        pass


async def check_client(client, bot_name, token=None):
    """discord.py hook for on_ready: leave every non-allowed guild the client is in."""
    import asyncio
    try:
        tok = token or client.http.token
        for g in list(getattr(client, "guilds", []) or []):
            await asyncio.to_thread(leave_if_foreign, g.id, getattr(g, "name", None), tok, bot_name)
    except Exception as e:
        _log(bot_name, "client check error", type(e).__name__)


async def check_guild(guild, bot_name, token=None):
    """discord.py hook for on_guild_join."""
    import asyncio
    try:
        tok = token or guild._state.http.token
        await asyncio.to_thread(leave_if_foreign, guild.id, getattr(guild, "name", None), tok, bot_name)
    except Exception as e:
        _log(bot_name, "guild check error", type(e).__name__)


BOTS = [("Grok", "DISCORD_BOT_TOKEN"), ("Update Grok", "DISCORD_SYSTEM_BOT_TOKEN"),
        ("Grok Enforcer", "DISCORD_MOD_BOT_TOKEN"), ("DJ grok", "DISCORD_MUSIC_BOT_TOKEN"),
        ("Apply grok", "DISCORD_APPLY_BOT_TOKEN")] + [("VC Guard %d" % i, "VOICE_LISTENER_TOKEN_%d" % i) for i in range(1, 9)]


def sweep_all(leave=False):
    """REST sweep of all 13 bots. Returns {bot: {...}}. Never prints tokens."""
    import bot_env; bot_env.inherit_discord_tokens()
    out = {}
    for name, k in BOTS:
        tok = os.environ.get(k)
        if not tok:
            out[name] = {"error": "missing token"}; continue
        r = urllib.request.Request(API + "/users/@me/guilds", headers={
            "Authorization": "Bot " + tok, "User-Agent": "DiscordBot (ghost-guild-guard, 1.0)"})
        guilds = None
        for attempt in range(5):
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    guilds = json.loads(resp.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    try:
                        time.sleep(min(float(json.loads(e.read()).get("retry_after", 2)), 15) + 0.5)
                    except Exception:
                        time.sleep(3)
                    continue
                out[name] = {"error": "HTTPError %s" % e.code}; break
            except Exception as e:
                out[name] = {"error": type(e).__name__}; break
        if guilds is None:
            out.setdefault(name, {"error": "HTTP 429 after retries"}); continue
        allowed = allowed_guilds()
        foreign = [{"id": g["id"], "name": g.get("name")} for g in guilds if allowed is not None and g["id"] not in allowed]
        left = []
        if leave and allowed is not None:
            for g in foreign:
                if leave_if_foreign(g["id"], g["name"], tok, name):
                    left.append(g)
        out[name] = {"guilds": [{"id": g["id"], "name": g.get("name")} for g in guilds], "foreign": foreign, "left": left}
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(sweep_all(leave="--leave" in sys.argv), indent=1, ensure_ascii=False))
