"""Button games for The Ghost Community (main Grok bot): /tictactoe and /trivia.

Wired from interactions.py (slash commands + `ttt:*` / `trivia:*` buttons) and gateway.py (games.start() sweeper).
XP: 1 'XP' = 1 count in msg_leaderboard.json, awarded exactly like vc_xp.py does it (same leaderboard flock,
same atomic write, then levels.check() posts the normal level-up).  Nothing here ever stores or logs a token:
interaction tokens live only in memory for the instant they are used; the state file holds game data only.

State: /data/discord/games_state.json (override GAMES_STATE).
Tests can swap XP_HOOK (uid, amount), EDIT_HOOK (channel_id, message_id, data), SYNC_XP, RNG and _now.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch
import json, os, random, threading, time, uuid

D = "/data/discord"
STATE = os.environ.get("GAMES_STATE", f"{D}/games_state.json")
G = "1465029066401779815"
NAMES = {"tictactoe", "trivia"}

# ---- tunables
TTT_IDLE = 300            # 5 min with no move -> game expires
TTT_XP = {"human_win": 15, "human_draw": 0}  # 1v1 vs a member; every draw is 0 XP
TTT_CAP = 3               # XP-earning TTT wins per user per rolling hour
TTT_DIFF_XP = {"easy": (7, 0), "medium": (10, 0), "hard": (15, 0)}  # (win, draw); Extreme uses EXTREME_TTT_XP
TRIVIA_SECONDS = 12       # Medium default
TRIVIA_COOLDOWN = 45      # per channel, after a round ends
TRIVIA_XP_SOLO, TRIVIA_XP_MULTI = 10, 13  # Medium default
TRIVIA_CAP = 5            # XP-earning trivia wins per user per rolling hour
TRIVIA_DIFF = {           # Easy / Medium / Hard; Extreme uses EXTREME_TRIVIA
    "easy":   {"secs": 15, "solo": 7,  "multi": 9},
    "medium": {"secs": 12, "solo": 10, "multi": 13},
    "hard":   {"secs": 10, "solo": 15, "multi": 20},
}
HOUR = 3600
CAP_NOTE = "Hourly XP cap reached — playing for fun!"
CATEGORIES = ["All", "Fortnite", "GTA", "Minecraft", "Roblox"]  # ABC order
DIFFICULTIES = ["Easy", "Medium", "Hard", "Extreme"]  # easiest -> hardest
# Tic-Tac-Toe vs Grok: Easy blocks an obvious win 40%; Medium/Hard/Extreme use minimax at 80/92/97%. Extreme also moves first.
GROK_BLOCK = {"easy": 0.40}
GROK_MINIMAX = {"medium": 0.80, "hard": 0.92}
EXTREME_OPTIMAL = 0.97
EXTREME_TTT_XP = {"win": 30, "draw": 0}
EXTREME_TRIVIA = {"secs": 7, "solo": 30, "multi": 30}

# ---- test / hook points
XP_HOOK = None      # fn(uid, amount); default = real leaderboard award
EDIT_HOOK = None    # fn(channel_id, message_id, data); default = bot PATCH /channels/../messages/..
SYNC_XP = False     # tests: award inline instead of in a thread
RNG = random.Random()
_now = time.time

COMMANDS = [  # ABC order. Open to every member: no default_member_permissions, no password.
    {"name": "tictactoe", "type": 1, "description": "Play Tic-Tac-Toe vs Grok or another member — win XP!",
     "default_member_permissions": None, "dm_permission": False,
     "options": [{"type": 6, "name": "opponent", "description": "Challenge a member (leave empty to play Grok)", "required": False},
                 {"type": 3, "name": "difficulty", "description": "Grok's skill (Extreme: Grok moves first, +30 XP for a win!)", "required": False,
                  "choices": [{"name": c, "value": c} for c in DIFFICULTIES]}]},
    {"name": "trivia", "type": 1, "description": "Gaming trivia (Fortnite, GTA, Minecraft, Roblox) — answer fast, win XP!",
     "default_member_permissions": None, "dm_permission": False,
     "options": [{"type": 3, "name": "category", "description": "Pick a game (default: All)", "required": False,
                  "choices": [{"name": c, "value": c} for c in CATEGORIES]},
                 {"type": 3, "name": "difficulty", "description": "Difficulty (Extreme: 7s timer, +30 XP!)", "required": False,
                  "choices": [{"name": c, "value": c} for c in DIFFICULTIES]}]},
]

# =====================================================================  state
_LOCK = threading.RLock()
_ST = {}
_TOKENS = {}   # gid -> latest interaction token (memory only, never written to disk)
_TIMERS = {}   # trivia gid -> threading.Timer


def _blank():
    return {"ttt": {}, "trivia": {}, "xp_log": {"ttt": {}, "trivia": {}}, "recent_q": {}, "cooldown": {}, "pending_xp": {}, "totals": {}}


def _load(path=None):
    try:
        with open(path or STATE) as f: st = json.load(f)
    except Exception: st = {}
    base = _blank()
    for k, v in base.items(): st.setdefault(k, v)
    for k in ("ttt", "trivia"): st["xp_log"].setdefault(k, {})
    return st


def reset_state(path=None):
    """Tests: point at a temp file and start empty/clean."""
    global STATE, _ST
    if path: STATE = path
    with _LOCK:
        for t in list(_TIMERS.values()): t.cancel()
        _TIMERS.clear(); _TOKENS.clear()
        _ST = _load()
    return _ST


def _save():
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(_ST, f, indent=1)
    os.replace(tmp, STATE)


_ST = _load()


def eph(text, **kw):
    d = {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}; d.update(kw); return d


def _gid():
    return uuid.uuid4().hex[:8]


# =====================================================================  XP (same safe path as vc_xp.py)
def award_xp(uid, n):
    """+n leaderboard XP: flock the leaderboard, add to counts, then levels.check() announces level-ups."""
    if XP_HOOK: return XP_HOOK(str(uid), int(n))
    import vc_xp
    with vc_xp._LB():
        counts = vc_xp._add_counts({str(uid): int(n)})
        vc_xp._announce(counts, [str(uid)])


def _deliver(pays):
    """pays: list of (uid, amount). Failed awards are kept in pending_xp and retried by the sweeper."""
    for uid, n in pays:
        try:
            award_xp(uid, n)
            with _LOCK:
                t = _ST["totals"]; t[uid] = int(t.get(uid, 0)) + int(n); _save()
        except Exception as e:
            print("games xp award failed (will retry)", type(e).__name__, str(e)[:160], flush=True)
            with _LOCK:
                p = _ST["pending_xp"]; p[uid] = int(p.get(uid, 0)) + int(n); _save()


def _pay(pays):
    pays = [(str(u), int(n)) for u, n in pays if n > 0 and str(u).isdigit()]
    if not pays: return
    if SYNC_XP: return _deliver(pays)
    threading.Thread(target=_deliver, args=(pays,), daemon=True, name="games-xp").start()


def _retry_pending():
    with _LOCK:
        pend = dict(_ST["pending_xp"]); _ST["pending_xp"] = {}
        if pend: _save()
    if pend: _deliver([(u, n) for u, n in pend.items()])


def _recent(kind, uid, now=None):
    now = now or _now()
    return [t for t in _ST["xp_log"][kind].get(str(uid), []) if now - t < HOUR]


def capped(kind, uid):
    return len(_recent(kind, uid)) >= (TTT_CAP if kind == "ttt" else TRIVIA_CAP)


def _earn(kind, uid):
    """Anti-farm gate (call under _LOCK). True = this game pays XP and counts toward the hourly cap."""
    if capped(kind, uid): return False
    log = _recent(kind, uid); log.append(_now()); _ST["xp_log"][kind][str(uid)] = log
    return True


# =====================================================================  Discord edits (bot token, no interaction token)
def _edit(g, data):
    """Edit the game's message. Bot PATCH by message id; falls back to the in-memory interaction token."""
    try:
        if EDIT_HOOK: return EDIT_HOOK(g.get("ch"), g.get("mid"), data)
        import dapi
        if g.get("mid") and g.get("ch"):
            return dapi.req("PATCH", f"/channels/{g['ch']}/messages/{g['mid']}", data)
        tok = _TOKENS.get(g["id"])
        if tok: return dapi.req("PATCH", f"/webhooks/{dapi.APP}/{tok}/messages/@original", data)
    except Exception as e:
        print("games edit failed", type(e).__name__, str(e)[:120], flush=True)


