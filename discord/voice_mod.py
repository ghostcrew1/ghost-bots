"""🎙️ Grok Enforcer voice moderation (separate process; panel_watch.sh keeps ONE instance alive).

Joins (self-muted) the Ghost Squad VC with the most humans, receives each speaker's audio in memory,
transcribes it locally with Vosk (small English model, free, CPU), and checks it with voice_filter.
Never writes audio to disk and never stores transcripts: only the masked flagged word is kept.

On a hit: member_records 'warning' (source='voice', filter='language'), HQ #🔨ban-kick-timeout-log line,
short DM. 3 language hits in 1 hour (voice + text filter share the window) = 15-minute timeout + voice disconnect.
The Owner is never punished: he gets a 🧪 test-confirmation DM and the HQ line is marked as an Owner test.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
from bot_env import ensure_discord_tokens
ensure_discord_tokens(required=("DISCORD_MOD_BOT_TOKEN", "DISCORD_BOT_TOKEN"))
import os
os.environ.setdefault("OMP_NUM_THREADS", "1")
import sys, asyncio, datetime, json, logging, queue, threading, time, urllib.parse, urllib.request, urllib.error
import numpy as np
import discord
from discord.ext import voice_recv
from discord.ext.voice_recv import opus as vr_opus
import voice_filter as VF

D = "/data/discord"
G = 1465029066401779815
OWNER = "1516119617980989466"
API = "https://discord.com/api/v10"
MODEL_DIR = f"{D}/voice_models/vosk-model-small-en-us-0.15"
STATE_FILE = f"{D}/voice_mod.json"
VC_MAKER = {"1561921114371006528"}          # ➕│VC Maker (joining it spawns a VC) — never join
LEAVE_GRACE = 45                              # seconds a home VC must stay empty before the guard leaves
DEBOUNCE = 60                                 # seconds a busier VC must stay busier before moving
HIT_COOLDOWN = 12                             # one hit per speaker per 12 s (a rant isn't 3 hits in 3 s)
MAX_UTTER = 12.0                              # force-finalize long speech every 12 s
SILENCE_FLUSH = 0.9                           # finalize after 0.9 s of no packets
WHISPER_MODEL = "base.en"                     # second-pass transcriber (much better than Vosk on real mic audio); "" disables
WHISPER_DIR = f"{D}/voice_models/whisper"
MIN_UTTER_BYTES = 16000 * 2 * 0.35            # ignore <0.35 s blips
MAX_BACKLOG = 1500                            # ~30 s of frames; beyond this, drop to keep CPU sane

log = logging.getLogger("voice_mod")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("discord.voice_state").setLevel(logging.CRITICAL)  # connect failures are logged by join_fresh
for noisy in ("discord.ext.voice_recv", "discord.gateway", "discord.client"):
    logging.getLogger(noisy).setLevel(logging.WARNING)


# ─────────────── DAVE (E2EE) receive patch ───────────────
# voice-recv 0.5.2a doesn't decrypt Discord's end-to-end voice layer yet (upstream PR #58). discord.py 2.7 +
# davey already keeps the DAVE session. Use the voice-recv PR #65 receive path: decrypt before opus,
# never decrypt a frame twice (FEC peek), drop frames until the MLS session is ready instead of
# decoding ciphertext into silence, and never let OpusError kill the packet router.
try:
    import davey
except ImportError:
    davey = None
from discord.opus import Decoder as _OpusDecoder, OpusError as _OpusError

_orig_pd_init = vr_opus.PacketDecoder.__init__
_orig_pd_reset = vr_opus.PacketDecoder.reset


def _pd_init(self, *a, **k):
    _orig_pd_init(self, *a, **k)
    self._dave_ok, self._dave_bad = set(), set()
    self._dave_drops = self._opus_errors = 0


def _pd_reset(self):
    _orig_pd_reset(self)
    self._dave_ok.clear(); self._dave_bad.clear()


def _pd_process_packet(self, packet):
    member = self._get_cached_member()
    if member is None:
        self._cached_id = self.sink.voice_client._get_id_from_ssrc(self.ssrc)
        member = self._get_cached_member()
    self._last_seq = packet.sequence
    self._last_ts = packet.timestamp
    if not self._dave_decrypt(packet):
        return None
    pcm = None
    if not self.sink.wants_opus():
        packet, pcm = self._decode_packet(packet)
    return vr_opus.VoiceData(packet, member, pcm=pcm)


def _dave_log_drop(self, reason):
    self._dave_drops += 1
    if self._dave_drops == 1 or self._dave_drops % 250 == 0:
        log.warning("DAVE: dropped %s undecryptable frame(s) on ssrc %s (%s)", self._dave_drops, self.ssrc, reason)


def _dave_decrypt(self, packet, *, peek=False):
    if davey is None or not packet or not packet.decrypted_data:
        return True
    seq = packet.sequence
    if not peek:
        if seq in self._dave_ok:
            self._dave_ok.discard(seq); return True
        if seq in self._dave_bad:
            self._dave_bad.discard(seq); return False
    ok = self._dave_decrypt_inner(packet)
    if peek:
        if len(self._dave_ok) + len(self._dave_bad) > 64:
            self._dave_ok.clear(); self._dave_bad.clear()
        (self._dave_ok if ok else self._dave_bad).add(seq)
    return ok


def _dave_decrypt_inner(self, packet):
    if packet.is_silence():
        return True
    vc = self.sink.voice_client
    state = getattr(vc, "_connection", None)
    if not getattr(state, "dave_protocol_version", 0):
        return True
    session = getattr(state, "dave_session", None)
    if session is None or not session.ready:
        self._dave_log_drop("session not ready")
        return False
    user_id = self._cached_id
    if user_id is None:
        user_id = self._cached_id = vc._get_id_from_ssrc(self.ssrc)
    if user_id is None:
        self._dave_log_drop("ssrc not mapped to a user yet")
        return False
    try:
        packet.decrypted_data = session.decrypt(int(user_id), davey.MediaType.audio, bytes(packet.decrypted_data))
        return True
    except BaseException as e:
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        if "UnencryptedWhenPassthroughDisabled" in (str(e) or repr(e)):
            return True
        self._dave_log_drop(str(e) or type(e).__name__)
        return False


def _decode_safe(self, data, *, fec):
    assert self._decoder is not None
    try:
        return self._decoder.decode(data, fec=fec)
    except _OpusError as e:
        self._opus_errors += 1
        if self._opus_errors == 1 or self._opus_errors % 250 == 0:
            log.warning("Opus decode error on ssrc %s (%s total): %s", self.ssrc, self._opus_errors, e)
    try:
        return self._decoder.decode(None, fec=False)
    except _OpusError:
        return b"\x00" * 3840


def _pd_decode_packet(self, packet):
    assert self._decoder is not None
    if packet:
        return packet, self._decode_safe(packet.decrypted_data, fec=False)
    next_packet = self._buffer.peek_next()
    if next_packet is not None and self._dave_decrypt(next_packet, peek=True):
        pcm = self._decode_safe(next_packet.decrypted_data, fec=True)
    else:
        pcm = self._decode_safe(None, fec=False)
    return packet, pcm


vr_opus.PacketDecoder.__init__ = _pd_init
vr_opus.PacketDecoder.reset = _pd_reset
vr_opus.PacketDecoder._process_packet = _pd_process_packet
vr_opus.PacketDecoder._dave_log_drop = _dave_log_drop
vr_opus.PacketDecoder._dave_decrypt = _dave_decrypt
vr_opus.PacketDecoder._dave_decrypt_inner = _dave_decrypt_inner
vr_opus.PacketDecoder._decode_safe = _decode_safe
vr_opus.PacketDecoder._decode_packet = _pd_decode_packet


# ─────────────── voice endpoint port patch ───────────────
# This box's egress only passes TLS on port 443; Discord hands out voice endpoints like host:2053, but the same
# voice servers accept wss on 443. Strip the port so the voice websocket goes to :443.
from discord import voice_state as _vs
import dave_fix  # davey 0.2 prepare/execute transition (session.ready) — must load before the logging hooks below
_orig_vsu = _vs.VoiceConnectionState.voice_server_update


_LAST_EP = {}  # raw voice endpoint host:port last handed out, per guild (diagnostics + non-443 fail-fast)


# "443" = force the voice websocket to :443 (this box's usual path). "orig" = use the port Discord advertised.
_EP_MODE = "443"

async def _vsu_443(self, data):
    try:
        ep = data.get("endpoint")
        _LAST_EP["ep"] = ep
        raw = (ep or "").replace("wss://", "")
        if _EP_MODE == "443" and raw and ":" in raw:
            data = dict(data); data["endpoint"] = raw.rsplit(":", 1)[0]
    except Exception:
        pass
    return await _orig_vsu(self, data)


_vs.VoiceConnectionState.voice_server_update = _vsu_443

# Keep logging DAVE/MLS voice-websocket frames so we can see why the session might not become ready.
from discord.gateway import DiscordVoiceWebSocket as _DVWS
_orig_recv = _DVWS.received_message
_orig_bin = _DVWS.received_binary_message


def _who_ws(ws):
    try: return ws._connection.user.name
    except Exception: return "?"


async def _recv_msg(self, msg):
    try:
        op = msg.get("op")
        if op in (2, 4, 11, 13, 21, 22, 23, 24, 31):  # session description + DAVE JSON ops
            d = msg.get("d") or {}
            log.info("voice ws[%s] op=%s dave_ver=%s keys=%s", _who_ws(self), op, d.get("dave_protocol_version") or d.get("protocol_version"), list(d)[:8])
    except Exception:
        pass
    return await _orig_recv(self, msg)


async def _recv_bin(self, msg):
    try:
        op = msg[2] if len(msg) > 2 else None
        sess = getattr(self._connection, "dave_session", None)
        log.info("voice binary[%s] op=%s bytes=%s ready=%s", _who_ws(self), op, len(msg or b""), getattr(sess, "ready", None))
    except Exception:
        pass
    try:
        return await _orig_bin(self, msg)
    except Exception as e:
        log.warning("voice binary handler error %s", type(e).__name__)
        raise


_orig_send_bin = _DVWS.send_binary


async def _send_bin(self, opcode, data):
    log.info("voice binary SEND[%s] op=%s bytes=%s", _who_ws(self), opcode, len(data or b""))
    return await _orig_send_bin(self, opcode, data)


_DVWS.received_message = _recv_msg
_DVWS.received_binary_message = _recv_bin
_DVWS.send_binary = _send_bin


# ─────────────── REST helpers (Grok Enforcer token) ───────────────
def api(method, path, body=None, reason=None, owner_dm=False):
    h = {"Authorization": "Bot " + os.environ["DISCORD_MOD_BOT_TOKEN"], "Content-Type": "application/json",
         "User-Agent": "DiscordBot (ghost-enforcer-voice, 1.0)"}
    if reason: h["X-Audit-Log-Reason"] = urllib.parse.quote(reason[:400], safe=" ,.:;()'/-_")
    data = json.dumps(body).encode() if body is not None else None
    opener = quiet._orig if owner_dm else urllib.request.urlopen
    for attempt in range(3):
        r = urllib.request.Request(API + path, data=data, method=method, headers=h)
        try:
            raw = opener(r, timeout=15).read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code == 429 and attempt < 2:
                try: w = float(json.loads(raw.decode() or "{}").get("retry_after", 1))
                except Exception: w = 1.0
                time.sleep(min(w, 5) + 0.2); continue
            raise RuntimeError(f"HTTP {e.code} {method} {path.split('?')[0]}")


def dm(uid, text):
    try:
        ch = api("POST", "/users/@me/channels", {"recipient_id": str(uid)}, owner_dm=str(uid) == OWNER)
        api("POST", f"/channels/{ch['id']}/messages", {"content": text[:2000], "allowed_mentions": {"parse": []}},
            owner_dm=str(uid) == OWNER)
        return True
    except Exception as e:
        log.info("dm failed %s", e); return False


def who(uid, fallback=None):
    try:
        import names
        return names.who(uid, fallback=fallback)
    except Exception:
        return fallback or f"<@{uid}>"


def hq_log(text, color):
    try:
        import admin_log
        admin_log.log_ban(text, color)
    except Exception as e:
        log.info("hq log failed %s", type(e).__name__)


def load_state():
    try: return json.load(open(STATE_FILE))
    except Exception: return {}


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f: json.dump(st, f, indent=1)
    os.replace(tmp, STATE_FILE)


NOTICE = ("🎙️ **Voice chat here is moderated by Grok Enforcer.** It listens for cussing, sexual talk and slurs. "
          "Speech is turned into text on the spot, and no audio or transcripts are saved.\n"
          "1st and 2nd time: a DM warning. 3 times in an hour (text chat counts too): a 15-minute timeout. Keep it clean 👻")
_notice_lock = threading.Lock()


def ensure_notice(channel_id):
    """One non-pinned notice per VC's built-in text chat (ids kept in voice_mod.json). Never raises."""
    cid = str(channel_id)
    with _notice_lock:
        st = load_state(); notes = st.setdefault("notices", {})
        mid = notes.get(cid)
        if mid:
            try:
                api("GET", f"/channels/{cid}/messages/{mid}"); return mid
            except Exception as e:
                if "HTTP 404" not in str(e): return mid
        try:
            m = api("POST", f"/channels/{cid}/messages", {"content": NOTICE, "flags": 4096, "allowed_mentions": {"parse": []}})
            notes[cid] = m["id"]; save_state(st); log.info("notice posted in %s", cid)
            return m["id"]
        except Exception as e:
            log.info("notice failed %s %s", cid, e); return None


