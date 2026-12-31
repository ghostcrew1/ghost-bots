"""Slash commands + buttons for the Grok bot (gateway.py calls handle() for every INTERACTION_CREATE).
/rank and /coinflip — anyone. Every other slash command — Owner only."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, subprocess, sys, threading, time
import dapi, extras, levels, vc_maker, verify
from dapi import APP, G, OWNER, req

D = "/data/discord"


def _owner_ok(uid, inter=None):
    """Owner, a fixed-password #🧪test-control unlock, or test.ghost.community in Ghost HQ only."""
    try:
        import ghost_hq
        return ghost_hq.owner_ok(uid, inter)
    except Exception:
        return str(uid) == OWNER

LB_STATE = f"{D}/msg_leaderboard.json"
ADMIN = "0"  # default_member_permissions: hidden from everyone except the Server Owner
PUBLIC_SLASH_COMMANDS = {"avatar", "banner", "coinflip", "level", "rank", "roll", "server", "tictactoe", "trivia", "userinfo"}  # open to all members (games.py + extras.py + /level)

COMMANDS = [  # ABC order
    {"name": "askgrok", "type": 1, "description": "Ask Discord Grok to do or fix something (Owner only)",
     "default_member_permissions": ADMIN, "dm_permission": False,
     "options": [{"type": 3, "name": "request", "description": "What you want Discord Grok to do or fix", "required": False}]},
    {"name": "leaderboard-remove", "type": 1, "description": "Owner only: remove one person's message count from the leaderboard",
     "default_member_permissions": ADMIN, "dm_permission": False,
     "options": [{"type": 6, "name": "user", "description": "Who to remove", "required": True}]},
    {"name": "level", "type": 1, "description": "See your level, message count and leaderboard place (same as /rank)",
     "dm_permission": False,
     "options": [{"type": 6, "name": "user", "description": "Check someone else (optional)", "required": False}]},
    {"name": "lock", "type": 1, "description": "Owner only: lock a person out of the test panel (same as ❌)",
     "default_member_permissions": ADMIN, "dm_permission": False,
     "options": [{"type": 6, "name": "user", "description": "Who to lock", "required": True}]},
    {"name": "rank", "type": 1, "description": "See your level, message count and leaderboard place",
     "options": [{"type": 6, "name": "user", "description": "Check someone else (optional)", "required": False}]},
    {"name": "reset-leaderboard", "type": 1, "description": "Owner only: reset every message count to zero (asks to confirm)",
     "default_member_permissions": ADMIN, "dm_permission": False},
    {"name": "unlock", "type": 1, "description": "Owner only: unlock a person (password pop-up if you're not the Owner)",
     "default_member_permissions": ADMIN, "dm_permission": False,
     "options": [
         {"type": 6, "name": "user", "description": "Who to unlock", "required": True},
     ]},
    {"name": "update-leaderboard", "type": 1, "description": "Owner only: redraw the public and role leaderboards now",
     "default_member_permissions": ADMIN, "dm_permission": False},
]


import panel_cmds
import pwguard
COMMANDS = pwguard.apply(COMMANDS, skip=pwguard.EXEMPT_GROK) + panel_cmds.COMMANDS  # Server Control Panel actions as Owner-only slash commands
import games
COMMANDS = COMMANDS + games.COMMANDS  # /tictactoe + /trivia: every member, no password (added AFTER pwguard.apply on purpose)


# Registered ONLY in Ghost HQ (never in Ghost Squad). Toggles DJ grok copyright-free mode
# for Ghost Squad 👻; Ghost HQ music is never affected. The Owner needs no password.
import record_cmd
import remove_record_cmd
import casefile_cmd
import hq_access
import partners
import partner_blacklist
import edit_message_cmd
import early_leave
HQ_ONLY_COMMANDS = [
    early_leave.CMD,  # 🚪 /leave-message (Ghost HQ only)
    edit_message_cmd.CMD,
    record_cmd.CMD,
    casefile_cmd.CMD,
    partners.CMD,
    partner_blacklist.CMD,
    remove_record_cmd.CMD,
    *hq_access.COMMANDS,
    {"name": "copyright-free", "type": 1,
     "description": "Owner only: copyright-free shuffle on/off for Ghost Squad 👻 (never Ghost HQ)",
     "dm_permission": False,
     "options": [
         {"type": 3, "name": "mode", "description": "on, off, or status (leave unset to only show status)", "required": False,
          "choices": [
              {"name": "on", "value": "on"},
              {"name": "off", "value": "off"},
              {"name": "status", "value": "status"},
          ]},
     ]},
]