def _capture_mid(kind, gid, inter):
    """After the first reply: remember the message id so timeouts can edit it later."""
    def go():
        try:
            if EDIT_HOOK: return
            import dapi
            m = dapi.req("GET", f"/webhooks/{dapi.APP}/{inter['token']}/messages/@original")
            with _LOCK:
                g = _ST[kind].get(gid)
                if g and m and m.get("id"): g["mid"] = str(m["id"]); _save()
        except Exception as e:
            print("games mid capture failed", type(e).__name__, flush=True)
    threading.Thread(target=go, daemon=True, name="games-mid").start()


# =====================================================================  TIC-TAC-TOE
LINES = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]
GROK = "grok"


def ttt_winner(b):
    """-> (mark, line) or (None, None)."""
    for ln in LINES:
        a, c, d = ln
        if b[a] and b[a] == b[c] == b[d]: return b[a], ln
    return None, None


def _find_win(b, mark):
    for ln in LINES:
        vals = [b[i] for i in ln]
        if vals.count(mark) == 2 and vals.count("") == 1: return ln[vals.index("")]
    return None


_MM = {}
def _minimax(b, turn, me):
    """Perfect-play value for `me` (+1 win, 0 draw, -1 loss) with `turn` to move. b is a tuple."""
    key = (b, turn, me)
    if key in _MM: return _MM[key]
    m, _ = ttt_winner(b)
    if m: v = 1 if m == me else -1
    elif all(b): v = 0
    else:
        other = "O" if turn == "X" else "X"
        vals = [_minimax(b[:i] + (turn,) + b[i + 1:], other, me) for i, c in enumerate(b) if not c]
        v = max(vals) if turn == me else min(vals)
    _MM[key] = v
    return v


def optimal_moves(b, mark):
    """All squares that keep the best achievable result for `mark` (who is to move)."""
    other = "O" if mark == "X" else "X"
    bt = tuple(b); scores = {}
    for i, c in enumerate(bt):
        if not c: scores[i] = _minimax(bt[:i] + (mark,) + bt[i + 1:], other, mark)
    best = max(scores.values())
    return [i for i, v in scores.items() if v == best]


def grok_move(b, rng=None, diff="medium", mark="O"):
    """Easy: always takes its own win, blocks an obvious human win 40% of the time, otherwise centre/corners/random.
    Medium / Hard: minimax-optimal 80% / 92% of the time (otherwise a random slip).
    Extreme: minimax-optimal 97% of the time (3% random slip) — Grok also moves first."""
    rng = rng or RNG
    diff = (diff or "medium").lower()
    empty = [i for i, v in enumerate(b) if not v]
    other = "O" if mark == "X" else "X"
    if diff == "extreme":
        if rng.random() < EXTREME_OPTIMAL: return rng.choice(optimal_moves(b, mark))
        return rng.choice(empty)
    if diff in GROK_MINIMAX:
        if rng.random() < GROK_MINIMAX[diff]: return rng.choice(optimal_moves(b, mark))
        return rng.choice(empty)
    w = _find_win(b, mark)
    if w is not None: return w
    if rng.random() < GROK_BLOCK.get("easy", 0.40):
        bl = _find_win(b, other)
        if bl is not None: return bl
    if rng.random() < 0.6:
        pref = [i for i in (4, 0, 2, 6, 8) if not b[i]]
        if pref: return pref[0] if 4 in pref else rng.choice(pref)
    return rng.choice(empty)


def grok_mark(g):
    return "X" if g["x"] == GROK else "O" if g["o"] == GROK else None


def _pname(uid): return "Grok 🤖" if uid == GROK else f"<@{uid}>"


