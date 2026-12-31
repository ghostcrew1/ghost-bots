"""Grok Enforcer gateway: slash-command interactions plus test-mode suspicious-activity watch."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import railway_guard  # exits if this bot is hosted on Railway (see railway_hosting.json)

import bot_env; bot_env.inherit_discord_tokens()
import json, os, random, socket, threading, time
import websocket

D = "/data/discord"
G = "1465029066401779815"
MOD_APP = "1572676660745084958"
MOD_TOKEN = os.environ["DISCORD_MOD_BOT_TOKEN"]
INTENT_BASE = (1 << 0) | (1 << 2) | (1 << 9) | (1 << 21)  # GUILDS, GUILD_MODERATION, GUILD_MESSAGES, AUTO_MODERATION_EXECUTION
INTENT_MESSAGE_CONTENT = 1 << 15  # needed to read Owner message text; REST fetch is the fallback
_use_content_intent = True
INTENTS = INTENT_BASE | INTENT_MESSAGE_CONTENT


import dapi
dapi.APP = MOD_APP
dapi.TOKEN = MOD_TOKEN
import extras
import test_guard
import hosted_music_cleanup


def _handle(inter, reply):
    import pwguard
    if pwguard.resume(inter, reply, _handle):
        return
    typ = inter.get("type")
    import helper_timeout as HT  # ⭐ Helper timeout/kick/ban: /helper-timeout, /helper-kick, /helper-ban + Owner buttons (DM, no guild)
    if HT.is_owner_button(inter):
        HT.handle_button(inter, reply)
        return
    if typ == 2 and (inter.get("data") or {}).get("name") in HT.CMD_NAMES:
        HT.handle_command(inter, reply)
        return
    import ban_appeals  # ⚖️ ban appeals: DM button / modal (no guild) and Ghost HQ Approve / Deny buttons
    if ban_appeals.is_appeal_interaction(inter):
        ban_appeals.handle_component(inter, reply)
        return
    import ghost_hq  # Ghost HQ mod commands act on The Ghost Community
    if not ghost_hq.to_community(inter, MOD_APP):
        if typ in (2, 3, 5):
            reply(inter, extras.eph("That command isn't available in Ghost HQ. Use it in Ghost Squad 👻." if ghost_hq.is_admin_guild(inter.get("guild_id")) else "This only works in Ghost Squad 👻 or Ghost HQ."))
        return
    if typ != 2:
        return
    name = (inter.get("data") or {}).get("name")
    uid, member = dapi.clicker(inter)
    import hq_pick  # HQ-ONLY: every mod command is an admin command, so it refuses outside Ghost HQ
    refusal = hq_pick.squad_refusal(inter)
    if refusal:
        reply(inter, extras.eph(refusal))
        return
    if name not in extras.MOD:
        reply(inter, extras.eph("Unknown command."))
        return
    bad = hq_pick.normalize(inter)  # HQ pickers (member / channel) are Ghost Squad lookups
    if bad:
        reply(inter, extras.eph("⚠️ " + bad))
        return
    extras.handle_command(inter, reply, uid, member, name)


def _autocomplete(inter):
    """Type 4: live member search for Ghost HQ's mod commands. Answered directly (never auto-deferred)."""
    import ghost_hq, hq_members, hq_pick
    try:
        if ghost_hq.to_community(inter, MOD_APP) and inter.get("_origin_guild") == ghost_hq.ADMIN_GUILD:
            name = (inter.get("data") or {}).get("name")
            uid, _m = dapi.clicker(inter)
            if name in extras.MOD and hq_pick.is_pick_focus(inter):
                hq_pick.autocomplete(inter, allowed=extras._owner_ok(uid, inter))
                return
        dapi.respond(inter, {"choices": []}, 8)  # not allowed / unknown: empty list
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "autocomplete error", type(e).__name__, str(e)[:120], flush=True)


def handle_safe(inter):
    if inter.get("type") == 4:
        return _autocomplete(inter)
    """Auto-ACK (defer) if a handler takes >1.8 s; clean error message on any failure."""
    import interact_guard
    interact_guard.run(inter, _handle, app_id=MOD_APP)


def _force_close(ws):
    """Drop a dead gateway socket immediately so recv() does not sit on a long timeout."""
    try:
        sock = getattr(ws, "sock", None)
        if sock is not None:
            try: sock.shutdown(socket.SHUT_RDWR)
            except Exception: pass
        ws.close()
    except Exception:
        pass


