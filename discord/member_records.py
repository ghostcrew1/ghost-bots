"""Permanent shared member record (member_records.json), keyed by Discord USER ID, never deleted.

Every bot appends here: kicks, bans, unbans, timeouts, warnings, strikes, auto-mod actions, application decisions,
joins and leaves. Entries survive leaving, being kicked and rejoining. Each user also has a permanent first_joined
timestamp that is set once and only ever moved earlier (a rejoin never overwrites it). Atomic writes + file lock; audit-log entries are
deduped by audit entry id. Readers: Apply grok auto review, /record, rejoin notes, spam strike escalation.
No tokens or passwords are stored or logged.
"""
import sys as _s; _s.path.insert(0, '/data/discord')
import fcntl, json, os, time, urllib.request, urllib.error, datetime

D = "/data/discord"
FILE = f"{D}/member_records.json"
MAIN = "1465029066401779815"
HQ = "1577836105427066923"
EPOCH = 1420070400000
SEVERE = ("kick", "ban", "unban", "timeout")      # any of these = not a clean record
KINDS = ("join", "leave", "kick", "ban", "unban", "timeout", "untimeout", "warning", "strike", "automod", "application", "note", "watch", "unwatch")
_MAX_SKEW = 180


def _now():
    return time.time()


class _Lock:
    def __enter__(self):
        self.f = open(FILE + ".lock", "w"); fcntl.flock(self.f, fcntl.LOCK_EX); return self
    def __exit__(self, *a):
        try: fcntl.flock(self.f, fcntl.LOCK_UN)
        finally: self.f.close()


def _empty():
    return {"version": 1, "meta": {"backfilled": None, "last_audit_sync": None, "seen_audit": []}, "users": {}}


def load():
    try:
        with open(FILE) as f:
            d = json.load(f)
        d.setdefault("meta", {}); d.setdefault("users", {})
        d["meta"].setdefault("seen_audit", [])
        return d
    except FileNotFoundError:
        return _empty()
    # a corrupt / unreadable file raises: callers treat that as a lookup failure


def _save(d):
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1, ensure_ascii=False); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, FILE)


def _mutate(fn):
    with _Lock():
        d = load(); r = fn(d); _save(d); return r


def _user(d, uid, name=None):
    u = d["users"].setdefault(str(uid), {"id": str(uid), "names": [], "first_seen": _now(), "events": []})
    if name and name not in u["names"]:
        u["names"] = (u["names"] + [name])[-10:]
    return u



def note_names(uid, *names_):
    """Remember a person's names (username first, then display name) on their record. Never loses an existing name."""
    names_ = [str(n).strip() for n in names_ if n and str(n).strip()]
    if not names_: return False
    def go(d):
        u = d["users"].get(str(uid))
        if u is None and not names_: return False
        u = _user(d, uid)
        before = list(u["names"])
        for n in names_: _user(d, uid, n)
        return u["names"] != before
    return _mutate(go)


def lookup_names(uid):
    """[username, display name] for a user id via GET /users/{id} (works after they left). [] when it can't be resolved."""
    try:
        import dapi
        u = dapi.req("GET", f"/users/{uid}", max_wait=3, timeout=8) or {}
    except Exception:
        return []
    un, gn = u.get("username"), u.get("global_name")
    return [n for n in (un, gn if gn and gn != un else None) if n]


def stored_names(uid):
    try: return list((load()["users"].get(str(uid)) or {}).get("names") or [])
    except Exception: return []


