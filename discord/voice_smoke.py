"""Live smoke test: Grok Enforcer joins an EMPTY VC self-muted, receives + transcribes a clean TTS phrase that a
second bot (Apply grok) plays, then both leave. No records/DMs/logs. Usage: python3 voice_smoke.py <vc_id> <mp3>"""
import sys; sys.path.insert(0, '/data/discord')
import voice_mod as VM  # applies the DAVE patch + loads tokens
import asyncio, os, time, discord
from discord.ext import voice_recv
G = VM.G; VC = int(sys.argv[1]); MP3 = sys.argv[2]
heard, frames = [], {"n": 0, "users": set()}

class AnySink(VM.Sink):
    def write(self, user, data):
        if user is None or not data.pcm: return
        frames["n"] += 1; frames["users"].add(str(user.id))
        self.bot.stt.feed(str(user.id), data.pcm)

class Listener(discord.Client):
    def __init__(self):
        i = discord.Intents.none(); i.guilds = True; i.voice_states = True
        super().__init__(intents=i)
        self.stt = VM.STT(lambda u, t: heard.append(t)); self.stt.start()
    async def on_ready(self):
        ch = self.get_guild(G).get_channel(VC)
        humans = [m for m in ch.members if not m.bot]
        if humans: print("VC not empty, abort"); await self.close(); return
        v = await ch.connect(cls=voice_recv.VoiceRecvClient, self_mute=True, self_deaf=False, timeout=20)
        v.listen(AnySink(self))
        st = v._connection
        print("listener joined", ch.name, "self_mute", ch.guild.me.voice.self_mute if ch.guild.me.voice else "?",
              "dave_version", getattr(st, "dave_protocol_version", None))
        ready.set()
        await done.wait()
        await asyncio.sleep(3)
        print("dave ready", bool(st.dave_session and st.dave_session.ready))
        await v.disconnect(force=True); print("listener left"); await self.close()

class Speaker(discord.Client):
    def __init__(self):
        i = discord.Intents.none(); i.guilds = True; i.voice_states = True
        super().__init__(intents=i)
    async def on_ready(self):
        await ready.wait(); await asyncio.sleep(2)
        ch = self.get_guild(G).get_channel(VC)
        v = await ch.connect(timeout=20); await asyncio.sleep(2)
        fin = asyncio.Event(); v.play(discord.FFmpegPCMAudio(MP3), after=lambda e: self.loop.call_soon_threadsafe(fin.set))
        await fin.wait(); await asyncio.sleep(1.5)
        await v.disconnect(force=True); print("speaker left"); done.set(); await self.close()

async def main():
    global ready, done
    ready, done = asyncio.Event(), asyncio.Event()
    L, S = Listener(), Speaker()
    await asyncio.wait_for(asyncio.gather(L.start(os.environ["DISCORD_MOD_BOT_TOKEN"]), S.start(os.environ[sys.argv[3] if len(sys.argv) > 3 else "DISCORD_APPLY_BOT_TOKEN"])), 90)

t = time.time()
try: asyncio.run(main())
except Exception as e: print("error", type(e).__name__, e)
print("frames", frames["n"], "speakers", len(frames["users"]), "heard:", heard, "secs", round(time.time() - t, 1))
