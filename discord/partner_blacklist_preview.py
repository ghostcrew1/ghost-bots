"""Preview PNGs for /partner-blacklist (sample data, nothing is sent)."""
import sys, json, re; sys.path.insert(0, "/data/discord")
import partner_blacklist as B, partners_preview as PV
from PIL import Image, ImageDraw

def clean(s):
    s = re.sub(r"<@!?(\d+)>", lambda m: "@" + {"222222222222222222": "CoolGuy", "333333333333333333": "StarServer_Owner", "1516119617980989466": "the Owner"}.get(m.group(1), "user"), s)
    s = re.sub(r"<t:(\d+):[a-zA-Z]>", "Dec 10, 2026", s)
    return s

def fix(e):
    e = json.loads(clean(json.dumps(e, ensure_ascii=False))); return e

def page(path, header, sub, cards):
    W = 900; img = Image.new("RGB", (W, 2400), (49, 51, 56)); d = ImageDraw.Draw(img)
    PV.text(img, d, 24, 16, header, 20, True, (255, 255, 255)); PV.text(img, d, 24, 46, sub, 13, False, (148, 155, 164))
    y = 78
    for emb, label in cards:
        y = PV.card(img, d, 24, y, W - 48, emb, [], label)
    img.crop((0, 0, W, y + 4)).save(path); return path

U1, U2 = "222222222222222222", "333333333333333333"
lst = {"title": "🚫 Partner Blacklist (2)", "color": B.COLOR_LIST,
       "description": f"**CoolGuy** (@coolguy) (<@{U1}>, `{U1}`) — <t:1796954975:d>\n📝 became a partner, posted our ad, then deleted it\n🌐 Cool Server\n\n"
                      f"**StarServer Owner** (@starsrv_owner) (<@{U2}>, `{U2}`) — <t:1796800000:d>\n📝 deleted our ad the day after partnering\n🌐 https://discord.gg/starsrv",
       "footer": {"text": "Ghost Squad 👻 • partners who posted our ad, then deleted it"}}
log = B.log_embed("add", U1, "1516119617980989466", "became a partner, posted our ad, then deleted it", "Cool Server",
                  ["removed the **🤝 Partners** role", "deleted 1 partner ad", "timed out in Ghost Squad for 5 days (until <t:1797386975:d>)",
                   "future partnership requests from them are auto-declined"], "CoolGuy")
logrm = B.log_embed("remove", U2, "1516119617980989466", "appealed: ad was deleted by a mod on their server by mistake", None,
                    ["they can send partnership requests again", "an active timeout is NOT lifted. Remove it by hand if needed"], "StarServer_Owner")
member = {"title": "📒 Record — CoolGuy", "color": 0x5865F2,
          "fields": [{"name": "📝 Staff notes (2)", "value":
                      "<t:1796900000:d> staff: friendly, active in voice\n<t:1796954975:d> the Owner: 🚫 Partner blacklist: ADDED by staff. Reason: became a partner, posted our ad, then deleted it. Server: Cool Server. timed out in Ghost Squad for 5 days (until <t:1797386975:d>)"}],
          "footer": {"text": "HQ /record • permanent member record"}}
public = {"title": "📋 Record — CoolGuy", "color": 0x5865F2,
          "description": "First joined: Dec 1, 2026\n\nClean record\n🚫 Partner blacklist: **Yes** (since <t:1796954975:d>)",
          "footer": {"text": "Public counts only • no punishment dates or reasons"}}
print(page("/workspace/partner_blacklist_list_preview.png", "Ghost HQ · /partner-blacklist list", "Only you can see this (ephemeral)",
           [(fix(lst), "List embed")]))
print(page("/workspace/partner_blacklist_log_preview.png", "#  🤝│partner-requests · Ghost HQ", "Log messages posted for add and remove, plus where it is recorded",
           [(fix(log), "HQ log: add"), (fix(logrm), "HQ log: remove"), (fix(member), "Member record (HQ /record)"), (fix(public), "Public record lookup (#📋│public-record)")]))
