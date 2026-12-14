#!/usr/bin/env python3
"""Render diary prose to notebook-style PNG (reusable template).

Usage: render_diary.py <date> <text_file> <out.png> [--title NAME]
Text file: prose paragraphs separated by blank lines; wrapped here.
Fonts are NOT bundled (licensing/size): put your own CJK handwriting-ish
fonts in diary/fonts/ or point DIARY_FONT / DIARY_PUNCT_FONT at them.
DIARY_FONT = body font; DIARY_PUNCT_FONT = thinner punctuation font
(optional; falls back to the body font). Without any font file the PIL
default bitmap font is used (ugly, but renders). Needs Pillow.
"""
import os, sys, textwrap
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

args = [a for a in sys.argv[1:] if not a.startswith("--")]
title_name = os.environ.get("DIARY_TITLE", "日記")
if "--title" in sys.argv:
    title_name = sys.argv[sys.argv.index("--title") + 1] + "的日記"
date, text_path, out = args[0], args[1], args[2]
_HERE = Path(__file__).parent
FONT = os.environ.get("DIARY_FONT") or str(_HERE / "fonts" / "body.ttf")
PUNCT_FONT = os.environ.get("DIARY_PUNCT_FONT") or str(_HERE / "fonts" / "punct.ttf")


def load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()
raw = open(text_path, encoding="utf-8").read().strip()
paras = [p.replace("\n", "") for p in raw.split("\n\n") if p.strip()]
lines = []
for p in paras:
    lines += textwrap.wrap(p, width=19)
    lines.append("")
if lines and lines[-1] == "":
    lines.pop()

W, H = 1080, 1400
PER_PAGE = 14
pages = [lines[i:i + PER_PAGE] for i in range(0, len(lines), PER_PAGE)]
for pi, page in enumerate(pages):
    img = Image.new("RGB", (W, H), (250, 244, 224))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W - 1, H - 1], outline=(214, 196, 160), width=6)
    font_title = load_font(FONT, 54)
    font = load_font(FONT, 44)
    font_punct = load_font(PUNCT_FONT if Path(PUNCT_FONT).exists() else FONT, 40)
    ink = (58, 48, 40)
    suffix = f"（{pi + 1}/{len(pages)}）" if len(pages) > 1 else ""
    d.text((90, 70), f"{date} {title_name}{suffix}",
           font=font_title, fill=ink)
    d.line([(70, 40), (70, H - 40)], fill=(220, 150, 140), width=3)
    top, lh = 200, 78
    for i, line in enumerate(page):
        y = top + i * lh
        d.line([(40, y + 56), (W - 40, y + 56)],
               fill=(176, 196, 214), width=2)
        if line:
            x = 100
            for ch in line:
                f = font_punct if ch in "，。、！？：；「」『』（）…" else font
                dy = 10 if f is font_punct else 0
                d.text((x, y + dy), ch, font=f, fill=ink)
                x += d.textlength(ch, font=font)
    page_out = out if pi == 0 else out.replace(".png", f"-p{pi + 1}.png")
    img.save(page_out)
    print(page_out)
