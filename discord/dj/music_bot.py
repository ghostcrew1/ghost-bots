#!/usr/bin/env python3
"""Music grok — standalone voice music bot for Ghost Squad 👻 + Ghost HQ (clean rebuild, 2026-12-02).

SHARED PLAYBACK (default, when copyright-free mode is off): ONE queue / current track / pause state
is fanned out to BOTH 🎵 Music VCs (Ghost Squad 👻 and Ghost HQ). Any command in either server
changes both. Each VC has its own voice session, AudioPlayer thread and watchdog; a VC that
(re)connects mid-track is re-synced to the shared position.

COPYRIGHT-FREE MODE (Ghost Squad 👻 only): when the flag is on, playback is SPLIT so Ghost Squad
can only play no-copyright music (NCS / royalty-free). Ghost HQ always plays any song normally
and never shares a copyrighted track into Ghost Squad. Toggle with Grok's /copyright-free in
Ghost HQ (no redeploy). Presence follows Ghost Squad; the live card in Ghost HQ #🎵music-control
shows both servers when split.

Slash commands (guild-scoped): /play /skip /pause /resume /stop /queue /nowplaying
Plays 24/7 in the dedicated 🎵 Music VC; commands live in #🎵music (owner may use anywhere).
Control hook: unix socket /data/tmp/music_bot.sock (see music_ctl.py).
Token comes from env DISCORD_MUSIC_BOT_TOKEN (never logged).

Design rules (each one fixes a bug we actually hit):
 1. HARD DAVE GATE: no packet ever leaves unless DAVE is active, the MLS session can encrypt, no
    transition is pending, and the state has been stable for SETTLE_SECS. discord.py's stock
    send path falls back to PLAIN opus when it can't encrypt -> clients hear static/"scary" noise.
 2. While the gate is closed the audio thread HOLDS (does not consume the track), so no audio is
    lost and nothing is sent. No silence frames are ever sent (not on stop, pause or shutdown).
 3. Clean shutdown/reconnect: stop player -> wait 0.25s -> disconnect(force=True).
 4. No-burst pacing: after any stall >100ms the clock is rebased (never fast-forwards).
 5. Voice WS dead-peer detection: never treat a quiet (but alive) socket as dead. Discord's
    voice heartbeat is ~13.75–15s; we wait 15s, send a ws.ping(), then wait 30s more. Voice
    heartbeats are capped at <=10s so ACKs keep any proxy alive. The watchdog never
    disconnects a healthy parked connection in an empty 🎵 Music VC.
 6. /play never hangs: defer first, 12s metadata timeout, everything wrapped, always answers.
 7. Songs are downloaded + pre-baked to Opus .ogg; playback reads packets from disk (no ffmpeg
    at play time).
"""
import asyncio, collections, hashlib, json, logging, math, os, random, re, signal, struct, subprocess, sys, threading, time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord import app_commands
from discord.http import Route
from discord.errors import HTTPException, NotFound
from discord.oggparse import OggStream
import yt_dlp
import audio_sources as AS
import copyright_free as CF

BASE = os.path.dirname(os.path.abspath(__file__))   # /app in Docker


def _load_env_fallback():
    """Token normally comes from the real environment (Railway variable); fall back to a local .env if present."""
    envf = os.path.join(BASE, ".env")
    if os.environ.get("DISCORD_MUSIC_BOT_TOKEN") or not os.path.exists(envf):
        return
    for line in open(envf):
        k, _, v = line.strip().partition("=")
        if k == "DISCORD_MUSIC_BOT_TOKEN" and v:
            os.environ[k] = v.strip().strip('"').strip("'")


_load_env_fallback()
GUILD_ID = 1465029066401779815
ADMIN_GUILD_ID = 1577836105427066923    # Ghost HQ (private Admin server): same music commands as The Ghost Community
HQ_MUSIC_CONTROL_ID = 1577838370690699304  # Ghost HQ #🎵music-control (live status card)
HQ_VC_ID = 1577840210606301255            # Ghost HQ 🎵 Music VC (synced 24/7 with The Ghost Community's)
HQ_BOTS_ROLE_ID = 1577838342941450263      # Ghost HQ 🤖 Bots role
# Ghost's Server 👻 (Mark's third server): its OWN independent player, never synced with Squad/HQ
GS_GUILD_ID = 1578669236707139704
GS_VC_ID = 1578671848210698331            # 🎶｜Music Lounge 1 (24/7 voice)
GS_TEXT_ID = 1578671841848074301          # 🎶｜music-requests (music commands channel)
GS_BOTS_ROLE_ID = 1578670470692081794     # Ghost's Server "Bots" role
EXTRA_GUILD_IDS = frozenset({GS_GUILD_ID})  # guilds that never join the shared Squad/HQ player
OWNER_ID = 1516119617980989466
_ch = json.load(open(f"{BASE}/music_channels.json"))
TEXT_ID, VC_ID = int(_ch["text"]), int(_ch["voice"])
GUIDE_MSG_ID = 1577540759437975733      # pinned #🎵music guide — never auto-delete
BOT_USER_ID = 1577537888827216033       # Music grok application / bot user
TRUTH_SECS = 30                         # REST voice-state ground-truth interval
GATEWAY_SILENCE_SECS = 90               # no gateway traffic -> zombie, exit for respawn
LATENCY_ZOMBIE_SECS = 30                # bot.latency inf/NaN or this high -> zombie
MUSIC_MSG_TTL = 60                      # seconds a Music grok message may live in #🎵music
SOCK = "/data/tmp/music_bot.sock"
CACHE = Path(os.environ.get("MUSIC_CACHE_DIR", f"{BASE}/music_cache"))
CACHE_MAX_BYTES = 500 * 1024 * 1024
MAX_TRACK_SECS = 15 * 60
MAX_USER_QUEUE = 25
RESOLVE_TIMEOUT = 25                    # strict yt-dlp metadata timeout for /play
SETTLE_SECS = 2.0                       # DAVE stable-time before the first packet
WS_DEAD_SECS = 45.0                     # must exceed Discord voice heartbeat (~13.75–15s)
VOTE_RATIO = 0.75

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("discord").setLevel(logging.WARNING)
logging.getLogger("discord.voice_state").setLevel(logging.INFO)
log = logging.getLogger("music")

OPUS_FRAME_SAMPLES = 960
STATS = {"sent": 0, "dropped": 0, "enc_fail": 0}
SEND_TS: collections.deque = collections.deque(maxlen=2000)   # perf_counter of every sent packet
GATE = {"key": None, "since": 0.0, "reason": "init"}


# ───────────────────────── DAVE / voice patches ─────────────────────────
def gate_state(vc) -> tuple[bool, str]:
    """Single source of truth: may an audio packet leave right now?"""
    try:
        G = vc.__dict__.setdefault("_gate", {"key": None, "since": 0.0}) if vc is not None else {"key": None, "since": 0.0}
        if vc is None or not vc.is_connected():
            G["key"] = None
            return False, "disconnected"
        conn = vc._connection
        ver = conn.dave_protocol_version
        sess = conn.dave_session
        if ver <= 0:
            # Only a real DAVE downgrade may send plain opus; before negotiation never.
            if getattr(conn, "dave_downgraded", False):
                return True, "plain(downgraded)"
            G["key"] = None
            return False, "dave-not-negotiated"
        if sess is None:
            G["key"] = None
            return False, "no-session"
        if conn.dave_pending_transitions:
            G["key"] = None
            return False, "transition-pending"
        if not (sess.ready and sess.can_encrypt):
            G["key"] = None
            return False, "session-not-ready"
        key = (id(sess), sess.epoch, ver)
        now = time.monotonic()
        if G["key"] != key:
            G["key"], G["since"] = key, now
        if now - G["since"] < SETTLE_SECS:
            return False, "settling"
        return True, "ok"
    except Exception as e:  # never let a status probe kill the audio thread
        return False, f"gate-error:{type(e).__name__}"


def dave_snapshot(vc) -> dict:
    out = {"protocol": None, "ready": False, "can_encrypt": False, "status": None, "epoch": None,
           "users": 0, "pending": 0, "enc_ok": 0, "enc_fail": 0, "enc_attempts": 0}
    try:
        conn = vc._connection
        sess = conn.dave_session
        out["protocol"] = conn.dave_protocol_version
        out["pending"] = len(conn.dave_pending_transitions)
        if sess is not None:
            out.update(ready=bool(sess.ready), can_encrypt=bool(sess.can_encrypt), status=str(sess.status),
                       epoch=sess.epoch, users=len(sess.get_user_ids() or []))
            st = sess.get_encryption_stats()
            out.update(enc_ok=st.successes, enc_fail=st.failures, enc_attempts=st.attempts)
    except Exception:
        pass
    return out


def _patch_dave_and_voice():
    import aiohttp
    import discord.gateway as gw
    import discord.voice_state as vs
    import discord.voice_client as vcl
    import discord.player as pl
    from discord import utils

    # --- 1. teach discord.py 2.7.1 the davey prepare/execute calls it never makes -------------
    orig_exec = vs.VoiceConnectionState._execute_transition

    async def _execute_transition(self, transition_id: int):
        # Stock _execute_transition is a no-op for davey and returns immediately when
        # the id is not pending. Transition 0 is never pending (it's handled in the
        # MLS binary path). Calling davey execute_transition(0) here used to reset the
        # session to epoch=0 / can_encrypt=False mid-song, which closed the DAVE gate,
        # tripped recover, and made the current track start over.
        pending = transition_id in self.dave_pending_transitions
        await orig_exec(self, transition_id)
        sess = self.dave_session
        if sess is None or not pending or transition_id == 0:
            return
        try:
            sess.execute_transition(transition_id)
            log.info("dave execute_transition(%s) ready=%s can_encrypt=%s epoch=%s",
                     transition_id, sess.ready, sess.can_encrypt, sess.epoch)
        except Exception:
            log.exception("dave execute_transition(%s) failed", transition_id)

    vs.VoiceConnectionState._execute_transition = _execute_transition

    MLS_DONE = (gw.DiscordVoiceWebSocket.MLS_ANNOUNCE_COMMIT_TRANSITION, gw.DiscordVoiceWebSocket.MLS_WELCOME)
    orig_bin = gw.DiscordVoiceWebSocket.received_binary_message

    async def received_binary_message(self, msg: bytes):
        op = msg[2] if len(msg) >= 3 else None
        tid = struct.unpack_from(">H", msg, 3)[0] if op in MLS_DONE and len(msg) >= 5 else None
        await orig_bin(self, msg)
        sess = self._connection.dave_session
        if not sess or op not in MLS_DONE:
            return
        try:
            proto = self._connection.dave_protocol_version
            sess.prepare_transition(tid, proto)
            if tid == 0:
                sess.execute_transition(0)
            log.info("dave mls op=%s tid=%s -> ready=%s can_encrypt=%s epoch=%s",
                     op, tid, sess.ready, sess.can_encrypt, sess.epoch)
        except Exception:
            log.exception("dave prepare/execute after binary op=%s failed", op)

    gw.DiscordVoiceWebSocket.received_binary_message = received_binary_message

    orig_msg = gw.DiscordVoiceWebSocket.received_message

    async def received_message(self, msg):
        op = msg.get("op") if isinstance(msg, dict) else None
        data = msg.get("d") if isinstance(msg, dict) else None
        if op == gw.DiscordVoiceWebSocket.DAVE_PREPARE_TRANSITION and isinstance(data, dict) and self._connection.dave_session:
            try:
                self._connection.dave_session.prepare_transition(data["transition_id"], data["protocol_version"])
            except Exception:
                log.exception("dave prepare_transition failed")
        await orig_msg(self, msg)
        # Stock starts VoiceKeepAliveHandler at min(hello_interval, 5.0). Reaffirm a <=10s
        # cap so Discord ACKs well under the ~13.75–15s heartbeat window, even if a future
        # library change drops that cap.
        if op == gw.DiscordVoiceWebSocket.HELLO:
            ka = getattr(self, "_keep_alive", None)
            if ka is not None and getattr(ka, "interval", 0) > 10.0:
                ka.interval = 10.0
                log.info("voice keep-alive interval capped at 10s")

    gw.DiscordVoiceWebSocket.received_message = received_message

    # --- 2. HARD GATE: never send an unencrypted/unsettled packet ----------------------------
    def send_audio_packet(self, data: bytes, *, encode: bool = True) -> bool:
        """Send one 20ms Opus frame. Returns True only if it actually went out.
        RTP timestamp advances only on a successful send, so a dropped frame
        cannot leave a hole the client would try to time-scale across.
        """
        ok, why = gate_state(self)
        if not ok:
            STATS["dropped"] += 1
            GATE["reason"] = why
            return False
        conn = self._connection
        try:
            payload = self.encoder.encode(data, self.encoder.SAMPLES_PER_FRAME) if encode else data
            if conn.dave_protocol_version > 0:
                payload = conn.dave_session.encrypt_opus(payload)      # raises if not encryptable -> drop
            seq = (self.sequence + 1) & 0xFFFF
            header = bytearray(12)
            header[0], header[1] = 0x80, 0x78
            struct.pack_into(">H", header, 2, seq)
            struct.pack_into(">I", header, 4, self.timestamp)
            struct.pack_into(">I", header, 8, self.ssrc)
            packet = getattr(self, "_encrypt_" + self.mode)(header, payload)
        except Exception:
            STATS["enc_fail"] += 1
            return False
        try:
            conn.send_packet(packet)
        except OSError:
            STATS["dropped"] += 1
            return False
        self.sequence = seq
        self.timestamp = (self.timestamp + OPUS_FRAME_SAMPLES) & 0xFFFFFFFF
        STATS["sent"] += 1
        SEND_TS.append(time.perf_counter())
        return True

    vcl.VoiceClient.send_audio_packet = send_audio_packet

    # --- 2b. never let two AudioPlayer threads send to the same VC -----------------------------
    # VoiceClient.stop() sets _end and immediately clears _player without joining the thread.
    # _attach / sync / skip then call play() while the old thread can still be sending. Two
    # 20ms streams at once fill Discord's NetEQ jitter buffer and the client time-scales
    # (speeds up) to drain it — the ongoing "music plays sped up" bug. Join the old thread
    # first, but never from inside that thread (would deadlock).
    _orig_vc_stop = vcl.VoiceClient.stop
    _orig_vc_play = vcl.VoiceClient.play

    def _join_player_thread(player, timeout: float = 1.0):
        if player is None:
            return
        try:
            if player.is_alive() and threading.current_thread() is not player:
                player.join(timeout=timeout)
        except Exception:
            pass

    def _vc_stop(self):
        player = getattr(self, "_player", None)
        _orig_vc_stop(self)
        _join_player_thread(player)

    def _vc_play(self, source, **kwargs):
        leftover = getattr(self, "_player", None)
        if leftover is not None:
            try:
                leftover.stop()
            except Exception:
                pass
            _join_player_thread(leftover)
            self._player = None
        return _orig_vc_play(self, source, **kwargs)

    vcl.VoiceClient.stop = _vc_stop
    vcl.VoiceClient.play = _vc_play

    # --- 3. no-burst AudioPlayer that HOLDS while the gate is closed, never sends silence -----
    def _do_run(self):
        """Pace exactly one 20ms Opus frame per 20.000ms of wall clock.

        A single `time.sleep(delay)` often wakes 1–3ms early. Sending then
        would be slightly *faster* than real time, Discord's NetEQ jitter
        buffer would fill, and the client time-scales (speeds up) for about
        a second to drain it — the glitch Mark keeps hearing.

        Rules:
          * Never send a packet before its deadline (sleep + short spin).
          * If we are already late by more than 5ms, send one frame and
            reset the deadline to now — never burst catch-up frames.
        """
        client = self.client
        FRAME = 0.02
        LATE = 0.005
        self.held = 0
        self.loops = 0

        def wait_for(deadline: float) -> float:
            now = time.perf_counter()
            if now > deadline + LATE:
                return now  # late: do not catch up
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                if remaining > 0.002:
                    time.sleep(remaining - 0.001)
                else:
                    while time.perf_counter() < deadline:
                        pass
                    break
            return deadline

        self._speak(pl.SpeakingState.voice)
        deadline = time.perf_counter()  # first packet may go out immediately
        while not self._end.is_set():
            if not self._resumed.is_set():
                self._resumed.wait()
                deadline = time.perf_counter()
                continue
            ok, _why = gate_state(client)
            if not ok or not client.is_connected():
                self.held += 1
                time.sleep(FRAME)
                deadline = time.perf_counter()
                continue
            deadline = wait_for(deadline)
            if self._end.is_set():
                break
            if not self._resumed.is_set():
                continue
            ok, _why = gate_state(client)
            if not ok or not client.is_connected():
                deadline = time.perf_counter()
                continue
            data = self.source.read()
            if not data:
                if self._current_error is None:
                    self._current_error = getattr(self.source, "_current_error", None)
                self.stop()
                break
            if client.send_audio_packet(data, encode=False):
                self.loops += 1
                deadline += FRAME
            else:
                # Packet did not leave; do not advance RTP/deadline catch-up.
                deadline = time.perf_counter() + FRAME

    pl.AudioPlayer._do_run = _do_run

    # --- 4. voice websocket dead-peer detection ---------------------------------------------
    # Discord's voice heartbeat interval is ~13.75–15s. A 12s receive timeout kills a
    # perfectly healthy quiet socket and makes Music grok leave/rejoin 🎵 Music in a loop.
    async def poll_event(self) -> None:
        try:
            msg = await asyncio.wait_for(self.ws.receive(), timeout=15.0)
        except asyncio.TimeoutError:
            try:
                await asyncio.wait_for(self.ws.ping(), timeout=5.0)
                msg = await asyncio.wait_for(self.ws.receive(), timeout=30.0)
            except Exception as e:
                raise asyncio.TimeoutError from e
        if msg.type is aiohttp.WSMsgType.TEXT:
            await self.received_message(utils._from_json(msg.data))
        elif msg.type is aiohttp.WSMsgType.BINARY:
            await self.received_binary_message(msg.data)
        elif msg.type is aiohttp.WSMsgType.ERROR:
            raise gw.ConnectionClosed(self.ws, shard_id=None) from msg.data
        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING):
            raise gw.ConnectionClosed(self.ws, shard_id=None, code=self._close_code)
        elif msg.type is aiohttp.WSMsgType.PONG:
            return

    gw.DiscordVoiceWebSocket.poll_event = poll_event