def _ttt_amounts(g):
    """(win_xp, draw_xp) for this game."""
    if GROK in (g["x"], g["o"]):
        d = g.get("diff") or "medium"
        if d == "extreme": return EXTREME_TTT_XP["win"], EXTREME_TTT_XP["draw"]
        return TTT_DIFF_XP.get(d, TTT_DIFF_XP["medium"])
    return TTT_XP["human_win"], TTT_XP["human_draw"]


def _ttt_humans(g): return [u for u in (g["x"], g["o"]) if u != GROK]


def ttt_components(g, win_line=None):
    done = g["done"]
    rows = []
    for r in range(3):
        row = []
        for c in range(3):
            i = r * 3 + c; m = g["board"][i]
            style = 4 if m == "X" else 1 if m == "O" else 2
            if win_line and i in win_line: style = 3
            row.append({"type": 2, "custom_id": f"ttt:{g['id']}:{i}", "label": m or "\u200b", "style": style, "disabled": bool(done)})
        rows.append({"type": 1, "components": row})
    rows.append({"type": 1, "components": [{"type": 2, "custom_id": f"ttt:{g['id']}:f", "label": "Forfeit", "style": 2,
                                           "emoji": {"name": "🏳️"}, "disabled": bool(done)}]})
    return rows


def ttt_embed(g):
    vs_grok = GROK in (g["x"], g["o"])
    ext = g.get("diff") == "extreme"
    desc = f"❌ {_pname(g['x'])}  vs  ⭕ {_pname(g['o'])}"
    if vs_grok: desc += f"\n🎚️ Difficulty: **{(g.get('diff') or 'medium').title()}**" + (" 🔥 — Grok moves first!" if ext else "")
    if not g["done"]:
        who = g["x"] if g["turn"] == "X" else g["o"]
        desc += f"\n\n**Turn:** {'❌' if g['turn'] == 'X' else '⭕'} {_pname(who)}"
        color = 0x5865F2
    else:
        desc += f"\n\n{g.get('result', 'Game over')}"
        color = {"win": 0x2ECC71, "draw": 0x95A5A6}.get(g.get("kind"), 0xE74C3C)
    pay, drw = _ttt_amounts(g)
    fields = [{"name": "XP", "value": f"Win **+{pay}** • Draw **+{drw}** • {'vs Grok' if vs_grok else '1v1'}", "inline": True}]
    if g["done"] and g.get("xp_lines"):
        fields = [{"name": "XP earned", "value": "\n".join(g["xp_lines"]), "inline": True}]
    cap = g.get("capped") or []
    if cap:
        txt = CAP_NOTE if vs_grok else "\n".join(f"<@{u}>: {CAP_NOTE}" for u in cap)
        fields.append({"name": "⚠️ XP", "value": txt, "inline": False})
    return {"title": "❌⭕ Tic-Tac-Toe", "description": desc, "color": color, "fields": fields,
            "footer": {"text": "Grok • Ghost Squad 👻 • idle 5 min = game expires"}}


def _ttt_payload(g, win_line=None):
    return {"embeds": [ttt_embed(g)], "components": ttt_components(g, win_line), "allowed_mentions": {"parse": []}}


def _finish_ttt(g, kind, text, winner_uid=None, draw=False, pay=True):
    """Mark finished, settle XP under the caps (call under _LOCK). Returns list of (uid, xp) to deliver."""
    g.update(done=True, kind=kind, result=text, end=_now())
    pays, lines, cap_users = [], [], []
    if pay:
        win_xp, draw_xp = _ttt_amounts(g)
        if draw: cands = [(u, draw_xp) for u in _ttt_humans(g) if draw_xp > 0]
        elif winner_uid and winner_uid != GROK: cands = [(winner_uid, win_xp)]
        else: cands = []
        for u, amt in cands:
            if _earn("ttt", u): pays.append((u, amt)); lines.append(f"<@{u}> **+{amt} XP**")
            else: cap_users.append(u)
    g["xp_lines"] = lines
    g["capped"] = cap_users
    _TOKENS.pop(g["id"], None)
    return pays


def _prune_user_active(uid):
    return [g for g in _ST["ttt"].values() if not g["done"] and g.get("by") == uid]


def start_ttt(inter, reply, uid, opts):
    data = inter.get("data") or {}
    opp = str(opts.get("opponent") or "")
    diff = str(opts.get("difficulty") or "").lower()
    if diff not in ("easy", "medium", "hard", "extreme"): diff = "medium"
    ru = ((data.get("resolved") or {}).get("users") or {}).get(opp) or {}
    vs_grok = (not opp or opp == uid or bool(ru.get("bot")))
    if not vs_grok and opts.get("difficulty"):
        return reply(inter, eph("Difficulty only applies when you play Grok — leave `opponent` empty (or drop `difficulty`)."))
    ch = str(inter.get("channel_id") or "")
    with _LOCK:
        if _prune_user_active(uid):
            return reply(inter, eph("You already have a Tic-Tac-Toe game running. Finish it (or hit **Forfeit**) first!"))
        if vs_grok and diff == "extreme": x, o = GROK, uid    # Extreme: Grok is ❌ and opens right away
        elif vs_grok: x, o = uid, GROK
        else: x, o = uid, opp
        g = {"id": _gid(), "x": x, "o": o, "by": uid, "diff": diff if vs_grok else None, "board": [""] * 9, "turn": "X", "ch": ch,
             "mid": None, "done": False, "start": _now(), "last": _now(),
             "capped": [u for u in {uid, o if o != uid else x} - {GROK} if capped("ttt", u)]}
        if g["x"] == GROK:  # Grok takes the opening move immediately
            g["board"][grok_move(g["board"], diff=diff, mark="X")] = "X"; g["turn"] = "O"
        _ST["ttt"][g["id"]] = g
        _TOKENS[g["id"]] = inter.get("token")
        _save()
        payload = _ttt_payload(g)
    if not vs_grok:
        payload["content"] = f"<@{o}> — <@{uid}> challenged you to Tic-Tac-Toe! You're ⭕, they go first."
        payload["allowed_mentions"] = {"users": [o]}
    reply(inter, payload)
    _capture_mid("ttt", g["id"], inter)


