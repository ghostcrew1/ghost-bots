#!/usr/bin/env python3
"""Unit tests for copyright-free mode (no Discord token, no live /play)."""
import sys
sys.path.insert(0, "/data/discord")
sys.path.insert(0, "/data/discord/music-bot-railway")
import copyright_free as CF

failed = 0

def check(cond, msg):
    global failed
    if not cond:
        failed += 1
        print("FAIL", msg)
    else:
        print("OK  ", msg)

# HQ is never limited
check(CF.is_on_for(CF.HQ_GUILD) is False, "HQ is never in copyright-free mode")
# Main defaults on (we wrote the flag on)
check(CF.is_on_for(CF.MAIN_GUILD) is True, "Ghost Squad flag currently on")

# Query refusals
check(CF.refuse_query("https://open.spotify.com/track/abc") is not None, "Spotify link refused before lookup")
check(CF.refuse_query("On & On NCS") is None, "NCS search is allowed to look up")

# Resolved tracks
ok, _ = CF.allow_track("On & On NCS", title="Cartoon - On & On | NCS - Copyright Free Music", uploader="NoCopyrightSounds")
check(ok, "Official NCS uploader is allowed")
ok, why = CF.allow_track("Five Finger Death Punch Jekyll and Hyde", title="Five Finger Death Punch - Jekyll and Hyde", uploader="Five Finger Death Punch")
check(not ok and "copyright-free mode" in why.lower(), "Regular artist search is refused on Ghost Squad")
ok, _ = CF.allow_track("Complicated Avril Lavigne", title="Avril Lavigne - Complicated (Official Video)", uploader="Avril Lavigne")
check(not ok, "Chart hit is refused")
ok, why = CF.allow_track("Alan Walker Spectre", title="Alan Walker - Spectre [COPYRIGHTED NCS Release]", uploader="Deleted NCS")
check(not ok, "Copyrighted NCS release is refused")
ok, _ = CF.allow_track("lofi girl beats", title="lofi hip hop radio", uploader="Lofi Girl")
check(ok, "Lofi Girl is allowed")

# Flag message parse
on_msg = CF.format_flag_message(True)
off_msg = CF.format_flag_message(False)
check(CF.parse_flag_message(on_msg) is True, "parse on")
check(CF.parse_flag_message(off_msg) is False, "parse off")
check("DJ_GROK_COPYRIGHT_FREE_MODE" in on_msg, "marker present")
# toggling the in-memory/file flag
st = CF.set_main_mode(False)
check(CF.is_on_for(CF.MAIN_GUILD) is False, "set off")
check(CF.is_on_for(CF.HQ_GUILD) is False, "HQ still off after toggle")
CF.set_main_mode(True)
check(CF.is_on_for(CF.MAIN_GUILD) is True, "set back on")

if failed:
    sys.exit(f"{failed} test(s) failed")
print("all copyright-free tests passed")