_patch_dave_and_voice()


# ───────────────────────── tracks, filter, download + bake ─────────────────────────
@dataclass
class Track:
    title: str
    url: str
    duration: int = 0
    uploader: str = ""
    requester: str = ""
    kind: str = "user"            # "user" | "starter"
    query: str = ""
    is_live: bool = False
    age_limit: int = 0
    categories: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    description: str = ""
    resume_frames: int = 0          # skip this many 20ms packets after a mid-track reconnect
    audio_url: str = ""              # alternate source (SoundCloud) used when YouTube blocks the download; key stays url-based

    @property
    def key(self) -> str:
        m = re.search(r"(?:youtube\.com/watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})", self.url or "")
        return m.group(1) if m else hashlib.sha1((self.url or self.title).encode()).hexdigest()[:16]

    def label(self) -> str:
        d = f"{self.duration // 60}:{self.duration % 60:02d}" if self.duration else "?:??"
        who = f" — {self.requester}" if self.kind == "user" and self.requester else ""
        return f"{self.title} [{d}]{'' if self.kind == 'user' else ' 🔁'}{who}"

    def clone(self) -> "Track":
        t = Track(**{k: (list(v) if isinstance(v, list) else v) for k, v in self.__dict__.items()})
        return t


STARTER_KNOWN = [   # Mark's starter playlist (pre-approved; official audio is pre-baked in music_cache/)
    dict(query="A Symptom Of Being Human Shinedown", title="Shinedown - A Symptom Of Being Human (Official Video)",
         url="https://www.youtube.com/watch?v=tmMOMK5c4EY", duration=258, uploader="Shinedown"),
    dict(query="Flower In A Hurricane Justice Tame Impala SZA King Gizzard",
         title="Justice - Flower In A Hurricane (ft Tame Impala, SZA, King Gizzard & the Lizard Wizard) [from GTAVI]",
         url="https://www.youtube.com/watch?v=5dPwBWvmcbQ", duration=225, uploader="Justice"),
    dict(query="Lean On Major Lazer DJ Snake MO", title="Major Lazer & DJ Snake - Lean On (feat. MØ) [Official 4K Music Video]",
         url="https://www.youtube.com/watch?v=YqeW9_5kURI", duration=179, uploader="Major Lazer"),
    dict(query="Love Me Not Ravyn Lenae", title="Ravyn Lenae - Love Me Not",
         url="https://www.youtube.com/watch?v=eOgsU9Mfveg", duration=214, uploader="Ravyn Lenae"),
    dict(query="Pardon Me Incubus", title="Incubus - Pardon Me",
         url="https://www.youtube.com/watch?v=PXzuDXZwZtI", duration=210, uploader="Incubus"),
    dict(query="Complicated Avril Lavigne", title="Avril Lavigne - Complicated (Official Video)",
         url="https://www.youtube.com/watch?v=5NPBIwQyPWE", duration=254, uploader="Avril Lavigne"),
    dict(query="Girlfriend Avril Lavigne", title="Avril Lavigne - Girlfriend (Official Video)",
         url="https://www.youtube.com/watch?v=Bg59q4puhmg", duration=228, uploader="Avril Lavigne"),
    dict(query="I'm With You Avril Lavigne", title="Avril Lavigne - I'm With You (Official Video)",
         url="https://www.youtube.com/watch?v=dGR65RWwzg8", duration=225, uploader="Avril Lavigne"),
    dict(query="Sk8er Boi Avril Lavigne", title="Avril Lavigne - Sk8er Boi (Official Video)",
         url="https://www.youtube.com/watch?v=TIy3n2b7V9k", duration=219, uploader="Avril Lavigne"),
]


def starter_tracks() -> list[Track]:
    return [Track(title=m["title"], url=m["url"], duration=m["duration"], uploader=m["uploader"],
                  requester="auto-loop", kind="starter", query=m["query"]) for m in STARTER_KNOWN]


def free_starter_tracks() -> list[Track]:
    """NCS / copyright-free auto-loop used on Ghost Squad while copyright-free mode is on."""
    return [Track(title=m["title"], url=m["url"], duration=m["duration"], uploader=m["uploader"],
                  requester="auto-loop", kind="starter", query=m["query"]) for m in CF.FREE_STARTERS]


_BLOCK_RE = re.compile(r"""
    (?:
        \b(?:porn(?:ograph(?:y|ic)|o)?|xxx|onlyfans|only\s*fans|nsfw|hentai|rule\s*34)\b
        |\b(?:sex\s*tape|explicit\s+sex|child\s*porn|csam|loli|shota|blowjob|handjob|creampie)\b
        |\b(?:gore|guro|beheading|decapitat(?:e|ion)|snuff\s*(?:film|video)|disembowel|graphic\s+violence|execution\s+video)\b
        |\b(?:how\s+to\s+(?:commit\s+)?suicide|kill\s+yourself|self[\s-]*harm(?:\s+guide)?)\b
        |\b(?:how\s+to\s+(?:cook|make|cut)\s+(?:meth|fentanyl|heroin|crack)|fentanyl\s+tutorial)\b
        |\b(?:ear\s*rape|earrape|screaming\s+compilation|mlg\s+horn|troll\s+audio|loudest\s+scream|jump\s*scare|screamer|extremely\s+loud)\b
        |\b(?:nigg(?:er|a)s?|fag(?:got)?s?|kikes?|spics?|wetbacks?|trannys?|troons?|retard(?:ed|s)?|chink|gook)\b
    )""", re.I | re.X)


class Inappropriate(RuntimeError):
    pass


def appropriateness_check(query: str, t: Track | None = None) -> tuple[bool, str]:
    """(ok, public reason). Starter tracks are pre-approved."""
    if t is not None and t.kind == "starter":
        return True, ""
    if t is not None:
        if int(t.age_limit or 0) >= 18:
            return False, "That video is age-restricted, so it wasn't added."
        if t.is_live:
            return False, "Live streams can't be added — please request a specific song."
        if t.duration and t.duration > MAX_TRACK_SECS:
            return False, "That's longer than 15 minutes, so it wasn't added."
    parts = [query or ""]
    if t is not None:
        parts += [t.title, t.uploader, t.description, " ".join(t.categories or []), " ".join(t.tags or [])]
    if _BLOCK_RE.search("\n".join(parts)):
        return False, "That song wasn't added because it didn't pass the server's appropriateness filter."
    return True, ""


# ---- metadata lookup (fast; runs in a worker thread under a strict timeout) ----
URL_RE = re.compile(r"^https?://", re.I)
YT_HOST_RE = re.compile(r"^https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/", re.I)
SC_HOST_RE = re.compile(r"^https?://(?:www\.|m\.)?soundcloud\.com/", re.I)
_YDL_BASE = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 8,
             "ignore_no_formats_error": True, "js_runtimes": {"node": {}},
             "extractor_args": {"youtube": {"player_client": ["mweb", "tv", "web_safari"]}}}


def _track_from_info(info: dict, query: str, requester: str) -> Track:
    vid = info.get("id") or ""
    url = info.get("webpage_url") or info.get("url") or ""
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        url = f"https://www.youtube.com/watch?v={vid}"
    cats, tags = info.get("categories") or [], info.get("tags") or []
    live = bool(info.get("is_live")) or info.get("live_status") in ("is_live", "is_upcoming", "post_live")
    return Track(title=info.get("title") or query, url=url, duration=int(info.get("duration") or 0),
                 uploader=info.get("uploader") or info.get("channel") or "", requester=requester, kind="user",
                 query=query, is_live=live, age_limit=int(info.get("age_limit") or 0),
                 categories=[str(c) for c in ([cats] if isinstance(cats, str) else cats)],
                 tags=[str(c) for c in ([tags] if isinstance(tags, str) else tags)],
                 description=(info.get("description") or "")[:800])


def _sc_track(entry: dict, query: str, requester: str, title_hint: str = "") -> Track:
    url = entry.get("webpage_url") or entry.get("url") or ""
    return Track(title=entry.get("title") or title_hint or query, url=url, duration=int(entry.get("duration") or 0),
                 uploader=entry.get("uploader") or "", requester=requester, kind="user", query=query)


def lookup_blocking(query: str, requester: str) -> Track:
    q = query.strip()
    sc_direct = bool(SC_HOST_RE.match(q))
    if URL_RE.match(q) and not YT_HOST_RE.match(q) and not sc_direct:
        raise RuntimeError("Only YouTube / SoundCloud links or song names are supported.")
    if sc_direct:
        with yt_dlp.YoutubeDL(dict(_YDL_BASE)) as ydl:
            info = ydl.extract_info(q, download=False) or {}
        if info.get("entries") is not None:
            info = next((e for e in info["entries"] if e), None) or {}
        if not info.get("title"):
            raise RuntimeError(f"Couldn't find anything for `{q[:80]}`.")
        if 0 < float(info.get("duration") or 0) <= AS.PREVIEW_MAX_SECS:
            raise RuntimeError("That SoundCloud link is only a 30-second preview — try another version.")
        t = _track_from_info(info, q, requester)
        t.url = info.get("webpage_url") or q
        return t
    is_url = bool(URL_RE.match(q))
    info, yt_err = None, ""
    try:
        if is_url:
            opts, target = dict(_YDL_BASE), q
        else:
            opts, target = dict(_YDL_BASE, extract_flat="in_playlist"), f"ytsearch1:{q}"
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
        if info and info.get("entries") is not None:
            info = next((e for e in info["entries"] if e), None)
        if not info or not (info.get("id") or info.get("url") or info.get("webpage_url")):
            info = None
    except Exception as e:
        yt_err = str(e)
        log.warning("YouTube lookup failed for %r (%s) — falling back to SoundCloud", q[:60], yt_err.replace("\n", " ")[:120])
    if info:
        return _track_from_info(info, q, requester)
    # ---- fallback: SoundCloud (YouTube bot-check / search broken / nothing found) ----
    title = q
    if is_url:
        title = AS.youtube_oembed_title(q)         # public oEmbed: no cookies, works when yt-dlp is blocked
        if not title:
            raise RuntimeError("Couldn't read that YouTube link right now — try the song name instead.")
    ok, why = appropriateness_check(title)
    if not ok:
        raise Inappropriate(why)
    try:
        pick = AS.find_soundcloud(title, 0, AS.oembed_author(q) if is_url else "")
    except RuntimeError as e:
        raise RuntimeError((lambda m: m[:1].upper() + m[1:] + ".")(AS.friendly_error(str(e)))) from e
    except Exception as e:
        log.warning("SoundCloud search failed for %r: %s", title[:60], str(e)[:120])
        pick = None
    if not pick:
        raise RuntimeError(f"Couldn't find a full-length version of `{title[:80]}`.")
    t = _sc_track(pick, q, requester, title)
    t.title = (title if is_url else pick.get("title")) or t.title
    log.info("lookup %r -> SoundCloud %s (%ss)", q[:60], pick.get("title"), pick.get("duration"))
    return t


def full_info_blocking(url: str) -> dict:
    with yt_dlp.YoutubeDL(dict(_YDL_BASE)) as ydl:
        return ydl.extract_info(url, download=False) or {}


# ---- download + bake ----
FORMAT = "bestaudio[ext=webm]/bestaudio/best"
CLIENT_SETS = ["mweb,tv,web_safari", "tv,web_safari", "tv_embedded,mweb,tv", "web_embedded,tv", "android_vr,tv", "ios,mweb", "web_safari,web"]
# Keep the studio master intact. The old volume=+6dB/bass/treble/alimiter chain
# squashed and muffled commercial masters ("down the drain"). Single-pass loudnorm
# is also forbidden: it dynamically compresses and can sound hollow/pump-y.
# Gentle -1 dB only, to leave headroom against inter-sample peaks. No EQ.
BAKE_AF = "volume=-1dB,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"


def baked_path(key: str) -> Path:
    return CACHE / f"{key}.ogg"