def ttt_click(inter, reply, uid, gid, arg):
    """Returns after replying. Every path answers the click (component update or ephemeral)."""
    with _LOCK:
        g = _ST["ttt"].get(gid)
        if not g: return reply(inter, eph("That game isn't around anymore. Start a new one with `/tictactoe`!"))
        if g["done"]: return reply(inter, eph("That game is already over. Start a new one with `/tictactoe`!"))
        if uid not in (g["x"], g["o"]): return reply(inter, eph("You're not in this game — start your own with `/tictactoe`!"))
        mid = (inter.get("message") or {}).get("id")
        if mid and not g.get("mid"): g["mid"] = str(mid)
        if inter.get("token"): _TOKENS[gid] = inter["token"]
        pays, win_line = [], None
        if arg == "f":  # forfeit: opponent wins, no XP (stops forfeit farming)
            other = g["o"] if uid == g["x"] else g["x"]
            _finish_ttt(g, "forfeit", f"🏳️ {_pname(uid)} forfeited — {_pname(other)} wins!", pay=False)
        else:
            try: cell = int(arg)
            except Exception: cell = -1
            if not 0 <= cell <= 8: return reply(inter, eph("That's not a square."))
            me = "X" if uid == g["x"] else "O"
            if g["turn"] != me:
                return reply(inter, eph("It's not your turn yet!" if GROK not in (g["x"], g["o"]) else "Hold on — Grok is thinking!"))
            if g["board"][cell]: return reply(inter, eph("That square is taken — pick an empty one!"))
            g["board"][cell] = me; g["last"] = _now()
            pays, win_line = _after_move(g, uid)
            gm = grok_mark(g)
            if not g["done"] and gm:  # Grok answers in the same update: zero lag
                g["board"][grok_move(g["board"], diff=g.get("diff") or "medium", mark=gm)] = gm
                pays, win_line = _after_move(g, GROK)
        _save()
        payload = _ttt_payload(g, win_line)
    reply(inter, payload, typ=7)
    _pay(pays)


def _after_move(g, mover):
    """Check the board after `mover` played; finish or hand over the turn (under _LOCK)."""
    m, ln = ttt_winner(g["board"])
    if m:
        wu = g["x"] if m == "X" else g["o"]
        return _finish_ttt(g, "win", f"🏆 **{_pname(wu)} wins!**" if wu != GROK else "🤖 **Grok wins!** Better luck next time!", winner_uid=wu), ln
    if all(g["board"]):
        return _finish_ttt(g, "draw", "🤝 **It's a draw!**", draw=True), None
    g["turn"] = "O" if g["turn"] == "X" else "X"
    return [], None


def _expire_ttt(g):
    with _LOCK:
        if g["done"]: return
        _finish_ttt(g, "expired", "⏰ **Game expired** — nobody moved for 5 minutes.", pay=False)
        _save(); data = _ttt_payload(g)
    _edit(g, data)