def _as_ts(value):
    """Parse a unix timestamp or ISO-8601 string into a float, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        return ts if ts > 0 else None
    return _iso(value)


def earliest_join_ts(u):
    """Earliest Ghost Squad join-event timestamp on a user record, or None."""
    ts = None
    for e in u.get("events") or []:
        if e.get("kind") != "join":
            continue
        guild = str(e.get("guild") or MAIN)
        if guild not in (str(MAIN), ""):
            continue
        t = _as_ts(e.get("ts"))
        if t is not None and (ts is None or t < ts):
            ts = t
    return ts


def _offer_first_joined(u, *candidates):
    """Set u['first_joined'] to the earliest of the stored value and candidates. Never moves later."""
    ts = _as_ts(u.get("first_joined"))
    for c in candidates:
        t = _as_ts(c)
        if t is not None and (ts is None or t < ts):
            ts = t
    if ts is not None:
        u["first_joined"] = ts
    return ts


def add(uid, kind, reason=None, by=None, guild=MAIN, source="bot", ts=None, audit_id=None, name=None, **extra):
    """Append one event. Returns the stored event (or the matching existing one when deduped)."""
    if kind not in KINDS:
        raise ValueError("unknown kind " + str(kind))
    uid = str(uid); ts = float(ts or _now()); audit_id = str(audit_id) if audit_id else None
    if not name and uid.isdigit() and not stored_names(uid):   # store the name at record time so it still reads right after they leave
        try:
            found = lookup_names(uid)
            if found: name = found[0]; note_names(uid, *found)
        except Exception:
            pass
    def go(d):
        if audit_id and str(audit_id) in (d["meta"].get("removed_audit") or []):
            return {"ts": ts, "kind": kind, "removed": True}   # an approved record appeal removed this audit entry: don't re-add it
        u = _user(d, uid, name)
        if audit_id:
            for e in u["events"]:
                if e.get("audit_id") == audit_id:
                    return e
            # merge with a bot-written event for the same action instead of double counting
            for e in u["events"]:
                if e["kind"] == kind and not e.get("audit_id") and e.get("source") == "bot" and abs(e["ts"] - ts) <= _MAX_SKEW \
                        and e.get("guild") == str(guild):
                    e["audit_id"] = audit_id
                    if reason and not e.get("reason"): e["reason"] = reason
                    return e
        ev = {"ts": ts, "kind": kind, "guild": str(guild), "by": str(by) if by else None, "reason": (reason or None) and str(reason)[:500],
              "source": source}
        if audit_id: ev["audit_id"] = audit_id
        ev.update({k: v for k, v in extra.items() if v is not None})
        u["events"].append(ev); u["events"].sort(key=lambda e: e["ts"])
        if kind == "join":
            _offer_first_joined(u, ts)
        return ev
    return _mutate(go)


def remove_one(uid, kind):
    """Remove exactly ONE entry of `kind` (the most recent) from a member's record, under the file lock with an atomic
    write. Returns the removed event, or None when there was nothing of that kind. Audit-sourced entries are
    remembered in meta.removed_audit so a later audit sync can't add them back."""
    if kind not in ("ban", "kick", "timeout", "warning"):
        raise ValueError("can't remove kind " + str(kind))
    def go(d):
        u = (d["users"].get(str(uid)) or {})
        evs = u.get("events") or []
        for i in range(len(evs) - 1, -1, -1):
            if evs[i].get("kind") == kind:
                ev = evs.pop(i)
                if ev.get("audit_id"):
                    d["meta"].setdefault("removed_audit", []).append(str(ev["audit_id"]))
                return ev
        return None
    return _mutate(go)


# kinds that /removerecord and public-record "Warnings" both use.
# public_record.counts_of only reads counts["warning"], not strike or automod.
REMOVE_KINDS = ("ban", "kick", "timeout", "warning")


