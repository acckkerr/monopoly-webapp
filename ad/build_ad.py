# -*- coding: utf-8 -*-
import os, shutil, subprocess, random
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = r"C:\Users\sanechek\telegram_monopoly"
AD = os.path.join(ROOT, "ad")
os.makedirs(AD, exist_ok=True)
W, H = 1080, 1920
GOLD = (246, 205, 125, 255)
GOLD_SOFT = (255, 231, 176, 255)
WHITE = (242, 247, 242, 255)
DARK = (4, 18, 15, 255)
FONT_B = r"C:\Windows\Fonts\segoeuib.ttf"
FONT_BI = r"C:\Windows\Fonts\segoeuibl.ttf" if os.path.exists(r"C:\Windows\Fonts\segoeuibl.ttf") else FONT_B

SHOTS = {
    "lobby": r"C:\Users\sanechek\.cache\opencode\browser-exports\305d74b2a04a15c4931f401d8acb07c913d841d65dfbaabc75827e25243f93f2\a10f04c1-43dc-4f99-b326-52380fc33ddf\0\screenshot.png",
    "board": r"C:\Users\sanechek\.cache\opencode\browser-exports\305d74b2a04a15c4931f401d8acb07c913d841d65dfbaabc75827e25243f93f2\f57d3246-19c8-4e82-8fd7-08ea76a4228c\0\screenshot.png",
    "cases": r"C:\Users\sanechek\.cache\opencode\browser-exports\305d74b2a04a15c4931f401d8acb07c913d841d65dfbaabc75827e25243f93f2\e49315cb-beef-47b7-ae4e-8e11503dc54c\0\screenshot.png",
    "dice": r"C:\Users\sanechek\.cache\opencode\browser-exports\305d74b2a04a15c4931f401d8acb07c913d841d65dfbaabc75827e25243f93f2\3a15f825-8ea2-457a-9223-218cfee88d29\0\screenshot.png",
    "team": r"C:\Users\sanechek\.cache\opencode\browser-exports\305d74b2a04a15c4931f401d8acb07c913d841d65dfbaabc75827e25243f93f2\0b7c3adf-96d1-4807-aaf9-3cb17ff88ad9\0\screenshot.png",
}
for k, p in SHOTS.items():
    shutil.copyfile(p, os.path.join(AD, "shot-%s.png" % k))

random.seed(7)