def verify_ogg(path: Path, expect_secs: float | None = None) -> dict:
    """Prove a baked file is clean: headers exactly once at the top, only audio packets after, decodes
    without errors, not silent. Raises ValueError otherwise."""
    with open(path, "rb") as fp:
        it = OggStream(fp).iter_packets()
        first, second = next(it, b""), next(it, b"")
        if not first.startswith(b"OpusHead") or not second.startswith(b"OpusTags"):
            raise ValueError("missing OpusHead/OpusTags at start")
        n = leaks = nbytes = bad = 0
        for p in it:
            if p.startswith(b"OpusHead") or p.startswith(b"OpusTags"):
                leaks += 1
            if len(p) < 1:
                bad += 1
            n += 1
            nbytes += len(p)
    secs = n * 0.02
    if leaks or bad:
        raise ValueError(f"header leaks={leaks} empty_packets={bad}")
    if n < 100:
        raise ValueError(f"too few audio packets ({n})")
    if expect_secs and abs(secs - expect_secs) > max(8, expect_secs * 0.15):
        raise ValueError(f"duration {secs:.0f}s != expected {expect_secs:.0f}s")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, timeout=180)
    err = (r.stderr or b"").decode("utf-8", "replace")
    m = re.search(r"mean_volume: (-?[\d.]+) dB", err)
    mx = re.search(r"max_volume: (-?[\d.]+) dB", err)
    real_errs = [l for l in err.splitlines() if re.search(r"error|invalid|corrupt|discard|truncat", l, re.I)]
    if r.returncode != 0 or real_errs:
        raise ValueError("decode errors: " + " | ".join(real_errs[:2])[:200])
    mean = float(m.group(1)) if m else -99.0
    if mean < -45:
        raise ValueError(f"audio is silent (mean {mean} dB)")
    pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                         "-show_entries", "stream=codec_name,sample_rate,channels",
                         "-of", "json", str(path)], capture_output=True, timeout=20)
    try:
        st = json.loads(pr.stdout)["streams"][0]
        codec, rate, ch = st["codec_name"], str(st["sample_rate"]), int(st["channels"])
    except Exception as e:
        raise ValueError(f"ffprobe failed: {e}") from e
    if codec != "opus" or rate != "48000" or ch != 2:
        raise ValueError(f"expected 48 kHz stereo opus, got {codec}/{rate}/{ch}ch")
    # RFC 6716 TOC: config 28-31 = CELT fullband; bit 0x04 = stereo; low 2 bits = 0 (one 20 ms frame)
    bad_toc = 0
    with open(path, "rb") as fp:
        it = OggStream(fp).iter_packets()
        next(it, b""); next(it, b"")
        for pkt in it:
            if not pkt or pkt.startswith(b"OpusHead") or pkt.startswith(b"OpusTags"):
                continue
            toc = pkt[0]
            # config 31 = CELT fullband 20 ms; bit 0x04 = stereo; low 2 bits 0 = one frame
            if (toc >> 3) != 31 or not (toc & 0x04) or (toc & 0x03) != 0:
                bad_toc += 1
    if bad_toc:
        raise ValueError(f"{bad_toc} packets are not 20 ms CELT fullband stereo")
    return {"packets": n, "secs": round(secs, 1), "kbps": round(nbytes * 8 / secs / 1000, 1),
            "mean_db": mean, "max_db": float(mx.group(1)) if mx else None, "leaks": leaks,
            "codec": f"{codec}/{rate}/{ch}ch", "toc": "CELT/FB/20ms/stereo"}


def _download_raw(track: Track, url: str | None = None) -> Path:
    raw_dir = CACHE / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    key = track.key
    src = url or track.audio_url or track.url
    is_yt = bool(YT_HOST_RE.match(src))
    for p in raw_dir.glob(key + ".*"):
        p.unlink(missing_ok=True)
    last = ""
    for clients in (CLIENT_SETS if is_yt else [""]):
        cmd = [sys.executable, "-m", "yt_dlp", "--js-runtimes", "node"]
        if is_yt:
            cmd += ["--extractor-args", f"youtube:player_client={clients}"]
        cmd += ["-f", FORMAT, "--no-playlist", "--retries", "5", "--fragment-retries", "5", "--socket-timeout", "15",
                "--max-filesize", "120M", "--http-chunk-size", "5M", "-o", str(raw_dir / f"{key}.%(ext)s"), src]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=900)
            txt = (r.stderr or r.stdout or b"").decode("utf-8", "replace")
            errs = [l for l in txt.splitlines() if l.startswith("ERROR")]
            last = (errs[-1] if errs else txt[-200:])[:300]
        except subprocess.TimeoutExpired:
            last = "download timeout"
        got = [p for p in raw_dir.glob(key + ".*") if p.suffix not in (".part", ".ytdl", ".temp") and p.stat().st_size > 10_000]
        if got:
            return got[0]
        log.info("download %s failed (clients=%s): %s", key, clients or "-", last.replace("\n", " ")[:120])
        # Keep trying the remaining player clients — a bot-check on one client (e.g. tv_embedded)
        # does not always mean every client is blocked. SoundCloud is the last resort after all fail.
    raise DownloadBlocked(last)


class DownloadBlocked(RuntimeError):
    """Source refused / failed. str() is the raw yt-dlp text (logs only); use AS.friendly_error() for users."""


def _fallback_soundcloud(track: Track) -> Path:
    """YouTube blocked this video: find a full-length SoundCloud copy and bake from that instead."""
    pick = AS.find_soundcloud(track.title, track.duration or 0, track.uploader)
    if not pick:
        raise RuntimeError("no full-length SoundCloud match")
    cand = Track(title=pick.get("title") or track.title, url=pick.get("url") or "", uploader=pick.get("uploader") or "",
                 duration=int(pick.get("duration") or 0), kind=track.kind, query=track.query)
    ok, why = appropriateness_check(track.query, cand)
    if not ok:
        raise Inappropriate(why)
    url = pick.get("url") or pick.get("webpage_url")
    log.info("YouTube blocked %s — using SoundCloud %r (%ss)", track.key, pick.get("title"), pick.get("duration"))
    raw = _download_raw(track, url)
    track.audio_url = url
    return raw


def _ffprobe_secs(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, timeout=30)
    try:
        return float((r.stdout or b"0").decode().strip() or 0)
    except ValueError:
        return 0.0


def bake_from_file(track: Track, raw: Path) -> dict:
    """ffmpeg-bake `raw` into the verified Opus .ogg for `track` (atomic: .part -> verify -> rename)."""
    dest = baked_path(track.key)
    secs = _ffprobe_secs(raw)
    if track.kind != "starter" and secs > MAX_TRACK_SECS:
        raise Inappropriate("That's longer than 15 minutes, so it wasn't added.")
    tmp = CACHE / f"{track.key}.ogg.part"
    tmp.unlink(missing_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(raw), "-vn",
           "-map_metadata", "-1", "-af", BAKE_AF,
           "-c:a", "libopus", "-b:a", "96k", "-vbr", "on", "-compression_level", "10",
           "-application", "audio", "-frame_duration", "20", "-ar", "48000", "-ac", "2", "-f", "ogg", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, timeout=300)
    if r.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise RuntimeError("bake failed: " + (r.stderr or b"").decode("utf-8", "replace")[-160:])
    try:
        stats = verify_ogg(tmp, secs or None)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return stats


def prepare_blocking(track: Track) -> dict:
    """Make sure `track` has a verified baked .ogg. Returns verify stats. Raises Inappropriate/RuntimeError."""
    CACHE.mkdir(parents=True, exist_ok=True)
    dest = baked_path(track.key)
    if dest.is_file():
        try:
            return verify_ogg(dest, track.duration if track.kind == "starter" else None)
        except Exception as e:
            log.warning("cached %s failed verification (%s) — re-baking", dest.name, e)
            dest.unlink(missing_ok=True)
    if track.kind != "starter":          # second, full-metadata screen (age limit, tags, description)
        try:
            info = full_info_blocking(track.url)
            full = _track_from_info(info, track.query, track.requester)
            track.age_limit, track.categories, track.tags = full.age_limit, full.categories, full.tags
            track.description, track.is_live = full.description, full.is_live
            track.duration = full.duration or track.duration
            track.title = full.title or track.title
        except Exception as e:
            log.info("full metadata unavailable for %s: %s", track.key, str(e)[:100])
        ok, why = appropriateness_check(track.query, track)
        if not ok:
            raise Inappropriate(why)
    try:
        raw = _download_raw(track)
    except DownloadBlocked as e:
        log.warning("primary fetch failed for %s (%s) — trying SoundCloud", track.key, str(e).replace("\n", " ")[:140])
        try:
            raw = _fallback_soundcloud(track)
        except Inappropriate:
            raise
        except Exception as e2:
            log.warning("SoundCloud fallback failed for %s: %s", track.key, str(e2)[:140])
            msg = str(e2)
            raise RuntimeError(AS.friendly_error(msg if "preview" in msg else str(e))) from e2
    try:
        stats = bake_from_file(track, raw)
    finally:
        raw.unlink(missing_ok=True)
    log.info("baked %s: %s", dest.name, stats)
    prune_cache()
    return stats


def prune_cache():
    keep = {t.key for t in starter_tracks()}
    files = [p for p in CACHE.glob("*.ogg") if p.stem not in keep]
    total = sum(p.stat().st_size for p in files)
    for p in sorted(files, key=lambda x: x.stat().st_mtime):
        if total <= CACHE_MAX_BYTES:
            break
        total -= p.stat().st_size
        p.unlink(missing_ok=True)


class CachedOpusSource(discord.AudioSource):
    """Reads pre-baked 20 ms Opus packets straight from a verified .ogg (no ffmpeg, no libopus).
    OpusHead/OpusTags are consumed and validated at open time and can never be sent."""

    def __init__(self, path: Path, start_frames: int = 0):
        self._fp = open(path, "rb")
        self._it = OggStream(self._fp).iter_packets()
        a, b = next(self._it, b""), next(self._it, b"")
        if not a.startswith(b"OpusHead") or not b.startswith(b"OpusTags"):
            self._fp.close()
            raise ValueError(f"{path.name}: bad Opus headers")
        self.frames = 0
        self.done = False
        skip = max(0, int(start_frames or 0))
        while self.frames < skip:
            if not self.read():
                break

    def is_opus(self) -> bool:
        return True

    def read(self) -> bytes:
        for pkt in self._it:
            if not pkt or pkt.startswith(b"OpusHead") or pkt.startswith(b"OpusTags"):
                continue
            self.frames += 1
            return pkt
        self.done = True
        return b""

    def cleanup(self):
        try:
            self._fp.close()
        except Exception:
            pass



def should_requeue_after_stop(frames: int, duration: int | None, *,
                              intentional: bool = False, natural_end: bool = False,
                              start_frames: int = 0) -> bool:
    """True when a mid-track drop should resume later; False for a normal end or no progress.

    Starter YouTube durations can be longer than the baked .ogg (Invincible is 280s of
    metadata but the file ends at ~273s). Treating that EOF as a 4006-style resume
    tight-loops NOW PLAYING / voice-status PUTs, rate-limits voice, and kicks DJ grok.
    """
    if intentional or natural_end:
        return False
    if frames < 150:          # ended within 3s of a fresh start; fast-fail path, no resume
        return False
    if duration and frames * 0.02 >= max(0, duration - 2):
        return False
    if frames <= (start_frames or 0) + 25:    # <0.5s of new audio after a resume seek
        return False
    return True