def session():
    ws = websocket.create_connection("wss://gateway.discord.gg/?v=10&encoding=json", timeout=60)
    hello = json.loads(ws.recv())
    interval = hello["d"]["heartbeat_interval"] / 1000
    seq = {"s": None}
    alive = {"ok": True}
    acked = {"ok": True}
    ws.settimeout(5)

    def beat():
        time.sleep(interval * random.random())
        while alive["ok"]:
            if not acked["ok"]:
                print(time.strftime("%H:%M:%S"), "heartbeat not ACKed, reconnecting", flush=True)
                alive["ok"] = False
                _force_close(ws)
                break
            acked["ok"] = False
            try:
                ws.send(json.dumps({"op": 1, "d": seq["s"]}))
            except Exception:
                alive["ok"] = False
                _force_close(ws)
                break
            end = time.monotonic() + interval
            ack_by = time.monotonic() + 12  # a healthy ACK takes <1 s; 12 s of silence = zombie socket
            while alive["ok"] and time.monotonic() < end:
                if not acked["ok"] and time.monotonic() > ack_by:
                    print(time.strftime("%H:%M:%S"), "heartbeat ACK overdue (12s), reconnecting", flush=True)
                    alive["ok"] = False
                    _force_close(ws)
                    break
                time.sleep(0.5)

    threading.Thread(target=beat, daemon=True).start()
    global _use_content_intent
    intents = INTENT_BASE | (INTENT_MESSAGE_CONTENT if _use_content_intent else 0)
    print("mod gateway identifying", "with" if _use_content_intent else "without", "MESSAGE_CONTENT", flush=True)
    ws.send(json.dumps({"op": 2, "d": {"token": MOD_TOKEN, "intents": intents,
             "properties": {"os": "linux", "browser": "ghostbot", "device": "enforcer"}}}))
    last_event = time.monotonic()
    got_ready = False
    try:
        while alive["ok"]:
            try:
                raw = ws.recv()
            except (websocket.WebSocketTimeoutException, TimeoutError):
                if not alive["ok"]:
                    break
                if time.monotonic() - last_event > max(interval * 2, 30):
                    print(time.strftime("%H:%M:%S"), "mod gateway silent, reconnecting", flush=True)
                    break
                continue
            except Exception as e:
                # Closed after identify is typical when a privileged intent isn't enabled (4014).
                if not got_ready and _use_content_intent:
                    print("mod gateway: MESSAGE_CONTENT not enabled; using REST fetch for Owner tests", flush=True)
                    _use_content_intent = False
                else:
                    print(time.strftime("%H:%M:%S"), "mod gateway recv", type(e).__name__, flush=True)
                break
            if not raw:
                break
            last_event = time.monotonic()
            p = json.loads(raw)
            if p.get("s") is not None:
                seq["s"] = p["s"]
            if p["op"] == 11:
                acked["ok"] = True
            if p["op"] == 1:
                try:
                    ws.send(json.dumps({"op": 1, "d": seq["s"]}))
                except Exception:
                    pass
            if p["op"] in (7, 9):
                break
            if p.get("t") == "READY":
                got_ready = True
                print("mod gateway ready", "content_intent=" + ("on" if _use_content_intent else "off"), flush=True)
            if p.get("t") in ("READY", "GUILD_CREATE"):
                try:
                    import guild_guard  # 👻 auto-leave servers that aren't Ghost Squad / Ghost HQ / test server
                    guild_guard.on_gateway_event(p.get("t"), p.get("d"), MOD_TOKEN, "Grok Enforcer")
                except Exception:
                    pass
            if p.get("t") == "INTERACTION_CREATE":
                threading.Thread(target=handle_safe, args=(p["d"],), daemon=True).start()
            elif p.get("t") == "AUTO_MODERATION_ACTION_EXECUTION":
                data = p.get("d") or {}
                def _am(dd=data):
                    try:
                        import automod_language
                        automod_language.on_gateway_event(dd)
                    except Exception as e:
                        print(time.strftime("%H:%M:%S"), "automod language error", type(e).__name__, flush=True)
                threading.Thread(target=_am, daemon=True).start()
            elif p.get("t") in ("GUILD_AUDIT_LOG_ENTRY_CREATE", "MESSAGE_CREATE"):
                data = p.get("d") or {}
                if p.get("t") == "GUILD_AUDIT_LOG_ENTRY_CREATE":  # 📒 permanent record: human + bot kicks, bans, unbans, timeouts
                    def _rec(dd=data):
                        try:
                            import member_records; member_records.on_audit_event(dd)
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "member record audit error", type(e).__name__, flush=True)
                    threading.Thread(target=_rec, daemon=True).start()
                    def _purge(dd=data):  # 🗂️ Admin kick/ban/timeout -> archive + delete the target's flagged messages
                        try:
                            import case_purge; case_purge.on_audit_entry(dd)
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "case purge audit error", type(e).__name__, flush=True)
                    threading.Thread(target=_purge, daemon=True).start()
                if p.get("t") == "MESSAGE_CREATE":
                    try:
                        hosted_music_cleanup.on_message(data)
                    except Exception as e:
                        print(time.strftime("%H:%M:%S"), "hosted music cleanup error", type(e).__name__, str(e)[:200], flush=True)
                    def _squad_filters(dd=data):
                        try:
                            import self_promo
                            self_promo.on_gateway_message(dd)
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "self promo error", type(e).__name__, flush=True)
                        spam_out = {}
                        try:
                            import spam_filter
                            spam_out = spam_filter.on_squad_message(dd) or {}
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "spam filter error", type(e).__name__, flush=True)
                        # Skip language if spam/link/invite already handled this message (avoids a second punishment).
                        if spam_out.get("handled") and not spam_out.get("owner_test"):
                            return
                        try:
                            author = (dd.get("author") or {})
                            if str(dd.get("guild_id") or "") == G and not author.get("bot"):
                                import automod_language
                                automod_language.on_squad_message(dd)
                        except Exception as e:
                            print(time.strftime("%H:%M:%S"), "language filter error", type(e).__name__, flush=True)
                    threading.Thread(target=_squad_filters, daemon=True).start()
                threading.Thread(target=test_guard.on_gateway_event, args=(p.get("t"), data), daemon=True).start()
    finally:
        alive["ok"] = False
        close_code = getattr(ws, "close_status_code", None)
        try:
            ws.close()
        except Exception:
            pass
        if not got_ready and _use_content_intent:
            print("mod gateway: no READY with MESSAGE_CONTENT (close", close_code, "); using REST fetch for Owner tests", flush=True)
            _use_content_intent = False