def bg():
    im = Image.new("RGBA", (W, H))
    d = ImageDraw.Draw(im)
    top, bot = (4, 20, 16), (2, 8, 6)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for r in range(700, 0, -25):
        gd.ellipse((W // 2 - r, 40 - r, W // 2 + r, 40 + r), fill=(246, 205, 125, int(34 * (1 - r / 700))))
    glow = glow.filter(ImageFilter.GaussianBlur(70))
    im.alpha_composite(glow)
    parts = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(parts)
    for _ in range(70):
        x, y = random.randint(0, W), random.randint(0, H)
        r = random.choice([1, 1, 2, 2, 3, 4])
        a = random.randint(25, 130)
        pd.ellipse((x - r, y - r, x + r, y + r), fill=(246, 205, 125, a))
    parts = parts.filter(ImageFilter.GaussianBlur(1.4))
    im.alpha_composite(parts)
    vig = Image.new("L", (W, H), 0)
    vd = ImageDraw.Draw(vig)
    vd.ellipse((-W * 0.35, -H * 0.2, W * 1.35, H * 1.2), fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(160))
    black = Image.new("RGBA", (W, H), (0, 0, 0, 190))
    black.putalpha(Image.eval(vig, lambda v: 190 - int(v * 190 / 255)))
    im.alpha_composite(black)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((28, 28, W - 28, H - 28), radius=34, outline=(246, 205, 125, 60), width=2)
    return im


def wrap(d, text, font, maxw):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=font) <= maxw:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def caption(im, text, y, size=78, color=GOLD_SOFT, maxw=940, line_h=None, glow=GOLD):
    font = ImageFont.truetype(FONT_B, size)
    d = ImageDraw.Draw(im)
    lines = wrap(d, text, font, maxw)
    lh = line_h or int(size * 1.16)
    total = lh * len(lines)
    yy = y
    gl = Image.new("RGBA", im.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(gl)
    for ln in lines:
        w = gd.textlength(ln, font=font)
        gd.text(((W - w) / 2, yy), ln, font=font, fill=glow)
        yy += lh
    gl = gl.filter(ImageFilter.GaussianBlur(9))
    im.alpha_composite(gl)
    d = ImageDraw.Draw(im)
    yy = y
    for ln in lines:
        w = d.textlength(ln, font=font)
        d.text(((W - w) / 2 + 2, yy + 4), ln, font=font, fill=(0, 0, 0, 150))
        d.text(((W - w) / 2, yy), ln, font=font, fill=color)
        yy += lh
    return y + total


def card(im, img_path, cx, cy, maxw, maxh, radius=26):
    src = Image.open(img_path).convert("RGBA")
    k = min(maxw / src.width, maxh / src.height)
    w, h = int(src.width * k), int(src.height * k)
    src = src.resize((w, h), Image.LANCZOS)
    x, y = int(cx - w / 2), int(cy - h / 2)
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x - 6, y + 10, x + w + 6, y + h + 16), radius=radius + 6, fill=(0, 0, 0, 170))
    sh = sh.filter(ImageFilter.GaussianBlur(18))
    im.alpha_composite(sh)
    frame = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(frame).rounded_rectangle((x - 7, y - 7, x + w + 7, y + h + 7), radius=radius + 7, fill=(10, 34, 28, 245), outline=GOLD, width=3)
    im.alpha_composite(frame)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w, h), radius=radius, fill=255)
    im.paste(src, (x, y), mask)
    return (x, y, w, h)