# ─────────────── action on a hit ───────────────
_last_hit = {}
_hit_lock = threading.Lock()


def handle_hit(uid, display, vc_name, hits, now=None):
    """hits = [(word, category)]. Returns the action taken ('owner_test' | 'warn' | 'timeout' | 'cooldown')."""
    now = now or time.time()
    uid = str(uid)
    with _hit_lock:
        if now - _last_hit.get(uid, 0) < (3 if uid == OWNER else HIT_COOLDOWN):  # Owner tests: near-instant repeats
            return "cooldown"
        _last_hit[uid] = now
    masked = ", ".join(f"'{VF.mask(w)}'" for w, _ in hits)
    cats = sorted({c for _, c in hits})
    name = who(uid, fallback=f"**{display}** <@{uid}>")
    if uid == OWNER:
        # Reuse the text filter's Owner-test DM + persisted 1-minute delete. Never record, timeout, or post to HQ.
        word, cat = hits[0]
        reason = {"profanity": "profanity", "sexual": "sexual content", "slur": "a slur"}.get(cat, cat)
        try:
            import automod_language as AL
            res = AL.send_owner_test_dm(vc_name, word, reason, place=f"🔊 {vc_name}", now=now)
            log.info("owner test DM sent=%s delete_scheduled=%s", res.get("ok"), res.get("scheduled"))
        except Exception as e:
            log.info("owner test dm failed %s", type(e).__name__)
        log.info("owner test hit (word omitted)")
        return "owner_test"
    import member_records as MR
    try:
        MR.add(uid, "warning", reason=f"Voice language filter: said {masked} in {vc_name}", by="Grok Enforcer",
               source="voice", name=display, filter=VF.LANG_TAG, words=[VF.mask(w) for w, _ in hits], category=cats,
               channel=vc_name, ts=now)
    except Exception as e:
        log.info("record failed %s", type(e).__name__)
    try: n = VF.language_hits(uid, now)
    except Exception: n = 1
    action = VF.decide(n)
    if action == "timeout":
        until = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=VF.TIMEOUT_SEC)).isoformat()
        ok = True
        try:
            api("PATCH", f"/guilds/{G}/members/{uid}", {"communication_disabled_until": until},
                reason=f"Voice language filter: {n} hits in 1 hour (Grok Enforcer)")
        except Exception as e:
            ok = False; log.info("timeout failed %s", e)
        try: api("PATCH", f"/guilds/{G}/members/{uid}", {"channel_id": None}, reason="Voice language filter timeout")
        except Exception as e: log.info("disconnect failed %s", e)
        if ok:
            try:
                MR.add(uid, "timeout", reason=f"15-minute timeout: {n} language hits in 1 hour (last in voice: {masked})",
                       by="Grok Enforcer", source="voice", name=display, filter=VF.LANG_TAG, seconds=VF.TIMEOUT_SEC, ts=now + 0.001)
            except Exception: pass
        dm(uid, f"⏳ You've been timed out for 15 minutes in Ghost Squad for repeated bad language "
                f"({n} times in an hour, last in 🔊 {vc_name}). Keep it clean when you're back.")
        hq_log(f"⏳ **Voice timeout 15m** · {name} said {masked} in 🔊 **{vc_name}** "
               f"({n} language hits in 1 hour). Disconnected from voice."
               + ("" if ok else " ⚠️ Timeout call failed, check Grok Enforcer's role position."), 0xE74C3C)
    else:
        dm(uid, f"⚠️ Heads up from Grok Enforcer: watch your language in 🔊 {vc_name} ({masked}). "
                f"Voice chat is moderated. {n} of {VF.HITS_FOR_TIMEOUT} in an hour; at {VF.HITS_FOR_TIMEOUT} it's a 15-minute timeout.")
        hq_log(f"🎙️ **Voice warning {n}/{VF.HITS_FOR_TIMEOUT}** · {name} said {masked} ({'/'.join(cats)}) "
               f"in 🔊 **{vc_name}**.", 0xE67E22)
    log.info("hit uid=%s action=%s n=%s", uid, action, n)
    return action


