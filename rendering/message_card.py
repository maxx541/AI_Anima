#!/usr/bin/env python3
"""message_card.py -- render a Discord-style message card PNG.

Circular avatar + display name + timestamp + message text on Discord's
dark background, so a bot can quote/show a message as an image in
channels where plain text quoting is awkward.

Usage:
  message_card.py --name <display name> --text <message> --out card.png
                  [--avatar <image file or https URL>] [--time <label>]
                  [--width 1080]

Fonts are NOT bundled (licensing): point CARD_FONT / CARD_FONT_BOLD at
your own CJK-capable TTF/TTC, or drop fonts/body.ttf + fonts/bold.ttf
next to this script. Without any font file the PIL default bitmap font
is used (ugly, but renders). Needs Pillow (pip install Pillow).
"""
import argparse, io, os, sys, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
BG = (49, 51, 56)          # Discord dark chat background
NAME_FG = (242, 243, 245)
TIME_FG = (148, 155, 164)
TEXT_FG = (219, 222, 225)


def load_font(bold, size):
    from PIL import ImageFont
    env = os.environ.get("CARD_FONT_BOLD" if bold else "CARD_FONT")
    path = env or str(HERE / "fonts" / ("bold.ttf" if bold else "body.ttf"))
    candidates = [path,
                  "/usr/share/fonts/opentype/noto/NotoSansCJK-%s.ttc"
                  % ("Bold" if bold else "Regular"),
                  "/usr/share/fonts/truetype/noto/NotoSansCJK-%s.ttc"
                  % ("Bold" if bold else "Regular")]
    for cand in candidates:
        try:
            return ImageFont.truetype(cand, size)
        except OSError:
            continue
    try:
        raise OSError(path)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def fetch_avatar(src, size):
    from PIL import Image, ImageDraw, ImageOps
    if src.startswith(("http://", "https://")):
        req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=20).read()
        img = Image.open(io.BytesIO(raw))
    else:
        img = Image.open(src)
    av = ImageOps.fit(img.convert("RGB"), (size, size))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size, size], fill=255)
    return av, mask


def render(name, text, out_path, avatar=None, time_label="", width=1080):
    from PIL import Image, ImageDraw
    W, PAD, AV = width, 48, 96
    # Strip emoji/symbols most CJK fonts cannot render (tofu boxes).
    text = "".join(ch for ch in text
                   if ord(ch) < 0x1F000 and ch not in "️‍")
    f_text = load_font(False, 42)
    tmp = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    max_w = W - PAD - (PAD + AV + 28)
    lines = []
    for para in text.split("\n"):
        cur = ""
        for ch in para:
            if tmp.textlength(cur + ch, font=f_text) > max_w and cur:
                lines.append(cur); cur = ch
            else:
                cur += ch
        lines.append(cur)
    lines = lines[:20]
    H = PAD + 52 + len(lines) * 58 + PAD
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    if avatar:
        try:
            av, mask = fetch_avatar(avatar, AV)
            img.paste(av, (PAD, PAD), mask)
        except Exception:
            d.ellipse([PAD, PAD, PAD + AV, PAD + AV], fill=(88, 101, 242))
    else:
        d.ellipse([PAD, PAD, PAD + AV, PAD + AV], fill=(88, 101, 242))
    x = PAD + AV + 28
    d.text((x, PAD), name, font=load_font(True, 40), fill=NAME_FG)
    if time_label:
        nx = x + d.textlength(name, font=load_font(True, 40)) + 18
        d.text((nx, PAD + 10), time_label, font=load_font(False, 30),
               fill=TIME_FG)
    y = PAD + 52
    for ln in lines:
        d.text((x, y), ln, font=f_text, fill=TEXT_FG)
        y += 58
    img.save(out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--text", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--avatar", default=None, help="image file or https URL")
    ap.add_argument("--time", default="", help="timestamp label, free text")
    ap.add_argument("--width", type=int, default=1080)
    a = ap.parse_args()
    render(a.name, a.text, a.out, a.avatar, a.time, a.width)
    print(a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
