#!/usr/bin/env python3
"""Update the pinned 🎛️ Server Control command list in Ghost HQ.

Run:  python3 /data/discord/update_command_list.py

Edits the live pinned message in place (does not repost). Edit GROUPS below,
then re-run. Flags:
  --check     compare the list to live registered slash commands (no edit)
  --preview   also write /workspace/command_list_preview.png
  --dry-run   print the embed, do not PATCH Discord
"""
from __future__ import annotations

import argparse, json, os, re, sys, urllib.request

sys.path.insert(0, "/data/discord")

import ghost_hq

# ───────── canonical list (edit this, then re-run) ─────────
# Commands in each group are listed alphabetically. Family shorthands
# (`/add-<role>`, `/join-roles-*`) stay on purpose so the post stays short.
# Call Mark "the Owner".


def _applications_value():
    controls = ghost_hq.ch("applications") or "1578617152230137966"
    review = ghost_hq.ch("applications_review") or "1578617153597341789"
    return (
        "`/applications` (the Owner, opens the controls) `/apply` (members). "
        f"Controls live in <#{controls}>: forms, questions, review channel, role on accept, "
        "panel channel, cooldown, open/close. Submissions go to "
        f"<#{review}> with Accept / Deny. Auto review accepts clean records and denies "
        "kicks, bans and timeouts; anything unclear goes to staff."
    )


GROUPS = [
    (
        "Server",
        "`/code-blue` `/code-green` `/code-red` `/code-red-off` `/maintenance-off` "
        "`/maintenance-on` `/test-access-off` `/test-access-on` `/vc-freeze` `/vc-unfreeze`\n"
        "Setup: `/boost-*` `/count` `/counting-*` `/faq` `/faq-add` `/faq-list` "
        "`/faq-remove` `/farewell-*` `/giveaway` `/poll` `/post-embed` `/say` `/sticky-*`",
    ),
    (
        "Members & invites",
        "`/add` `/add-<role>` `/generate-recruiter` (in admin-chat) `/hq-approve` `/hq-unapprove` "
        "`/invite-<role>` `/join-roles-*` `/leaderboard-remove` `/leave-message` (ready-to-copy feedback DM for someone who left Ghost Squad early; optional name) `/reset-leaderboard` `/update-leaderboard` `/xp` "
        "(pre-approve a person by ID or mention before they join Ghost HQ; unapproved humans are kicked on join. "
        "Approval does not grant channel access — they still need a role)",
    ),
    (
        "Info",
        "`/analytics` `/askgrok` `/casefile` (Owner and admins: type part of a name to find a person's "
        "📁 Case Files thread, with offense count and last offense date) `/edit-message` (Owner only, works in Ghost HQ and Ghost Squad 👻: paste a message link, "
        "edit the text of a message my bots sent in a pop-up; embeds and buttons stay) `/partner-ad` (Owner and admins: post a partner's ad "
        "in Squad #📢│partner-ads for a partnership you arranged by DM or ticket) `/partner-blacklist` (Owner and admins: add / remove / list people who became partners, posted our ad, then deleted it; user: name, @username or ID, even for people who left; add auto-declines future requests, removes their role and ad, 5-day timeout) `/record` (type a name, @username or ID, with autocomplete; "
        "works for people who left) `/removerecord` (take bans, kicks, timeouts or warnings "
        "off a record by name or ID; pick the type and how many, or leave amount blank to "
        "remove all; All types clears every ban, kick, timeout and warning)",
    ),
    (
        "Music",
        "`/copyright-free` (on / off / status) — when on, Ghost Squad 👻 gets a shuffled "
        "instrumental copyright-free mix (no vocals) and #🎵│music is locked for requests. "
        "Ghost HQ is never limited. DJ grok (anyone, both servers): `/nowplaying` `/pause` "
        "`/play` `/queue` `/resume` `/skip` `/stop`",
    ),
    (
        "Applications (Apply grok)",
        _applications_value,
    ),
    (
        "Helpers",
        "`/helper-ban` `/helper-kick` `/helper-timeout` — for ⭐ Helpers and 🛡️ Moderators in Ghost Squad 👻 (Admins and the Owner act directly). "
        "Grok Enforcer reviews every request against the Punishment Guide before anything happens. "
        "When it approves, the reported member's rule-breaking messages are archived to a private thread in the HQ 📁 Case Files category, then deleted.",
    ),
    (
        "Grok Enforcer",
        "`/ban` `/clearwarnings` `/kick` `/lock` `/massmove` `/purge` `/slowmode` `/timeout` "
        "`/unlock` `/untimeout` `/warn` `/warnings` (`/lock` `/unlock` lock or unlock a Ghost Squad "
        "channel; `/massmove` and `/slowmode` also act on Ghost Squad)",
    ),
    (
        "Heads up",
        "Admin commands work only in Ghost HQ and act on Ghost Squad 👻. Member commands work in "
        "Ghost Squad and, for `/avatar` `/banner` `/level` `/roll` `/server` `/userinfo`, also in Ghost HQ: "
        "`/apply` `/avatar` `/banner` `/birthday set` (add or change your birthday for the 🎂 shoutout; only month + day shown) `/coinflip` `/level` `/rank` `/roll` `/server` `/tictactoe` `/trivia` "
        "`/userinfo`, DJ grok's music commands, and the Helper `/helper-*` requests. To pick a person, "
        "channel or role in an admin command, start typing its Ghost Squad name, @username or #channel "
        "(autocomplete), or paste an ID or mention. People who left still show up from their record.",
    ),
]

