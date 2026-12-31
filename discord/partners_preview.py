"""Preview PNG of the #🤝│partners requirements post and an HQ request card (sample data, nothing is sent)."""
import sys; sys.path.insert(0, "/data/discord")
import re
from PIL import Image, ImageDraw, ImageFont
import partners as P

POP = "/data/discord/fonts/Poppins"
EMOJI = "/data/discord/fonts/NotoColorEmoji.ttf"
DJ = "/data/discord/fonts/dejavu/"
_ec = {}
RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u267E]")


def F(sz, bold=False):
    try: return ImageFont.truetype(f"{POP}/{'Poppins-SemiBold' if bold else 'Poppins-Regular'}.ttf", sz)
    except Exception: return ImageFont.truetype(DJ + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), sz)


def emo(ch, px):
    k = (ch, px)
    if k not in _ec:
        try:
            c = Image.new("RGBA", (136, 128), (0, 0, 0, 0)); ImageDraw.Draw(c).text((4, 0), ch, font=ImageFont.truetype(EMOJI, 109), embedded_color=True)
            b = c.getbbox(); cr = c.crop(b); _ec[k] = cr.resize((px, max(1, int(cr.size[1] * px / cr.size[0]))), Image.Resampling.LANCZOS)
        except Exception: _ec[k] = None
    return _ec[k]


def text(img, d, x, y, s, sz=15, bold=False, fill=(219, 222, 225)):
    font = F(sz, bold); fb = ImageFont.truetype(DJ + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), sz)
    i = 0; cx = x
    while i < len(s):
        ch = s[i]
        if ch in "\ufe0f\u200b": i += 1; continue
        if RE.match(ch):
            im = emo(ch, sz + 3)
            if im: img.paste(im, (int(cx), int(y)), im); cx += im.size[0] + 2
            i += 1; continue
        use = font
        try:
            if ch != " " and (font.getmask(ch).size[0] < 2 or 0x2500 <= ord(ch) <= 0x257F): use = fb
        except Exception: use = fb
        d.text((cx, y), ch, font=use, fill=fill); cx += d.textlength(ch, font=use); i += 1
    return cx


def wrap(d, s, sz, width, bold=False):
    out = []
    for para in s.split("\n"):
        cur = ""
        for w in para.split(" "):
            t = (cur + " " + w).strip()
            if text_w(d, t, sz, bold) > width and cur: out.append(cur); cur = w
            else: cur = t
        out.append(cur)
    return out


def text_w(d, s, sz, bold=False):
    return d.textlength(RE.sub("MM", s.replace("\ufe0f", "")), font=F(sz, bold))


def md(s): return re.sub(r"\*\*|\[([^\]]+)\]\([^)]+\)", lambda m: m.group(1) or "", s)


def card(img, d, x, y, w, emb, comps, label):
    text(img, d, x, y, label, 13, False, (148, 155, 164)); y += 26
    start = y
    # measure
    h = 16
    fields = emb.get("fields", [])
    lay = []
    inner = w - 52
    lay.append(("title", wrap(d, md(emb["title"]), 17, inner, True)))
    if emb.get("description"): lay.append(("desc", wrap(d, md(emb["description"]), 14, inner)))
    for f in fields:
        lay.append(("fname", [md(f["name"])])); lay.append(("fval", wrap(d, md(f["value"]), 14, inner)))
    foot = emb.get("footer", {}).get("text", "")
    for k, ls in lay: h += len(ls) * (24 if k == "title" else 21 if k != "fname" else 22) + (6 if k in ("title", "desc", "fval") else 0)
    h += 30 + (54 if comps else 8)
    d.rounded_rectangle((x, y, x + w, y + h), radius=8, fill=(43, 45, 49)); d.rectangle((x, y, x + 6, y + h), fill=emb["color"] and ((emb["color"] >> 16) & 255, (emb["color"] >> 8) & 255, emb["color"] & 255))
    cy = y + 14
    for k, ls in lay:
        for ln in ls:
            if k == "title": text(img, d, x + 22, cy, ln, 17, True, (255, 255, 255)); cy += 24
            elif k == "fname": text(img, d, x + 22, cy, ln, 14, True, (255, 255, 255)); cy += 22
            else: text(img, d, x + 22, cy, ln, 14, False, (219, 222, 225)); cy += 21
        if k in ("title", "desc", "fval"): cy += 6
    text(img, d, x + 22, cy + 4, foot, 12, False, (148, 155, 164)); cy += 30
    bx = x + 22
    for c in (comps[0]["components"] if comps else []):
        lab = ("  " + c["label"]) if True else c["label"]
        wd = int(text_w(d, "XX " + c["label"], 14, True)) + 36
        col = {1: (88, 101, 242), 3: (36, 128, 70), 4: (218, 55, 60), 5: (78, 80, 88)}[c["style"]]
        d.rounded_rectangle((bx, cy, bx + wd, cy + 36), radius=6, fill=col)
        text(img, d, bx + 16, cy + 8, c["emoji"]["name"] + " " + c["label"], 14, True, (255, 255, 255)); bx += wd + 10
    return y + h + 24


def render(path="/workspace/partner_preview.png"):
    sample = {"id": "003", "user_id": "424242424242424242", "username": "alex_gamer", "claimed_name": "Cool Gamers", "claimed_members": 150,
              "description": "A friendly gaming server for Fortnite and Minecraft fans. Weekly game nights and a clips channel.",
              "code": "coolgamers", "resolved_name": "Cool Gamers", "members": 148, "online": 41, "badges": ["Community"],
              "permanent": True, "nsfw": False, "status": "pending", "created_at": "2026-12-05T21:30:00+00:00"}
    W = 940; img = Image.new("RGB", (W, 1500), (49, 51, 56)); d = ImageDraw.Draw(img)
    text(img, d, 24, 16, "#  🤝│partners", 20, True, (255, 255, 255)); text(img, d, 24, 46, "Ghost Squad 👻 · ▬▬ INFO ▬▬ · members can read, only Grok can post · 📌 pinned", 13, False, (148, 155, 164))
    y = card(img, d, 24, 80, W - 48, P.requirements_embed(), P.requirements_components(), "Pinned requirements post (Squad)")
    text(img, d, 24, y + 8, "#  🤝│partner-requests", 20, True, (255, 255, 255)); text(img, d, 24, y + 38, "Ghost HQ · ▬▬ STAFF ▬▬ · Owner + Admins only", 13, False, (148, 155, 164))
    y = card(img, d, 24, y + 70, W - 48, P.request_embed(sample), P.request_components(sample), "Request card (HQ)")
    img = img.crop((0, 0, W, y + 6)); img.save(path); return path


if __name__ == "__main__":
    print(render())