def _audit_poll_loop():
    """Every 2 minutes: catch any audit entries the gateway event missed (deduped by audit entry id)."""
    import member_records
    while True:
        try: member_records.poll_audit()
        except Exception as e: print(time.strftime("%H:%M:%S"), "member record poll error", type(e).__name__, flush=True)
        time.sleep(120)


if __name__ == "__main__":
    threading.Thread(target=_audit_poll_loop, daemon=True).start()
    hosted_music_cleanup.start()
    try:  # ⭐ Helper welcome DMs (once per grant) + resume unfinished Helper timeout reviews
        import helper_timeout
        helper_timeout.start()
    except Exception as e:
        print("helper timeout start failed", type(e).__name__, flush=True)
    try:  # ⏳ appeal holds: re-lock rejoiners, recover stuck AI reviews, keep every new channel hidden (every 10 s)
        import ban_appeals
        ban_appeals.start_worker()
    except Exception as e:
        print("appeal hold worker failed to start", type(e).__name__, flush=True)
    import hq_members
    hq_members.prewarm()
    try:  # 🔇 cache language AutoMod rule ids for AUTO_MODERATION_ACTION_EXECUTION
        import automod_language
        automod_language.on_startup()
    except Exception as e:
        print("automod language startup failed", type(e).__name__, flush=True)
    try:
        import spam_filter
        spam_filter.on_startup()
    except Exception as e:
        print("spam filter startup failed", type(e).__name__, flush=True)
    while True:
        try:
            session()
        except Exception as e:
            msg = str(e)
            print("mod gateway error:", type(e).__name__, flush=True)
            # 4014 = privileged intent not enabled on the Enforcer app. Keep running;
            # Owner tests fall back to REST-fetching the message content.
            if _use_content_intent and ("4014" in msg or "disallowed intent" in msg.lower() or "invalid intent" in msg.lower()):
                print("mod gateway: MESSAGE_CONTENT intent not enabled; using REST fetch for Owner tests", flush=True)
                globals()["_use_content_intent"] = False
        time.sleep(5)