# ───────────────────────── player (queues + one supervisor loop) ─────────────────────────
class Player:
    """ONE shared playback state (queues, current track, pause) fanned out to every target 🎵 Music VC.

    Each connected VC gets its own CachedOpusSource of the same baked .ogg (no ffmpeg, no extra decode),
    started at the same frame. Each VC has its own AudioPlayer thread, so one VC's stall/reconnect can never
    block the other. `sync` re-attaches a VC that (re)connected mid-track at the shared position and
    restarts one that fell >1s behind (e.g. its DAVE gate was closed).
    """
    SYNC_DRIFT_FRAMES = 50          # 1.0 s

    def __init__(self, bot: "MusicBot", only_guilds: set[int] | None = None, use_free_starters: bool = False):
        self.bot = bot
        self.only_guilds = only_guilds          # None = every target (shared playback)
        self.use_free_starters = use_free_starters
        self.running = True
        self.current: Track | None = None
        self.source: CachedOpusSource | None = None                      # first attached source (compat)
        self.srcs: dict[int, CachedOpusSource] = {}                      # guild_id -> source of the SHARED track
        self.user_q: collections.deque[Track] = collections.deque()      # FIFO user requests
        self.loop_q: collections.deque[Track] = collections.deque()      # 24/7 starter auto-loop
        self.auto_loop = True
        self.paused = False
        self.wake = asyncio.Event()
        self.gen = 0
        self.intentional = False
        self.fast_fail = 0
        self.started_at = 0.0
        self._start_frames = 0
        self.prep: dict[str, asyncio.Future] = {}
        self.sem = asyncio.Semaphore(2)

    # ---- preparation (download + bake) ----
    def prepare(self, track: Track) -> asyncio.Future:
        f = self.prep.get(track.key)
        if f is not None and not (f.done() and (f.cancelled() or f.exception())):
            return f

        async def run():
            async with self.sem:
                return await asyncio.to_thread(prepare_blocking, track)

        f = asyncio.ensure_future(run())
        f.add_done_callback(lambda fut: fut.cancelled() or fut.exception())     # mark retrieved
        self.prep[track.key] = f
        return f

    async def _watch_prepare(self, track: Track):
        """Background: when a user request fails the second (full-metadata) screen or can't be fetched, drop it."""
        try:
            await self.prepare(track)
            return
        except Inappropriate as e:
            reason = str(e)
        except Exception as e:
            why = str(e)
            if "ERROR" in why or "[youtube" in why or len(why) > 140:
                why = AS.friendly_error(why)
            reason = f"Couldn't play **{track.title}** — {why}. It was removed from the queue."
            log.warning("prepare failed for %s: %s", track.key, e)
        if track in self.user_q:
            self.user_q.remove(track)
            self.bot.refresh_card()
            await self.bot.notify(f"🚫 **{track.title}** — {reason}")

    # ---- queue ops ----
    def add_user(self, track: Track) -> int:
        self.user_q.append(track)
        self.auto_loop = True
        asyncio.ensure_future(self._watch_prepare(track))
        self.wake.set()
        self.bot.refresh_card()
        return len(self.user_q)

    def starter_pool(self) -> list[Track]:
        return free_starter_tracks() if self.use_free_starters else starter_tracks()

    def refill_starters(self):
        pool = list(self.starter_pool())
        if self.use_free_starters:
            random.shuffle(pool)
        self.loop_q.extend(pool)
        log.info("auto-loop refilled %d starter tracks%s: %s",
                 len(self.loop_q),
                 " (copyright-free shuffle)" if self.use_free_starters else "",
                 " | ".join(t.title for t in self.loop_q))

    def warm_starters(self):
        for t in self.starter_pool():
            self.prepare(t)

    def vcs(self) -> list:
        found = self.bot.voices()
        if self.only_guilds is not None:
            found = [vc for vc in found if vc.guild.id in self.only_guilds]
        else:
            found = [vc for vc in found if vc.guild.id not in EXTRA_GUILD_IDS]
        return found

    def _active_vcs(self) -> list:
        return [vc for vc in self.vcs() if vc.is_playing() or vc.is_paused()]

    def voice_status_ids(self) -> list[int] | None:
        if self.only_guilds is None:
            return None
        return [self.bot.targets[g].vc_id for g in self.only_guilds if g in self.bot.targets]

    def frames(self) -> int:
        return max([s.frames for s in self.srcs.values()], default=0)

    def skip(self) -> str | None:
        vcs, cur = self._active_vcs(), self.current
        if cur is None or not vcs:
            return None
        self.intentional = True
        self.paused = False
        for vc in vcs:
            vc.stop()
        return cur.title

    def pause(self) -> bool:
        done = False
        for vc in self.vcs():
            if vc.is_playing():
                vc.pause()
                done = True
        if done:
            self.paused = True
            self.bot.after_state_change()
        return done

    def resume(self) -> bool:
        done = False
        for vc in self.vcs():
            if vc.is_paused():
                vc.resume()
                done = True
        if done:
            self.paused = False
            self.bot.after_state_change()
        return done

    def stop(self):
        """Stop playback in EVERY VC, clear all queues, pause the auto-loop. Stays in the VCs."""
        self.user_q.clear()
        self.loop_q.clear()
        self.auto_loop = False
        self.paused = False
        vcs = self._active_vcs()
        if vcs:
            self.intentional = True
            for vc in vcs:
                vc.stop()
        self.bot.set_voice_status(None, vc_ids=self.voice_status_ids())
        self.bot.after_state_change()

    def starter_on(self):
        self.auto_loop = True
        self.wake.set()

    def position(self) -> float:
        return self.frames() * 0.02

    # ---- end-of-track handling ----
    def _on_vc_end(self, gen: int, gid: int, src, err):
        """after-callback of ANY VC's source (runs on the loop). Stale callbacks are ignored."""
        if gen != self.gen or self.current is None or self.srcs.get(gid) is not src:
            return
        if self.intentional or src.done or len(self.srcs) <= 1:
            self._finish(src.frames, err, natural_end=bool(src.done) and not self.intentional)
            return
        # one VC dropped mid-track while another keeps playing: just forget it; sync re-attaches it later
        self.srcs.pop(gid, None)
        log.warning("voice %s stopped mid-track (%s) — other VC keeps playing; will re-sync", gid, err or "no error")
        self.bot.refresh_card()

    def _finish(self, frames: int, err, intentional: bool | None = None, natural_end: bool = False):
        if self.current is None:
            return
        if intentional is None:
            intentional = self.intentional
        self.srcs.clear()                                  # makes every outstanding callback stale
        for vc in self._active_vcs():
            try:
                vc.stop()
            except Exception:
                pass
        if err:
            log.warning("playback error on %r: %s", self.current.title, err)
        if not intentional and frames < 150:       # ended within 3s without being skipped
            self.fast_fail += 1
            if self.fast_fail >= 3:
                baked_path(self.current.key).unlink(missing_ok=True)    # corrupt? force a re-bake
                self.prep.pop(self.current.key, None)
        else:
            self.fast_fail = 0
        # Unexpected mid-track stop (voice 4006, etc.): put the song back where it left off.
        # A source that simply ran out of packets is a normal end, even if YouTube duration
        # is a few seconds longer than the baked file.
        if self.current is not None and should_requeue_after_stop(
                frames, self.current.duration, intentional=intentional,
                natural_end=natural_end, start_frames=self._start_frames):
            cur = self.current
            already = ((self.user_q and self.user_q[0] is cur) or
                       (self.loop_q and self.loop_q[0] is cur))
            if not already:
                cur.resume_frames = frames
                (self.user_q if cur.kind == "user" else self.loop_q).appendleft(cur)
        self.current, self.source, self.paused = None, None, False
        self.wake.set()
        self.bot.after_state_change()

    def drop_vc(self, gid: int):
        """A VC went away (disconnect/recover). Others keep playing; if it was the last one, requeue at position."""
        src = self.srcs.pop(gid, None)
        vc = self.bot.voice_for(gid)
        if vc is not None and (vc.is_playing() or vc.is_paused()):
            try:
                vc.stop()
            except Exception:
                pass
        if self.current is not None and not self.srcs and src is not None:
            self._finish(src.frames, None, intentional=False)
        elif src is not None:
            self.bot.refresh_card()

    # ---- fan-out ----
    def _attach(self, vc, t: Track, start_frames: int):
        gid = vc.guild.id
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        src = CachedOpusSource(baked_path(t.key), start_frames=start_frames)
        loop = asyncio.get_running_loop()
        gen = self.gen
        try:
            vc.play(src, after=lambda err, g=gen, i=gid, s=src: loop.call_soon_threadsafe(self._on_vc_end, g, i, s, err),
                    application="audio", bitrate=96)
        except Exception:
            src.cleanup()
            raise
        self.srcs[gid] = src
        if self.source is None:
            self.source = src
        tg = self.bot.targets.get(gid)
        if tg is not None:
            tg.last_enc_ok, tg.last_enc_change = dave_snapshot(vc)["enc_ok"], time.monotonic()
        return src

    def sync(self, vcs: list):
        """Attach VCs that (re)connected mid-track and restart ones that fell behind, at the shared position."""
        t = self.current
        if t is None or self.paused or not self.srcs:
            return
        mf = self.frames()
        if t.duration and mf > t.duration * 50 - 150:       # last 3s: let it end
            return
        for vc in vcs:
            gid = vc.guild.id
            src = self.srcs.get(gid)
            if src is None:
                if not gate_state(vc)[0]:
                    continue
                try:
                    self._attach(vc, t, mf + 10)
                    log.info("re-synced voice %s into %r at %.1fs", gid, t.title, (mf + 10) * 0.02)
                except Exception as e:
                    log.warning("re-sync of voice %s failed: %s", gid, str(e)[:120])
            elif mf - src.frames > self.SYNC_DRIFT_FRAMES and gate_state(vc)[0]:
                lag = (mf - src.frames) * 0.02
                self.srcs.pop(gid, None)                    # old callback becomes stale
                try:
                    self._attach(vc, t, mf + 10)
                    log.info("voice %s was %.1fs behind — re-synced", gid, lag)
                except Exception as e:
                    log.warning("drift re-sync of voice %s failed: %s", gid, str(e)[:120])

    # ---- supervisor ----
    async def run(self):
        log.info("player supervisor started (guilds=%s free=%s)",
                 sorted(self.only_guilds) if self.only_guilds is not None else "all",
                 self.use_free_starters)
        self.running = True
        while self.running and not self.bot.closing:
            try:
                await asyncio.wait_for(self.wake.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            try:
                await self.tick()
            except Exception:
                log.exception("player tick failed")
                await asyncio.sleep(1)

    async def _pick(self) -> Track | None:
        if self.user_q:
            t = self.user_q[0]
            try:
                await asyncio.wait_for(asyncio.shield(self.prepare(t)), 30)
            except asyncio.TimeoutError:
                return None                                  # still baking: keep FIFO order, try again
            except Exception:
                if self.user_q and self.user_q[0] is t:
                    self.user_q.popleft()
                self.wake.set()
                return None
            if self.user_q and self.user_q[0] is t:
                return self.user_q.popleft()
            return None
        if not self.auto_loop:
            return None
        if not self.loop_q:
            self.refill_starters()
        t = self.loop_q[0]
        if not baked_path(t.key).is_file():
            try:
                await asyncio.wait_for(asyncio.shield(self.prepare(t)), 60)
            except Exception as e:
                log.warning("starter %s unavailable: %s", t.key, e)
                if self.loop_q and self.loop_q[0] is t:
                    self.loop_q.popleft()
                await asyncio.sleep(1)
                self.wake.set()
                return None
        if self.loop_q and self.loop_q[0] is t:
            return self.loop_q.popleft()
        return None

    async def tick(self):
        bot = self.bot
        if bot.closing:
            return
        vcs = self.vcs()
        if not vcs:
            return
        if self.current is not None:
            if self.srcs and any(vc.is_playing() or vc.is_paused() for vc in vcs):
                self.sync(vcs)
                return
            # Immediate end after start (dead VC, after-callback race): do not tight-loop
            # NOW PLAYING + voice-status PUTs — that rate-limits voice and triggers 4006.
            if self.started_at and (time.monotonic() - self.started_at) < 2.0:
                return
            self.current = self.source = None                 # safety: stale state
            self.srcs.clear()
        if not any(gate_state(vc)[0] for vc in vcs):
            return                                             # wait for DAVE (+2s settle); nothing is sent meanwhile
        if self.fast_fail >= 3:
            await asyncio.sleep(5)
            self.fast_fail = 0
        t = await self._pick()
        if t is None:
            return
        ready = [vc for vc in self.vcs() if gate_state(vc)[0]]
        if bot.closing or not ready:
            (self.user_q if t.kind == "user" else self.loop_q).appendleft(t)   # put it back; try again shortly
            return
        start = t.resume_frames or 0
        if not baked_path(t.key).is_file():
            self.prep.pop(t.key, None)
            (self.user_q if t.kind == "user" else self.loop_q).appendleft(t)
            self.fast_fail += 1
            self.wake.set()
            return
        self.gen += 1
        self.intentional = False
        self.current, self.source, self.started_at, self.paused, self._start_frames = t, None, time.monotonic(), False, start
        self.srcs = {}
        errs = []
        for vc in ready:
            try:
                self._attach(vc, t, start)
            except Exception as e:
                errs.append(str(e)[:100])
                log.warning("start on voice %s failed: %s", vc.guild.id, e)
        if not self.srcs:
            log.warning("can't start %s on any VC: %s", t.key, errs)
            baked_path(t.key).unlink(missing_ok=True)
            self.prep.pop(t.key, None)
            t.resume_frames = 0
            self.current = self.source = None
            self.fast_fail += 1
            self.wake.set()
            return
        if start:
            log.info("resuming %s at %.1fs", t.title, start * 0.02)
        t.resume_frames = 0
        log.info("NOW PLAYING %s (%s) on %d VC(s) %s", t.title, t.kind, len(self.srcs),
                 {vc.guild.id: dave_snapshot(vc) for vc in ready})
        bot.set_voice_status(voice_status_text(t.title), vc_ids=self.voice_status_ids())
        bot.after_state_change()
        for u in list(self.user_q)[:3]:
            self.prepare(u)



_STATUS_NOISE = re.compile(
    r"\s*[\(\[]\s*(?:official(?:\s+\d+k)?\s+(?:music\s+)?video|official\s+4k(?:\s+music\s+video)?)\s*[\)\]]",
    re.I,
)


def voice_status_text(title: str) -> str:
    """Clean now-playing line for the 🎵 Music voice-channel status (Rythm-style, <=80 chars)."""
    clean = _STATUS_NOISE.sub("", title or "")
    clean = re.sub(r"\s{2,}", " ", clean).strip(" -–—")
    text = f"🎵 {clean}" if clean else "🎵"
    if len(text) > 80:
        text = text[:79].rstrip() + "…"
    return text


# ───────────────────────── vote cards ─────────────────────────
def _fmt_secs(s: float) -> str:
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


async def _delete_later(msg, delay: float):
    try:
        await asyncio.sleep(delay)
        await msg.delete()
    except Exception:
        pass


def embed(title: str, desc: str = "", color: int = 0x1DB954) -> discord.Embed:
    return discord.Embed(title=title, description=desc, color=color)


async def reply(interaction: discord.Interaction, content: str | None = None, *, emb: discord.Embed | None = None,
                view: discord.ui.View | None = None, ephemeral: bool = False, delete_after: float | None = None):
    """Always-silent reply that works whether or not the interaction was deferred."""
    kw: dict = {"silent": True}
    if content:
        kw["content"] = content
    if emb is not None:
        kw["embed"] = emb
    if view is not None:
        kw["view"] = view
    try:
        if interaction.response.is_done():
            msg = await interaction.followup.send(wait=True, ephemeral=ephemeral, **kw)
        else:
            await interaction.response.send_message(ephemeral=ephemeral, **kw)
            msg = await interaction.original_response()
    except Exception as e:
        log.warning("reply failed: %s", str(e)[:150])
        return None
    if delete_after and not ephemeral:
        asyncio.ensure_future(_delete_later(msg, delete_after))
    return msg


class VoteView(discord.ui.View):
    """✅/❌ card. Needs ceil(75% of the humans in 🎵 Music) votes (min 1); requester = 1 ✅."""

    def __init__(self, bot: "MusicBot", title: str, detail: str, requester_id: int, execute, gid: int | None = None):
        super().__init__(timeout=60)
        self.bot, self.title, self.detail, self.execute = bot, title, detail, execute
        self.gid = gid
        self.requester_id = requester_id
        self.yes: set[int] = {requester_id}
        self.no: set[int] = set()
        self.done = False
        self.message: discord.Message | None = None

    def _humans(self) -> list[int]:
        return self.bot.vote_humans(self.gid)

    def _electorate(self) -> set[int]:
        return set(self._humans()) | {self.requester_id}

    def needed(self) -> int:
        return max(1, math.ceil(len(self._humans()) * VOTE_RATIO))

    def card(self, status: str | None = None, color: int = 0x5865F2) -> discord.Embed:
        n, need = len(self._humans()), self.needed()
        tally = f"✅ **{len(self.yes)}**/{n}  ·  ❌ **{len(self.no)}**/{n}  —  {need} of {n} needed (75%)"
        return embed(f"🗳️ {self.title}", f"{self.detail}\n\n{status or tally}", color)

    def _finish(self):
        self.done = True
        for c in self.children:
            c.disabled = True
        self.stop()

    async def _vote(self, interaction: discord.Interaction, is_yes: bool):
        try:
            if self.done:
                await interaction.response.defer()
                return
            uid = interaction.user.id
            if uid not in self._humans():
                await interaction.response.send_message("Only people in the 🎵 Music voice channel can vote.", ephemeral=True)
                return
            (self.yes if is_yes else self.no).add(uid)
            (self.no if is_yes else self.yes).discard(uid)
            electorate = self._electorate()
            self.yes &= electorate
            self.no &= electorate
            need = self.needed()
            if len(self.yes) >= need:
                self._finish()
                try:
                    result = await self.execute()
                except Exception as e:
                    log.exception("vote action failed")
                    result = f"⚠️ Couldn't do that: {str(e)[:100]}"
                await interaction.response.edit_message(embed=self.card(f"✅ **Passed** — {result}", 0x2ECC71), view=self)
                asyncio.ensure_future(_delete_later(self.message or interaction.message, 45))
            elif len(self.no) >= need:
                self._finish()
                await interaction.response.edit_message(embed=self.card("❌ **Rejected** — not done.", 0xE74C3C), view=self)
                asyncio.ensure_future(_delete_later(self.message or interaction.message, 45))
            else:
                await interaction.response.edit_message(embed=self.card(), view=self)
        except Exception:
            log.exception("vote handler failed")

    @discord.ui.button(label="Yes", emoji="✅", style=discord.ButtonStyle.success)
    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._vote(interaction, True)

    @discord.ui.button(label="No", emoji="❌", style=discord.ButtonStyle.danger)
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._vote(interaction, False)

    async def on_timeout(self):
        if self.done:
            return
        self._finish()
        if self.message:
            try:
                await self.message.edit(embed=self.card("⌛ **Expired** — not enough votes.", 0x95A5A6), view=self)
            except Exception:
                pass
            asyncio.ensure_future(_delete_later(self.message, 30))


async def start_vote(interaction: discord.Interaction, *, title: str, detail: str, execute, force: bool = False) -> bool:
    """Instant when alone (or owner force); otherwise a silent ✅/❌ card. `execute` -> result text."""
    bot = BOT
    humans = bot.vote_humans(interaction.guild_id)
    uid = interaction.user.id
    if force or len(humans) <= 1:
        result = await execute()
        await reply(interaction, result, delete_after=MUSIC_MSG_TTL)
        return True
    view = VoteView(bot, title, detail, uid, execute, gid=interaction.guild_id)
    view.message = await reply(interaction, emb=view.card(), view=view)
    return True


# ───────────────────────── the bot ─────────────────────────
BOT: "MusicBot"


class Target:
    """One 🎵 Music VC the shared player is fanned out to (per-VC reconnect/watchdog state)."""

    def __init__(self, gid: int, vc_id: int, name: str):
        self.gid, self.vc_id, self.name = gid, vc_id, name
        self.lock = asyncio.Lock()
        self.rejoin_task: asyncio.Task | None = None
        self.recovering = False
        self.last_recover = 0.0
        self.recoveries = 0
        self.disc_since: float | None = None
        self.gate_bad_since: float | None = None
        self.idle_since: float | None = None
        self.skip_quick_rejoin = False
        self.ignore_local_disconnect = False
        self.join_wait_until = 0.0
        self.fail_streak = 0
        self.last_rest_channel: int | None = None
        self.stale_human_hits = 0
        self.last_enc_ok = 0
        self.last_enc_change = time.monotonic()


class MusicBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        # Copyright-free mode starts OFF. The Owner turns it on with /copyright-free in Ghost HQ.
        # When on, playback is split: Ghost Squad shuffles NCS/lofi/royalty-free; Ghost HQ is unchanged.
        self._cf_main = False
        self._split = False
        self.guild_players: dict[int, Player] = {}
        self.player = Player(self)
        self._player_tasks: list[asyncio.Task] = []
        self.targets: dict[int, Target] = {
            GUILD_ID: Target(GUILD_ID, VC_ID, "Ghost Squad 👻"),
            ADMIN_GUILD_ID: Target(ADMIN_GUILD_ID, HQ_VC_ID, "Ghost HQ"),
            GS_GUILD_ID: Target(GS_GUILD_ID, GS_VC_ID, "Ghost's Server 👻"),
        }
        # Ghost's Server has its own independent player (never shared with Squad/HQ, never copyright-free split).
        self.extra_players: dict[int, Player] = {
            GS_GUILD_ID: Player(self, only_guilds={GS_GUILD_ID}, use_free_starters=False),
        }
        self._extra_tasks: list[asyncio.Task] = []
        self._joining_gs = False
        self.main = self.targets[GUILD_ID]
        self.closing = False
        self.booted = False
        self.synced: list[str] = []
        self.tasks: list[asyncio.Task] = []
        self._resume_task: asyncio.Task | None = None
        self._last_gw_event = time.monotonic()
        self._zombie_gw_hits = 0
        self._last_recover = 0.0
        self._presence_last: str | None = None
        self._presence_gen = 0
        self._card_task: asyncio.Task | None = None
        self._card_dirty = False
        self._card_last: str | None = None
        self._card_msg_id: int | None = None
        self._joining_hq = False

    @property
    def recovering(self) -> bool:
        return any(t.recovering for t in self.targets.values())

    @property
    def recoveries(self) -> int:
        return sum(t.recoveries for t in self.targets.values())

    # ---- helpers ----
    def guild_obj(self):
        return self.get_guild(GUILD_ID)

    def voice_for(self, gid: int) -> discord.VoiceClient | None:
        g = self.get_guild(gid)
        return g.voice_client if g else None

    def voice(self) -> discord.VoiceClient | None:
        """Main-server voice client (compat)."""
        return self.voice_for(GUILD_ID)

    def voices(self) -> list:
        """Connected voice clients of every target that is not mid-recovery (main first)."""
        out = []
        for tg in self.targets.values():
            vc = self.voice_for(tg.gid)
            if vc is not None and not tg.recovering and vc.is_connected() and vc.channel and vc.channel.id == tg.vc_id:
                out.append(vc)
        return out

    def vote_humans(self, guild_id=None) -> list[int]:
        """Electorate for votes: the guild's own Music VC for Ghost's Server, else the Squad/HQ shared set."""
        try:
            gid = int(guild_id or 0)
        except (TypeError, ValueError):
            gid = 0
        if gid in EXTRA_GUILD_IDS and gid in self.targets:
            return self.humans(self.targets[gid])
        return self.humans()

    def all_players(self) -> list:
        return self.active_players() + list(self.extra_players.values())

    def _start_extra_tasks(self):
        for t in self._extra_tasks:
            t.cancel()
        self._extra_tasks = [asyncio.ensure_future(p.run()) for p in self.extra_players.values()]

    def copyright_free_on(self, guild_id) -> bool:
        """True only for Ghost Squad while the flag is on. Ghost HQ is always False."""
        if int(guild_id or 0) == ADMIN_GUILD_ID:
            return False
        if int(guild_id or 0) != GUILD_ID:
            return False
        return bool(self._cf_main)

    def player_for(self, guild_id) -> Player:
        try:
            if int(guild_id or 0) in self.extra_players:
                return self.extra_players[int(guild_id)]
        except (TypeError, ValueError):
            pass
        if self._split:
            try:
                gid = int(guild_id or GUILD_ID)
            except (TypeError, ValueError):
                gid = GUILD_ID
            return self.guild_players.get(gid) or self.guild_players[GUILD_ID]
        return self.player

    def active_players(self) -> list:
        if self._split:
            return [self.guild_players[GUILD_ID], self.guild_players[ADMIN_GUILD_ID]]
        return [self.player]

    def _start_player_tasks(self):
        for t in self._player_tasks:
            t.cancel()
        self._player_tasks = [asyncio.ensure_future(p.run()) for p in self.active_players()]

    async def apply_cf_mode(self, on: bool, *, reason: str = ""):
        """Turn Ghost Squad copyright-free mode on or off. Ghost HQ is never limited."""
        want = bool(on)
        if self._cf_main == want and self._split == want:
            return
        log.info("copyright_free_mode Ghost Squad -> %s (%s)", "on" if want else "off", reason or "toggle")
        for p in self.active_players():
            p.running = False
            p.intentional = True
            try:
                p.stop()
            except Exception:
                pass
        for vc in [v for v in self.voices() if v.guild.id not in EXTRA_GUILD_IDS]:
            try:
                vc.stop()
            except Exception:
                pass
        await asyncio.sleep(0.25)
        for t in self._player_tasks:
            t.cancel()
        self._player_tasks = []
        self._cf_main = want
        self._split = want
        if want:
            self.guild_players = {
                GUILD_ID: Player(self, only_guilds={GUILD_ID}, use_free_starters=True),
                ADMIN_GUILD_ID: Player(self, only_guilds={ADMIN_GUILD_ID}, use_free_starters=False),
            }
            self.player = self.guild_players[GUILD_ID]
            # Start the copyright-free shuffle immediately on Ghost Squad (no /play needed).
            squad = self.guild_players[GUILD_ID]
            squad.auto_loop = True
            squad.refill_starters()
        else:
            self.guild_players = {}
            self.player = Player(self)
        for p in self.active_players():
            p.warm_starters()
        if self.booted and not self.closing:
            self._start_player_tasks()
            self.after_state_change()

    async def cf_poll_loop(self):
        """Pick up /copyright-free (and resume-script) flag changes without a redeploy."""
        await asyncio.sleep(3)
        while not self.closing:
            try:
                wanted = await self._read_cf_flag()
                if wanted is not None and wanted != self._cf_main:
                    await self.apply_cf_mode(wanted, reason="flag file/message")
            except Exception:
                log.exception("copyright-free flag poll failed")
            await asyncio.sleep(5)

    async def _read_cf_flag(self) -> bool | None:
        # Local / image JSON (updated by Grok on the box; shipped in the image as the default).
        try:
            local = CF.is_on_for(GUILD_ID)
        except Exception:
            local = None
        mid = (CF.load_state().get("message_id") if hasattr(CF, "load_state") else None)
        cid = CF.FLAG_CHANNEL_ID
        # 🔒 reaction on the flag message wins: readable without message-content intent
        # and not subject to channel-topic rate limits (a stale topic can linger after a 429).
        try:
            if mid:
                msg = await self.http.request(
                    Route("GET", "/channels/{channel_id}/messages/{message_id}",
                          channel_id=int(cid), message_id=int(mid)))
                if hasattr(CF, "parse_reactions"):
                    parsed_r = CF.parse_reactions(msg or {})
                    if parsed_r is not None:
                        return parsed_r
                parsed = CF.parse_flag_message((msg or {}).get("content") or "")
                if parsed is not None:
                    return parsed
            else:
                msgs = await self.http.request(
                    Route("GET", "/channels/{channel_id}/messages", channel_id=int(cid)),
                    params={"limit": 30})
                for m in msgs or []:
                    if hasattr(CF, "parse_reactions"):
                        parsed_r = CF.parse_reactions(m or {})
                        if parsed_r is True:
                            CF.set_main_mode(True, message_id=m.get("id"))
                            return True
                    parsed = CF.parse_flag_message((m or {}).get("content") or "")
                    if parsed is not None:
                        CF.set_main_mode(parsed, message_id=m.get("id"))
                        return parsed
        except Exception as e:
            log.info("cf flag message/reaction read failed: %s", str(e)[:120])
        try:
            ch = await self.http.request(
                Route("GET", "/channels/{channel_id}", channel_id=int(cid)))
            parsed = CF.parse_topic((ch or {}).get("topic") or "") if hasattr(CF, "parse_topic") else None
            if parsed is not None:
                return parsed
        except Exception as e:
            log.info("cf flag topic read failed: %s", str(e)[:120])
        return local

    def humans(self, tg: Target | None = None) -> list[int]:
        """Humans in the 🎵 Music VC of `tg` — or, with no target, in ANY of the synced VCs."""
        if tg is None:
            out: list[int] = []
            for t in self.targets.values():
                if t.gid in EXTRA_GUILD_IDS:
                    continue
                out += [u for u in self.humans(t) if u not in out]
            return out
        g = self.get_guild(tg.gid)
        ch = g.get_channel(tg.vc_id) if g else None
        if ch is None or self.user is None:
            return []
        out = []
        for uid in ch.voice_states:
            if uid == self.user.id:
                continue
            m = g.get_member(uid)
            if m is not None and m.bot:
                continue
            out.append(uid)
        return out

    # ---- "what's playing" surfaces: VC status, presence, live card ----
    def after_state_change(self):
        """Playback state changed (track start/end, pause, resume, stop): refresh every display."""
        self.update_presence()
        self.refresh_card()
        for p in self.all_players():
            ids = p.voice_status_ids()
            if p.current is not None and p.paused:
                self.set_voice_status(f"⏸️ {voice_status_text(p.current.title)[2:].strip() or p.current.title}"[:80], vc_ids=ids)
            elif p.current is not None:
                self.set_voice_status(voice_status_text(p.current.title), vc_ids=ids)
            elif not p.auto_loop and not p.user_q:
                self.set_voice_status(None, vc_ids=ids)

    def presence_text(self) -> str:
        p = self.player
        if p.current is None:
            return "24/7 Music"
        title = _STATUS_NOISE.sub("", p.current.title or "").strip(" -–—") or p.current.title or "music"
        text = f"Paused: {title}" if p.paused else title
        return text if len(text) <= 128 else text[:127].rstrip() + "…"

    def update_presence(self):
        """Discord activity: `Listening to <song>` / `Listening to Paused: <song>` / `Listening to 24/7 Music`."""
        text = self.presence_text()
        if text == self._presence_last or self.user is None:
            return
        self._presence_last = text
        self._presence_gen += 1
        gen = self._presence_gen

        async def go():
            if gen != self._presence_gen:
                return
            try:
                await self.change_presence(activity=discord.Activity(type=discord.ActivityType.listening, name=text))
                log.info("presence -> Listening to %s", text)
            except Exception as e:
                log.warning("presence update failed: %s", str(e)[:120])
                if gen == self._presence_gen:
                    self._presence_last = None

        try:
            asyncio.get_running_loop().create_task(go())
        except RuntimeError:
            pass

    def set_voice_status(self, text: str | None, vc_ids: list[int] | None = None):
        """Update the 🎵 Music VC status line. Fire-and-forget; never breaks playback.

        Uses PUT /channels/{id}/voice-status directly. A generation counter drops stale tasks so an older
        title cannot overwrite a newer one. 403/unsupported fails quietly. When split, pass vc_ids
        so Ghost Squad and Ghost HQ can show different now-playing lines.
        """
        key = tuple(vc_ids) if vc_ids is not None else ("all",)
        want = text if text else None
        last = getattr(self, "_voice_status_text", None)
        if last is None:
            last = self._voice_status_text = {}
        if last.get(key) == want:
            return
        last[key] = want
        gens = getattr(self, "_voice_status_gens", None)
        if gens is None:
            gens = self._voice_status_gens = {}
        gens[key] = gens.get(key, 0) + 1
        gen = gens[key]
        payload = {"status": want}

        async def put_once(vc_id: int) -> bool:
            if vc_id in getattr(self, "_voice_status_denied", ()):
                return True
            try:
                await self.http.request(
                    Route("PUT", "/channels/{channel_id}/voice-status", channel_id=vc_id), json=payload)
                return True
            except HTTPException as e:
                if e.status in (403, 404):
                    denied = getattr(self, "_voice_status_denied", None)
                    if denied is None:
                        denied = self._voice_status_denied = set()
                    if vc_id not in denied:
                        log.info("voice status not allowed on %s (HTTP %s) — skipped", vc_id, e.status)
                    denied.add(vc_id)
                    return True
                log.info("voice status update failed on %s: %s", vc_id, str(e)[:120])
                return False
            except Exception as e:
                log.info("voice status update failed on %s: %s", vc_id, str(e)[:120])
                return False

        async def go():
            if vc_ids is not None:
                ids = list(vc_ids)
            else:
                ids = [t.vc_id for t in self.targets.values() if t.gid not in EXTRA_GUILD_IDS and self.get_channel(t.vc_id) is not None]
            for attempt in range(2):
                if gen != self._voice_status_gens.get(key):
                    return
                bad = [i for i in ids if not await put_once(i)]
                if not bad:
                    break
                ids = bad
                await asyncio.sleep(2.0)
            else:
                return
            # confirm after Discord's status cooldown window
            await asyncio.sleep(2.0)
            if gen == self._voice_status_gens.get(key):
                for i in ids:
                    await put_once(i)

        try:
            asyncio.get_running_loop().create_task(go())
        except RuntimeError:
            pass

    def _card_now_line(self, p: Player, name: str) -> str:
        if p.current is not None:
            t = p.current
            clean = _STATUS_NOISE.sub("", t.title or "").strip(" -–—") or t.title
            now = f"{'⏸️ Paused' if p.paused else '▶️ Now playing'}: **[{clean}]({t.url})**"
            now += f"\nRequested by {t.requester}" if t.kind == "user" and t.requester else "\n🔁 24/7 auto-loop"
        else:
            now = "⏹️ Nothing playing" + ("" if (p.auto_loop or p.user_q) else " (auto-loop paused — use /play)")
        return f"**{name}**\n{now}"

    def card_embed(self) -> discord.Embed:
        if self._split:
            squad, hq = self.player_for(GUILD_ID), self.player_for(ADMIN_GUILD_ID)
            desc = (
                "🔒 Ghost Squad 👻 is in **copyright-free mode** — shuffled instrumental copyright-free mix (no vocals), "
                "and #🎵│music is locked for requests. Ghost HQ still plays any song normally.\n\n"
                + self._card_now_line(squad, "Ghost Squad 👻") + "\n\n"
                + self._card_now_line(hq, "Ghost HQ")
            )
            e = discord.Embed(title="🎵 DJ grok — live status", color=0x1DB954, description=desc[:1900])
            if squad.user_q or hq.user_q:
                def _q(pl, label):
                    if not pl.user_q:
                        return None
                    qlines = [f"`{i}.` {t.label()}" for i, t in enumerate(list(pl.user_q)[:5], 1)]
                    if len(pl.user_q) > 5:
                        qlines.append(f"… +{len(pl.user_q) - 5} more")
                    return (f"Up next — {label}", "\n".join(qlines)[:1000])
                for item in (_q(squad, "Ghost Squad 👻"), _q(hq, "Ghost HQ")):
                    if item:
                        e.add_field(name=item[0], value=item[1], inline=False)
            connected = {vc.guild.id for vc in self.voices()}
            rows = []
            for tg in self.targets.values():
                if tg.gid in EXTRA_GUILD_IDS:
                    continue
                pl = self.player_for(tg.gid)
                if self.get_guild(tg.gid) is None:
                    rows.append(f"⚪ **{tg.name}** — not joined yet")
                elif tg.gid in connected:
                    rows.append(f"🟢 **{tg.name}** — 🎵 Music" + (" · playing" if tg.gid in pl.srcs else ""))
                else:
                    rows.append(f"🔴 **{tg.name}** — reconnecting…")
            e.add_field(name="24/7 voice (split — each server has its own queue)", value="\n".join(rows), inline=False)
            e.set_footer(text="Ghost Squad is on an instrumental copyright-free shuffle. Toggle: /copyright-free in Ghost HQ")
            return e
        p = self.player
        if p.current is not None:
            t = p.current
            clean = _STATUS_NOISE.sub("", t.title or "").strip(" -–—") or t.title
            now = f"{'⏸️ Paused' if p.paused else '▶️ Now playing'}: **[{clean}]({t.url})**"
            now += f"\nRequested by {t.requester}" if t.kind == "user" and t.requester else "\n🔁 24/7 auto-loop"
        else:
            now = "⏹️ Nothing playing" + ("" if (p.auto_loop or p.user_q) else " (auto-loop paused — use /play)")
        e = discord.Embed(title="🎵 DJ grok — live status", color=0x1DB954, description=now[:1900])
        if p.user_q:
            qlines = [f"`{i}.` {t.label()}" for i, t in enumerate(list(p.user_q)[:5], 1)]
            if len(p.user_q) > 5:
                qlines.append(f"… +{len(p.user_q) - 5} more")
            e.add_field(name="Up next (requests)", value="\n".join(qlines)[:1000], inline=False)
        elif p.auto_loop:
            nxt = list(p.loop_q)[:1] or p.starter_pool()[:1]
            e.add_field(name="Up next", value=f"🔁 {nxt[0].title}"[:1000], inline=False)
        connected = {vc.guild.id for vc in self.voices()}
        rows = []
        for tg in self.targets.values():
            if tg.gid in EXTRA_GUILD_IDS:
                continue
            if self.get_guild(tg.gid) is None:
                rows.append(f"⚪ **{tg.name}** — not joined yet")
            elif tg.gid in connected:
                rows.append(f"🟢 **{tg.name}** — 🎵 Music" + (" · in sync" if tg.gid in p.srcs else ""))
            else:
                rows.append(f"🔴 **{tg.name}** — reconnecting…")
        e.add_field(name="24/7 voice (both 🎵 Music VCs play the same track)", value="\n".join(rows), inline=False)
        e.set_footer(text="Commands: /play /skip /pause /resume /stop /queue /nowplaying — applies to both VCs")
        return e

    def refresh_card(self):
        """Coalesced, de-duplicated update of the ONE live status card in Ghost HQ #🎵music-control."""
        self._card_dirty = True
        if self._card_task is None or self._card_task.done():
            try:
                self._card_task = asyncio.get_running_loop().create_task(self._card_worker())
            except RuntimeError:
                pass

    async def _card_worker(self):
        try:
            await asyncio.sleep(1.0)
            while self._card_dirty:
                self._card_dirty = False
                await self._card_once()
                await asyncio.sleep(2.0)
        except Exception as ex:
            log.info("hq status skipped: %s", str(ex)[:120])

    async def _card_once(self):
        ch = self.get_channel(HQ_MUSIC_CONTROL_ID)
        if ch is None or self.user is None:
            return
        e = self.card_embed()
        sig = json.dumps(e.to_dict(), sort_keys=True)
        if sig == self._card_last and self._card_msg_id:
            return
        try:
            if self._card_msg_id is None:
                async for m in ch.history(limit=25):
                    if m.author.id == self.user.id:
                        self._card_msg_id = m.id
                        break
            if self._card_msg_id is not None:
                try:
                    await ch.get_partial_message(self._card_msg_id).edit(embed=e)
                    self._card_last = sig
                    return
                except NotFound:
                    self._card_msg_id = None
            msg = await ch.send(embed=e, silent=True)
            self._card_msg_id, self._card_last = msg.id, sig
        except Exception as ex:
            log.info("hq status skipped: %s", str(ex)[:120])

    async def notify(self, text: str):
        ch = self.get_channel(TEXT_ID)
        if ch is not None:
            try:
                await ch.send(text, silent=True, allowed_mentions=discord.AllowedMentions.none())
            except Exception as e:
                log.warning("notify failed: %s", str(e)[:100])

    async def setup_hook(self):
        register(self)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, lambda: asyncio.ensure_future(self.shutdown()))

    # ---- lifecycle ----
    async def on_ready(self):
        self._last_gw_event = time.monotonic()
        g = self.guild_obj()
        log.info("READY %s in_main=%s in_hq=%s booted=%s", self.user, g is not None,
                 self.get_guild(ADMIN_GUILD_ID) is not None, self.booted)
        try:
            import guild_guard  # 👻 auto-leave servers that aren't Ghost Squad / Ghost HQ / test server
            await guild_guard.check_client(self, "DJ grok")
        except Exception as ex:
            log.info("guild guard error: %s", type(ex).__name__)
        if g is None:
            return
        await self.bootstrap()

    async def sync_hq(self):
        """Mirror music commands into Ghost HQ when DJ grok is a member."""
        if self.get_guild(ADMIN_GUILD_ID) is None:
            return
        try:
            cmds = await self.tree.sync(guild=discord.Object(ADMIN_GUILD_ID))
            log.info("SYNCED Ghost HQ /%s", ", /".join(sorted(c.name for c in cmds)))
        except Exception as e:
            log.warning("Ghost HQ command sync failed: %s", str(e)[:150])

    async def _hq_join_setup(self):
        """DJ grok just landed in Ghost HQ: commands, 🤖 Bots role (best effort), join its 🎵 Music VC 24/7."""
        if self._joining_hq:
            return
        self._joining_hq = True
        try:
            await self.sync_hq()
            try:
                await self.http.add_role(ADMIN_GUILD_ID, self.user.id, HQ_BOTS_ROLE_ID, reason="DJ grok: Ghost HQ bot role")
                log.info("assigned 🤖 Bots role in Ghost HQ")
            except Exception as e:
                log.info("could not assign 🤖 Bots role in Ghost HQ (admin perms bypass VC overwrites): %s", str(e)[:100])
            self.refresh_card()
            if self.booted:
                tg = self.targets[ADMIN_GUILD_ID]
                for attempt in range(8):
                    vc = await self.ensure_vc(tg)
                    if vc is not None and vc.is_connected():
                        break
                    await asyncio.sleep(2)
                self.player_for(tg.gid).wake.set()
                self.refresh_card()
        finally:
            self._joining_hq = False

    async def sync_gs(self):
        """Mirror music commands into Ghost's Server 👻 when DJ grok is a member."""
        if self.get_guild(GS_GUILD_ID) is None:
            return
        try:
            cmds = await self.tree.sync(guild=discord.Object(GS_GUILD_ID))
            log.info("SYNCED Ghost's Server /%s", ", /".join(sorted(c.name for c in cmds)))
        except Exception as e:
            log.warning("Ghost's Server command sync failed: %s", str(e)[:150])

    async def _gs_join_setup(self):
        """DJ grok landed in Ghost's Server: commands, Bots role (best effort), its own player, join 🎶 Music Lounge 1 24/7."""
        if self._joining_gs:
            return
        self._joining_gs = True
        try:
            await self.sync_gs()
            try:
                await self.http.add_role(GS_GUILD_ID, self.user.id, GS_BOTS_ROLE_ID, reason="DJ grok: Bots role")
                log.info("assigned Bots role in Ghost's Server")
            except Exception as e:
                log.info("could not assign Bots role in Ghost's Server: %s", str(e)[:100])
            if self.booted:
                if not any(not t.done() for t in self._extra_tasks):
                    self._start_extra_tasks()
                self.extra_players[GS_GUILD_ID].warm_starters()
                tg = self.targets[GS_GUILD_ID]
                for attempt in range(8):
                    vc = await self.ensure_vc(tg)
                    if vc is not None and vc.is_connected():
                        break
                    await asyncio.sleep(2)
                self.player_for(tg.gid).wake.set()
        finally:
            self._joining_gs = False

    async def on_guild_join(self, guild: discord.Guild):
        try:
            import guild_guard  # 👻 auto-leave + HQ #health-checks alert
            await guild_guard.check_guild(guild, "DJ grok")
        except Exception as ex:
            log.info("guild guard error: %s", type(ex).__name__)
        if guild.id == GS_GUILD_ID:
            log.info("joined Ghost's Server — syncing music commands and joining its 24/7 Music VC")
            await self._gs_join_setup()
            return
        if guild.id == ADMIN_GUILD_ID:
            log.info("joined Ghost HQ — syncing Owner music controls and joining its 🎵 Music VC")
            await self._hq_join_setup()
            return
        if guild.id != GUILD_ID:
            log.info("leaving foreign guild %s", guild.id)
            await guild.leave()
            return
        await self.bootstrap()

    async def on_socket_raw_receive(self, msg):
        self._last_gw_event = time.monotonic()

    async def on_resumed(self):
        self._last_gw_event = time.monotonic()
        self._zombie_gw_hits = 0
        log.info("gateway resumed — checking voice in 3s")
        if self._resume_task is None or self._resume_task.done():
            self._resume_task = asyncio.ensure_future(self._resume_voice_check())

    async def _resume_voice_check(self):
        await asyncio.sleep(3.0)
        if self.closing:
            return
        for tg in self.targets.values():
            if self.get_guild(tg.gid) is None:
                continue
            vc = self.voice_for(tg.gid)
            if not vc or not vc.is_connected():
                log.warning("gateway resumed but voice is down in %s — reconnecting to 🎵 Music", tg.name)
                await self.reconnect_voice(tg, "gateway resumed, voice not connected", cooldown=0)
            else:
                log.info("gateway resumed; voice still connected in %s", tg.name)

    async def bootstrap(self):
        if self.booted:
            return
        self.booted = True
        try:
            cmds = await self.tree.sync(guild=discord.Object(GUILD_ID))
            self.synced = sorted(c.name for c in cmds)
            log.info("SYNCED /%s", ", /".join(self.synced))
        except Exception:
            log.exception("command sync failed")
        await self.sync_hq()
        if self.get_guild(ADMIN_GUILD_ID) is not None:
            try:
                await self.http.add_role(ADMIN_GUILD_ID, self.user.id, HQ_BOTS_ROLE_ID, reason="DJ grok: Ghost HQ bot role")
            except Exception:
                pass
        await self.sync_gs()
        if self.get_guild(GS_GUILD_ID) is not None:
            try:
                await self.http.add_role(GS_GUILD_ID, self.user.id, GS_BOTS_ROLE_ID, reason="DJ grok: Bots role")
            except Exception:
                pass
        self.update_presence()
        try:
            wanted = await self._read_cf_flag()
            if wanted is not None and wanted != self._cf_main:
                await self.apply_cf_mode(wanted, reason="bootstrap flag")
        except Exception:
            log.exception("bootstrap flag read failed — leaving copyright-free mode off")
        for pl in self.all_players():
            pl.warm_starters()
        # Join every target's 🎵 Music VC right away (retry on Discord media-endpoint failures).
        # These boot attempts do not count as recoveries. Suppress the voice-state
        # quick-rejoin so a failed handshake cannot race a second connect (Discord 4006).
        for tg in self.targets.values():
            tg.skip_quick_rejoin = True
        try:
            # Squad last: a Music 4006 cooldown must not delay HQ / Ghost's Server joins.
            boot_order = [tg for tg in self.targets.values() if tg.gid != GUILD_ID]
            if GUILD_ID in self.targets:
                boot_order.append(self.targets[GUILD_ID])
            for tg in boot_order:
                if self.get_guild(tg.gid) is None:
                    log.info("not a member of %s yet — will join its 🎵 Music VC as soon as invited", tg.name)
                    continue
                for attempt in range(8):
                    vc = await self.ensure_vc(tg)
                    if vc is not None and vc.is_connected():
                        break
                    wait = max(0.0, tg.join_wait_until - time.monotonic())
                    if wait <= 0:
                        wait = min(20, 3 * (2 ** min(attempt, 3)))
                    log.warning("bootstrap join attempt %d failed for %s — retrying in %.1fs",
                                attempt + 1, tg.name, wait)
                    await asyncio.sleep(wait)
        finally:
            for tg in self.targets.values():
                if tg.rejoin_task is not None and not tg.rejoin_task.done():
                    tg.rejoin_task.cancel()
                    tg.rejoin_task = None
                # Stay connected: only the watchdog may recover after boot.
                tg.skip_quick_rejoin = False
        self._start_player_tasks()
        self._start_extra_tasks()
        self.tasks = list(self._player_tasks) + list(self._extra_tasks) + [asyncio.ensure_future(c) for c in (
            self.watchdog(), self.cleanup_loop(), self.ctl_server(), self.truth_loop(), self.cf_poll_loop(),
        )]
        self.refresh_card()
        log.info("bootstrap done: supervisor, watchdog, cleanup, control socket and REST truth loop started")

    async def shutdown(self):
        if self.closing:
            return
        self.closing = True
        log.info("shutdown: stopping player, waiting 0.25s, then leaving voice")
        self.set_voice_status(None)
        vcs = [self.voice_for(t.gid) for t in self.targets.values()]
        vcs = [v for v in vcs if v is not None]
        try:
            for pl in self.all_players():
                pl.running = False
                pl.intentional = True
            for vc in vcs:
                if vc.is_playing() or vc.is_paused():
                    vc.stop()
            await asyncio.sleep(0.25)
            for vc in vcs:
                await asyncio.wait_for(vc.disconnect(force=True), 8)
        except Exception as e:
            log.warning("shutdown voice cleanup: %s", str(e)[:100])
        try:
            os.unlink(SOCK)
        except OSError:
            pass
        await self.close()

    # ---- voice presence (permanent, per target) ----
    async def ensure_vc(self, tg: Target | None = None):
        tg = tg or self.main
        async with tg.lock:
            return await self._ensure_unlocked(tg)

    async def _ensure_unlocked(self, tg: Target):
        g = self.get_guild(tg.gid)
        ch = g.get_channel(tg.vc_id) if g else None
        if ch is None or self.closing:
            return None
        vc = g.voice_client
        if vc is not None and vc.is_connected() and vc.channel and vc.channel.id == tg.vc_id:
            tg.fail_streak = 0
            return vc
        wait = tg.join_wait_until - time.monotonic()
        if wait > 0:
            log.info("deferring join of %s for %.1fs (voice session cooldown)", tg.name, wait)
            await asyncio.sleep(wait)
            if self.closing:
                return None
            # Re-check after the cooldown; a parallel join may have succeeded.
            vc = g.voice_client
            if vc is not None and vc.is_connected() and vc.channel and vc.channel.id == tg.vc_id:
                tg.fail_streak = 0
                return vc
        if vc is not None:
            try:
                await asyncio.wait_for(vc.disconnect(force=True), 8)
            except Exception:
                pass
            await asyncio.sleep(0.8)
        # Drop any stale Discord voice session before a new handshake. After a region
        # change or a 4006 storm, identify with the old session is rejected immediately.
        try:
            ws = getattr(self, "ws", None)
            if ws is not None:
                await ws.voice_state(tg.gid, None, self_deaf=True)
                linger = 5.0 if (tg.fail_streak or "4006" in (getattr(tg, "last_join_err", "") or "")) else 2.0
                log.info("cleared voice session for %s, waiting %.0fs before join", tg.name, linger)
                await asyncio.sleep(linger)
        except Exception as e:
            log.warning("voice session clear for %s failed: %s", tg.name, str(e)[:120])
        try:
            vc = await asyncio.wait_for(ch.connect(timeout=20.0, reconnect=False, self_deaf=True), 25)
            if vc and vc.is_connected():
                tg.fail_streak = 0
                tg.join_wait_until = 0.0
                log.info("joined 🎵 Music VC in %s", tg.name)
                self.player_for(tg.gid).wake.set()
                self.refresh_card()
                return vc
            log.warning("join 🎵 Music in %s returned a disconnected client", tg.name)
            self._note_join_failure(tg, "disconnected client")
            return None
        except Exception as e:
            log.warning("join 🎵 Music in %s failed: %s", tg.name, str(e)[:120] or type(e).__name__)
            self._note_join_failure(tg, str(e))
            return None

    def _note_join_failure(self, tg: Target, err: str):
        """After Discord voice 4006 (session invalid), immediate retries make the leave/rejoin loop worse."""
        tg.fail_streak = int(getattr(tg, "fail_streak", 0) or 0) + 1
        tg.last_join_err = err or ""
        # 4006 needs the old session to die; short retries keep getting 4006.
        if "4006" in (err or ""):
            base, cap = 20.0, 120.0
        else:
            base, cap = 4.0, 30.0
        backoff = min(cap, base * (2 ** min(max(tg.fail_streak - 1, 0), 3)))
        tg.join_wait_until = time.monotonic() + backoff
        log.warning("voice join cooldown for %s: %.0fs after failure #%d", tg.name, backoff, tg.fail_streak)

    async def on_voice_state_update(self, member, before, after):
        if self.user is None or member.id != self.user.id or self.closing or not self.booted:
            return
        tg = self.targets.get(member.guild.id)
        if tg is None:
            return
        if after.channel is None or after.channel.id != tg.vc_id:
            log.info("not in 🎵 Music of %s (before=%s after=%s) — rejoining", tg.name,
                     getattr(before.channel, "id", None), getattr(after.channel, "id", None))
            self.player_for(tg.gid).drop_vc(tg.gid)
            if tg.skip_quick_rejoin:
                log.info("quick rejoin skipped (watchdog will recover)")
                return
            if tg.recovering or tg.lock.locked():
                return  # a join is already in flight
            if tg.rejoin_task is not None and not tg.rejoin_task.done():
                return  # one rejoin is enough
            if time.monotonic() < getattr(tg, "join_wait_until", 0):
                log.info("quick rejoin of %s deferred (voice session cooldown)", tg.name)
                return
            tg.rejoin_task = asyncio.ensure_future(self._rejoin_later(tg))

    async def _rejoin_later(self, tg: Target):
        wait = max(1.0, getattr(tg, "join_wait_until", 0) - time.monotonic())
        await asyncio.sleep(wait)
        if self.closing or tg.recovering or tg.skip_quick_rejoin:
            return
        await self.ensure_vc(tg)

    def _halt_dead_player(self, tg: Target):
        """Detach a dead/zombie VC from the shared player (others keep playing; last one requeues at position)."""
        try:
            self.player_for(tg.gid).drop_vc(tg.gid)
        except Exception:
            pass

    async def recover(self, tg: Target, reason: str):
        await self.reconnect_voice(tg, reason)

    async def reconnect_voice(self, tg: Target, reason: str, *, cooldown: float = 8.0):
        now = time.monotonic()
        if tg.recovering or self.closing or now - tg.last_recover < cooldown:
            return
        g = self.get_guild(tg.gid)
        if g is None or g.get_channel(tg.vc_id) is None:
            return
        tg.recovering, tg.last_recover = True, now
        tg.recoveries += 1
        tg.skip_quick_rejoin = True
        log.warning("RECOVER[%s]: %s — force rejoin 🎵 Music", tg.name, reason)
        try:
            self._halt_dead_player(tg)
            await asyncio.sleep(0.25)
            async with tg.lock:
                attempts = 0
                while not self.closing:
                    vc = self.voice_for(tg.gid)
                    if vc is not None:
                        try:
                            await asyncio.wait_for(vc.disconnect(force=True), 8)
                        except Exception:
                            pass
                        await asyncio.sleep(0.4)
                    if self.get_guild(tg.gid) is None:
                        return
                    vc = await self._ensure_unlocked(tg)
                    if vc is not None and vc.is_connected():
                        tg.skip_quick_rejoin = False
                        return vc
                    attempts += 1
                    if attempts >= 5 or tg.fail_streak >= 8:
                        log.warning("rejoin of %s giving up after %d tries — watchdog will retry later",
                                    tg.name, attempts)
                        return None
                    wait = max(2.0, getattr(tg, "join_wait_until", 0) - time.monotonic())
                    log.warning("rejoin of %s not yet connected — retrying in %.0fs", tg.name, wait)
                    await asyncio.sleep(wait)
        finally:
            tg.recovering = False
            tg.disc_since = tg.gate_bad_since = tg.idle_since = None
            tg.skip_quick_rejoin = False
            tg.ignore_local_disconnect = False
            self.player_for(tg.gid).wake.set()
            self.refresh_card()

    # ---- playback watchdog (every 5s, per target) ----
    async def watchdog(self):
        log.info("watchdog started (5s)")
        while not self.closing:
            await asyncio.sleep(5)
            for tg in list(self.targets.values()):
                try:
                    await self._watch_once(tg)
                except Exception:
                    log.exception("watchdog tick failed for %s", tg.name)
            self.refresh_card()          # de-duplicated; picks up VC connect/disconnect changes

    async def _watch_once(self, tg: Target):
        if self.closing or tg.recovering:
            return
        g = self.get_guild(tg.gid)
        if g is None:
            return                         # not (yet) a member of this server
        now = time.monotonic()
        vc = g.voice_client
        connected = bool(vc and vc.is_connected())
        # UNCONDITIONAL — even when humans_in_vc == 0. A hung handshake
        # (in_vc=true, connected=false) must be force-rejoined.
        if not connected:
            if tg.ignore_local_disconnect:
                return  # REST ground truth is the authority for this stale/zombie state
            tg.disc_since = tg.disc_since or now
            self._halt_dead_player(tg)
            if now - tg.disc_since > 15:
                await self.reconnect_voice(tg, "voice not connected for >15s")
            return
        tg.disc_since = None
        me_ch = g.me.voice.channel if g.me and g.me.voice else None
        if me_ch is None or me_ch.id != tg.vc_id:
            await self.reconnect_voice(tg, "not sitting in 🎵 Music")
            return
        p = self.player_for(tg.gid)
        ok, why = gate_state(vc)
        # Empty VC: stay parked. A healthy, connected bot in an empty VC must never leave.
        if not self.humans(tg):
            tg.gate_bad_since = tg.idle_since = None
            if p.current is None and ok and not p.paused and (p.auto_loop or p.user_q):
                p.wake.set()
            return
        if not ok and why != "settling":
            tg.gate_bad_since = tg.gate_bad_since or now
            if now - tg.gate_bad_since > 30:
                await self.recover(tg, f"DAVE not ready for >30s with listeners ({why})")
                return
        else:
            tg.gate_bad_since = None
        if p.current is not None and vc.is_playing() and ok:
            enc = dave_snapshot(vc)["enc_ok"]
            if enc != tg.last_enc_ok:
                tg.last_enc_ok, tg.last_enc_change = enc, now
            elif now - tg.last_enc_change > 10:
                await self.recover(tg, "encrypted-packet counter frozen >10s while playing")
                return
            if p.current.duration and p.position() > p.current.duration + 15:
                await self.recover(tg, "track stuck past its end")
                return
            tg.idle_since = None
        elif p.current is None and ok and not p.paused and (p.auto_loop or p.user_q):
            tg.idle_since = tg.idle_since or now
            if now - tg.idle_since > 8:
                p.wake.set()
            if now - tg.idle_since > 25:
                await self.recover(tg, "nothing playing for >25s though auto-loop is on (listeners present)")
        else:
            tg.idle_since = None

    def _latency_s(self) -> float:
        try:
            return float(self.latency)
        except Exception:
            return float("inf")

    async def on_socket_event_type(self, event_type):
        # Heartbeat ACKs have t=None; they still prove the gateway is alive.
        self._last_gw_event = time.monotonic()

    async def _rest_voice_state(self, user_id: int, gid: int = GUILD_ID):
        """Ground-truth voice state via Discord REST. None = not in any VC (404)."""
        try:
            return await self.http.request(
                Route("GET", "/guilds/{guild_id}/voice-states/{user_id}",
                      guild_id=gid, user_id=user_id)
            )
        except NotFound:
            return None
        except HTTPException as e:
            if e.status == 404:
                return None
            log.warning("REST voice-state %s failed: HTTP %s", user_id, e.status)
            raise

    async def _die_for_restart(self, reason: str):
        if self.closing:
            return
        log.warning("exiting for supervisor restart (%s)", reason)
        try:
            await asyncio.wait_for(self.shutdown(), 12)
        except Exception:
            pass
        os._exit(1)  # non-zero so Railway (restart policy ON_FAILURE) restarts it; exit 0 left it stopped (Dec 15, 2026)

    async def truth_loop(self):
        log.info("REST ground-truth loop started (30s)")
        await asyncio.sleep(15)
        while not self.closing:
            try:
                await self._truth_once()
            except Exception:
                log.exception("truth tick failed")
            await asyncio.sleep(TRUTH_SECS)

    async def _truth_once(self):
        if self.closing or not self.booted:
            return
        # --- zombie / silent gateway (event loop is still running) ---
        lat = self._latency_s()
        silent = time.monotonic() - self._last_gw_event
        bad_lat = (lat != lat) or lat == float("inf") or lat > LATENCY_ZOMBIE_SECS
        ws = getattr(self, "ws", None)
        ws_closed = ws is None or not getattr(ws, "open", True)
        zombie = bad_lat or ws_closed or (silent > GATEWAY_SILENCE_SECS and bad_lat)
        if silent > GATEWAY_SILENCE_SECS and not zombie:
            log.info("gateway quiet for %.1fs but latency=%s — still alive",
                     silent, None if bad_lat else round(lat, 3))
        if zombie:
            self._zombie_gw_hits += 1
            log.warning("zombie gateway candidate latency=%s silent=%.1fs hits=%d",
                        "nan" if lat != lat else ("inf" if lat == float("inf") else round(lat, 3)),
                        silent, self._zombie_gw_hits)
            if self._zombie_gw_hits >= 2:
                await self._die_for_restart("zombie-gateway")
            return
        self._zombie_gw_hits = 0
        if not bad_lat:
            self._last_gw_event = time.monotonic()
        for tg in list(self.targets.values()):
            if self.get_guild(tg.gid) is None or tg.recovering:
                continue
            await self._truth_target(tg, lat, silent)

    async def _truth_target(self, tg: Target, lat: float, silent: float):
        # --- REST: are we actually in 🎵 Music? ---
        try:
            me = await self._rest_voice_state(self.user.id if self.user else BOT_USER_ID, tg.gid)
        except Exception:
            return  # don't act on a REST outage
        ch = int(me["channel_id"]) if me and me.get("channel_id") else None
        tg.last_rest_channel = ch
        vc = self.voice_for(tg.gid)
        if ch != tg.vc_id:
            log.warning("REST ground truth[%s]: bot channel_id=%s local_connected=%s — force rejoin",
                        tg.name, ch, bool(vc and vc.is_connected()))
            tg.ignore_local_disconnect = False
            tg.skip_quick_rejoin = False
            await self.reconnect_voice(tg, "REST: not actually in 🎵 Music", cooldown=0)
            return
        # REST says we are in the VC, but the local VoiceClient is dead
        if not vc or not vc.is_connected():
            log.warning("REST says we are in 🎵 Music of %s but local voice is dead — force rejoin", tg.name)
            tg.ignore_local_disconnect = False
            await self.reconnect_voice(tg, "REST: in 🎵 Music but local voice is dead", cooldown=0)
            return
        # --- REST: is the owner in this 🎵 Music while local cache says no humans? ---
        try:
            owner = await self._rest_voice_state(OWNER_ID, tg.gid)
        except Exception:
            return
        owner_ch = int(owner["channel_id"]) if owner and owner.get("channel_id") else None
        if owner_ch == tg.vc_id and not self.humans(tg):
            tg.stale_human_hits += 1
            log.warning("REST: owner is in 🎵 Music of %s but local humans==0 (stale gateway cache) hits=%d",
                        tg.name, tg.stale_human_hits)
            if tg.stale_human_hits >= 2:
                await self._die_for_restart("stale-human-cache")
            return
        tg.stale_human_hits = 0
        log.info("truth ok[%s] rest_channel=%s connected=%s humans=%d latency=%.3f silent=%.1f",
                 tg.name, ch, True, len(self.humans(tg)), 0.0 if lat != lat or lat == float("inf") else lat, silent)

    # ---- #🎵music auto-cleanup ----
    async def cleanup_loop(self):
        first = True
        while not self.closing:
            try:
                ch = self.get_channel(TEXT_ID)
                if ch is not None:
                    n = 0
                    now = datetime.now(timezone.utc)
                    async for m in ch.history(limit=60):
                        if m.author.id != self.user.id or m.pinned or m.id == GUIDE_MSG_ID:
                            continue
                        if first or (now - m.created_at).total_seconds() >= MUSIC_MSG_TTL:
                            try:
                                await m.delete()
                                n += 1
                            except Exception:
                                pass
                    if n:
                        log.info("cleaned %d Music grok messages in #🎵music", n)
                    first = False
            except Exception as e:
                log.warning("cleanup pass failed: %s", str(e)[:100])
            await asyncio.sleep(15)

    # ---- control socket (music_ctl.py) ----
    def status(self) -> dict:
        vc, p = self.voice(), self.player_for(GUILD_ID)
        g = self.guild_obj()
        ts = list(SEND_TS)[-500:]
        gaps = sorted((b - a) * 1000 for a, b in zip(ts, ts[1:]) if b - a < 1.0)
        pauses = sum(1 for a, b in zip(ts, ts[1:]) if b - a >= 1.0)
        def pct(q): return round(gaps[min(len(gaps) - 1, int(len(gaps) * q))], 2) if gaps else None
        recent = [t for t in SEND_TS if t > time.perf_counter() - 5]
        ok, why = gate_state(vc) if vc else (False, "no-vc")
        targets = {}
        for tg in self.targets.values():
            tvc, tgd = self.voice_for(tg.gid), self.get_guild(tg.gid)
            tok, twhy = gate_state(tvc) if tvc else (False, "no-vc")
            targets[tg.name] = {
                "in_guild": tgd is not None,
                "connected": bool(tvc and tvc.is_connected()),
                "in_vc": bool(tgd and tgd.me and tgd.me.voice and tgd.me.voice.channel and tgd.me.voice.channel.id == tg.vc_id),
                "playing": bool(tvc and tvc.is_playing()), "paused": bool(tvc and tvc.is_paused()),
                "synced_source": tg.gid in self.player_for(tg.gid).srcs,
                "frames": self.player_for(tg.gid).srcs[tg.gid].frames if tg.gid in self.player_for(tg.gid).srcs else None,
                "rest_channel": tg.last_rest_channel, "gate": {"open": tok, "reason": twhy},
                "humans": len(self.humans(tg)), "recoveries": tg.recoveries,
            }
        return {
            "ok": True, "pid": os.getpid(), "in_guild": g is not None, "synced": self.synced,
            "connected": bool(vc and vc.is_connected()),
            "in_vc": bool(g and g.me and g.me.voice and g.me.voice.channel and g.me.voice.channel.id == VC_ID),
            "rest_channel": self.main.last_rest_channel, "targets": targets,
            "presence": self._presence_last,
            "latency_s": None if (x := self._latency_s()) != x or x == float("inf") else round(x, 3),
            "gw_silent_s": round(time.monotonic() - self._last_gw_event, 1),
            "playing": bool(vc and vc.is_playing()), "paused": p.paused, "auto_loop": p.auto_loop,
            "now": p.current.label() if p.current else None, "now_url": p.current.url if p.current else None,
            "elapsed": round(p.position(), 1), "duration": p.current.duration if p.current else None,
            "user_queue": [t.label() for t in p.user_q], "loop_queue": [t.label() for t in p.loop_q],
            "humans_in_vc": len(self.humans()),
            "gate": {"open": ok, "reason": why},
            "dave": dave_snapshot(vc) if vc else None,
            "packets": {**STATS, "pps_5s": round(len(recent) / 5.0, 1)},
            "timing_ms": {"n": len(gaps), "min": round(gaps[0], 2) if gaps else None, "median": pct(0.5), "p95": pct(0.95),
                          "p99": pct(0.99), "max": round(gaps[-1], 2) if gaps else None,
                          "gt40": sum(1 for x in gaps if x > 40), "lt5": sum(1 for x in gaps if x < 5), "holds": pauses},
            "recoveries": self.recoveries, "tasks_alive": sum(1 for t in self.tasks if not t.done()),
        }

    async def ctl_server(self):
        try:
            os.unlink(SOCK)
        except OSError:
            pass

        async def handle(reader, writer):
            try:
                req = json.loads((await asyncio.wait_for(reader.readline(), 10)) or b"{}")
                out = await asyncio.wait_for(self.ctl(req.get("cmd"), (req.get("query") or "").strip()), 60)
            except Exception as e:
                out = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
            try:
                writer.write((json.dumps(out, default=str, ensure_ascii=False) + "\n").encode())
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_unix_server(handle, path=SOCK)
        os.chmod(SOCK, 0o600)
        log.info("control socket listening at %s", SOCK)
        async with server:
            await server.serve_forever()

    async def ctl(self, cmd, query) -> dict:
        p = self.player_for(GUILD_ID)
        if cmd == "status":
            return self.status()
        if cmd == "play":
            if not query:
                return {"ok": False, "error": "give a song name or YouTube link"}
            t = await asyncio.wait_for(asyncio.to_thread(lookup_blocking, query, "chat"), RESOLVE_TIMEOUT)
            ok, why = appropriateness_check(query, t)
            if not ok:
                return {"ok": False, "error": why}
            if self.copyright_free_on(GUILD_ID):
                ok, why = CF.allow_resolved(query, t)
                if not ok:
                    return {"ok": False, "error": why}
            pos = p.add_user(t)
            return {"ok": True, "queued": t.label(), "position": pos}
        if cmd == "starter":
            p.starter_on()
            return {"ok": True, "auto_loop": True}
        if cmd == "skip":
            title = p.skip()
            return {"ok": title is not None, "skipped": title}
        if cmd == "pause":
            return {"ok": p.pause()}
        if cmd == "resume":
            return {"ok": p.resume()}
        if cmd == "stop":
            p.stop()
            return {"ok": True, "note": "stopped; auto-loop paused until /play or `starter`; still in the VCs"}
        if cmd in ("dropvc", "stale_sim"):
            # Test hooks (main server VC): leave voice so the watchdog / REST-truth path can be verified.
            tg = self.main
            tg.skip_quick_rejoin = True
            if cmd == "stale_sim":
                tg.ignore_local_disconnect = True
            self._halt_dead_player(tg)
            vc = self.voice()
            dropped = False
            if vc is not None:
                try:
                    await asyncio.wait_for(vc.disconnect(force=True), 8)
                    dropped = True
                except Exception as e:
                    tg.skip_quick_rejoin = False
                    tg.ignore_local_disconnect = False
                    return {"ok": False, "error": str(e)[:120]}
            st = self.status()
            return {"ok": True, cmd: True, "dropped": dropped, "connected": st["connected"], "in_vc": st["in_vc"],
                    "playing": st["playing"], "humans_in_vc": st["humans_in_vc"]}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}



