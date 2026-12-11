"""FadeHost launcher for DJ grok (music_bot.py): loads libopus (system first, else the vendored manylinux libopus.so.0
next to this file), puts a bundled node (nodejs-wheel-binaries) on PATH for yt-dlp, then runs music_bot.py."""
import ctypes.util, glob, os, runpy, shutil, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if not shutil.which("node"):
    try:
        import nodejs_wheel
        for c in glob.glob(os.path.join(os.path.dirname(nodejs_wheel.__file__), "**", "bin", "node"), recursive=True):
            os.environ["PATH"] = os.path.dirname(c) + ":" + os.environ.get("PATH", ""); break
    except Exception as e:
        print("[dj] no bundled node:", type(e).__name__, flush=True)
import discord, discord.opus
for cand in (ctypes.util.find_library("opus"), "libopus.so.0", os.path.join(HERE, "libopus.so.0")):
    if discord.opus.is_loaded() or not cand:
        continue
    try: discord.opus.load_opus(cand)
    except Exception as e: print("[dj] opus load failed:", cand, type(e).__name__, flush=True)
print("[dj] opus loaded:", discord.opus.is_loaded(), "| node:", shutil.which("node") or "none", "| ffmpeg:", shutil.which("ffmpeg") or "none",
      "| ffprobe:", shutil.which("ffprobe") or "none", flush=True)
sys.argv = [os.path.join(HERE, "music_bot.py")] + sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
