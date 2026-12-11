#!/usr/bin/env python3
"""Legacy AutoMod spam-alert poll.

Live spam, mention, link, and invite filtering is done by Grok Enforcer in
spam_filter.py (same warn / strike / timeout ladder and strikes.json).
This script is kept so health_check can compile it; running it is a no-op
because Discord AutoMod is off and no new type-24 alerts are posted.
"""
import sys as _s; _s.path.insert(0, '/data/discord'); import quiet  # server-wide mute switch

if __name__ == "__main__":
    print("spam_strikes.py is retired; Grok Enforcer (spam_filter.py) handles this live.")
    raise SystemExit(0)
import bot_env; bot_env.inherit_discord_tokens()
import json, os, urllib.request, datetime
G="1465029066401779815"; ALERTS="1577838639394721892"; WARN_CH="1577838639394721892"  # TGC 🔒 Bot System #🚨automod-alerts (AutoMod alerts must stay in TGC)
STATE="/data/discord/strikes.json"
SPAM_RULES={"Grok • Block spam","Block Mention Spam"}
H={"Authorization":"Bot "+os.environ["DISCORD_BOT_TOKEN"],"Content-Type":"application/json","User-Agent":"GhostBot (local, 1.0)"}
def req(m,u,b=None):
    r=urllib.request.Request("https://discord.com/api/v10"+u,method=m,headers=H,data=json.dumps(b).encode() if b else None)
    d=urllib.request.urlopen(r).read(); return json.loads(d) if d else None
st=json.load(open(STATE)) if os.path.exists(STATE) else {"last":None,"strikes":{}}
st.setdefault("strikes", {}); st.setdefault("events", [])
q=f"/channels/{ALERTS}/messages?limit=100"+(f"&after={st['last']}" if st["last"] else "")
msgs=sorted(req("GET",q),key=lambda m:int(m["id"]))
if st["last"] is None:  # first run: baseline only
    st["last"]=msgs[-1]["id"] if msgs else "0"; json.dump(st,open(STATE,"w")); print("baselined"); raise SystemExit
acted=0
for m in msgs:
    st["last"]=m["id"]
    if m.get("type")!=24: continue
    f={e["name"]:e["value"] for e in (m.get("embeds") or [{}])[0].get("fields",[])}
    if f.get("rule_name") not in SPAM_RULES: continue
    user_id=m["author"]["id"]
    if user_id in ("1572385649699328010",): continue
    try:
        if {"1477990595736899634","1572407906169782353","1572425132310401125"} & set(req("GET",f"/guilds/{G}/members/{user_id}").get("roles",[])): continue
    except Exception: pass
    prev=st["strikes"].get(user_id,0)
    prev_n=(prev["n"] if isinstance(prev, dict) else prev)
    # 📒 A rejoiner's permanent record still counts: strikes already on record, and any earlier kick/ban/timeout,
    # mean they never restart at a fresh first warning.
    try:
        import member_records as MR
        rs=MR.summary(user_id); prev_n=max(prev_n, rs["counts"]["strike"])
        if prev_n==0 and rs["severe"]: prev_n=1
    except Exception: pass
    n=prev_n+1
    st["strikes"][user_id]=n; acted+=1
    now=datetime.datetime.now(datetime.timezone.utc).isoformat()
    ev={"user":user_id,"strike":n,"at":now,"action":"warn"}
    ch=f.get("channel_id")
    if n==1:
        if ch: req("POST",f"/channels/{ch}/messages",{"content":f"⚠️ <@{user_id}>, this is your warning: no spamming. Next time is a 1-hour timeout, and it goes up an hour each time after that.","allowed_mentions":{"users":[user_id]}})
    else:
        hours=n-1
        until=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=hours)).isoformat()
        req("PATCH",f"/guilds/{G}/members/{user_id}",{"communication_disabled_until":until})
        req("POST",f"/channels/{ALERTS}/messages",{"content":f"⏱️ <@{user_id}> got a {hours}-hour timeout for spamming again (strike {n}).","allowed_mentions":{"parse":[]}})
        ev["action"]="timeout"; ev["hours"]=hours
        try:
            import sys; sys.path.insert(0,"/data/discord"); import admin_log
            admin_log.log_ban(f"⏱️ **Timeout** — <@{user_id}> got a {hours}-hour timeout from the spam filter (strike {n}).",admin_log.ORANGE)
        except Exception: pass
    st["events"].append(ev)
    try:
        import member_records as MR
        MR.add(user_id,"strike",f"spam filter strike {n}","Grok (AutoMod spam filter)",source="bot")
        if ev["action"]=="timeout": MR.add(user_id,"timeout",f"spam filter strike {n}","Grok (AutoMod spam filter)",source="bot",duration=f"{ev['hours']}h")
    except Exception as e: print("member record write failed",type(e).__name__)
json.dump(st,open(STATE,"w")); print(f"actions {acted}")