def register():
    """Upsert each guild command by name (POST never wipes commands made elsewhere).
    Owner remote-control commands are mirrored into Ghost HQ (dapi.ADMIN_GUILD)."""
    import hq_pick
    out = []
    for c in COMMANDS:  # HQ-ONLY: Ghost Squad gets member commands only; every admin command goes to Ghost HQ
        if c["name"] in hq_pick.MEMBER_COMMANDS:
            r = req("POST", f"/applications/{APP}/guilds/{G}/commands", c, max_wait=10)
            out.append((r["name"], r["id"]))
            if c["name"] in hq_pick.MEMBER_ALSO_IN_HQ:  # keep a copy in Ghost HQ
                r = req("POST", f"/applications/{APP}/guilds/{dapi.ADMIN_GUILD}/commands", hq_pick.hq_schema(c), max_wait=10)
                out.append((r["name"], r["id"]))
        else:
            r = req("POST", f"/applications/{APP}/guilds/{dapi.ADMIN_GUILD}/commands", hq_pick.hq_schema(c), max_wait=10)
            out.append((r["name"], r["id"]))
    for c in HQ_ONLY_COMMANDS:
        r = req("POST", f"/applications/{APP}/guilds/{dapi.ADMIN_GUILD}/commands", {**c, "default_member_permissions": None}, max_wait=10)
        out.append((r["name"], r["id"]))
    # Dec 10, 2026: Mark's exception — /edit-message is ALSO registered in Ghost Squad 👻, hidden from regular members
    # (default_member_permissions "0" = Administrator only); the runtime check (Mark / 👑 Owner only) still applies.
    try:
        r = req("POST", f"/applications/{APP}/guilds/{G}/commands", {**edit_message_cmd.CMD, "default_member_permissions": "0"}, max_wait=10)
        out.append((r["name"] + " (Ghost Squad)", r["id"]))
    except Exception as e:
        print("edit-message Squad registration failed", type(e).__name__, flush=True)
    try:
        import ghost_hq, hq_pick
        names = [c["name"] for c in COMMANDS if c["name"] not in hq_pick.MEMBER_COMMANDS or c["name"] in hq_pick.MEMBER_ALSO_IN_HQ]
        names += [c["name"] for c in HQ_ONLY_COMMANDS]
        ghost_hq.save_hq_commands(APP, names)
    except Exception as e:
        print("hq_commands save failed", type(e).__name__, flush=True)
    return out


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}; d.update(kw); return d


def rank_embed(uid, member=None):
    st = json.load(open(LB_STATE)); counts = {k: int(v) for k, v in (st.get("counts") or {}).items()}
    try:
        mem = req("GET", f"/guilds/{G}/members?limit=1000")
        people = {m["user"]["id"]: m for m in mem if not m["user"].get("bot")}
    except Exception:
        people = {}
    ranked = sorted(((u, c) for u, c in counts.items() if c > 0 and (not people or u in people)),
                    key=lambda r: (-r[1], int(r[0])))
    place = next((i for i, (u, _) in enumerate(ranked, 1) if u == uid), None)
    c = counts.get(uid, 0); lv = levels.level_for(c); nxt = levels.need(lv + 1)
    m = member if (member and (member.get("nick") or (member.get("user") or {}).get("username"))) else None
    m = m or people.get(uid) or {"user": {"id": uid}}
    u = m.get("user") or {}
    e = {"title": f"📊 {dapi.display(m)}'s rank", "color": levels.COLOR,
         "fields": [{"name": "Level", "value": str(lv), "inline": True},
                    {"name": "Messages", "value": str(c), "inline": True},
                    {"name": "Leaderboard", "value": f"#{place} of {len(ranked)}" if place else "Not ranked yet", "inline": True},
                    {"name": "Next level", "value": f"{c}/{nxt} messages ({nxt - c} to go)", "inline": False}],
         "footer": {"text": "Grok • Ghost Squad 👻"}}
    if u.get("avatar"): e["thumbnail"] = {"url": f"https://cdn.discordapp.com/avatars/{u['id']}/{u['avatar']}.png?size=128"}
    return e


