#!/usr/bin/env python3
"""Helper kick/ban/timeout requests in #mod-requests; only the Owner's ✅/❌ reaction executes or denies."""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

import bot_env; bot_env.inherit_discord_tokens()
import json, os, re, urllib.error, urllib.request, urllib.parse
from datetime import datetime, timedelta, timezone

G="1465029066401779815"; A="https://discord.com/api/v10"; MARK="1516119617980989466"
TEST="1572421845968224266"  # test.ghost.community — unbannable/protected
ROLES_ALLOWED={"1572407907427815599","1572407906169782353","1477990595736899634"}  # Helper, Moderator, Admin
STATE="/data/discord/mod_requests.json"
PROTECTED={MARK, TEST}
CMD_RE=re.compile(r"^!(kick|ban|timeout|suspend)\s+<@!?(\d+)>\s*(.*)$", re.S|re.I)
DUR_RE=re.compile(r"^(\d+)\s*([mhd])\b\s*(.*)$", re.I)
MIN_SECS, MAX_SECS = 60, 28*86400
UNIT_SECS={"m":60,"h":3600,"d":86400}

def parse_command(content):
    mt=CMD_RE.match((content or "").strip())
    if not mt: return None
    raw=mt.group(1).lower()
    act="timeout" if raw=="suspend" else raw
    target=mt.group(2)
    rest=(mt.group(3) or "").strip()
    if act!="timeout":
        return {"action":act,"target":target,"reason":(rest or "No reason given")[:400]}
    secs,label,reason=parse_duration(rest)
    return {"action":act,"target":target,"reason":reason,"duration_secs":secs,"duration_label":label}

def parse_duration(rest):
    rest=(rest or "").strip()
    mt=DUR_RE.match(rest)
    if not mt:
        return 600, "10m", (rest or "No reason given")[:400]
    n=int(mt.group(1)); unit=mt.group(2).lower()
    reason=(mt.group(3).strip() or "No reason given")[:400]
    raw=n*UNIT_SECS[unit]
    secs=max(MIN_SECS, min(raw, MAX_SECS))
    if raw==secs:
        label=f"{n}{unit}"
    elif secs==MAX_SECS:
        label="28d"
    else:
        label="1m"
    return secs, label, reason

def iso_timeout_until(duration_secs):
    return (datetime.now(timezone.utc)+timedelta(seconds=int(duration_secs))).strftime("%Y-%m-%dT%H:%M:%S.000Z")