def remove_many(uid, kind, amount=None):
    """Remove up to `amount` of the most recent entries of `kind` in one locked atomic write.

    `amount` of None means all of that kind. `kind` may be "all" to clear every ban, kick,
    timeout and warning (amount is ignored). Returns
    {"removed": [events newest-first], "remaining": int, "had": int, "requested": int|"all",
     "kind": kind, "removed_by_kind": {kind: n}, "remaining_by_kind": {kind: n}, "had_by_kind": {kind: n}}.
    For a single kind, remaining/had stay ints so existing callers keep working.
    Audit-sourced entries are remembered in meta.removed_audit so a later audit sync can't add them back.
    """
    if kind == "all":
        kinds = REMOVE_KINDS
        amount = None
    elif kind not in REMOVE_KINDS:
        raise ValueError("can't remove kind " + str(kind))
    else:
        kinds = (kind,)
    if amount is not None:
        amount = int(amount)
        if amount < 1:
            raise ValueError("amount must be at least 1")
    def go(d):
        u = (d["users"].get(str(uid)) or {})
        evs = u.get("events") or []
        removed = []
        for i in range(len(evs) - 1, -1, -1):
            if evs[i].get("kind") in kinds:
                ev = evs.pop(i)
                if ev.get("audit_id"):
                    d["meta"].setdefault("removed_audit", []).append(str(ev["audit_id"]))
                removed.append(ev)
                if amount is not None and len(removed) >= amount:
                    break
        remaining_by_kind = {k: sum(1 for e in evs if e.get("kind") == k) for k in kinds}
        removed_by_kind = {k: sum(1 for e in removed if e.get("kind") == k) for k in kinds}
        had_by_kind = {k: remaining_by_kind[k] + removed_by_kind[k] for k in kinds}
        remaining = sum(remaining_by_kind.values()) if kind == "all" else remaining_by_kind[kind]
        had = sum(had_by_kind.values()) if kind == "all" else had_by_kind[kind]
        return {"removed": removed, "remaining": remaining, "had": had,
                "requested": "all" if amount is None else amount, "kind": kind,
                "removed_by_kind": removed_by_kind, "remaining_by_kind": remaining_by_kind,
                "had_by_kind": had_by_kind}
    return _mutate(go)


def events(uid):
    return list((load()["users"].get(str(uid)) or {}).get("events") or [])


def summary(uid, d=None):
    """Counts + latest evidence for one user across ALL history (past leaves/rejoins included)."""
    d = d or load()
    u = d["users"].get(str(uid)) or {}
    ev = list(u.get("events") or [])
    c = {k: 0 for k in KINDS}
    for e in ev: c[e["kind"]] = c.get(e["kind"], 0) + 1
    fj = _as_ts(u.get("first_joined"))
    earliest = earliest_join_ts(u)
    if earliest is not None and (fj is None or earliest < fj):
        fj = earliest
    return {"counts": c, "events": ev, "severe": [e for e in ev if e["kind"] in SEVERE],
            "warnings": [e for e in ev if e["kind"] in ("warning", "strike", "automod")],
            "notes": [e for e in ev if e["kind"] == "note"], "watch": watch_state(uid, d),
            "joins": c["join"], "leaves": c["leave"], "rejoiner": c["join"] > 1 or (c["leave"] >= 1 and c["join"] >= 1),
            "first_joined": fj}


# ───────────────────────── staff notes + watchlist ─────────────────────────
def add_note(uid, text, by, guild=MAIN):
    return add(uid, "note", str(text).strip()[:1000], by, guild, source="staff")


def notes(uid):
    return [e for e in events(uid) if e["kind"] == "note"]


def watch_state(uid, d=None):
    """{'on': bool, 'reason', 'by', 'ts'} from the latest watch/unwatch event."""
    d = d or load()
    last = None
    for e in (d["users"].get(str(uid)) or {}).get("events") or []:
        if e["kind"] in ("watch", "unwatch"): last = e
    if last and last["kind"] == "watch":
        return {"on": True, "reason": last.get("reason"), "by": last.get("by"), "ts": last["ts"]}
    return {"on": False, "reason": None, "by": None, "ts": None}


def set_watch(uid, on, by, reason=None, guild=MAIN):
    return add(uid, "watch" if on else "unwatch", reason, by, guild, source="staff")


def is_watched(uid):
    try: return watch_state(uid)["on"]
    except Exception: return False


def ts_text(ts):
    return f"<t:{int(ts)}:d>"


def line(e):
    who = f" by <@{e['by']}>" if e.get("by") and str(e["by"]).isdigit() else (f" by {e['by']}" if e.get("by") else "")
    extra = ""
    if e.get("duration"): extra += f" ({e['duration']})"
    if e.get("form"): extra += f" [{e['form']}]"
    return f"{ts_text(e['ts'])} **{e['kind']}**{extra}{who}" + (f": {e['reason']}" if e.get("reason") else "") + \
           (f" _{e.get('source')}_" if e.get("source") and e.get("source") != "bot" else "")