def logo(im, cx, cy, size):
    lg = Image.open(os.path.join(ROOT, "logo.png")).convert("RGBA")
    lg.thumbnail((size, size), Image.LANCZOS)
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(glow)
    d.ellipse((cx - size * .55, cy - size * .55, cx + size * .55, cy + size * .55), fill=(246, 205, 125, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(40))
    im.alpha_composite(glow)
    im.alpha_composite(lg, (int(cx - lg.width / 2), int(cy - lg.height / 2)))


def dice(im, name, cx, cy, size):
    dd = Image.open(os.path.join(ROOT, "monopoly_dice", name + ".png")).convert("RGBA")
    dd.thumbnail((size, size), Image.LANCZOS)
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((cx - size * .45, cy - size * .35, cx + size * .45, cy + size * .45), fill=(246, 205, 125, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(34))
    im.alpha_composite(glow)
    im.alpha_composite(dd, (int(cx - dd.width / 2), int(cy - dd.height / 2)))


scenes = []

# 1. Хук
im = bg()
logo(im, W // 2, 150, 130)
dice(im, "dice-10-artifact", W // 2, 620, 430)
caption(im, "ДУМАЕШЬ, ЧТО СМОЖЕШЬ СТАТЬ МАГНАТОМ?", 950, 84)
caption(im, "40 ПОЛЕЙ · КЕЙСЫ · СКИНЫ · 2 НА 2", 1500, 40, (157, 181, 171, 255))
scenes.append(im)

# 2. Геймплей
im = bg()
logo(im, W // 2, 120, 96)
caption(im, "ПОКУПАЙ. СТРОЙ. ЗАРАБАТЫВАЙ.", 230, 74)
card(im, os.path.join(AD, "shot-board.png"), W // 2, 960, 640, 1030)
dice(im, "dice-07-ruby", 880, 1640, 230)
scenes.append(im)

# 3. Кейсы и скины
im = bg()
logo(im, W // 2, 120, 96)
caption(im, "СОБИРАЙ РЕДКИЕ ПРЕДМЕТЫ И СОЗДАВАЙ СВОЙ СТИЛЬ!", 200, 58)
card(im, os.path.join(AD, "shot-cases.png"), W // 2, 930, 600, 760)
for i, nm in enumerate(["dice-05-crystal", "dice-08-ice", "dice-09-holographic", "dice-10-artifact"]):
    dice(im, nm, 190 + i * 235, 1580, 185)
scenes.append(im)

# 4. Друзья и 2 на 2
team_src = Image.open(os.path.join(AD, "shot-team.png")).convert("RGBA")
tw_, th_ = team_src.size
team_crop = team_src.crop((int(tw_ * 0.28), int(th_ * 0.2), int(tw_ * 0.72), int(th_ * 0.8)))
team_crop.save(os.path.join(AD, "shot-team-crop.png"))
im = bg()
logo(im, W // 2, 120, 96)
caption(im, "ИГРАЙ С ДРУЗЬЯМИ И ДОКАЖИ, КТО ЗДЕСЬ ГЛАВНЫЙ!", 230, 72)
card(im, os.path.join(AD, "shot-team-crop.png"), W // 2, 1000, 620, 720)
caption(im, "КОМАНДНЫЙ РЕЖИМ 2 НА 2", 1610, 44, GOLD)
scenes.append(im)

# 5. Финал
im = bg()
logo(im, W // 2, 470, 380)
caption(im, "ТВОЯ ИМПЕРИЯ НАЧИНАЕТСЯ ЗДЕСЬ!", 900, 84)
caption(im, "ЗАХОДИ В ИГРУ И ИГРАЙ УЖЕ СЕЙЧАС!", 1240, 50, WHITE, 900)
d = ImageDraw.Draw(im)
pill = "ССЫЛКА В ШАПКЕ ПРОФИЛЯ"
f = ImageFont.truetype(FONT_B, 40)
tw = d.textlength(pill, font=f)
d.rounded_rectangle((W / 2 - tw / 2 - 34, 1580, W / 2 + tw / 2 + 34, 1668), radius=44, fill=(246, 205, 125, 30), outline=GOLD, width=2)
d.text(((W - tw) / 2, 1598), pill, font=f, fill=GOLD_SOFT)
scenes.append(im)

for i, s in enumerate(scenes, 1):
    s.convert("RGB").save(os.path.join(AD, "scene-%d.png" % i), quality=95)
print("scenes:", len(scenes))

# --- монтаж ---
ff = r"C:\Users\sanechek\AppData\Roaming\Python\Python314\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe"
inputs = []
for i in range(1, 6):
    inputs += ["-loop", "1", "-t", "6", "-i", os.path.join(AD, "scene-%d.png" % i)]
inputs += ["-stream_loop", "-1", "-i", os.path.join(AD, "music.wav")]
zoom = "zoompan=z='min(zoom+0.0006,1.05)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=180:s=1080x1920:fps=30"
fc = []
for i in range(5):
    fc.append("[%d:v]%s,format=yuv420p[v%d]" % (i, zoom, i))
fc.append("[v0][v1]xfade=transition=fade:duration=0.5:offset=5.5[x1]")
fc.append("[x1][v2]xfade=transition=fade:duration=0.5:offset=11.0[x2]")
fc.append("[x2][v3]xfade=transition=fade:duration=0.5:offset=16.5[x3]")
fc.append("[x3][v4]xfade=transition=fade:duration=0.5:offset=22.0[x4]")
fc.append("[x4]fade=t=in:st=0:d=0.4,fade=t=out:st=27:d=1[vv]")
fc.append("[5:a]afade=t=in:st=0:d=0.6,afade=t=out:st=26.5:d=1.5,volume=0.85[a]")
cmd = [ff, "-y", "-hide_banner"] + inputs + ["-filter_complex", ";".join(fc), "-map", "[vv]", "-map", "[a]",
       "-t", "28", "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "192k", os.path.join(AD, "monopoly-tiktok.mp4")]
r = subprocess.run(cmd, capture_output=True, text=True)
print("ffmpeg rc:", r.returncode)
print((r.stderr or "")[-700:])
