"""Universal 3-second safety net for every Discord interaction (Grok and Grok Enforcer).

Wrap each INTERACTION_CREATE in `Responder(inter, app_id, token)`:
  * a watchdog (default 1.8 s) sends Discord's type-5/6 "thinking" ACK automatically when a handler has not
    answered yet, so a slow command can NEVER show "The application did not respond";
  * every later reply / edit is routed correctly: after a deferral a normal reply becomes an edit of the
    deferred message (or an ephemeral follow-up for a deferred button), after a first reply it becomes a follow-up;
  * unexpected errors become a clean message instead of silence.
No tokens, passwords or option values are ever logged here.
"""
import threading
import time

import dapi

DISCORD_EPOCH_MS = 1420070400000
WATCHDOG_SECONDS = 1.8
# Commands that answer publicly (everything else is deferred ephemeral so private output stays private).
# Buttons whose ONLY valid answer is a modal (type 9). A modal can never follow a defer, so the watchdog must not
# ACK these first; the handler answers them immediately.
MODAL_OPENER_PREFIXES = ("partner:open", "partner:deny:", "ticket_open_modal", "ticket_reply_modal:", "appeal_open_modal:", "appeal_record_pick:", "owner_report_open_modal", "owner_report_reply_modal:", "aplm:", "rec:")  # aplm: = 📝 Applications buttons (every one opens a pop-up form)
MODAL_OPENER_COMMANDS = frozenset({"partner-ad", "edit-message"})  # slash commands whose first reply is a modal (type 9)
PUBLIC_COMMANDS = {"coinflip", "rank", "roll", "faq", "count", "server", "avatar", "banner", "userinfo"}


def interaction_age(inter):
    try:
        return time.time() - (((int(inter["id"]) >> 22) + DISCORD_EPOCH_MS) / 1000.0)
    except Exception:
        return 0.0


class Responder:
    """Callable with the same signature as dapi.respond(inter, data, typ=4)."""

    def __init__(self, inter, app_id=None, watchdog=WATCHDOG_SECONDS, send=None, edit=None, follow=None):
        self.inter = inter
        self.app_id = app_id or dapi.APP
        self.state = "none"  # none | deferred_msg (type 5) | deferred_update (type 6) | replied
        self.lock = threading.RLock()
        self._send = send or (lambda typ, data: dapi.respond(inter, data, typ))
        self._edit = edit or (lambda data: dapi.req("PATCH", f"/webhooks/{self.app_id}/{inter['token']}/messages/@original", data))
        self._follow = follow or (lambda data: dapi.req("POST", f"/webhooks/{self.app_id}/{inter['token']}", data))
        self.timer = None
        if watchdog is not None:
            delay = max(0.0, watchdog - interaction_age(inter))  # time already lost in the queue counts too
            self.timer = threading.Timer(delay, self._auto_defer)
            self.timer.daemon = True
            self.timer.start()

    # ---- helpers
    def _public(self):
        data = self.inter.get("data") or {}
        return self.inter.get("type") == 2 and data.get("name") in PUBLIC_COMMANDS

    def _modal_opener(self):
        """True when the only valid first reply is a modal (type 9). Auto-defer would make that illegal."""
        data = self.inter.get("data") or {}
        t = self.inter.get("type")
        cid = data.get("custom_id") or ""
        if t == 3 and cid.startswith(MODAL_OPENER_PREFIXES):
            return True
        if t == 2 and data.get("name") in MODAL_OPENER_COMMANDS:
            return True
        return False

    def _auto_defer(self):
        with self.lock:
            if self.state != "none":
                return
            if self._modal_opener():
                return
            try:
                if self.inter.get("type") in (3, 5):  # button / modal: silent "working" state
                    self._send(6 if self.inter.get("type") == 3 else 5, {"flags": 64} if self.inter.get("type") == 5 else None)
                    self.state = "deferred_update" if self.inter.get("type") == 3 else "deferred_msg"
                else:
                    self._send(5, {} if self._public() else {"flags": 64})
                    self.state = "deferred_msg"
                print(time.strftime("%H:%M:%S"), "interaction auto-deferred (handler >%.1fs)" % WATCHDOG_SECONDS, flush=True)
            except Exception as e:  # already acked by the handler's own call, or the interaction expired
                print(time.strftime("%H:%M:%S"), "auto-defer failed", type(e).__name__, flush=True)

    @staticmethod
    def _clean(data):
        d = dict(data or {})
        d.pop("flags", None)  # flags cannot be changed after the first response
        return d

    def cancel(self):
        if self.timer:
            self.timer.cancel()

    # ---- the reply function handlers call
    def __call__(self, inter, data, typ=4):
        if typ not in (5, 6, 8, 9) and data:
            try:
                import ghost_hq, names
                if ghost_hq.from_hq(self.inter):
                    data = names.annotate_payload(data)
            except Exception:
                pass
        with self.lock:
            st = self.state
            if st == "none":
                r = self._send(typ, data)
                if typ == 5: self.state = "deferred_msg"
                elif typ == 6: self.state = "deferred_update"
                else: self.state = "replied"
                return r
            if typ in (5, 6):
                return None  # already acknowledged; a second deferral is a no-op
            if typ == 9:  # modal cannot open after an ACK
                typ, data = 4, {"content": "That took too long to open. Please run the command again.", "flags": 64}
            if st == "deferred_msg":
                self.state = "replied"
                return self._edit(self._clean(data))
            if st == "deferred_update":
                self.state = "replied"
                if typ == 7:
                    return self._edit(self._clean(data))
                return self._follow(dict(data or {}))
            # already replied once: later replies are follow-ups; component updates edit the message
            if typ == 7:
                return self._edit(self._clean(data))
            return self._follow(dict(data or {}))

    def fail(self, text="⚠️ Something went wrong. Try again in a moment."):
        """Last-resort clean error message that works in any state."""
        try:
            data = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}
            if self.state in ("none",):
                return self(self.inter, data)
            if self.state == "replied":
                return self._follow(data)
            return self(self.inter, data)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "interaction error reply failed", type(e).__name__, flush=True)


def run(inter, handler, app_id=None, watchdog=WATCHDOG_SECONDS):
    """Run handler(inter, reply) under a Responder; always ends with the interaction answered or a clean error."""
    rs = Responder(inter, app_id=app_id, watchdog=watchdog)
    try:
        handler(inter, rs)
    except Exception as e:
        print(time.strftime("%H:%M:%S"), "interaction error", type(e).__name__, str(e)[:200], flush=True)
        rs.fail()
    # If the handler returned without answering (it handed the work to a background thread), the watchdog keeps
    # running and sends the ACK by itself; later replies/edits are routed through `rs`.
    return rs