def evidence_text(uid, limit=8):
    s = summary(uid); c = s["counts"]
    head = (f"kicks {c['kick']}, bans {c['ban']}, unbans {c['unban']}, timeouts {c['timeout']}, "
            f"warnings {c['warning']}, strikes {c['strike']}, auto-mod {c['automod']}, joins {c['join']}, leaves {c['leave']}")
    rows = [line(e) for e in s["events"] if e["kind"] not in ("join", "leave", "note", "watch", "unwatch")][-limit:]
    return head + ("\n" + "\n".join(rows) if rows else "")


# ───────────────────────── audit log ─────────────────────────
ACTIONS = {20: "kick", 22: "ban", 23: "unban", 24: "member_update"}


def _grok_get(path):
    tok = os.environ.get("DISCORD_BOT_TOKEN")
    if not tok: raise RuntimeError("no token")
    r = urllib.request.Request("https://discord.com/api/v10" + path, headers={"Authorization": "Bot " + tok, "User-Agent": "GhostBot (local, 1.0)"})
    return json.loads(urllib.request.urlopen(r, timeout=20).read())


def _iso(t):
    try: return datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    except Exception: return None


def audit_entry_to_events(e):
    """One audit log entry -> list of (uid, kind, reason, by, ts, extra). Ignores everything else."""
    at = e.get("action_type"); tid = e.get("target_id"); eid = str(e.get("id"))
    if not tid: return []
    ts = ((int(eid) >> 22) + EPOCH) / 1000.0
    by = e.get("user_id"); reason = e.get("reason")
    if at in (20, 22, 23):
        return [(str(tid), ACTIONS[at], reason, by, ts, {})]
    if at == 24:
        for ch in e.get("changes") or []:
            if ch.get("key") == "communication_disabled_until":
                new = ch.get("new_value")
                if new:
                    until = _iso(new)
                    dur = None
                    if until and until > ts:
                        sec = int(until - ts); dur = f"{sec // 86400}d" if sec >= 86400 else (f"{sec // 3600}h" if sec >= 3600 else f"{max(1, sec // 60)}m")
                    return [(str(tid), "timeout", reason, by, ts, {"duration": dur})]
                return [(str(tid), "untimeout", reason, by, ts, {})]
    return []


def record_audit_entry(e):
    n = 0
    for uid, kind, reason, by, ts, extra in audit_entry_to_events(e):
        add(uid, kind, reason, by, MAIN, source="audit", ts=ts, audit_id=e.get("id"), **extra); n += 1
    return n


def on_audit_event(d):
    """Gateway GUILD_AUDIT_LOG_ENTRY_CREATE payload (same shape as an audit entry)."""
    if str(d.get("guild_id")) not in ("", "None", MAIN): return 0
    return record_audit_entry(d)


def poll_audit(pages=1, per_page=100):
    """Pull recent audit entries (kick/ban/unban/member_update). pages=1 is the cheap poll; backfill uses more."""
    n = 0
    for at in (20, 22, 23, 24):
        before = None
        for _ in range(pages):
            q = f"/guilds/{MAIN}/audit-logs?limit={per_page}&action_type={at}" + (f"&before={before}" if before else "")
            r = _grok_get(q); ents = r.get("audit_log_entries") or []
            for e in ents: n += record_audit_entry(e)
            if len(ents) < per_page: break
            before = ents[-1]["id"]
    def done(d): d["meta"]["last_audit_sync"] = _now()
    _mutate(done)
    return n


# ───────────────────────── backfill from existing state files ─────────────────────────
def _read(name, default):
    try:
        with open(f"{D}/{name}") as f: return json.load(f)
    except Exception: return default


