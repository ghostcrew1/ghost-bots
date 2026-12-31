"""Apply grok gateway: the 📝 Applications bot (Appy-style forms, review, control panel).

Runs on its own token (DISCORD_APPLY_BOT_TOKEN, loaded through bot_env). Config-only switch: if that token is
absent, applications.json "host" lets Grok serve the same interactions (see interactions.py hook).
One instance, kept alive by panel_watch.sh. Never logs tokens or passwords.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import railway_guard  # exits if this bot is hosted on Railway (see railway_hosting.json)

import bot_env; bot_env.inherit_discord_tokens()
import json, os, random, socket, threading, time
import websocket

D = "/data/discord"
INTENTS = 1 << 0  # GUILDS only: buttons, selects, modals and slash commands need nothing else
TOKEN_ENV = "DISCORD_APPLY_BOT_TOKEN"

import dapi
import applications as A
APP = str(A.load()["host"]["app_id"])
TOKEN = os.environ[TOKEN_ENV]
dapi.APP = APP
dapi.TOKEN = TOKEN
import interact_guard


def _handle(inter, reply):
    if not A.is_ours(inter):
        return
    A.handle(inter, reply)


def handle_safe(inter):
    if inter.get("type") == 4:  # autocomplete must be answered directly, never auto-deferred
        try:
            return A.autocomplete(inter, dapi.respond)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "autocomplete error", type(e).__name__, flush=True)
            return
    interact_guard.run(inter, _handle, app_id=APP)


def _force_close(ws):
    try:
        sock = getattr(ws, "sock", None)
        if sock is not None:
            try: sock.shutdown(socket.SHUT_RDWR)
            except Exception: pass
        ws.close()
    except Exception:
        pass


def setup_worker():
    """Every 30 s: finish setup that needs the bot to be in the servers (commands, pinned HQ control panel)."""
    while True:
        try:
            A.ensure_setup()
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "applications setup error", type(e).__name__, str(e)[:160], flush=True)
        time.sleep(30)


def session():
    ws = websocket.create_connection("wss://gateway.discord.gg/?v=10&encoding=json", timeout=60)
    hello = json.loads(ws.recv())
    interval = hello["d"]["heartbeat_interval"] / 1000
    seq = {"s": None}; alive = {"ok": True}; acked = {"ok": True}
    ws.settimeout(5)

    def beat():
        time.sleep(interval * random.random())
        while alive["ok"]:
            if not acked["ok"]:
                print(time.strftime("%H:%M:%S"), "heartbeat not ACKed, reconnecting", flush=True)
                alive["ok"] = False; _force_close(ws); break
            acked["ok"] = False
            try:
                ws.send(json.dumps({"op": 1, "d": seq["s"]}))
            except Exception:
                alive["ok"] = False; _force_close(ws); break
            end = time.monotonic() + interval
            ack_by = time.monotonic() + 12
            while alive["ok"] and time.monotonic() < end:
                if not acked["ok"] and time.monotonic() > ack_by:
                    print(time.strftime("%H:%M:%S"), "heartbeat ACK overdue (12s), reconnecting", flush=True)
                    alive["ok"] = False; _force_close(ws); break
                time.sleep(0.5)

    threading.Thread(target=beat, daemon=True).start()
    ws.send(json.dumps({"op": 2, "d": {"token": TOKEN, "intents": INTENTS,
             "properties": {"os": "linux", "browser": "ghostbot", "device": "apply"}}}))
    last_event = time.monotonic()
    try:
        while alive["ok"]:
            try:
                raw = ws.recv()
            except (websocket.WebSocketTimeoutException, TimeoutError):
                if not alive["ok"]: break
                if time.monotonic() - last_event > max(interval * 2, 30):
                    print(time.strftime("%H:%M:%S"), "apply gateway silent, reconnecting", flush=True); break
                continue
            if not raw: break
            last_event = time.monotonic()
            p = json.loads(raw)
            if p.get("s") is not None: seq["s"] = p["s"]
            if p["op"] == 11: acked["ok"] = True
            if p["op"] == 1:
                try: ws.send(json.dumps({"op": 1, "d": seq["s"]}))
                except Exception: pass
            if p["op"] in (7, 9): break
            if p.get("t") == "READY": print(time.strftime("%H:%M:%S"), "apply gateway ready", flush=True)
            if p.get("t") in ("READY", "GUILD_CREATE"):
                try:
                    import guild_guard  # 👻 auto-leave servers that aren't Ghost Squad / Ghost HQ / test server
                    guild_guard.on_gateway_event(p.get("t"), p.get("d"), TOKEN, "Apply grok")
                except Exception:
                    pass
            if p.get("t") == "INTERACTION_CREATE":
                threading.Thread(target=handle_safe, args=(p["d"],), daemon=True).start()
            elif p.get("t") == "GUILD_CREATE":
                threading.Thread(target=lambda: A.ensure_setup(), daemon=True).start()
    finally:
        alive["ok"] = False
        try: ws.close()
        except Exception: pass


if __name__ == "__main__":
    threading.Thread(target=setup_worker, daemon=True).start()
    while True:
        try:
            session()
        except Exception as e:
            print("apply gateway error:", e, flush=True)
        time.sleep(5)