def main():
    H={"Authorization":"Bot "+os.environ["DISCORD_BOT_TOKEN"],"Content-Type":"application/json","User-Agent":"GhostBot (local, 1.0)"}
    def req(m,u,b=None,extra=None):
        try:
            import names
            b=names.maybe_annotate_request(m,u,b)
        except Exception:
            pass
        h=dict(H); h.update(extra or {})
        r=urllib.request.Request(A+u,method=m,headers=h,data=json.dumps(b).encode() if b is not None else None)
        d=urllib.request.urlopen(r).read(); return json.loads(d) if d else None
    st=json.load(open(STATE)); C=st["channel"]
    # 1) new requests
    msgs=sorted(req("GET",f"/channels/{C}/messages?limit=100&after={st['last']}"),key=lambda m:int(m["id"]))
    new=0
    for m in msgs:
        st["last"]=m["id"]
        if m["author"].get("bot"): continue
        parsed=parse_command(m["content"])
        if not parsed: continue
        mem=req("GET",f"/guilds/{G}/members/{m['author']['id']}")
        if not ROLES_ALLOWED & set(mem["roles"]): continue
        act,target,reason=parsed["action"],parsed["target"],parsed["reason"]
        if target in PROTECTED: continue
        desc=f"**Target:** <@{target}>\n**Requested by:** <@{m['author']['id']}>\n"
        if act=="timeout":
            desc+=f"**Duration:** {parsed['duration_label']}\n"
        desc+=f"**Reason:** {reason}\n\nThe Owner: react ✅ to approve or ❌ to deny."
        card=req("POST",f"/channels/{C}/messages",{"content":f"<@{MARK}> new request","allowed_mentions":{"users":[MARK]},
          "embeds":[{"title":f"⚖️ {act.title()} request","color":0xE67E22,"description":desc}]})
        for e in ("✅","❌"): req("PUT",f"/channels/{C}/messages/{card['id']}/reactions/{urllib.parse.quote(e)}/@me")
        rec={"action":act,"target":target,"by":m["author"]["id"],"reason":reason}
        if act=="timeout":
            rec["duration_secs"]=parsed["duration_secs"]
            rec["duration_label"]=parsed["duration_label"]
        st["pending"][card["id"]]=rec
        try:
            dm=req("POST","/users/@me/channels",{"recipient_id":MARK})
            extra=f" for {parsed['duration_label']}" if act=="timeout" else ""
            req("POST",f"/channels/{dm['id']}/messages",{"content":f"⚖️ New {act} request{extra} for <@{target}> in Ghost Squad 👻: https://discord.com/channels/{G}/{C}/{card['id']} (react ✅ or ❌ there)"})
        except Exception: pass
        try:
            import admin_log
            extra=f" for {parsed['duration_label']}" if act=="timeout" else ""
            admin_log.log_ban(
                f"⚖️ **Mod request** — <@{m['author']['id']}> requested a {act}{extra} on <@{target}>.\nReason: {reason}",
                admin_log.ORANGE,
            )
        except Exception: pass
        new+=1
    # 2) decisions by the Owner
    done=0
    for cid,p in list(st["pending"].items()):
        def reacted(e):
            us=req("GET",f"/channels/{C}/messages/{cid}/reactions/{urllib.parse.quote(e)}?limit=100")
            return any(u["id"]==MARK for u in us)
        try:
            yes,no=reacted("✅"),reacted("❌")
        except urllib.error.HTTPError: st["pending"].pop(cid); continue
        if not (yes or no): continue
        audit={"X-Audit-Log-Reason":urllib.parse.quote(f"Approved by the Owner; requested by {p['by']}: {p['reason']}"[:500])}
        if yes and not no:
            try:
                if p["action"]=="kick":
                    req("DELETE",f"/guilds/{G}/members/{p['target']}",extra=audit)
                    out=f"✅ Approved: <@{p['target']}> was kicked."
                elif p["action"]=="timeout":
                    secs=int(p.get("duration_secs") or 600)
                    label=p.get("duration_label") or "10m"
                    req("PATCH",f"/guilds/{G}/members/{p['target']}",{"communication_disabled_until":iso_timeout_until(secs)},extra=audit)
                    out=f"✅ Approved: <@{p['target']}> was timed out for {label}."
                else:
                    req("PUT",f"/guilds/{G}/bans/{p['target']}",{},extra=audit)
                    out=f"✅ Approved: <@{p['target']}> was banned."
            except urllib.error.HTTPError as e: out=f"⚠️ Approved, but Discord refused ({e.code})."
        else: out=f"❌ Denied: no action taken on <@{p['target']}>."
        req("POST",f"/channels/{C}/messages",{"content":out,"message_reference":{"message_id":cid},"allowed_mentions":{"parse":[]}})
        try:
            import admin_log
            act=p["action"]; extra=f" for {p.get('duration_label')}" if act=="timeout" and p.get("duration_label") else ""
            if yes and not no:
                admin_log.log_ban(
                    f"✅ **Mod request approved** — the Owner approved a {act}{extra} on <@{p['target']}> (requested by <@{p['by']}>).\nReason: {p.get('reason') or 'No reason given'}",
                    admin_log.GREEN,
                )
            else:
                admin_log.log_ban(
                    f"❌ **Mod request denied** — the Owner denied a {act}{extra} on <@{p['target']}> (requested by <@{p['by']}>). No action taken.",
                    admin_log.GREY,
                )
        except Exception: pass
        st["pending"].pop(cid); done+=1
    json.dump(st,open(STATE,"w")); print(f"new {new}, decided {done}, pending {len(st['pending'])}")

if __name__=="__main__":
    main()