# ─────────────── speech-to-text (one thread, one recognizer per speaker) ───────────────
class STT(threading.Thread):
    def __init__(self, on_text):
        super().__init__(daemon=True)
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        self.model = Model(MODEL_DIR)
        self.q = queue.Queue()
        self.on_text = on_text
        self.recs = {}  # uid -> {"rec", "last", "start", "fed"}
        self.dropped = 0
        # Second pass: each finished utterance's audio (RAM only, never disk) is re-transcribed by Whisper, which is far
        # more accurate than Vosk small on real mic audio. The audio buffer is dropped right after.
        self.wq = queue.Queue(maxsize=24)
        self._whisper = None
        if WHISPER_MODEL:
            threading.Thread(target=self._whisper_run, daemon=True).start()

    def _whisper_run(self):
        try:
            from faster_whisper import WhisperModel
            self._whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=2,
                                         download_root=WHISPER_DIR)
            log.info("whisper %s ready", WHISPER_MODEL)
        except Exception as e:
            log.warning("whisper unavailable (%s); using Vosk text only", type(e).__name__)
            self._whisper = False
        while True:
            uid, audio, vtxt = self.wq.get()
            txt = vtxt
            if self._whisper:
                try:
                    a = np.frombuffer(audio, np.int16).astype(np.float32) / 32768
                    segs, _ = self._whisper.transcribe(a, language="en", beam_size=1, vad_filter=False,
                                                       condition_on_previous_text=False, without_timestamps=True)
                    txt = " ".join(x.text for x in segs).strip() or vtxt
                except Exception as e:
                    log.info("whisper error %s", type(e).__name__)
            audio = None
            if txt: self.on_text(uid, txt)

    def _emit(self, uid, r, vtxt):
        """An utterance ended: hand its audio to Whisper (or fall back to Vosk's text)."""
        buf = b"".join(r.get("buf", ())); r["buf"] = []
        if self._whisper is not False and WHISPER_MODEL and len(buf) >= MIN_UTTER_BYTES:
            try:
                self.wq.put_nowait((uid, buf, vtxt)); return
            except queue.Full:
                self.dropped += 1
        if vtxt: self.on_text(uid, vtxt)

    def feed(self, uid, pcm48_stereo):
        if self.q.qsize() > MAX_BACKLOG:
            self.dropped += 1; return
        self.q.put((uid, pcm48_stereo, time.time()))

    def reset(self):
        self.q.put(("__reset__", None, 0))

    @staticmethod
    def to16k(pcm):
        a = np.frombuffer(pcm, dtype=np.int16)
        if a.size % 6: a = a[: a.size - a.size % 6]
        mono = a.reshape(-1, 2).astype(np.int32).sum(axis=1)  # L+R
        return (mono.reshape(-1, 3).sum(axis=1) // 6).astype(np.int16).tobytes()  # /2 channels /3 samples

    def _final(self, uid, r):
        try:
            txt = json.loads(r["rec"].FinalResult()).get("text", "")
        except Exception:
            txt = ""
        self.recs.pop(uid, None)
        self._emit(uid, r, txt)

    def run(self):
        from vosk import KaldiRecognizer
        while True:
            try:
                uid, pcm, ts = self.q.get(timeout=0.3)
            except queue.Empty:
                uid = None
            now = time.time()
            if uid == "__reset__":
                self.recs.clear(); uid = None
            elif uid is not None:
                r = self.recs.get(uid)
                if r is None:
                    r = self.recs[uid] = {"rec": KaldiRecognizer(self.model, 16000), "start": now, "last": now}
                r["last"] = now
                try:
                    pcm16 = self.to16k(pcm)
                    r.setdefault("buf", []).append(pcm16)
                    if r["rec"].AcceptWaveform(pcm16):
                        txt = json.loads(r["rec"].Result()).get("text", "")
                        r["start"] = now
                        self._emit(uid, r, txt)
                except Exception as e:
                    log.info("stt error %s", type(e).__name__); self.recs.pop(uid, None)
            for u, r in list(self.recs.items()):
                if now - r["last"] > SILENCE_FLUSH or now - r["start"] > MAX_UTTER:
                    self._final(u, r)


class Sink(voice_recv.AudioSink):
    def __init__(self, bot):
        super().__init__(); self.bot = bot; self.frames = 0

    def wants_opus(self):
        return False

    def write(self, user, data):
        if user is None or not data.pcm:
            return
        if getattr(user, "bot", False):  # bots are never transcribed; just prove DAVE decrypt works
            k = f"bot:{user.id}"; n = self.bot._heard.get(k + ":n", 0) + 1; self.bot._heard[k + ":n"] = n
            if time.time() - self.bot._heard.get(k, 0) >= 30:
                self.bot._heard[k] = time.time()
                log.info("decrypted audio from bot %s (%s frames, not transcribed)", getattr(user, "display_name", user.id), n)
            return
        self.frames += 1
        uid = str(user.id)
        now = time.time()
        last = getattr(self.bot, "_heard", {}).get(uid, 0)
        if now - last >= 5:
            self.bot._heard[uid] = now
            log.info("receiving audio from %s (%s frames so far)", getattr(user, "display_name", uid), self.frames)
        self.bot.stt.feed(uid, data.pcm)

    def cleanup(self):
        pass


# ─────────────── the bot ───────────────
# ─────────────── listener accounts (Enforcer + VC Guards) ───────────────
LISTENERS_FILE = f"{D}/voice_listeners.json"   # {"multi": bool, "homes": {"0": vc_id, "1": vc_id, ...}}
HB_DIR = "/data/tmp/voice_listeners"                 # heartbeats: N.json {ts, ok, channel, user_id}
HB_STALE = 45
GROK_TOKEN_ENV = "DISCORD_BOT_TOKEN"            # Grok adds per-guard channel overwrites when needed
VIEW, CONNECT, SPEAK, STREAM = 1 << 10, 1 << 20, 1 << 21, 1 << 9


def token_env(account):
    return "DISCORD_MOD_BOT_TOKEN" if int(account) == 0 else f"VOICE_LISTENER_TOKEN_{int(account)}"


def load_listeners():
    try:
        d = json.load(open(LISTENERS_FILE))
    except Exception:
        d = {}
    d.setdefault("multi", False); d.setdefault("homes", {})
    d["homes"] = {int(k): str(v) for k, v in d["homes"].items()}
    return d


def heartbeat(account, **info):
    try:
        os.makedirs(HB_DIR, exist_ok=True)
        tmp = f"{HB_DIR}/{account}.json.tmp"
        with open(tmp, "w") as f: json.dump(dict(info, ts=time.time()), f)
        os.replace(tmp, f"{HB_DIR}/{account}.json")
    except Exception:
        pass


def alive_listeners(homes, me, now=None):
    now = now or time.time(); out = {me}
    for i in homes:
        try:
            hb = json.load(open(f"{HB_DIR}/{i}.json"))
            if hb.get("ok") and now - float(hb.get("ts", 0)) < HB_STALE: out.add(i)
        except Exception:
            pass
    return out


def grok_api(method, path, body=None, reason=None):
    h = {"Authorization": "Bot " + os.environ[GROK_TOKEN_ENV], "Content-Type": "application/json",
         "User-Agent": "GhostBot (local, 1.0)"}
    if reason: h["X-Audit-Log-Reason"] = urllib.parse.quote(reason[:400], safe=" ,.:;()'/-_")
    r = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=h)
    raw = urllib.request.urlopen(r, timeout=15).read()
    return json.loads(raw) if raw else None