def backfill(audit_pages=30):
    """Idempotent: state files (warnings, strikes, ban appeals) + as far back as the audit log reaches."""
    stats = {"warnings": 0, "strikes": 0, "bans": 0, "audit": 0}
    for uid, lst in (_read("warnings.json", {}) or {}).items():
        for w in lst or []:
            if _has(uid, "warning", w.get("at")): continue
            add(uid, "warning", w.get("reason"), w.get("by"), source="backfill:warnings.json", ts=w.get("at")); stats["warnings"] += 1
    st = _read("strikes.json", {}) or {}
    for ev in st.get("events") or []:
        ts = _iso(ev.get("at")) or _now()
        kind = "timeout" if ev.get("action") == "timeout" else "strike"
        if _has(ev.get("user"), kind, ts): continue
        extra = {"duration": f"{ev['hours']}h"} if ev.get("hours") else {}
        add(ev["user"], kind, f"spam filter strike {ev.get('strike')}", "Grok (AutoMod spam filter)", source="backfill:strikes.json", ts=ts, **extra); stats["strikes"] += 1
    for uid, b in ((_read("ban_appeals.json", {}) or {}).get("bans") or {}).items():
        ts = b.get("at") or b.get("banned_at") or b.get("created")
        ts = float(ts) if isinstance(ts, (int, float)) else (_iso(ts) if ts else None)
        if _has(uid, "ban", ts) if ts else any(e["kind"] == "ban" for e in events(uid)): continue
        add(uid, "ban", b.get("reason"), b.get("by") or b.get("moderator"), source="backfill:ban_appeals.json", ts=ts or _now(), name=b.get("username")); stats["bans"] += 1
    try:
        stats["audit"] = poll_audit(pages=audit_pages)
    except Exception as e:
        stats["audit_error"] = type(e).__name__
    def done(d): d["meta"]["backfilled"] = _now()
    _mutate(done)
    return stats


def _has(uid, kind, ts):
    if ts is None: return False
    return any(e["kind"] == kind and abs(e["ts"] - float(ts)) < 2 for e in events(uid))


# ───────────────────────── helpers used by other bots ─────────────────────────
def snow_ts(uid):
    return ((int(uid) >> 22) + EPOCH) / 1000.0


def record_join(uid, name=None, guild=MAIN, joined_at=None):
    return add(uid, "join", None, None, guild, source="gateway", ts=_iso(joined_at) if joined_at else None, name=name)


def record_leave(uid, name=None, guild=MAIN):
    return add(uid, "leave", None, None, guild, source="gateway", name=name)



def first_joined_ts(uid, d=None):
    """Permanent first-joined unix timestamp, or None if unknown."""
    return summary(uid, d).get("first_joined")


def first_joined_line(ts):
    """Public / HQ display line. Unknown if we have no first-join date."""
    if ts is None:
        return "First joined: unknown"
    return f"First joined: <t:{int(float(ts))}:D>"


def offer_first_joined(uid, *candidates, name=None):
    """Store first_joined if missing, or move it earlier. A later timestamp is ignored."""
    def go(d):
        u = _user(d, uid, name=name)
        before = _as_ts(u.get("first_joined"))
        ts = _offer_first_joined(u, *candidates)
        return {"ts": ts, "updated": ts is not None and (before is None or ts < before - 0.01)}
    return _mutate(go)


def iter_squad_members():
    """Paginate current Ghost Squad members (Discord cap 1000 per page)."""
    after = "0"
    while True:
        page = _grok_get(f"/guilds/{MAIN}/members?limit=1000&after={after}")
        if not isinstance(page, list) or not page:
            break
        for m in page:
            yield m
        if len(page) < 1000:
            break
        after = str(((page[-1].get("user") or {}).get("id") or ""))
        if not after or after == "0":
            break