# Member-facing commands that exist but stay off this Owner control post.
MEMBER_FACING = {
    "avatar", "banner", "birthday", "coinflip", "level", "rank", "roll", "server",
    "tictactoe", "trivia", "userinfo",
}

# Grok /lock and /unlock lock a person out of the test panel (name clash with Enforcer's channel lock).
# They predate this post and stay off the list on purpose.
INTENTIONALLY_UNLISTED = MEMBER_FACING | {"lock", "unlock"}

COLOR = ghost_hq.SERVER_CONTROL_COLOR
TITLE = "🎛️ Server Control"
DESCRIPTION = (
    "Type `/` here to run Owner commands against **Ghost Squad 👻**. "
    "The Owner, and anyone with the 👑 Owner role here, can run them with no password. "
    "Everyone else gets a password pop-up, locks out after wrong tries, and replies stay private."
)

# Discord embed limits
FIELD_VALUE_MAX = 1024
FIELD_NAME_MAX = 256
DESC_MAX = 4096
EMBED_TOTAL_MAX = 6000


def _value(v):
    return v() if callable(v) else v


def embed():
    """Canonical 🎛️ Server Control embed."""
    fields = [{"name": name, "value": _value(val), "inline": False} for name, val in GROUPS]
    return {
        "title": TITLE,
        "description": DESCRIPTION,
        "color": COLOR,
        "fields": fields,
    }


def validate(emb=None):
    """Raise ValueError if the embed would be rejected by Discord."""
    emb = emb or embed()
    problems = []
    if len(emb.get("title") or "") > 256:
        problems.append(f"title is {len(emb['title'])} chars (max 256)")
    if len(emb.get("description") or "") > DESC_MAX:
        problems.append(f"description is {len(emb['description'])} chars (max {DESC_MAX})")
    total = len(emb.get("title") or "") + len(emb.get("description") or "")
    if len(emb.get("fields") or []) > 25:
        problems.append(f"{len(emb['fields'])} fields (max 25)")
    for f in emb.get("fields") or []:
        n, v = f.get("name") or "", f.get("value") or ""
        if len(n) > FIELD_NAME_MAX:
            problems.append(f"field {n!r} name is {len(n)} chars (max {FIELD_NAME_MAX})")
        if len(v) > FIELD_VALUE_MAX:
            problems.append(f"field {n!r} value is {len(v)} chars (max {FIELD_VALUE_MAX})")
        if not v:
            problems.append(f"field {n!r} has an empty value")
        total += len(n) + len(v)
    if total > EMBED_TOTAL_MAX:
        problems.append(f"embed total is {total} chars (max {EMBED_TOTAL_MAX})")
    _assert_alpha(emb, problems)
    if problems:
        raise ValueError("Server Control embed failed checks:\n- " + "\n- ".join(problems))
    return emb


_CMD_RE = re.compile(r"`(/[A-Za-z0-9*<>\-]+)`")


def listed_patterns(emb=None):
    """Slash-command tokens mentioned in the embed, e.g. 'record' or 'add-<role>'."""
    emb = emb or embed()
    out = []
    chunks = [emb.get("description") or ""] + [f.get("value") or "" for f in emb.get("fields") or []]
    for chunk in chunks:
        for m in _CMD_RE.findall(chunk):
            out.append(m[1:])  # drop leading /
    return out


def _cmd_tokens_in(text):
    return [m[1:] for m in _CMD_RE.findall(text or "")]