def grant_listener(channel_id, user_id):
    """Member overwrite so a VC Guard can see + connect (speak/stream denied: listen-only)."""
    grok_api("PUT", f"/channels/{channel_id}/permissions/{user_id}",
             {"type": 1, "allow": str(VIEW | CONNECT), "deny": str(SPEAK | STREAM)}, reason="Grok Enforcer voice moderation listener")


class VoiceMod(discord.Client):
    def __init__(self, account=0):
        intents = discord.Intents.none(); intents.guilds = True; intents.voice_states = True
        super().__init__(intents=intents, chunk_guilds_at_startup=False, status=discord.Status.online)
        self.account = int(account)
        self.stt = STT(self.on_text)
        self.sel = {}
        self.busy = asyncio.Lock()
        self.wake = None
        self.names = {}
        self._heard = {}
        self._want = (None, 0.0)
        self._fail_until = {}
        self._fails = {}
        self._empty_since = None
        self._bad_since = None
        self._last_loop = time.time()

    async def setup_hook(self):
        self.stt.start()
        self.wake = asyncio.Event()
        self.loop.create_task(self.manager())
        try:
            import automod_language as AL
            if self.account == 0:
                AL.start_delete_worker()  # shared Owner-test DM deletions (survives restarts)
        except Exception as e:
            log.info("owner dm cleanup start failed %s", type(e).__name__)

    def on_text(self, uid, text):  # STT thread
        hits = VF.find_bad(text)
        log.info("stt uid=%s chars=%s hits=%s", uid, len(text or ""), bool(hits))
        if not hits: return
        vc = self.voice_clients[0] if self.voice_clients else None
        vc_name = getattr(getattr(vc, "channel", None), "name", "voice")
        display = self.names.get(uid, uid)
        threading.Thread(target=handle_hit, args=(uid, display, vc_name, hits), daemon=True).start()

    async def on_ready(self):
        log.info("ready as %s (account %s)", self.user, self.account)
        try:
            import guild_guard  # 👻 auto-leave servers that aren't ours
            await guild_guard.check_client(self, "Grok Enforcer (voice)" if self.account == 0 else f"VC Guard {self.account}")
        except Exception as e:
            log.info("guild guard error %s", type(e).__name__)
        if self.wake: self.wake.set()

    async def on_guild_join(self, guild):
        try:
            import guild_guard
            await guild_guard.check_guild(guild, "Grok Enforcer (voice)" if self.account == 0 else f"VC Guard {self.account}")
        except Exception as e:
            log.info("guild guard error %s", type(e).__name__)

    async def on_voice_state_update(self, member, before, after):
        if member.guild.id == G and self.wake: self.wake.set()

    def counts(self, guild, need_perm=True):
        me = guild.me
        out = {}
        afk = guild.afk_channel.id if guild.afk_channel else None
        for ch in guild.voice_channels:
            if str(ch.id) in VC_MAKER or ch.id == afk: continue
            if need_perm:
                p = ch.permissions_for(me)
                if not (p.view_channel and p.connect): continue
            humans = [m for m in ch.members if not m.bot]
            for m in humans: self.names[str(m.id)] = m.display_name
            out[str(ch.id)] = len(humans)
        return out

    def gw_ok(self):
        """Main gateway socket is open and heartbeating (False while discord.py is reconnecting)."""
        try:
            ws = self.ws
            return bool(ws is not None and not ws.socket.closed and self.latency == self.latency)
        except Exception:
            return False

    async def wait_gateway(self, maxwait=180):
        t0 = time.monotonic()
        while not self.gw_ok():
            if time.monotonic() - t0 > maxwait:
                return False
            await asyncio.sleep(1)
        return True

    async def manager(self):
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                now = time.time()
                gap = now - self._last_loop
                self._last_loop = now
                if gap > 45:
                    # The whole box was paused/frozen (sand-host "box pause detected"): voice sockets and the gateway
                    # session are dead on resume. Drop the stale voice client, wait for the gateway, then rejoin fresh.
                    log.warning("box pause detected (%ds gap); resetting voice and waiting for gateway", int(gap))
                    g0 = self.get_guild(G)
                    if g0 is not None and not self.busy.locked():
                        async with self.busy:
                            await self.hard_leave(g0, why="box-pause", rest=False)
                    self._fail_until.clear(); self._fails.clear()
                    await self.wait_gateway()
                self.wake.clear()
                await self.tick()
            except Exception as e:
                log.warning("tick error %s: %s", type(e).__name__, e)
            g = self.get_guild(G)
            vc = g.voice_client if g else None
            heartbeat(self.account, ok=g is not None, user_id=str(self.user.id) if self.user else None,
                      channel=str(vc.channel.id) if vc and vc.is_connected() and vc.channel else None)
            try: await asyncio.wait_for(self.wake.wait(), 5)
            except asyncio.TimeoutError: pass
            await asyncio.sleep(1)

    async def hard_leave(self, guild, why="leave", rest=True):
        """Full teardown: drop the dead/live voice client AND REST-leave so Discord invalidates the session.
        Used on 4006 and before a fresh join — never retry a stale handshake."""
        vc = getattr(guild, "voice_client", None)
        if vc:
            try:
                await vc.disconnect(force=True)
            except Exception as e:
                log.info("disconnect failed (%s): %s", why, type(e).__name__)
            try:
                vc.cleanup()
            except Exception:
                pass
        if rest:
            me = getattr(guild, "me", None)
            if me is not None and getattr(me, "voice", None) is not None:
                try:
                    await asyncio.to_thread(api, "PATCH", f"/guilds/{G}/members/{me.id}", {"channel_id": None}, "Voice leave")
                except Exception as e:
                    log.info("rest leave failed (%s): %s", why, type(e).__name__)
        self.stt.reset()

    async def join_fresh(self, ch, attempts=2):
        """Fresh session each attempt (reconnect=False). Try :443 first, then once on the port Discord advertised.
        Never hammer joins: connect() makes the bot appear in the VC immediately, so a 15-try 4006 loop looks like
        flapping (this is what Guard 7 was doing in Music)."""
        global _EP_MODE
        last = None
        await self.hard_leave(ch.guild, why="pre-join")
        modes = ["443"]
        try:
            i = 0
            while i < len(modes):
                i += 1
                mode = modes[i - 1]
                _EP_MODE = mode
                try:
                    if not await self.wait_gateway(120):
                        raise ConnectionError("gateway not ready")
                    v = await asyncio.wait_for(ch.connect(cls=voice_recv.VoiceRecvClient, self_mute=True, self_deaf=False,
                                                          timeout=15, reconnect=False), 40)
                    v.listen(Sink(self))
                    log.info("listening in %s (%s) after %s attempt(s) mode=%s", ch.name, ch.id, i, mode)
                    self.loop.create_task(self._log_dave(v))
                    return v
                except Exception as e:
                    last = e
                    code = getattr(e, "code", None)
                    ep = str(_LAST_EP.get("ep") or "")
                    port = ep.rsplit(":", 1)[-1] if ":" in ep else "443"
                    log.warning("join try %s mode=%s %s %s ep=%s", i, mode, type(e).__name__,
                                f"code={code}" if code else e, ep or "?")
                    # 443 got 4006 and Discord advertised a different port: try that port once, then stop.
                    if code == 4006 and mode == "443" and port not in ("", "443") and "orig" not in modes:
                        modes.append("orig")
                    await self.hard_leave(ch.guild, why=f"retry {i}", rest=True)
                    if i < len(modes):
                        await asyncio.sleep(2 if self.gw_ok() else 3)
        finally:
            _EP_MODE = "443"
        if last:
            if getattr(last, "code", None) == 4006:
                self._bad_node_backoff = True
            raise last

    async def _log_dave(self, v):
        for _ in range(15):
            if not v.is_connected():
                return
            st = getattr(v, "_connection", None)
            sess = getattr(st, "dave_session", None)
            ready = bool(sess and getattr(sess, "ready", False))
            if ready or not getattr(st, "dave_protocol_version", 0):
                log.info("dave version=%s ready=%s", getattr(st, "dave_protocol_version", None), ready)
                return
            await asyncio.sleep(2)
        log.warning("dave session not ready after 30s")

    def target(self, guild, current):
        cfg = load_listeners()
        now = time.time()
        if not cfg["multi"]:
            return VF.choose_vc(self.counts(guild), current, self.sel, now, debounce=DEBOUNCE)
        # On demand (Mark's final call): a guard joins its HOME VC only when a human is in it, and leaves once it has been
        # empty for LEAVE_GRACE seconds (no flapping). While a join is backing off it just stays out and retries.
        home = cfg["homes"].get(self.account)
        if not home or guild.get_channel(int(home)) is None:
            return None
        occupied = self.counts(guild, need_perm=False).get(str(home), 0) > 0
        if occupied:
            self._empty_since = None
            if current == str(home): return current
            if self._fail_until.get(home, 0) > now: return current
            return home
        if current == str(home):
            self._empty_since = self._empty_since or now
            if now - self._empty_since < LEAVE_GRACE: return current
            self._empty_since = None
            return None
        self._empty_since = None
        return None

    async def ensure_access(self, ch):
        p = ch.permissions_for(ch.guild.me)
        if p.view_channel and p.connect:
            return True
        if self.account == 0:
            return False
        try:
            await asyncio.to_thread(grant_listener, ch.id, ch.guild.me.id)
            log.info("granted listener access to %s", ch.name)
            await asyncio.sleep(1.5)
            return True
        except Exception as e:
            log.warning("grant access failed %s: %s", ch.name, e); return False

    async def tick(self):
        guild = self.get_guild(G)
        if guild is None: return
        vc = guild.voice_client
        if vc and not vc.is_connected():
            log.info("stale/dead voice client — hard leave before rejoin")
            await self.hard_leave(guild, why="dead-client")
            vc = guild.voice_client
        current = str(vc.channel.id) if vc and vc.is_connected() and vc.channel else None
        if not self.gw_ok():
            return  # gateway reconnecting; don't burn join attempts against a closing socket
        if current:
            # The library thinks we're connected; make sure Discord agrees (a gateway session reset drops us from the VC).
            mv = getattr(guild.me, "voice", None)
            if mv is None or mv.channel is None or str(mv.channel.id) != current:
                self._bad_since = self._bad_since or time.time()
                if time.time() - self._bad_since > 15:
                    log.warning("voice state mismatch (client=%s discord=%s); rejoining", current, getattr(getattr(mv, "channel", None), "id", None))
                    self._bad_since = None
                    async with self.busy:
                        await self.hard_leave(guild, why="state-mismatch", rest=True)
                    return
            else:
                self._bad_since = None
        else:
            self._bad_since = None
        target = self.target(guild, current)
        now = time.time()
        if now - getattr(self, "_tick_log", 0) >= 60:
            self._tick_log = now
            log.info("tick account=%s current=%s target=%s", self.account, current, target)
        if target == current: return
        async with self.busy:
            if current:
                await self.hard_leave(guild, why="move" if target else "empty")
                log.info("left %s", current)
            if target:
                ch = guild.get_channel(int(target))
                if ch is None: return
                if not await self.ensure_access(ch):
                    self._fail_until[target] = now + 120; return
                humans = [m.display_name for m in ch.members if not m.bot]
                log.info("joining %s (humans=%s)", ch.name, len(humans))
                try:
                    await self.join_fresh(ch)
                    self._fails.pop(target, None)
                except Exception as e:
                    n = self._fails[target] = self._fails.get(target, 0) + 1
                    if getattr(self, "_bad_node_backoff", False):
                        base = min(180, 60 * 2 ** min(n - 1, 1))  # 60s, then 120–180s; a pinned Music node will not change in 20s
                    else:
                        base = min(60, 15 * 2 ** min(n - 1, 2))
                    self._fail_until[target] = time.time() + base  # retries forever, backoff capped (never gives up)
                    self._bad_node_backoff = False
                    log.warning("join failed (%s): %s; next try in %ss", ch.name, type(e).__name__, int(base))
                    return
                if self.account == 0:
                    with _notice_lock:
                        st = load_state(); st["current"] = target; st["since"] = time.time(); save_state(st)
                threading.Thread(target=ensure_notice, args=(ch.id,), daemon=True).start()
            elif self.account == 0:
                with _notice_lock:
                    st = load_state(); st["current"] = None; save_state(st)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--notices":
    # One-off: post the notice in every permanent VC's text chat (skips ➕ VC Maker).
    for cid in sys.argv[2:]:
        print(cid, "ok" if ensure_notice(cid) else "failed")
    raise SystemExit
if __name__ == "__main__":
    import fcntl
    ACCOUNT = int(sys.argv[sys.argv.index("--account") + 1]) if "--account" in sys.argv else 0
    try:
        _dis = [str(x) for x in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_listeners.json"))).get("disabled", [])]
    except Exception:
        _dis = []
    if str(ACCOUNT) in _dis:
        print(f"account {ACCOUNT} disabled in voice_listeners.json; idling", flush=True)
        while True: time.sleep(3600)
    env = token_env(ACCOUNT)
    if not os.environ.get(env):
        log.error("account %s: %s is not set; exiting", ACCOUNT, env)
        raise SystemExit(0)
    _flock = open(f"/data/tmp/voice_mod.{ACCOUNT}.flock", "w")
    try:
        fcntl.flock(_flock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.error("voice_mod account %s already running; exiting", ACCOUNT)
        raise SystemExit(0)
    _flock.write(str(os.getpid()) + "\n"); _flock.flush()
    logging.getLogger().handlers[0].setFormatter(logging.Formatter(f"%(asctime)s %(levelname)s [L{ACCOUNT}] %(name)s: %(message)s"))
    VoiceMod(ACCOUNT).run(os.environ[env], log_handler=None)
