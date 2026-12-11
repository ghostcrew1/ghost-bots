"""DAVE (Discord E2EE voice) fixes for discord.py 2.7.1 + davey 0.2.0. Import before connecting to voice.

davey 0.2 requires DaveSession.prepare_transition() after process_commit/process_welcome and
execute_transition() on DAVE_EXECUTE_TRANSITION (op 22), or immediately for transition id 0.
discord.py 2.7.1 never calls them, so the MLS group goes 'active' but session.ready stays False:
no encrypt on send and no decrypt on receive. This module adds those calls (idempotent patch).
"""
import logging, struct
from discord import voice_state as _vs
from discord.gateway import DiscordVoiceWebSocket as _W

log = logging.getLogger("dave_fix")
_PATCHED = getattr(_W, "_dave_fix_patched", False)


async def _received_binary_message(self, msg):
    op = msg[2] if len(msg) > 2 else None
    state = self._connection
    sess = state.dave_session
    if sess is None or op not in (_W.MLS_ANNOUNCE_COMMIT_TRANSITION, _W.MLS_WELCOME):
        return await _orig_bin(self, msg)
    self.seq_ack = struct.unpack_from(">H", msg, 0)[0]
    tid = struct.unpack_from(">H", msg, 3)[0]
    try:
        if op == _W.MLS_ANNOUNCE_COMMIT_TRANSITION:
            sess.process_commit(msg[5:])
        else:
            sess.process_welcome(msg[5:])
        ver = state.dave_protocol_version
        sess.prepare_transition(tid, ver)
        if tid == 0:
            sess.execute_transition(0)
        else:
            state.dave_pending_transitions[tid] = ver
            await self.send_transition_ready(tid)
        log.info("DAVE %s processed, transition %s (ready=%s)", "commit" if op == 29 else "welcome", tid, sess.ready)
    except Exception as e:
        log.warning("DAVE %s failed (%s); recovering", op, type(e).__name__)
        await state._recover_from_invalid_commit(tid)


async def _execute_transition(self, transition_id):
    await _orig_exec(self, transition_id)
    sess = self.dave_session
    if sess is not None:
        try:
            sess.execute_transition(transition_id)
        except Exception as e:
            log.info("execute_transition(%s) %s", transition_id, type(e).__name__)
        log.info("DAVE transition %s executed (ready=%s)", transition_id, sess.ready)


async def _received_message(self, msg):
    # op 21 (prepare transition, e.g. downgrade/upgrade): tell davey too.
    try:
        if msg.get("op") == _W.DAVE_PREPARE_TRANSITION and self._connection.dave_session is not None:
            d = msg.get("d") or {}
            if d.get("transition_id"):
                self._connection.dave_session.prepare_transition(int(d["transition_id"]), int(d.get("protocol_version") or 0))
    except Exception as e:
        log.info("prepare_transition(op21) %s", type(e).__name__)
    return await _orig_msg(self, msg)


if not _PATCHED:
    _orig_bin = _W.received_binary_message
    _orig_msg = _W.received_message
    _orig_exec = _vs.VoiceConnectionState._execute_transition
    _W.received_binary_message = _received_binary_message
    _W.received_message = _received_message
    _vs.VoiceConnectionState._execute_transition = _execute_transition
    _W._dave_fix_patched = True