# =====================================================================  TRIVIA
# (category, question, correct answer, [3 wrong answers])
BANK = [
    # ---- Fortnite
    ("Fortnite", "What company created Fortnite?", "Epic Games", ["Valve", "Activision", "Ubisoft"]),
    ("Fortnite", "In which year did Fortnite Battle Royale launch?", "2017", ["2015", "2016", "2018"]),
    ("Fortnite", "How many players start a standard Fortnite Battle Royale match?", "100", ["50", "75", "150"]),
    ("Fortnite", "What flying vehicle drops players onto the island?", "The Battle Bus", ["The Sky Cruiser", "The Drop Ship", "The Storm Jet"]),
    ("Fortnite", "What is Fortnite's in-game currency called?", "V-Bucks", ["F-Coins", "Robux", "Gold Bars"]),
    ("Fortnite", "Which animal-shaped piñata is filled with supplies and ammo?", "A llama", ["A unicorn", "A pig", "A cow"]),
    ("Fortnite", "What colour is the Legendary rarity in Fortnite?", "Orange", ["Purple", "Blue", "Green"]),
    ("Fortnite", "Which of these is NOT a building material in Fortnite?", "Glass", ["Wood", "Stone", "Metal"]),
    ("Fortnite", "What was the name of Travis Scott's 2020 in-game concert event?", "Astronomical", ["Rift Tour", "Fracture", "Showdown"]),
    ("Fortnite", "Peely, the popular Fortnite skin, is shaped like which fruit?", "A banana", ["A pear", "A pineapple", "A mango"]),
    ("Fortnite", "Who won the 2019 Fortnite World Cup Solo final at just 16 years old?", "Bugha", ["Ninja", "Tfue", "Mongraal"]),
    ("Fortnite", "How did the original Fortnite map end in October 2019?", "A black hole swallowed the island", ["A giant meteor hit it", "A flood washed it away", "A volcano erupted"]),
    ("Fortnite", "Which Marvel villain could players become with the Infinity Gauntlet in the 2018 limited-time mode?", "Thanos", ["Loki", "Ultron", "Red Skull"]),
    ("Fortnite", "What is the deadly shrinking circle in Fortnite Battle Royale called?", "The Storm", ["The Fog", "The Zone", "The Gas"]),
    ("Fortnite", "What is Fortnite's no-building mode called?", "Zero Build", ["Peaceful Mode", "Chill Mode", "No Build Lite"]),
    ("Fortnite", "What do you use to harvest wood, stone and metal?", "A pickaxe", ["A hammer", "A shovel", "A wrench"]),
    ("Fortnite", "Which letter does the 'Take the L' emote make?", "L", ["W", "X", "V"]),
    ("Fortnite", "In Fortnite: Save the World, what are the zombie-like enemies called?", "Husks", ["Walkers", "Ghouls", "Zombs"]),
    # ---- GTA
    ("GTA", "In which year was Grand Theft Auto V first released?", "2013", ["2011", "2014", "2015"]),
    ("GTA", "Which fictional state is GTA V set in?", "San Andreas", ["Leonida", "Liberty State", "Vice State"]),
    ("GTA", "Which of these is NOT one of GTA V's three playable characters?", "Niko Bellic", ["Michael De Santa", "Franklin Clinton", "Trevor Philips"]),
    ("GTA", "What is the name of Franklin's loyal Rottweiler in GTA V?", "Chop", ["Rex", "Bruno", "Max"]),
    ("GTA", "Which real-life city is GTA V's Los Santos based on?", "Los Angeles", ["Miami", "New York City", "Chicago"]),
    ("GTA", "What is GTA V's in-game parody of Facebook called?", "Lifeinvader", ["Bleeter", "Snapmatic", "Eyefind"]),
    ("GTA", "Where does Trevor Philips live in GTA V?", "Sandy Shores", ["Vinewood", "Del Perro", "Paleto Bay"]),
    ("GTA", "What is the name of GTA V's version of the Hollywood sign?", "The Vinewood Sign", ["The Los Santos Sign", "The Richman Sign", "The Del Perro Sign"]),
    ("GTA", "Which city is the setting of Grand Theft Auto III?", "Liberty City", ["Vice City", "San Fierro", "Los Santos"]),
    ("GTA", "Who is the main character of Grand Theft Auto IV?", "Niko Bellic", ["CJ", "Tommy Vercetti", "Claude"]),
    ("GTA", "Who is the main character of GTA: San Andreas?", "Carl 'CJ' Johnson", ["Tommy Vercetti", "Niko Bellic", "Franklin Clinton"]),
    ("GTA", "Who is the main character of GTA: Vice City?", "Tommy Vercetti", ["CJ", "Michael De Santa", "Luis Lopez"]),
    ("GTA", "Which fictional US state is GTA VI set in?", "Leonida", ["San Andreas", "Liberty State", "Carolina"]),
    ("GTA", "Who are the two main characters of GTA VI?", "Jason and Lucia", ["Michael and Franklin", "Tommy and Lance", "Niko and Roman"]),
    ("GTA", "Which city is the main hub of GTA VI?", "Vice City", ["Liberty City", "Los Santos", "San Fierro"]),
    ("GTA", "GTA VI launched on November 19, 2026 for which platforms?", "PS5 and Xbox Series X|S", ["PC and PS5", "Nintendo Switch 2 only", "Xbox One only"]),
    ("GTA", "Which studio makes the Grand Theft Auto games?", "Rockstar Games", ["Ubisoft", "Bethesda", "Epic Games"]),
    ("GTA", "In which month and year did the first GTA VI trailer arrive?", "December 2023", ["March 2022", "June 2024", "January 2025"]),
    # ---- Minecraft
    ("Minecraft", "Who created Minecraft?", "Markus 'Notch' Persson", ["Jens 'Jeb' Bergensten", "Gabe Newell", "Toby Fox"]),
    ("Minecraft", "In which year did Minecraft have its full official release?", "2011", ["2009", "2013", "2014"]),
    ("Minecraft", "Which company bought Mojang in 2014?", "Microsoft", ["Google", "Sony", "Electronic Arts"]),
    ("Minecraft", "Which mob sneaks up and explodes?", "Creeper", ["Zombie", "Skeleton", "Spider"]),
    ("Minecraft", "Which dimension do you reach through an obsidian portal?", "The Nether", ["The Aether", "The Void", "The Twilight Forest"]),
    ("Minecraft", "Which mob is the 'final boss' of The End?", "Ender Dragon", ["Wither", "Warden", "Elder Guardian"]),
    ("Minecraft", "How many diamonds do you need to craft a diamond pickaxe?", "3", ["2", "4", "5"]),
    ("Minecraft", "What is the minimum number of obsidian blocks for a Nether portal frame?", "10", ["8", "12", "14"]),
    ("Minecraft", "Which ore is needed to upgrade diamond gear to Netherite?", "Ancient Debris", ["Gold Ore", "Nether Quartz", "Glowstone"]),
    ("Minecraft", "Which mob drops Ender Pearls?", "Enderman", ["Blaze", "Ghast", "Shulker"]),
    ("Minecraft", "What do Minecraft villagers trade with you for goods?", "Emeralds", ["Gold ingots", "Diamonds", "Redstone"]),
    ("Minecraft", "What are the two classic default player skins?", "Steve and Alex", ["Steve and Eve", "Alex and Sam", "Notch and Jeb"]),
    ("Minecraft", "What causes Phantoms to start attacking you?", "Going several nights without sleeping", ["Mining diamonds", "Killing a bat", "Swimming at night"]),
    ("Minecraft", "Which character does Jack Black play in A Minecraft Movie (2025)?", "Steve", ["Alex", "Herobrine", "Notch"]),
    ("Minecraft", "In which biome does the Warden spawn?", "The Deep Dark", ["Lush Caves", "Dripstone Caves", "Nether Wastes"]),
    ("Minecraft", "Where can you find an Elytra?", "In End ships in End Cities", ["In villages", "In strongholds", "In bastions"]),
    ("Minecraft", "Which material is used to make circuits and machines?", "Redstone", ["Lapis Lazuli", "Glowstone", "Quartz"]),
    ("Minecraft", "What do you need to summon the Wither?", "Soul sand and 3 Wither Skeleton skulls", ["Obsidian and 2 diamonds", "Gold blocks and a pumpkin", "Netherite and 3 ender pearls"]),
    ("Minecraft", "What do you feed a wolf to tame it?", "Bones", ["Wheat", "Raw fish", "Apples"]),
    # ---- Roblox
    ("Roblox", "Who co-founded Roblox and serves as its CEO?", "David Baszucki", ["Markus Persson", "Tim Sweeney", "Reed Hastings"]),
    ("Roblox", "What is Roblox's in-game currency called?", "Robux", ["V-Bucks", "Minecoins", "Gems"]),
    ("Roblox", "Roblox games are scripted in Luau, which comes from which language?", "Lua", ["Python", "Ruby", "JavaScript"]),
    ("Roblox", "What free tool do creators use to build Roblox games?", "Roblox Studio", ["Roblox Builder", "Roblox Maker", "Studio Forge"]),
    ("Roblox", "Which Roblox game is all about cops versus robbers?", "Jailbreak", ["Adopt Me!", "Piggy", "Brookhaven"]),
    ("Roblox", "Which hit game lets you raise, trade and hatch pets?", "Adopt Me!", ["Tower of Hell", "Murder Mystery 2", "Blox Fruits"]),
    ("Roblox", "In which game do you build a house and work jobs?", "Welcome to Bloxburg", ["Jailbreak", "Piggy", "Tower of Hell"]),
    ("Roblox", "What does 'obby' mean on Roblox?", "Obstacle course", ["Oblivion mode", "Obsidian block", "Online lobby"]),
    ("Roblox", "Which game has you sail the seas and eat fruits to gain powers?", "Blox Fruits", ["Adopt Me!", "Brookhaven", "Jailbreak"]),
    ("Roblox", "Where is Roblox headquartered?", "San Mateo, California", ["Austin, Texas", "Seattle, Washington", "Miami, Florida"]),
    ("Roblox", "Roblox went public in 2021 under which stock ticker?", "RBLX", ["ROBX", "RBX", "BLOX"]),
    ("Roblox", "What sound did the classic Roblox avatar make when it died?", "Oof", ["Bruh", "Boom", "Ugh"]),
    ("Roblox", "In which year did Roblox officially launch?", "2006", ["2004", "2008", "2010"]),
    ("Roblox", "What is Roblox's monthly membership called?", "Roblox Premium", ["Roblox Plus", "Robux Club", "Roblox Gold"]),
    ("Roblox", "What are Roblox's annual community awards called?", "The Bloxy Awards", ["The RoGolds", "The Oofys", "The Blox Cups"]),
    ("Roblox", "Which Roblox horror series has you escaping a chasing pig character?", "Piggy", ["Doors", "Dead Rails", "Rainbow Friends"]),
    ("Roblox", "Which game has you climb a tower with no checkpoints?", "Tower of Hell", ["Adopt Me!", "Brookhaven", "Murder Mystery 2"]),
    ("Roblox", "Which game has Murderer, Sheriff and Innocent roles?", "Murder Mystery 2", ["Jailbreak", "Piggy", "Bloxburg"]),
]
BANK += [  # ---- EXTREME: obscure pro-level questions (difficulty tag "X")
    ("Fortnite", "Who won the 2019 Fortnite World Cup Duo final?", "Nyhrox & Aqua", ["Zayt & Mongraal", "Bugha & Tfue", "Ninja & Myth"]),
    ("Fortnite", "On what date did Fortnite Battle Royale launch?", "September 26, 2017", ["July 25, 2017", "December 14, 2017", "October 3, 2017"]),
    ("Fortnite", "What was Epic Games' original name when Tim Sweeney founded it in 1991?", "Potomac Computer Systems", ["Unreal Software", "Chair Entertainment", "Gears Interactive"]),
    ("Fortnite", "Fortnite moved to Unreal Engine 5 with which season?", "Chapter 4 Season 1", ["Chapter 3 Season 1", "Chapter 3 Season 4", "Chapter 2 Season 8"]),
    ("Fortnite", "Which of these is NOT a hero class in Fortnite: Save the World?", "Engineer", ["Soldier", "Constructor", "Outlander"]),
    ("GTA", "On what date did Grand Theft Auto V release on PC?", "April 14, 2015", ["January 27, 2015", "November 18, 2014", "March 24, 2015"]),
    ("GTA", "Which studio, originally called DMA Design, developed the first GTA in 1997?", "Rockstar North", ["Rockstar Leeds", "Rockstar Vienna", "Criterion Games"]),
    ("GTA", "In which year is GTA: Vice City set?", "1986", ["1984", "1988", "1980"]),
    ("GTA", "Who is Trevor's paranoid conspiracy-theorist associate in GTA V?", "Ron Jakowski", ["Wade Hebert", "Lester Crest", "Dave Norton"]),
    ("GTA", "What is the name of the prison Lucia was locked up in, in GTA VI?", "Leonida Penitentiary", ["Bolingbroke Penitentiary", "Fort Carson Federal", "Port Gellhorn Correctional"]),
    ("GTA", "Which of these is NOT one of the six regions of Leonida in GTA VI?", "Cayo Perico", ["Grassrivers", "Port Gellhorn", "Mount Kalaga"]),
    ("Minecraft", "What was Minecraft's early working title during development?", "Cave Game", ["Block Quest", "Craftworld", "Digger"]),
    ("Minecraft", "On what date did Minecraft's first public version (Classic) release?", "May 17, 2009", ["November 18, 2011", "December 20, 2010", "June 30, 2010"]),
    ("Minecraft", "Which Minecraft update introduced the Warden?", "1.19 The Wild Update", ["1.17 Caves & Cliffs", "1.18 Caves & Cliffs Part II", "1.20 Trails & Tales"]),
    ("Minecraft", "How much XP does the Ender Dragon drop the first time it's killed?", "12,000", ["500", "5,000", "20,000"]),
    ("Minecraft", "How much health does the Ender Dragon have?", "200 (100 hearts)", ["100 (50 hearts)", "300 (150 hearts)", "400 (200 hearts)"]),
    ("Minecraft", "What is the Overworld build height range in Minecraft 1.18 and later?", "-64 to 320", ["0 to 256", "-64 to 256", "0 to 320"]),
    ("Roblox", "What was Roblox's 2004 prototype originally called?", "DynaBlocks", ["BlockBuilder", "Robloxia", "Bloxel"]),
    ("Roblox", "Who co-founded Roblox with David Baszucki and passed away in 2013?", "Erik Cassel", ["Eric Cartwright", "Marcus Dahl", "Ethan Marsh"]),
    ("Roblox", "On what date did Roblox begin trading on the NYSE?", "March 10, 2021", ["June 17, 2021", "November 5, 2020", "February 1, 2022"]),
    ("Roblox", "Luau, Roblox's scripting language, is derived from which version of Lua?", "Lua 5.1", ["Lua 4.0", "Lua 5.3", "Lua 5.4"]),
    ("Roblox", "What was Roblox's old free daily currency, retired in 2017, called?", "Tix", ["Coins", "Studs", "Gems"]),
    ("Roblox", "Which name describes Roblox's classic six-part avatar rig?", "R6", ["R15", "R12", "R9"]),
]
# difficulty tag per question, aligned with BANK order: E(asy) M(edium) H(ard) X(treme). Per-category strings, then all X.
DIFF = ("EMEEEEMEHEMMMEMEEM"   # Fortnite 18
        "MEMMEHHMMEMMEEEMEH"    # GTA 18
        "EMMEEEEHMMEEMMMHEHE"   # Minecraft 19
        "MEMEEEEMEHHEMMHMMM"    # Roblox 18
        + "X" * 23)