def backfill_first_joined(members=None):
    """Set a permanent first_joined on every record.

    Current members: earliest recorded join, or Discord joined_at if that is earlier
    or nothing is stored. Past leavers: earliest recorded join only. Never moves an
    existing first_joined later. Current members with no record yet get one. Bots
    are skipped. `members` is a list of Discord guild member objects or a uid-to-
    member dict; if None, members are fetched from Ghost Squad.
    """
    if members is None:
        members = list(iter_squad_members())
    if isinstance(members, dict):
        by_uid = {str(k): v for k, v in members.items()}
    else:
        by_uid = {}
        for m in members or []:
            uid = str(((m or {}).get("user") or {}).get("id") or (m or {}).get("id") or "")
            if uid:
                by_uid[uid] = m
    def go(d):
        stats = {"set": 0, "earlier": 0, "kept": 0, "new_users": 0, "members": 0, "unknown": 0}
        humans = {}
        for uid, m in by_uid.items():
            u = (m or {}).get("user") or {}
            if u.get("bot"):
                continue
            humans[str(uid)] = m
        stats["members"] = len(humans)
        seen = set()
        def apply(uid, live_ts=None, name=None, create=False):
            uid = str(uid)
            if uid not in d["users"]:
                if not create:
                    return
                stats["new_users"] += 1
            u = _user(d, uid, name=name)
            seen.add(uid)
            before = _as_ts(u.get("first_joined"))
            ts = _offer_first_joined(u, earliest_join_ts(u), live_ts)
            if ts is None:
                stats["unknown"] += 1
            elif before is None:
                stats["set"] += 1
            elif ts < before - 0.01:
                stats["earlier"] += 1
            else:
                stats["kept"] += 1
        for uid, m in humans.items():
            u = (m or {}).get("user") or {}
            live = _iso(m.get("joined_at")) if (m or {}).get("joined_at") else None
            apply(uid, live_ts=live, name=u.get("username"), create=True)
        for uid in list(d["users"]):
            if uid not in seen:
                apply(uid)  # past leavers: earliest recorded join only
        return stats
    return _mutate(go)


def rejoin_note(uid):
    """Text for the HQ log when someone with a prior kick/ban/timeout rejoins (else None)."""
    s = summary(uid)
    if not s["severe"]: return None
    rows = [line(e) for e in s["severe"][-5:]]
    return f"🔁 <@{uid}> rejoined Ghost Squad 👻 with a prior record ({len(s['severe'])} kick/ban/timeout entries):\n" + "\n".join(rows)


def _hq_alert(text, color=None):
    """Alerts go to Ghost HQ only (#📒│activity-log). Never posts in Ghost Squad 👻."""
    try:
        import admin_log
        admin_log.activity(text, color if color is not None else admin_log.ORANGE)
    except Exception as e:
        print("member record alert failed", type(e).__name__, flush=True)


def on_member_add(d):
    """Gateway GUILD_MEMBER_ADD: log the join (kept forever), alert HQ for rejoiners with a prior record or on the watchlist."""
    u = d.get("user") or {}; uid = str(u.get("id") or "")
    if not uid or u.get("bot"): return
    try:
        prior = summary(uid); watched = prior["watch"]["on"]
        record_join(uid, name=u.get("username"), joined_at=d.get("joined_at"))
        note_names(uid, u.get("username"), d.get("nick") or u.get("global_name"))
        note = rejoin_note(uid) if prior["severe"] else None
        if watched:
            w = prior["watch"]
            _hq_alert(f"👀 **Watchlist:** <@{uid}> just joined Ghost Squad 👻." + (f"\n**Why watched:** {w['reason']}" if w.get("reason") else "")
                      + (f"\n{note}" if note else ""))
        elif note:
            _hq_alert(note)
    except Exception as e:
        print("member join record failed", type(e).__name__, flush=True)


def on_member_remove(d):
    u = d.get("user") or {}; uid = str(u.get("id") or "")
    if not uid or u.get("bot"): return
    try:
        record_leave(uid, name=u.get("username"))
        note_names(uid, u.get("username"), u.get("global_name"))   # saved now: after they leave, ids are all the HQ can show
    except Exception as e: print("member leave record failed", type(e).__name__, flush=True)


def prior_penalty_count(uid):
    """For escalation: past timeouts/kicks/bans still count after a rejoin."""
    try:
        return len(summary(uid)["severe"])
    except Exception:
        return 0


def last_sync_age():
    m = load()["meta"].get("last_audit_sync")
    return None if not m else _now() - m


if __name__ == "__main__":
    import bot_env; bot_env.ensure_discord_tokens()
    import sys
    if "--backfill-first-joined" in sys.argv:
        print(backfill_first_joined())
    elif "--backfill" in sys.argv:
        print(backfill())
    elif "--poll" in sys.argv:
        print(poll_audit())