# ───────────────────────── slash commands ─────────────────────────
def register(bot: MusicBot):
    G = [discord.Object(GUILD_ID), discord.Object(ADMIN_GUILD_ID), discord.Object(GS_GUILD_ID)]  # Ghost Squad 👻 + Ghost HQ + Ghost's Server 👻
    tree = bot.tree

    def p_of(interaction: discord.Interaction) -> Player:
        return bot.player_for(interaction.guild_id)

    async def guarded(interaction: discord.Interaction, fn):
        """Every command ALWAYS answers, even on errors/timeouts."""
        try:
            await asyncio.wait_for(fn(), 45)
        except Exception as e:
            log.exception("command %s failed", getattr(interaction.command, "name", "?"))
            msg = "⏱️ That took too long — please try again." if isinstance(e, asyncio.TimeoutError) else "⚠️ Something went wrong — please try again."
            await reply(interaction, msg, ephemeral=not interaction.response.is_done(), delete_after=30)

    async def precheck(interaction: discord.Interaction) -> bool:
        """Right channel + must be in 🎵 Music (owner exempt). Replies ephemerally when not OK."""
        uid = interaction.user.id
        owner = uid == OWNER_ID
        allowed_ch = (HQ_MUSIC_CONTROL_ID if interaction.guild_id == ADMIN_GUILD_ID
                      else GS_TEXT_ID if interaction.guild_id == GS_GUILD_ID else TEXT_ID)
        if not owner and interaction.channel_id != allowed_ch:
            await reply(interaction, f"Please use music commands in <#{allowed_ch}>.", ephemeral=True)
            return False
        tg = bot.targets.get(interaction.guild_id)
        listeners = bot.humans(tg) if (tg is not None and (bot._split or tg.gid in EXTRA_GUILD_IDS)) else bot.humans()
        if not owner and uid not in listeners:
            await reply(interaction, "Join the 🎵 Music voice channel first — then you can use music commands.", ephemeral=True)
            return False
        return True

    @tree.command(name="play", description="Request a song (queued right after the current one)", guilds=G)
    @app_commands.describe(query="Song name or YouTube link")
    async def play_cmd(interaction: discord.Interaction, query: str):
        async def go():
            p = p_of(interaction)
            q = query.strip()
            if not await precheck(interaction):
                return
            if not q or len(q) > 200:
                return await reply(interaction, "Give me a song name or a YouTube link (max 200 characters).", ephemeral=True)
            ok, why = appropriateness_check(q)
            if not ok:
                return await reply(interaction, f"🚫 {why}", ephemeral=True)
            if bot.copyright_free_on(interaction.guild_id):
                quick = CF.refuse_query(q)
                if quick:
                    return await reply(interaction, f"🚫 {quick}", ephemeral=True)
            await interaction.response.defer(thinking=True)
            try:
                t = await asyncio.wait_for(asyncio.to_thread(lookup_blocking, q, interaction.user.display_name), RESOLVE_TIMEOUT)
            except asyncio.TimeoutError:
                return await reply(interaction, "⏱️ YouTube lookup timed out — try again or paste a link.", delete_after=30)
            except Exception as e:
                return await reply(interaction, f"❌ {str(e)[:150]}", delete_after=30)
            ok, why = appropriateness_check(q, t)
            if not ok:
                log.info("blocked /play %r -> %s (%s)", q, t.title, why)
                return await reply(interaction, f"🚫 {why}", delete_after=30)
            if bot.copyright_free_on(interaction.guild_id):
                ok, why = CF.allow_resolved(q, t)
                if not ok:
                    log.info("copyright-free blocked /play %r -> %s in guild %s", q, t.title, interaction.guild_id)
                    return await reply(interaction, f"🚫 {why}", delete_after=30)
            if len(p.user_q) >= MAX_USER_QUEUE:
                return await reply(interaction, "The request queue is full — try again after a few songs.", delete_after=30)
            if any(x.key == t.key for x in p.user_q) or (p.current and p.current.key == t.key):
                return await reply(interaction, f"**{t.title}** is already queued or playing.", delete_after=30)

            async def execute():
                pos = p.add_user(t)
                return f"🎶 Queued **{t.title}** ({_fmt_secs(t.duration)}) — request #{pos}, plays after the current song."
            await start_vote(interaction, title=f"Play: {t.title}", detail=f"Requested by **{interaction.user.display_name}**", execute=execute)
        await guarded(interaction, go)

    @tree.command(name="skip", description="Skip the current song (75% vote)", guilds=G)
    @app_commands.describe(force="Owner only: skip instantly")
    async def skip_cmd(interaction: discord.Interaction, force: bool = False):
        async def go():
            p = p_of(interaction)
            if not await precheck(interaction):
                return
            if p.current is None:
                return await reply(interaction, "Nothing is playing right now.", ephemeral=True)
            if force and interaction.user.id != OWNER_ID:
                return await reply(interaction, "Only the owner can force-skip.", ephemeral=True)
            await interaction.response.defer(thinking=True)
            cur = p.current.title

            async def execute():
                t = p.skip()
                return f"⏭️ Skipped **{t or cur}**."
            await start_vote(interaction, title=f"Skip: {cur}", detail=f"Requested by **{interaction.user.display_name}**", execute=execute, force=force)
        await guarded(interaction, go)

    def simple(name, desc, ready, action, label):
        @tree.command(name=name, description=desc, guilds=G)
        async def cmd(interaction: discord.Interaction):
            async def go():
                if not await precheck(interaction):
                    return
                p = p_of(interaction)
                bad = ready(p)
                if bad:
                    return await reply(interaction, bad, ephemeral=True)
                await interaction.response.defer(thinking=True)

                async def execute():
                    return action(p)
                await start_vote(interaction, title=label, detail=f"Requested by **{interaction.user.display_name}**", execute=execute)
            await guarded(interaction, go)
        return cmd

    simple("pause", "Pause playback (75% vote)", lambda p: None if (p.current and not p.paused) else "Nothing is playing.",
           lambda p: "⏸️ Paused." if p.pause() else "Nothing to pause.", "Pause the music")
    simple("resume", "Resume playback (75% vote)", lambda p: None if p.paused else "Music isn't paused.",
           lambda p: "▶️ Resumed." if p.resume() else "Nothing to resume.", "Resume the music")
    simple("stop", "Stop & clear the queue — the bot stays in the VC (75% vote)", lambda p: None,
           lambda p: (p.stop() or "⏹️ Stopped and cleared the queue. Use /play to start music again (24/7 auto-loop resumes)."),
           "Stop the music and clear the queue")

    @tree.command(name="queue", description="Show what's playing and what's up next", guilds=G)
    async def queue_cmd(interaction: discord.Interaction):
        p = p_of(interaction)
        lines = []
        if p.current:
            lines.append(f"**Now:** {p.current.label()}{' ⏸️' if p.paused else ''}")
        else:
            lines.append("**Now:** nothing" + ("" if p.auto_loop else " (auto-loop paused — use /play)"))
        if p.user_q:
            lines.append("\n**Up next — requests (first come, first played):**")
            lines += [f"`{i}.` {t.label()}" for i, t in enumerate(p.user_q, 1)]
        if p.auto_loop:
            nxt = list(p.loop_q) or p.starter_pool()
            lines.append("\n**Then — 24/7 auto-loop:**")
            lines += [f"• {t.title}" for t in nxt]
        if bot.copyright_free_on(interaction.guild_id):
            lines.append("\n🔒 Copyright-free shuffle is on in Ghost Squad 👻 — NCS / lofi / royalty-free. Requests are locked.")
        await reply(interaction, emb=embed("🎶 Queue", "\n".join(lines)[:3900]), delete_after=MUSIC_MSG_TTL)

    @tree.command(name="nowplaying", description="Show the current song", guilds=G)
    async def np_cmd(interaction: discord.Interaction):
        p = p_of(interaction)
        if not p.current:
            return await reply(interaction, "Nothing is playing right now.", delete_after=30)
        t, pos = p.current, p.position()
        width, frac = 20, (min(1.0, pos / t.duration) if t.duration else 0)
        bar = "▬" * int(frac * width) + "🔘" + "▬" * (width - int(frac * width))
        if interaction.guild_id == GS_GUILD_ID:
            where = "\n🔊 Playing in this server's 🎶 Music Lounge 1 (Ghost's Server 👻 — its own queue)"
        elif bot._split:
            where = f"\n🔊 Playing in this server's 🎵 Music VC ({'Ghost HQ' if interaction.guild_id == ADMIN_GUILD_ID else 'Ghost Squad 👻'})"
        else:
            where = "\n🔊 Playing in sync in both 🎵 Music VCs (Ghost Squad 👻 + Ghost HQ)"
        await reply(interaction, emb=embed("⏸️ Paused" if p.paused else "🎵 Now playing",
                                           f"**[{t.title}]({t.url})**\n{bar}\n`{_fmt_secs(pos)} / {_fmt_secs(t.duration)}`"
                                           + (f"\nRequested by {t.requester}" if t.kind == "user" else "\n🔁 24/7 auto-loop")
                                           + where),
                    delete_after=MUSIC_MSG_TTL)



# ───────────────────────── CLI entry ─────────────────────────
def cli_bake():
    """`music_bot.py --bake`: download + bake + verify the starter tracks (no Discord)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    failed = 0
    for t in starter_tracks():
        try:
            st = prepare_blocking(t)
            print(f"OK   {t.key} {t.title[:50]!r} {st}", flush=True)
        except Exception as e:
            failed += 1
            print(f"FAIL {t.key} {t.title[:50]!r}: {e}", flush=True)
    sys.exit(1 if failed else 0)


def main():
    if "--hold" in sys.argv:       # placeholder process so panel_watch.sh doesn't spawn a bot mid-swap
        time.sleep(float(sys.argv[sys.argv.index("--hold") + 1]))
        return
    if "--bake" in sys.argv:
        return cli_bake()
    token = os.environ.get("DISCORD_MUSIC_BOT_TOKEN")
    if not token:
        sys.exit("DISCORD_MUSIC_BOT_TOKEN is not set")
    global BOT
    BOT = MusicBot()
    BOT.run(token, log_handler=None)


if __name__ == "__main__":
    main()