assert len(DIFF) == len(BANK), (len(DIFF), len(BANK))
CAT_STYLE = {"All": ("🎮", 0xF1C40F), "Fortnite": ("🪂", 0x7D5FFF), "GTA": ("🚗", 0x2ECC71),
             "Minecraft": ("⛏️", 0x8B5E3C), "Roblox": ("🧱", 0xE74C3C)}
LETTERS = "ABCD"


DIFF_TAGS = {"easy": "E", "medium": "M", "hard": "MH", "extreme": "X"}  # Hard = Medium + Hard questions; no difficulty = E+M+H


def bank_ids(category="All", difficulty=None):
    tags = DIFF_TAGS.get((difficulty or "").lower(), "EMH")  # unspecified difficulty never includes the Extreme set
    return [i for i, q in enumerate(BANK) if DIFF[i] in tags and (category in (None, "", "All") or q[0] == category)]


def pick_question(channel, category="All", rng=None, difficulty=None):
    """Random question for the category/difficulty that this channel hasn't seen recently (under _LOCK)."""
    rng = rng or RNG
    pool = bank_ids(category, difficulty)
    seen = _ST["recent_q"].setdefault(str(channel), [])
    fresh = [i for i in pool if i not in seen]
    if not fresh:  # everything in this category was seen: forget those and start over
        for i in pool:
            while i in seen: seen.remove(i)
        fresh = pool
    i = rng.choice(fresh)
    seen.append(i); del seen[:-40]
    return i