def _bg(inter, args, done_prefix):
    """Run lb_admin / leaderboard redraw after a deferred reply, then edit the reply with the result."""
    def go():
        try:
            r = subprocess.run(args, cwd=D, capture_output=True, text=True, timeout=180)
            out = (r.stdout or "").strip().splitlines()
            txt = f"{done_prefix}\n`{out[0] if out else 'done'}`" if r.returncode == 0 else f"⚠️ Something went wrong (exit {r.returncode})."
        except Exception as e:
            txt = f"⚠️ Something went wrong: {type(e).__name__}"
        try: dapi.edit_original(inter, {"content": txt, "components": []})
        except Exception as e: print("interaction edit failed", type(e).__name__, flush=True)
    threading.Thread(target=go, daemon=True).start()


def handle(inter, reply=dapi.respond):
    if pwguard.resume(inter, reply, handle):
        return
    t = inter.get("type")
    uid, member = dapi.clicker(inter)
    data = inter.get("data") or {}
    cid = data.get("custom_id", "")
    # Code Red confirm/cancel works in the Owner's DM (no guild_id).
    if t == 3 and cid in ("codered_confirm", "codered_cancel"):
        import code_red
        return code_red.handle_confirm_click(inter, reply, uid)
    # 🤝 Partnership Accept / Deny live ONLY in the Owner's Grok DM (no guild): only the Owner can press them.
    if t == 3 and not inter.get("guild_id") and cid.startswith(("partner:approve:", "partner:deny:")):
        import partners as _ptn_dm
        return _ptn_dm.handle_component(inter, reply, uid)
    # ✅ Server verification button (🔐 Get Verification Code in #✅│verify): fresh picture code, no thread.
    if t == 3 and cid in ("svcode:get", "svage:15plus", "svage:13plus"):
        import server_verify as _sv
        return _sv.handle_button(inter, reply, uid)
    # 🚫 I'm under 13 (13+ age check in #✅│verify): polite notice + kick, never the Owner/staff/bots.
    if t == 3 and cid in ("svage:under15", "svage:under13"):
        import server_verify as _sv
        return _sv.handle_under15(inter, reply, uid)
    # 🎂 Birthday step after the 13+ tap (bday:* buttons / modal) and the /birthday set member command (Ghost Squad).
    if (t in (3, 5) and cid.startswith("bday:")) or (t == 2 and data.get("name") == "birthday"):
        import birthdays as _bd
        return _bd.handle(inter, reply, uid)
    # 📝 Applications belong to the Apply grok bot (apply_gateway.py). Grok only serves them when the interaction
    # was addressed to Grok itself (config-only fallback: applications.json host / token).
    import applications as _apl
    if _apl.is_ours(inter):
        if str(inter.get("application_id")) == str(dapi.APP): return _apl.handle(inter, reply)
        return
    # 🌐 Other ALLOWED servers (e.g. Test server): only guild-agnostic member commands + game buttons work there.
    _extra_ok = False
    try:
        import guild_guard as _gg
        _eg = str(inter.get("guild_id") or "")
        if _eg and _eg not in (dapi.G, dapi.ADMIN_GUILD) and _eg in (_gg.allowed_guilds() or ()):
            _okc = _gg.EXTRA_GUILD_COMMANDS.get(str(APP), frozenset())
            if (t in (2, 4) and data.get("name") in _okc) or (t == 3 and cid.startswith(("ttt:", "trivia:"))):
                _extra_ok = True
                (data.get("resolved") or {}).pop("members", None)  # avatar URLs must not use Squad member data
            else:
                if t in (2, 3, 5): reply(inter, eph("That command only works in Ghost Squad 👻."))
                return
    except Exception:
        pass
    # Ghost HQ (private Admin server): remote-control commands run against The Ghost Community.
    import ghost_hq
    if not _extra_ok and not ghost_hq.to_community(inter, APP):
        if t in (2, 3, 5): reply(inter, eph("That command isn't available in Ghost HQ. Use it in Ghost Squad 👻." if ghost_hq.is_admin_guild(inter.get("guild_id")) else "This only works in Ghost Squad 👻 or Ghost HQ."))
        return
    # 🤝 Partnerships: answer partner:open with a modal immediately (a modal can never follow a defer).
    # Routed here, before games/tickets/other handlers, so a slow import or handler cannot burn the 3s window.
    if t in (3, 5) and cid.startswith("partner:"):
        print(time.strftime("%H:%M:%S"), "partner interaction", t, cid, flush=True)
        import partners as _ptn
        return _ptn.handle_component(inter, reply, uid)
    if t == 5 and cid.startswith("editmsg:"):  # ✏️ /edit-message pop-up submit (Owner gate re-checked inside)
        import edit_message_cmd as _em
        return _em.handle_submit(inter, reply, uid)
    if t == 2:  # HQ-ONLY: admin commands refuse outside Ghost HQ; HQ pickers become Ghost Squad ID lookups
        import hq_pick
        _refusal = hq_pick.squad_refusal(inter)
        if _refusal: return reply(inter, eph(_refusal))
        _bad = hq_pick.normalize(inter)
        if _bad: return reply(inter, eph("⚠️ " + _bad))
    if t == 4:
        import hq_pick
        if hq_pick.is_pick_focus(inter):  # Ghost Squad member / channel / role search for HQ commands
            if (inter.get("data") or {}).get("name") not in ("removerecord",):
                hq_pick.autocomplete(inter, allowed=_owner_ok(uid, inter)); return
        # /record and /removerecord: live name search over Ghost Squad members
        # (HQ user pickers can't see them). /removerecord also suggests people in member_records.json.
        cname = (inter.get("data") or {}).get("name")
        if cname == "casefile" and ghost_hq.from_hq(inter):   # 📁 live search over existing case-file threads
            import casefile_cmd
            import pwguard as _pwg
            if _pwg.is_owner_user(uid, inter) or _owner_ok(uid, inter): casefile_cmd.autocomplete(inter)   # names only for Mark/👑 Owner (admins type the name after the password pop-up)
            else: dapi.respond(inter, {"choices": []}, 8)
            return
        if cname == "partner-blacklist" and ghost_hq.from_hq(inter):   # 🚫 same Ghost Squad member search (incl. people who left)
            import partner_blacklist
            partner_blacklist.autocomplete(inter)
            return
        if cname in ("record", "removerecord") and ghost_hq.from_hq(inter):
            if _owner_ok(uid, inter):
                if cname == "removerecord":
                    import remove_record_cmd
                    remove_record_cmd.autocomplete(inter)
                else:
                    hq_pick.autocomplete(inter)  # live Squad members + people who left (member_records.json)
            else:
                dapi.respond(inter, {"choices": []}, 8)
            return
        return extras.autocomplete(inter, reply)  # FAQ / giveaway / poll pickers
    # ✏️ /edit-message in Ghost Squad 👻 (Mark's Dec 10 exception): Mark and 👑 Owner only, NEVER a password pop-up there.
    # Runs before pwguard.guard so a non-owner in Squad gets a plain "not allowed" instead of the password modal.
    if t == 2 and data.get("name") == "edit-message" and not ghost_hq.from_hq(inter):
        import edit_message_cmd as _em
        return _em.handle_squad_command(inter, reply, uid)
    if t == 3 and games.handle_component(inter, reply, uid): return
    if t in (3, 5) and (data.get("custom_id") or "").startswith(("rec:", "recs:")):
        import record_cmd  # 📒 /record buttons: staff note + watchlist (Owner + password)
        if record_cmd.handle_component(inter, reply, uid): return
    if t in (3, 5):
        import public_record  # 📋 Public record lookup: counts-only, no password, every member
        if public_record.handle_component(inter, reply, uid): return
        import tickets  # 🎫 Report a Problem: modal button, report submit, staff reply / resolve (Ghost HQ)
        if tickets.handle_component(inter, reply, uid): return
        import assistant  # 🤖 private AI assistant: Start / Clear chat / Close buttons (no password, every member)
        if assistant.handle_component(inter, reply, uid): return
        import owner_reports  # 🔒 confidential member/staff reports -> Owner-only #🔒owner-reports (Ghost HQ)
        if owner_reports.handle_component(inter, reply, uid): return
        if verify.handle_component(inter, reply): return
        if vc_maker.handle_component(inter, reply): return
        if extras.handle_component(inter, reply, uid): return  # giveaway 🎉 and poll buttons
        if cid in ("codered_panel_red", "codered_panel_off"):
            import code_red
            return code_red.handle_panel_click(inter, reply, uid)
        if cid in ("lbreset_yes", "lbreset_no"):
            if not _owner_ok(uid, inter): return reply(inter, eph("Only the server Owner can do that."))
            if cid == "lbreset_no": return reply(inter, {"content": "Cancelled. Nothing was changed.", "components": []}, typ=7)
            reply(inter, {"content": "⏳ Resetting the leaderboard…", "components": []}, typ=7)
            _bg(inter, ["python3", f"{D}/lb_admin.py", "reset"], "✅ Leaderboard reset. A backup of the old counts was saved.")
        return
    if t != 2: return
    name = data.get("name")
    opts = {o["name"]: o.get("value") for o in data.get("options") or []}
    if name in games.NAMES: return games.handle_command(inter, reply, uid, member, name, opts)  # open to ALL members, no password
    import askgrok
    # Owner control commands work in ANY channel (Owner-only + password + lockout + ephemeral replies).
    if not pwguard.guard(inter, reply, name): return  # Owner skips; everyone else gets a password pop-up
    if name == "copyright-free":
        return _copyright_free_cmd(inter, reply, uid, opts)
    if name == "record":  # 📒 permanent member record (Owner + password, pwguard already ran)
        import record_cmd
        return record_cmd.handle_command(inter, reply, uid)
    if name == "casefile":  # 📁 find a person's case-file thread by name (Owner/admins; password pop-up unless Mark/👑 Owner)
        import casefile_cmd
        return casefile_cmd.handle_command(inter, reply, uid)
    if name == "leave-message":  # 🚪 ready-to-copy early-leave feedback DM (HQ only; password pop-up unless Mark/👑 Owner)
        import early_leave
        return early_leave.handle_command(inter, reply, uid)
    if name == "edit-message":  # ✏️ edit a message my bots sent (HQ only; Owner; password pop-up unless Mark/👑 Owner)
        import edit_message_cmd
        return edit_message_cmd.handle_command(inter, reply, uid)
    if name == "partner-blacklist":  # 🚫 partner blacklist (HQ only; Owner/admins; password pop-up unless Mark/👑 Owner)
        import partner_blacklist
        return partner_blacklist.handle_command(inter, reply, uid)
    if name == "partner-ad":  # 🤝 post a partner ad in Squad #📢│partner-ads (Owner/admins; password pop-up unless Mark/👑 Owner)
        import partners
        return partners.handle_command(inter, reply, uid)
    if name == "removerecord":  # take bans/kicks/timeouts/warnings off a record
        import remove_record_cmd
        return remove_record_cmd.handle_command(inter, reply, uid)
    if name in ("hq-approve", "hq-unapprove"):
        import hq_access
        return hq_access.handle_command(inter, reply, uid)
    if name == "askgrok":
        return askgrok.handle(inter, reply, uid)
    if name in panel_cmds.NAMES:  # Owner-only (strict id check, no fixed-unlock bypass)
        return panel_cmds.handle(inter, reply, uid, name)
    if name not in PUBLIC_SLASH_COMMANDS and not _owner_ok(uid, inter):
        return reply(inter, eph("Only the server Owner can use this command."))
    if name == "level": name = "rank"  # /level is another name for /rank
    if name == "rank":
        target = str(opts.get("user") or uid)
        tm = ((data.get("resolved") or {}).get("members") or {}).get(target)
        if tm is not None: tm = dict(tm, user=((data.get("resolved") or {}).get("users") or {}).get(target, {"id": target}))
        elif target == uid: tm = member
        return reply(inter, {"embeds": [rank_embed(target, tm)], "allowed_mentions": {"parse": []}})
    if name in ("update-leaderboard", "reset-leaderboard", "leaderboard-remove", "lock", "unlock") and not _owner_ok(uid, inter):
        return reply(inter, eph("Only the server Owner can use this command."))
    if name == "update-leaderboard":
        reply(inter, {"flags": 64}, typ=5)
        return _bg(inter, ["flock", "/data/tmp/lock-msg_leaderboard.py", "timeout", "100", "python3", f"{D}/msg_leaderboard.py", "--force"],
                   "✅ Public and role leaderboards are up to date.")
    if name == "reset-leaderboard":
        return reply(inter, eph("⚠️ This sets **everyone's** message count and level back to **zero**. A backup is kept. Are you sure?",
            components=[{"type": 1, "components": [
                {"type": 2, "custom_id": "lbreset_no", "label": "Cancel", "style": 2},
                {"type": 2, "custom_id": "lbreset_yes", "label": "Yes, reset it", "style": 4}]}]))
    if name == "leaderboard-remove":
        target = str(opts.get("user"))
        reply(inter, {"flags": 64}, typ=5)
        return _bg(inter, ["python3", f"{D}/lb_admin.py", "remove", target],
                   f"✅ Removed <@{target}> from the leaderboard. A backup was saved.")
    if name in ("lock", "unlock"):
        if not _owner_ok(uid, inter):
            return reply(inter, eph("Only the server Owner can use this command."))
        import test_password as P
        target = str(opts.get("user") or "")
        if name == "unlock":
            # Password already verified by pwguard (or skipped for the Owner). Never log it.
            msg = P.slash_unlock(target, verified=True)
            return reply(inter, eph(msg))
        return reply(inter, eph(P.slash_lock(target)))
    if extras.handle_command(inter, reply, uid, member, name): return  # everything that replaced the Assistance bot
    reply(inter, eph("Unknown command."))