def _assert_alpha(emb, problems):
    """Commands within each group should be alphabetical (family shorthands count as written)."""
    for f in emb.get("fields") or []:
        if f.get("name") == "Heads up":
            continue
        # Alphabetize within each line so a "Setup:" follow-up line can stay its own list.
        # Unique-consecutive: the Enforcer field mentions /lock /unlock again in the note.
        for i, line in enumerate((f.get("value") or "").splitlines()):
            seen, order = set(), []
            for t in _cmd_tokens_in(line):
                if t not in seen:
                    seen.add(t)
                    order.append(t)
            if order and order != sorted(order):
                where = f"{f.get('name')!r}" + (f" line {i+1}" if i else "")
                problems.append(f"{where} commands are not alphabetical: {order}")


def covers(name, patterns):
    for p in patterns:
        if p.endswith("-<role>") or p.endswith("-*"):
            prefix = p[: p.rfind("-") + 1]  # keep trailing dash
            if name.startswith(prefix) and name != prefix[:-1]:
                return True
        elif name == p:
            return True
    return False


def _api(token, path):
    req = urllib.request.Request(
        "https://discord.com/api/v10" + path,
        headers={"Authorization": f"Bot {token}", "User-Agent": "GhostSquadCmdList/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:400]
        return e.code, body


def _bot_specs():
    """Token env name + label. Tokens themselves are never logged."""
    return [
        ("Grok", "DISCORD_BOT_TOKEN"),
        ("Grok Enforcer", "DISCORD_MOD_BOT_TOKEN"),
        ("Apply grok", "DISCORD_APPLY_BOT_TOKEN"),
        ("DJ grok", "DISCORD_MUSIC_BOT_TOKEN"),
        ("Update Grok", "DISCORD_SYSTEM_BOT_TOKEN"),
    ]


def fetch_live_commands():
    """Registered guild (and global) commands for every bot we have a token for.

    Returns {bot_label: {"id", "username", "global": [names], "guilds": {name: [names]}, "errors": {}}}
    Never includes tokens.
    """
    from bot_env import ensure_discord_tokens
    ensure_discord_tokens()
    guilds = {"Ghost Squad": ghost_hq.COMMUNITY_GUILD, "Ghost HQ": ghost_hq.ADMIN_GUILD}
    out = {}
    for label, env in _bot_specs():
        tok = os.environ.get(env) or ""
        entry = {"id": None, "username": None, "global": [], "guilds": {}, "errors": {}}
        if not tok:
            entry["errors"]["token"] = f"{env} is not set"
            out[label] = entry
            continue
        st, me = _api(tok, "/users/@me")
        if st != 200:
            entry["errors"]["identity"] = f"/users/@me HTTP {st}"
            out[label] = entry
            continue
        entry["id"], entry["username"] = me.get("id"), me.get("username")
        st2, app = _api(tok, "/oauth2/applications/@me")
        app_id = app["id"] if st2 == 200 else me.get("id")
        stg, gcmds = _api(tok, f"/applications/{app_id}/commands")
        if stg == 200:
            entry["global"] = sorted(c["name"] for c in gcmds)
        else:
            entry["errors"]["global"] = f"HTTP {stg}"
        for gname, gid in guilds.items():
            stc, cmds = _api(tok, f"/applications/{app_id}/guilds/{gid}/commands")
            if stc != 200:
                entry["errors"][gname] = f"HTTP {stc}"
                continue
            entry["guilds"][gname] = sorted(c["name"] for c in cmds)
        out[label] = entry
    return out


def coverage_report(live=None, emb=None):
    """Compare the embed to live registered commands. Returns (lines, ok)."""
    emb = validate(emb or embed())
    patterns = listed_patterns(emb)
    live = live if live is not None else fetch_live_commands()
    lines = []
    ok = True
    all_names = set()
    for label, info in live.items():
        names = set(info.get("global") or [])
        for gcmds in (info.get("guilds") or {}).values():
            names.update(gcmds)
        all_names |= names
        if info.get("errors"):
            # Apply grok not being in HQ is expected (403); don't fail the update.
            err = info["errors"]
            expected_hq_gap = label == "Apply grok" and set(err) <= {"Ghost HQ"}
            flag = "note" if expected_hq_gap else "error"
            if not expected_hq_gap:
                ok = False
            lines.append(f"  [{flag}] {label}: {err}")
        listed, unlisted = [], []
        for n in sorted(names):
            (listed if covers(n, patterns) else unlisted).append(n)
        extra_unlisted = [n for n in unlisted if n not in INTENTIONALLY_UNLISTED]
        member_unlisted = [n for n in unlisted if n in MEMBER_FACING]
        # Grok lock/unlock (test panel) vs Enforcer lock/unlock (channel): Enforcer's are listed.
        if label != "Grok Enforcer":
            extra_unlisted = [n for n in extra_unlisted if n not in {"lock", "unlock"}]
        lines.append(f"  {label} ({info.get('username') or '?'}): {len(names)} registered, "
                     f"{len(listed)} on the list, {len(extra_unlisted)} unlisted, "
                     f"{len(member_unlisted)} member-facing omitted")
        if extra_unlisted:
            lines.append(f"    unlisted: " + ", ".join(f"/{n}" for n in extra_unlisted))
            # Unlisted existing commands are a warning, not a hard failure — the Owner
            # post is a curated control list, not a dump of every tool.
        if info.get("errors") and label == "Apply grok":
            lines.append("    (Apply grok is not in Ghost HQ, so /applications cannot be registered there yet)")
    # Listed patterns that match nothing registered
    dangling = []
    for p in patterns:
        if p in {"add-<role>", "invite-<role>"} or p.endswith("-*"):
            prefix = p[: p.rfind("-") + 1]
            if not any(n.startswith(prefix) and n != prefix[:-1] for n in all_names):
                dangling.append(p)
        elif not any(n == p for n in all_names):
            # /applications is coded and belongs on the list even if Apply grok isn't in HQ yet
            if p == "applications":
                lines.append("    note: /applications is listed but not registered (invite Apply grok to Ghost HQ)")
                continue
            dangling.append(p)
    if dangling:
        ok = False
        lines.append("  listed but not registered anywhere: " + ", ".join(f"/{p}" for p in dangling))
    return lines, ok


def update_pin():
    """Edit the pinned Server Control message in place."""
    validate()
    return ghost_hq.ensure_server_control_panel()


# ───────── preview PNG ─────────
PREVIEW_DEFAULT = "/workspace/command_list_preview.png"
CHANNEL_LABELS = {
    "1578617152230137966": "#📝│applications",
    "1578617153597341789": "#📥│applications-review",
    "1577838392714993757": "#💬│admin-chat",
    "1577838375782842378": "#🎛️│server-control",
    "1577539106160775188": "#🎵│music",
}


def _md_html(text):
    import html as _html
    t = _html.escape(text or "")
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    def ch(m):
        cid = m.group(1)
        return f'<span class="ch">{_html.escape(CHANNEL_LABELS.get(cid, f"#{cid}"))}</span>'
    t = re.sub(r"&lt;#(\d+)&gt;", ch, t)
    return t.replace("\n", "<br>")


def _avatar_data_uri():
    import base64
    for path in ("/workspace/grok-avatar.png", "/workspace/grok-discord-avatar.png",
                 "/data/discord/art/server-icon.png"):
        if os.path.isfile(path):
            data = base64.b64encode(open(path, "rb").read()).decode()
            return f"data:image/png;base64,{data}"
    return ""


def preview_html(emb=None):
    emb = emb or embed()
    fields = "".join(
        f'<div class="field"><div class="fn">{_md_html(f["name"])}</div>'
        f'<div class="fv">{_md_html(f["value"])}</div></div>'
        for f in emb["fields"]
    )
    color = f"{emb['color']:06x}"
    avatar = _avatar_data_uri()
    return f"""<!DOCTYPE html><html><meta charset="utf-8"><style>
@import url("https://fonts.googleapis.com/css2?family=Noto+Sans:wght@400;500;600;700&display=swap");
html,body{{margin:0;background:#313338;color:#dbdee1;font-family:"Noto Sans","DejaVu Sans",sans-serif;font-size:16px}}
.top{{background:#2b2d31;padding:12px 18px;font-weight:600;border-bottom:1px solid #1f2023;color:#f2f3f5;display:flex;align-items:center;gap:8px}}
.pin{{font-size:13px;color:#f0b232}}
.msg{{padding:16px 18px 18px;display:flex;gap:14px}}
.av{{width:40px;height:40px;border-radius:50%;background:#5865F2;flex:0 0 40px}}
.body{{flex:1;min-width:0}}
.nm{{font-weight:600;color:#f2f3f5;font-size:16px}}
.tag{{background:#5865F2;color:#fff;font-size:10px;font-weight:700;padding:1px 5px;border-radius:4px;margin-left:6px;vertical-align:2px}}
.ts{{color:#949ba4;font-size:12px;font-weight:400;margin-left:8px}}
.embed{{background:#2b2d31;border-left:4px solid #{color};border-radius:4px;padding:12px 16px 14px;max-width:520px;margin-top:8px}}
.et{{font-weight:700;color:#f2f3f5;font-size:16px;margin-bottom:6px}}
.ed{{line-height:1.45;margin-bottom:4px}}
.field{{margin-top:10px}}
.fn{{font-weight:700;color:#f2f3f5;font-size:14px;margin-bottom:2px}}
.fv{{line-height:1.5;color:#dbdee1}}
code{{background:#1e1f22;padding:1px 4px;border-radius:3px;font-family:"DejaVu Sans Mono",ui-monospace,monospace;font-size:13px;color:#dbdee1}}
.ch{{background:#3c4270;color:#c9cdfb;border-radius:3px;padding:0 4px;font-weight:500}}
</style>
<div class="top"><span class="pin">📌 Pinned</span> #🎛️│server-control — Ghost HQ</div>
<div class="msg"><img class="av" src="{avatar}" alt="">
<div class="body"><div class="nm">Grok<span class="tag">APP</span><span class="ts">Today at 12:22 AM</span></div>
<div class="embed"><div class="et">{_md_html(emb["title"])}</div>
<div class="ed">{_md_html(emb["description"])}</div>
{fields}
</div></div></div></html>"""


def write_preview(path=PREVIEW_DEFAULT, emb=None):
    import subprocess, tempfile
    from PIL import Image
    emb = validate(emb or embed())
    html = preview_html(emb)
    tmp = tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8")
    tmp.write(html)
    tmp.close()
    raw = path + ".raw.png"
    r = subprocess.run(
        ["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu",
         "--hide-scrollbars", "--force-device-scale-factor=2",
         "--window-size=720,2200", f"--screenshot={raw}", "file://" + tmp.name],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0 or not os.path.exists(raw):
        raise RuntimeError(f"chrome screenshot failed: {(r.stderr or r.stdout or '')[-400:]}")
    im = Image.open(raw).convert("RGB")
    # Crop trailing empty background (#313338)
    px = im.load()
    w, h = im.size
    bg = (0x31, 0x33, 0x38)
    cut = h
    for y in range(h - 1, 40, -1):
        # a row is "empty" if almost every pixel is the page background
        same = sum(1 for x in range(0, w, 4) if px[x, y] == bg)
        if same < (w // 4) * 0.98:
            cut = min(h, y + 24)
            break
    im.crop((0, 0, w, cut)).save(path, "PNG")
    try:
        os.remove(raw)
        os.remove(tmp.name)
    except OSError:
        pass
    return path


def main(argv=None):
    p = argparse.ArgumentParser(description="Update the Ghost HQ Server Control command list.")
    p.add_argument("--check", action="store_true", help="Only compare against live registered commands")
    p.add_argument("--dry-run", action="store_true", help="Print the embed JSON, do not PATCH Discord")
    p.add_argument("--preview", nargs="?", const=PREVIEW_DEFAULT, default=None,
                   help=f"Write a preview PNG (default: {PREVIEW_DEFAULT})")
    p.add_argument("--skip-check", action="store_true", help="Update the pin without hitting the commands API")
    args = p.parse_args(argv)

    emb = validate()
    print(f"embed ok: {len(emb['fields'])} fields, "
          f"{sum(len(f['name'])+len(f['value']) for f in emb['fields'])+len(emb['description'])} chars")

    check_ok = True
    if not args.skip_check:
        print("live registered commands:")
        lines, check_ok = coverage_report(emb=emb)
        print("\n".join(lines) if lines else "  (none)")
        if not check_ok and not args.check and not args.dry_run:
            print("coverage reported a problem; pin was not updated. Re-run with --skip-check to force.")
            return 1

    if args.dry_run:
        print(json.dumps(emb, indent=2, ensure_ascii=False))
    elif args.check:
        pass
    else:
        m = update_pin()
        mid = (m or {}).get("id") if isinstance(m, dict) else None
        print(f"updated pinned message {mid or ghost_hq.SERVER_CONTROL_PIN} "
              f"in channel {ghost_hq.SERVER_CONTROL}")

    if args.preview:
        path = write_preview(args.preview, emb)
        print(f"preview: {path}")
    return 0 if check_ok else 1


if __name__ == "__main__":
    sys.exit(main())