def trivia_components(g, reveal=False):
    row = []
    picked = {a[0] for a in g["answers"].values()}
    for i in range(4):
        style = 1
        if reveal: style = 3 if i == g["correct"] else (4 if i in picked else 2)
        row.append({"type": 2, "custom_id": f"trivia:{g['id']}:{i}", "label": LETTERS[i], "style": style, "disabled": bool(reveal)})
    return [{"type": 1, "components": row}]


def _diff_badge(g):
    d = g.get("diff")
    return f"  •  {'🔥 ' if d == 'extreme' else ''}{d.title()}" if d else ""


def trivia_embed(g):
    emo, color = CAT_STYLE.get(g["cat"], CAT_STYLE["All"])
    opts = "\n".join(f"**{LETTERS[i]}**  {c}" for i, c in enumerate(g["choices"]))
    return {"title": f"{emo} Gaming Trivia — {BANK[g['q']][0]}" + _diff_badge(g), "color": 0xE74C3C if g.get("diff") == "extreme" else color,
            "description": f"**{BANK[g['q']][1]}**\n\n{opts}",
            "fields": [{"name": "⏱️ Time", "value": f"**{g.get('secs', TRIVIA_SECONDS)}s** — ends <t:{int(g['end'])}:R>", "inline": True},
                       {"name": "XP", "value": f"Correct **+{g.get('xp_solo', TRIVIA_XP_SOLO)}** • vs others **+{g.get('xp_multi', TRIVIA_XP_MULTI)}**", "inline": True}],
            "footer": {"text": "Grok • Ghost Squad 👻 • one answer each — nobody can see yours"}}


def trivia_result_embed(g):
    emo, color = CAT_STYLE.get(g["cat"], CAT_STYLE["All"])
    q = BANK[g["q"]]
    opts = "\n".join(f"{'✅' if i == g['correct'] else '▫️'} **{LETTERS[i]}**  {c}" for i, c in enumerate(g["choices"]))
    res = g.get("results") or {}
    lines = []
    for n, (u, secs, xp, capd) in enumerate(res.get("right", [])):
        medal = "🥇 " if n == 0 else "• "
        tail = f" **+{xp} XP**" if xp else (" _(hourly XP cap — for fun!)_" if capd else "")
        lines.append(f"{medal}<@{u}> — {secs:.1f}s{tail}" + (" ⚡ fastest" if n == 0 and len(res['right']) > 1 else ""))
    right = "\n".join(lines) or "Nobody got it this time!"
    emb = {"title": f"{emo} Gaming Trivia — {q[0]}" + _diff_badge(g), "color": 0xE74C3C if g.get("diff") == "extreme" else color,
           "description": f"**{q[1]}**\n\n{opts}\n\n🎯 Correct answer: **{LETTERS[g['correct']]}) {q[2]}**",
           "fields": [{"name": f"🏆 Got it right ({len(res.get('right', []))})", "value": right[:1000], "inline": False}],
           "footer": {"text": "Grok • Ghost Squad 👻 • /trivia for another round"}}
    wrong = res.get("wrong", [])
    if wrong: emb["fields"].append({"name": f"❌ Missed ({len(wrong)})", "value": " ".join(f"<@{u}>" for u in wrong)[:1000], "inline": False})
    return emb


def _active_trivia(channel):
    for g in _ST["trivia"].values():
        if not g["done"] and g["ch"] == str(channel): return g
    return None