def handle_safe(inter):
    """Every interaction runs under interact_guard: auto-ACK (defer) if a handler takes >1.8 s, clean error on failure."""
    import interact_guard
    interact_guard.run(inter, lambda i, rs: handle(i, rs))


if __name__ == "__main__":
    if "--register" in sys.argv: print(register())
    if "--panel" in sys.argv: print("panel", vc_maker.ensure_panel())

def _copyright_free_cmd(inter, reply, uid, opts):
    """Owner-only: toggle DJ grok copyright-free mode for Ghost Squad 👻. Ghost HQ is never limited."""
    if not _owner_ok(uid, inter):
        return reply(inter, eph("Only the server Owner can use this command."))
    import time as _time
    import copyright_free as CF
    mode = (opts.get("mode") or "status").strip().lower()
    # Defer immediately (ephemeral). lock / unlock / flag publish can exceed Discord's
    # 3-second ACK window; interact_guard will turn this later typ=4 reply into an edit.
    print(_time.strftime("%H:%M:%S"), "copyright-free", mode, flush=True)
    reply(inter, {"flags": 64}, typ=5)
    if mode not in ("on", "off", "status"):
        return reply(inter, eph("Mode must be `on`, `off`, or `status`."))
    extra = ""
    if mode == "on":
        try:
            CF.lock_music_text()
        except Exception as e:
            print("copyright-free lock failed", type(e).__name__, flush=True)
            return reply(inter, eph("Couldn't lock #🎵│music, so copyright-free mode was not turned on."))
        try:
            CF.publish_flag(True)
        except Exception:
            CF.set_main_mode(True)
        extra = (
            " DJ grok will start a shuffled copyright-free mix in 🎵 Music within a few seconds. "
            "#🎵│music is now locked for requests (hidden from unverified members). No redeploy needed."
        )
    elif mode == "off":
        try:
            CF.publish_flag(False)
        except Exception:
            CF.set_main_mode(False)
        try:
            CF.unlock_music_text()
        except Exception as e:
            print("copyright-free unlock failed", type(e).__name__, flush=True)
            extra = " The flag is off, but I couldn't restore #🎵│music permissions automatically."
        else:
            extra = (
                " DJ grok will return Ghost Squad to normal requests within a few seconds, "
                "and #🎵│music can take requests again. No redeploy needed."
            )
    on = CF.is_on_for(CF.MAIN_GUILD)
    return reply(inter, eph(CF.status_text(on) + extra + " Ghost HQ music is not affected."))
