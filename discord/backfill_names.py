#!/usr/bin/env python3
"""One-off, safe to re-run: put real names on records of people who left (DG-91).

1. member_records.json: every person with no stored name gets username + display name via GET /users/{id}.
2. Ghost HQ text channels: bot-made posts that show a departed person as a bare <@id> mention (a number in HQ)
   are edited to "**Name** (@username) (ID 123)". Only our own bots' posts are edited; nothing is deleted;
   case-file / evidence threads are never touched.
Usage: backfill_names.py [--dry-run]. Never prints tokens."""
import sys as _s; _s.path.insert(0, "/data/discord")
import bot_env; bot_env.ensure_discord_tokens()
import json, re, sys, time
import dapi, member_records as M, names, edit_message_cmd as E

DRY = "--dry-run" in sys.argv
HQ, SQ = dapi.ADMIN_GUILD, dapi.G
MENTION = re.compile(r"(\*\*[^*]+\*\* \(@[^)]+\) )?<@!?(\d{15,22})>")


def in_squad(uid):
    try:
        dapi.req("GET", f"/guilds/{SQ}/members/{uid}", max_wait=5); return True
    except dapi.HTTPErr as e:
        return False if e.code == 404 else None


def step1():
    users = M.load()["users"]; fixed = []
    for uid, u in list(users.items()):
        if u.get("names"): continue
        found = M.lookup_names(uid); time.sleep(0.7)
        if found:
            if not DRY: M.note_names(uid, *found)
            fixed.append((uid, found))
    return fixed, len(users)


_dep = {}
def departed_info(uid):
    if uid in _dep: return _dep[uid]
    res = None
    if in_squad(uid) is False:
        time.sleep(0.4)
        names_ = M.stored_names(uid) or M.lookup_names(uid)
        try: u = dapi.req("GET", f"/users/{uid}", max_wait=5) or {}
        except Exception: u = {}
        un = u.get("username") or (names_[0] if names_ else None)
        dn = u.get("global_name") or (names_[-1] if names_ else None) or un
        if un or dn: res = (dn or un, un or dn)
        time.sleep(0.4)
    _dep[uid] = res
    return res


def fix_text(text, changed):
    if not text or "<@" not in text: return text
    def repl(m):
        uid = m.group(2)
        info = departed_info(uid)
        if not info: return m.group(0)
        changed.append(uid)
        return (m.group(1) + f"(ID {uid})") if m.group(1) else names.format_departed(uid, info[0], info[1])
    return MENTION.sub(repl, text)


def fix_embed(e, changed):
    e = json.loads(json.dumps(e))
    for k in ("title", "description"):
        if e.get(k): e[k] = fix_text(e[k], changed)
    for k in ("footer", "author"):
        kk = "text" if k == "footer" else "name"
        if isinstance(e.get(k), dict) and e[k].get(kk): e[k][kk] = fix_text(e[k][kk], changed)
    for f in e.get("fields") or []:
        f["name"] = fix_text(f.get("name"), changed); f["value"] = fix_text(f.get("value"), changed)
    return e


def step2():
    chans = dapi.req("GET", f"/guilds/{HQ}/channels")
    toks = {}
    for var, t in E._tokens():
        bid = E._bot_id(var, t)
        if bid: toks[bid] = t
    edited = []; scanned = 0
    for c in chans:
        if c.get("type") not in (0, 5): continue
        before = None
        for _page in range(3):
            try: ms = dapi.req("GET", f"/channels/{c['id']}/messages?limit=100" + (f"&before={before}" if before else ""), max_wait=10)
            except Exception: break
            if not ms: break
            before = ms[-1]["id"]
            for m in ms:
                scanned += 1
                aid = str((m.get("author") or {}).get("id") or "")
                if aid not in toks or int(m.get("type") or 0) != 0: continue
                ch = []
                body = {}
                new_c = fix_text(m.get("content"), ch)
                if new_c != m.get("content"): body["content"] = new_c
                emb = [fix_embed(e, ch) for e in m.get("embeds") or []]
                if emb != (m.get("embeds") or []): body["embeds"] = E._strip_ro(emb)
                if not body or not ch: continue
                body["allowed_mentions"] = {"parse": []}
                if not DRY:
                    code, _d = E._http(toks[aid], "PATCH", f"/channels/{c['id']}/messages/{m['id']}", body); time.sleep(0.6)
                else: code = "dry"
                edited.append((c.get("name"), m["id"], sorted(set(ch)), code))
            if len(ms) < 100: break
            time.sleep(0.5)
    return edited, scanned


if __name__ == "__main__":
    f, total = step1()
    print(f"records: {total} people, names backfilled: {len(f)}", [(u, n) for u, n in f])
    ed, sc = step2()
    print(f"HQ messages scanned: {sc}; posts edited: {len(ed)}")
    for e in ed: print(" ", e)
    print("departed resolved:", {u: v for u, v in _dep.items()})