def start_trivia(inter, reply, uid, opts):
    cat = opts.get("category") or "All"
    if cat not in CATEGORIES: cat = "All"
    diff = str(opts.get("difficulty") or "medium").lower()
    if diff not in ("easy", "medium", "hard", "extreme"): diff = "medium"
    if diff == "extreme":
        secs, xp_solo, xp_multi = EXTREME_TRIVIA["secs"], EXTREME_TRIVIA["solo"], EXTREME_TRIVIA["multi"]
    else:
        cfg = TRIVIA_DIFF[diff]
        secs, xp_solo, xp_multi = cfg["secs"], cfg["solo"], cfg["multi"]
    ch = str(inter.get("channel_id") or "")
    with _LOCK:
        act = _active_trivia(ch)
        if act:
            return reply(inter, eph(f"A trivia round is already running here — jump in and answer it! (ends <t:{int(act['end'])}:R>)"))
        wait = _ST["cooldown"].get(ch, 0) + TRIVIA_COOLDOWN - _now()
        if wait > 0:
            return reply(inter, eph(f"⏳ Trivia cooldown — next round in **{int(wait) + 1}s**."))
        qi = pick_question(ch, cat, difficulty=diff)
        q = BANK[qi]
        order = list(range(4)); RNG.shuffle(order)
        answers_all = [q[2]] + list(q[3])
        choices = [answers_all[i] for i in order]
        g = {"id": _gid(), "q": qi, "cat": cat, "diff": diff, "secs": secs, "xp_solo": xp_solo, "xp_multi": xp_multi,
             "choices": choices, "correct": order.index(0), "ch": ch, "mid": None,
             "answers": {}, "start": _now(), "end": _now() + secs, "done": False}
        _ST["trivia"][g["id"]] = g
        _TOKENS[g["id"]] = inter.get("token")
        _save()
        payload = {"embeds": [trivia_embed(g)], "components": trivia_components(g), "allowed_mentions": {"parse": []}}
    reply(inter, payload)
    _capture_mid("trivia", g["id"], inter)
    t = threading.Timer(g["secs"], finish_trivia, args=(g["id"],)); t.daemon = True
    with _LOCK: _TIMERS[g["id"]] = t
    t.start()


def trivia_click(inter, reply, uid, gid, arg):
    with _LOCK:
        g = _ST["trivia"].get(gid)
        if not g or g["done"] or _now() > g["end"] + 0.5:
            return reply(inter, eph("⏱️ This round has already ended!"))
        try: pick = int(arg)
        except Exception: pick = -1
        if not 0 <= pick <= 3: return reply(inter, eph("That's not an answer."))
        if uid in g["answers"]:
            return reply(inter, eph(f"You already locked in **{LETTERS[g['answers'][uid][0]]}** — no changes! Results in a few seconds..."))
        g["answers"][uid] = [pick, _now()]
        _save()
    reply(inter, eph(f"Locked in **{LETTERS[pick]}**! Results in a few seconds..."))


def finish_trivia(gid):
    """Timer callback (also called by the sweeper after a restart). Idempotent."""
    with _LOCK:
        g = _ST["trivia"].get(gid)
        if not g or g["done"]: return
        g["done"] = True
        t = _TIMERS.pop(gid, None)
        if t and t is not threading.current_thread(): t.cancel()
        ans = g["answers"]
        participants = len(ans)
        right = sorted(((u, a[1] - g["start"]) for u, a in ans.items() if a[0] == g["correct"]), key=lambda r: r[1])
        wrong = [u for u, a in ans.items() if a[0] != g["correct"]]
        xp_each = g.get("xp_multi", TRIVIA_XP_MULTI) if participants >= 2 else g.get("xp_solo", TRIVIA_XP_SOLO)
        pays, rows = [], []
        for u, secs in right:
            if _earn("trivia", u): pays.append((u, xp_each)); rows.append((u, max(0.0, secs), xp_each, False))
            else: rows.append((u, max(0.0, secs), 0, True))
        g["results"] = {"right": rows, "wrong": wrong}
        _ST["cooldown"][g["ch"]] = _now()
        _TOKENS.pop(gid, None)
        _save()
        data = {"embeds": [trivia_result_embed(g)], "components": trivia_components(g, reveal=True), "allowed_mentions": {"parse": []}}
    _edit(g, data)
    _pay(pays)


# =====================================================================  entry points used by interactions.py
def handle_command(inter, reply, uid, member, name, opts):
    if name == "tictactoe": return start_ttt(inter, reply, uid, opts)
    if name == "trivia": return start_trivia(inter, reply, uid, opts)


def handle_component(inter, reply, uid):
    """True if this button belongs to a game (and was answered)."""
    cid = (inter.get("data") or {}).get("custom_id") or ""
    if cid.startswith("ttt:") or cid.startswith("trivia:"):
        parts = cid.split(":")
        if len(parts) != 3:
            reply(inter, eph("Unknown game button.")); return True
        if parts[0] == "ttt": ttt_click(inter, reply, uid, parts[1], parts[2])
        else: trivia_click(inter, reply, uid, parts[1], parts[2])
        return True
    return False


def register():
    """Upsert only these two guild commands on The Ghost Community (POST upserts by name; others untouched)."""
    import dapi
    out = []
    for c in COMMANDS:
        r = dapi.req("POST", f"/applications/{dapi.APP}/guilds/{G}/commands", c, max_wait=10)
        out.append((r["name"], r["id"]))
    return out


# =====================================================================  sweeper
def sweep():
    now = _now()
    with _LOCK:
        idle = [g for g in _ST["ttt"].values() if not g["done"] and now - g["last"] > TTT_IDLE]
        late = [g["id"] for g in _ST["trivia"].values() if not g["done"] and now > g["end"] + 3]
    for g in idle: _expire_ttt(g)
    for gid in late: finish_trivia(gid)
    _retry_pending()
    with _LOCK:  # housekeeping
        for kind in ("ttt", "trivia"):
            for k in [k for k, g in _ST[kind].items() if g["done"] and now - g.get("end", g.get("last", now)) > 600]:
                _ST[kind].pop(k, None)
        for kind in ("ttt", "trivia"):
            log = _ST["xp_log"][kind]
            for u in list(log):
                log[u] = [t for t in log[u] if now - t < HOUR]
                if not log[u]: log.pop(u)
        _save()


def _loop():
    time.sleep(5)
    while True:
        try: sweep()
        except Exception as e: print("games sweep error", type(e).__name__, str(e)[:160], flush=True)
        time.sleep(15)


_started = False
def start():
    global _started
    if _started: return
    _started = True
    with _LOCK:
        global _ST
        _ST = _load()
    threading.Thread(target=_loop, daemon=True, name="games-sweep").start()
