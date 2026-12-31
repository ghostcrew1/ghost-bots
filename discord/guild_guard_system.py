"""Update Grok guild guard: small gateway session for Update Grok (which otherwise only uses REST).
Leaves any server that is not Ghost Squad, Ghost HQ or Ghost's Server (test). See guild_guard.py.
Started and kept alive by railway/supervisor.sh. Never logs tokens."""
import sys as _s; _s.path.insert(0, '/data/discord')
import bot_env; bot_env.inherit_discord_tokens()
import json, os, random, threading, time
import websocket
import guild_guard

NAME = "Update Grok"
TOKEN = os.environ.get("DISCORD_SYSTEM_BOT_TOKEN")


def session():
    ws = websocket.create_connection("wss://gateway.discord.gg/?v=10&encoding=json", timeout=60)
    hello = json.loads(ws.recv()); interval = hello["d"]["heartbeat_interval"] / 1000
    seq = {"s": None}; alive = {"ok": True}; acked = {"ok": True}
    ws.settimeout(5)

    def beat():
        time.sleep(interval * random.random())
        while alive["ok"]:
            if not acked["ok"]:
                alive["ok"] = False
                try: ws.close()
                except Exception: pass
                break
            acked["ok"] = False
            try: ws.send(json.dumps({"op": 1, "d": seq["s"]}))
            except Exception:
                alive["ok"] = False; break
            time.sleep(interval)
    threading.Thread(target=beat, daemon=True).start()
    ws.send(json.dumps({"op": 2, "d": {"token": TOKEN, "intents": 1 << 0,
             "properties": {"os": "linux", "browser": "ghostbot", "device": "guildguard"}}}))
    last = time.monotonic()
    try:
        while alive["ok"]:
            try:
                raw = ws.recv()
            except (websocket.WebSocketTimeoutException, TimeoutError):
                if not alive["ok"]: break
                if time.monotonic() - last > max(interval * 2, 30): break
                continue
            except Exception:
                break
            if not raw: break
            last = time.monotonic()
            p = json.loads(raw)
            if p.get("s") is not None: seq["s"] = p["s"]
            if p["op"] == 11: acked["ok"] = True
            if p["op"] == 1:
                try: ws.send(json.dumps({"op": 1, "d": seq["s"]}))
                except Exception: pass
            if p["op"] in (7, 9): break
            if p.get("t") == "READY":
                print(time.strftime("%H:%M:%S"), "guild guard (Update Grok) ready", flush=True)
            guild_guard.on_gateway_event(p.get("t"), p.get("d"), TOKEN, NAME)
    finally:
        alive["ok"] = False
        try: ws.close()
        except Exception: pass


if __name__ == "__main__":
    if not TOKEN:
        print("guild_guard_system: DISCORD_SYSTEM_BOT_TOKEN not set; exiting", flush=True)
        raise SystemExit(0)
    import fcntl
    _fl = open("/data/tmp/guild_guard_system.flock", "w")
    try:
        fcntl.flock(_fl, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit(0)
    while True:
        try:
            session()
        except Exception as e:
            print("guild guard (Update Grok) error:", type(e).__name__, flush=True)
        time.sleep(5)
