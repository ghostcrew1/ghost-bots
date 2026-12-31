#!/usr/bin/env python3
"""Keep Music channel overwrites correct. Idempotent; run by panel_watch.sh (throttled).

#🎵│music and 🎵 Music VC are hidden from unverified members: @everyone is
denied VIEW_CHANNEL and CONNECT on the music category, text channel, and VC.
👻 Ghost and staff/bot overwrites stay as they are now (verified members may
view the text channel and view+connect to the VC, listen-only).
#🎵│music sending is left alone while copyright-free mode or the manual lock
is on (only Owner and bots can post). When unlocked, verified members can
request songs again, but @everyone stays hidden.
Voice speak: only Owner and DJ grok. DJ grok may also set the VC status.
"""
import sys as _s; _s.path.insert(0, "/data/discord")
import json, dapi

MUSIC = "1577537888827216033"  # DJ grok
OWNER = "1516119617980989466"
GROK = "1572385649699328010"
GHOST = "1572406494962516070"
AV = "1572705372140212324"
VIEW, SEND, EMBED, READ, CONNECT, SPEAK, APPCMD, REACT, SET_VC_STATUS = 1 << 10, 1 << 11, 1 << 14, 1 << 16, 1 << 20, 1 << 21, 1 << 31, 1 << 6, 1 << 48
c = json.load(open("/data/discord/music_channels.json"))
G = dapi.G

# Text stays requestable for verified members unless copyright-free mode is on,
# or a manual lock is set. While either is set, do not touch #🎵│music
# overwrites at all (the lock covers every role, staff included; only Owner
# and bots can post). /copyright-free mode:off always unlocks and clears the
# manual lock, but must keep @everyone denied VIEW+CONNECT.
# Voice and category overwrites are never changed by copyright-free mode or
# the manual lock, except @everyone remains hidden from music.
try:
    import copyright_free as CF
    _skip_text = CF.is_on_for(CF.MAIN_GUILD) or CF.is_manual_lock()
except Exception as e:
    print(f"music_perms: lock-flag check failed ({type(e).__name__}: {e}); will not skip text")
    _skip_text = False
print(f"music_perms: skip_text={_skip_text}")

# @everyone must not view or connect. Do not re-grant view later.
everyone_hide = (G, 0, 0, VIEW | CONNECT)

text_ows = [
    (G, 0, 0, VIEW | CONNECT),
    (GHOST, 0, VIEW | SEND | READ | APPCMD | REACT, 0),
    (AV, 0, VIEW | SEND | READ | REACT, 0),
    (GROK, 1, VIEW | SEND | EMBED | READ, 0),
]
voice_ows = [
    (G, 0, 0, VIEW | CONNECT | SPEAK),
    (GHOST, 0, VIEW | CONNECT, SPEAK),
    (AV, 0, VIEW | CONNECT, SPEAK),
    (GROK, 1, VIEW | CONNECT, SPEAK),
    (OWNER, 1, VIEW | CONNECT | SPEAK, 0),
]
# Category: only enforce the @everyone hide. Other category role overwrites
# are left untouched.
category_ows = [
    (G, 0, 0, VIEW | CONNECT),
]

# Music grok member overwrites only apply while it's in the guild.
try:
    dapi.req("GET", f"/guilds/{G}/members/{MUSIC}")
    in_guild = True
except dapi.HTTPErr as e:
    if e.code != 404:
        raise
    in_guild = False
if in_guild:
    text_ows.append((MUSIC, 1, VIEW | SEND | EMBED | READ, 0))
    voice_ows.append((MUSIC, 1, VIEW | CONNECT | SPEAK | SET_VC_STATUS, 0))


want = {c["voice"]: voice_ows, c["category"]: category_ows}
if not _skip_text:
    want[c["text"]] = text_ows

def same(cur, typ, allow, deny):
    return cur and int(cur["type"]) == typ and int(cur["allow"]) == allow and int(cur["deny"]) == deny

for cid, rows in want.items():
    ch = dapi.req("GET", f"/channels/{cid}")
    ows = ch["permission_overwrites"]
    for rid, typ, allow, deny in rows:
        cur = next((o for o in ows if o["id"] == rid and int(o["type"]) == typ), None)
        if not same(cur, typ, allow, deny):
            dapi.req("PUT", f"/channels/{cid}/permissions/{rid}",
                     {"type": typ, "allow": str(allow), "deny": str(deny)},
                     reason="Music channel permissions")
            print(f"music_perms: set {rid} on {ch['name']} ({cid}) allow={allow} deny={deny}")

# Verify lockdown / maintenance hiding: music overwrites grant Ghost View, which must not
# undo the maintenance freeze or the lockdown. Put them back right after.
try:
    import verify_lock
    if verify_lock.maintenance_frozen() or verify_lock.gate_on():
        verify_lock.reapply_after_setup("music_perms")
except Exception as e:
    print("music_perms: verify lockdown reapply failed:", type(e).__name__, flush=True)
