# Discord changes waiting for the next two-week backup email
Rule (Mark, Dec 18, 2026): do not email after each change. Email once every two weeks with everything listed here, then move sent items to sent_changes.md.
Last biweekly email: none yet. Next due: Jan 1, 2027.

- Dec 15, 2026: Test server (1582283065160499283) added to the bots' allowed list. Backup zip was emailed on Dec 15.
- Dec 15, 2026: Bots auto-register member commands when added to an allowed server other than Ghost Squad / Ghost HQ.
- Dec 18, 2026: DJ grok restart fix. It now exits with code 1 when it shuts down to recover, so Railway restarts it. Backup zip: /workspace/bk_restart/djgrok_restart_2026-12-18.zip.txt (not emailed, per the new rule).
- Dec 18, 2026: Maintenance hiding fix. While maintenance is on, other setup code can no longer un-hide channels from verified members and the test account.
- Dec 18, 2026: Verify lockdown fix. Setup repairs and music_perms now re-apply the lockdown, so unverified members see only #verify after restarts and health checks.
- Dec 18, 2026: Test panel fix. Verified members with the 🧪 Test Account role get a personal override so they can see and type in #🧪test-control.
- Deployed together to Railway at 6:05 AM ET (build 20261218-060541-62f78f33). Backup zips: /workspace/bk_maintfix/maintfix_lockdown_2026-12-18.zip.txt and /workspace/bk_panelfix/panelfix_backup.zip.txt.

- Dec 19, 2026 2:57 PM ET: Kicked VC Guards 1–8 from Ghost Squad at Mark's request and turned their voice listening off.
- Dec 19, 2026: Starboard now counts any reaction (any emoji), not only ⭐. A message is posted to #⭐│starboard when 3+ different people have reacted. Deployed 2:55 PM ET (build 20261219-145515-ccd560a5). Backups: *.bakANYREACT.

- Dec 23, 2026 4:21 PM ET: Added 🎮 Fortnite role and 🎮│fortnite channel on Ghost Squad.

- Dec 23, 2026 4:22 PM ET: Made 🎮│fortnite private to the 🎮 Fortnite role, and moved that role above Vice owner so only Mark can assign it.

- Dec 23, 2026 4:29 PM ET: Added private Fortnite VC under ▬▬ Fortnite ▬▬.

- Dec 23, 2026 4:33 PM ET: Added separate Fortnite leveling for 🎮│fort-chat (1572395092566741042) in ▬▬ Fortnite ▬▬, with its own data (fortnite_levels.json), a pinned Fortnite Leaderboard in 🎮│fort-chat, and Fortnite level-up posts there. 🎮│fort-chat messages no longer count toward the main leaderboard. Deployed to Railway (build 20261223-163124-c6c75099). Mark had deleted the earlier fortnite channel (1585407008100847689); it was not recreated. No permissions, names, or voice channels were changed.
- Dec 23, 2026 ~4:45 PM ET: Fortnite leveling now counts human messages in 🍎-fort-chat (1585410465511510046) from 🎮 Fortnite role holders or the Owner (was watching 🎮│fortnite-leaderboard 1572395092566741042, which Mark had renamed). The Fortnite Leaderboard image and level-up announcements stay in 🎮│fortnite-leaderboard. Counting restarted from started_at so Mark's 3 earlier fort-chat messages count. 🍎-fort-chat and 🎮│fortnite-leaderboard are both excluded from the main leaderboard/levels.

- Dec 23, 2026 ~4:47 PM ET: 🎮 Fortnite role given View on every channel/category 👻 Ghost can see, plus the Fortnite channels (54 overwrites, View bit only). verify_lock.py updated so lockdown/health checks keep it (backup verify_lock.py.bakFORTVIEW; channel snapshot backups/fortview_channels_before_20261223.json). Deployed to Railway (build 20261223-164534-21786672).

- Dec 30, 2026 ~7:20 PM ET: Move to FadeHost requested but not done. The FadeHost app has not run since Dec 10 8:41 PM ET and can't be started from the box (needs the FadeHost panel). All bots stay on Railway; nothing on Railway was stopped. A sync slip briefly replaced 27 box state files with old FadeHost copies; they were restored right away.
