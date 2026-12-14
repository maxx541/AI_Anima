"""Render a VNDB info card as PNG. VNDB only, no credentials, bounded.

The cover is drawn ONLY when VNDB rates it fully safe (image.sexual == 0 and
image.violence == 0) and it comes from t.vndb.org. Otherwise a text
placeholder is drawn. Tags come from the "content" category only, spoiler
level 0. Standalone (no astrbot import) so it can be tested directly.
"""

from __future__ import annotations

import asyncio
import io
import os
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
from PIL import Image, ImageDraw, ImageFont

try:
    import certifi

    _SSL = ssl.create_default_context(cafile=certifi.where())
except Exception:  # pragma: no cover
    _SSL = ssl.create_default_context()

VNDB_URL = "https://api.vndb.org/kana/vn"
UA = "atri-tool-bridge/1.0 (private, read-only lookup)"
TIMEOUT = 8
MAX_JSON = 400_000
MAX_COVER = 800_000
FONT_DIR = Path(os.environ.get("TOOLBRIDGE_FONT_DIR", r"C:\Windows\Fonts"))
FONT_FILES = ("NotoSansTC-VF.ttf", "NotoSansJP-VF.ttf", "meiryo.ttc", "mingliu.ttc")

PLATFORMS = {
    "win": "Windows", "and": "Android", "ios": "iOS", "swi": "Switch", "ps4": "PS4",
    "ps5": "PS5", "ps3": "PS3", "psv": "PS Vita", "psp": "PSP", "lin": "Linux",
    "mac": "macOS", "xxb": "Xbox", "web": "Web", "drc": "Dreamcast", "sat": "Saturn",
    "dos": "DOS", "fmt": "FM Towns", "p98": "PC-98", "psx": "PS1",
}

BG, PANEL, INK, MUTED, ACCENT = (250, 247, 243), (255, 255, 255), (40, 36, 48), (120, 112, 128), (214, 96, 120)


class CardError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Card:
    png: bytes
    title: str
    vndb_id: str
    cover_drawn: bool
    others: list[str]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for name in FONT_FILES:
        p = FONT_DIR / name
        if p.exists():
            try:
                f = ImageFont.truetype(str(p), size)
                if bold:
                    try:
                        f.set_variation_by_name("Bold")
                    except Exception:
                        pass
                return f
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int, max_lines: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in text.replace("\n", " "):
        if draw.textlength(cur + ch, font=font) <= width:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
            if len(lines) == max_lines:
                break
    else:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
    if len(lines) == max_lines and "".join(lines) != text.replace("\n", " "):
        lines[-1] = lines[-1][:-1] + "…"
    return [ln for ln in lines if ln]


async def _json(resp: aiohttp.ClientResponse) -> Any:
    if resp.status != 200:
        raise CardError("upstream_error", f"vndb http {resp.status}")
    buf, total = [], 0
    async for chunk in resp.content.iter_chunked(65536):
        total += len(chunk)
        if total > MAX_JSON:
            raise CardError("upstream_error", "response too large")
        buf.append(chunk)
    import json

    return json.loads(b"".join(buf).decode("utf-8", "replace"))


async def _search(session: aiohttp.ClientSession, query: str) -> list[dict]:
    payload = {
        "filters": ["search", "=", query],
        "fields": (
            "title,alttitle,released,rating,votecount,length_minutes,"
            "developers.name,platforms,image.url,image.sexual,image.violence,"
            "tags.name,tags.rating,tags.spoiler,tags.category"
        ),
        "results": 4,
        "sort": "searchrank",
    }
    async with session.post(VNDB_URL, json=payload, allow_redirects=False) as r:
        data = await _json(r)
    return data.get("results", [])


async def _cover(session: aiohttp.ClientSession, vn: dict) -> Image.Image | None:
    img = vn.get("image") or {}
    url = img.get("url") or ""
    if img.get("sexual") != 0 or img.get("violence") != 0:
        return None
    if not url.startswith("https://t.vndb.org/"):
        return None
    try:
        async with session.get(url, allow_redirects=False) as r:
            if r.status != 200 or (r.content_length or 0) > MAX_COVER:
                return None
            chunks, total = [], 0
            async for chunk in r.content.iter_chunked(65536):
                total += len(chunk)
                if total > MAX_COVER:
                    return None
                chunks.append(chunk)
            body = b"".join(chunks)
        return Image.open(io.BytesIO(body)).convert("RGB")
    except Exception:
        return None


# Tags containing any of these are never drawn (keeps cards all-ages in tone).
TAG_BLOCK = (
    "sex", "virgin", "nud", "rape", "incest", "loli", "shota", "bdsm", "fetish",
    "pregnan", "prostitut", "breast", "panty", "underwear", "bondage", "ntr",
    "cheating", "erotic", "masturb", "harem sex", "slave", "torture", "gore",
)


def _tags(vn: dict, n: int = 8) -> list[str]:
    ts = [
        t for t in vn.get("tags", [])
        if t.get("category") == "cont" and t.get("spoiler") == 0
        and not any(b in t["name"].lower() for b in TAG_BLOCK)
    ]
    ts.sort(key=lambda t: -(t.get("rating") or 0))
    return [t["name"] for t in ts[:n]]


def _chip(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, font: ImageFont.FreeTypeFont) -> int:
    w = int(draw.textlength(text, font=font)) + 24
    draw.rounded_rectangle((x, y, x + w, y + 34), radius=17, fill=(247, 232, 237))
    draw.text((x + 12, y + 4), text, font=font, fill=(150, 60, 85))
    return w + 8


def render(vn: dict, cover: Image.Image | None, comment: str, others: list[str]) -> bytes:
    W, PAD = 980, 36
    f_title, f_sub, f_body, f_small = _font(36, True), _font(22), _font(24), _font(19)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    cov_w, cov_h = 300, 420
    tx = PAD + cov_w + 32
    tw = W - tx - PAD

    title_main = vn.get("alttitle") or vn.get("title") or "?"
    title_sub = vn.get("title") if vn.get("alttitle") else ""
    t_lines = _wrap(probe, title_main, f_title, tw, 2)
    comment = comment.strip()[:120]
    c_lines = _wrap(probe, comment, f_body, W - 2 * PAD - 48, 4) if comment else []

    rating = vn.get("rating")
    votes = vn.get("votecount")
    length = vn.get("length_minutes")
    devs = "、".join(d["name"] for d in vn.get("developers", [])[:3]) or "—"
    plats = " / ".join(PLATFORMS.get(p, p) for p in (vn.get("platforms") or [])[:6]) or "—"

    comment_h = (60 + 34 * len(c_lines)) if c_lines else 0
    others_h = 34 if others else 0
    H = PAD + max(cov_h, 330) + 28 + comment_h + others_h + 54
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((PAD - 12, PAD - 12, W - PAD + 12, H - PAD + 12), radius=24, fill=PANEL)

    # cover
    if cover:
        c = cover.copy()
        c.thumbnail((cov_w, cov_h))
        img.paste(c, (PAD, PAD))
        d.rounded_rectangle((PAD - 1, PAD - 1, PAD + c.width, PAD + c.height), radius=4, outline=(225, 220, 228))
    else:
        d.rounded_rectangle((PAD, PAD, PAD + cov_w, PAD + cov_h), radius=12, fill=(240, 236, 242))
        d.text((PAD + cov_w // 2, PAD + cov_h // 2), "NO COVER", font=f_sub, fill=MUTED, anchor="mm")

    y = PAD
    for ln in t_lines:
        d.text((tx, y), ln, font=f_title, fill=INK)
        y += 46
    if title_sub:
        for ln in _wrap(probe, title_sub, f_sub, tw, 1):
            d.text((tx, y), ln, font=f_sub, fill=MUTED)
            y += 32
    y += 14
    rows = [
        ("品牌", devs),
        ("發售", vn.get("released") or "—"),
        ("平台", plats),
        ("時長", f"約 {length / 60:.0f} 小時" if length else "—"),
        ("VNDB", f"{rating / 10:.2f} / 10（{votes} 票）" if rating else "尚無評分"),
    ]
    for k, v in rows:
        d.text((tx, y), k, font=f_small, fill=ACCENT)
        for ln in _wrap(probe, str(v), f_body, tw - 90, 1):
            d.text((tx + 90, y - 3), ln, font=f_body, fill=INK)
        y += 38

    # tags
    y = max(y + 6, PAD + 420 - 40) if False else y + 6
    cx = tx
    for tg in _tags(vn):
        w = int(probe.textlength(tg, font=f_small)) + 32
        if cx + w > W - PAD:
            cx, y = tx, y + 42
        cx += _chip(d, cx, y, tg, f_small)
    y_bottom = max(PAD + max(cov_h, 330), y + 44) + 28

    if c_lines:
        top = y_bottom
        d.rounded_rectangle((PAD, top, W - PAD, top + comment_h - 8), radius=16, fill=(253, 241, 245))
        d.text((PAD + 24, top + 14), "亞托莉的感想", font=f_small, fill=ACCENT)
        yy = top + 48
        for ln in c_lines:
            d.text((PAD + 24, yy), ln, font=f_body, fill=INK)
            yy += 34
        y_bottom = top + comment_h
    if others:
        d.text((PAD, y_bottom), "其他候選：" + " ｜ ".join(others)[:70], font=f_small, fill=MUTED)
    d.text((W - PAD, H - PAD - 6), f"vndb.org/{vn.get('id')}", font=f_small, fill=MUTED, anchor="rs")

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


async def make_card(query: str) -> Card:
    timeout = aiohttp.ClientTimeout(total=TIMEOUT)
    headers = {"User-Agent": UA, "Accept": "application/json"}
    async with aiohttp.ClientSession(
        timeout=timeout, headers=headers, connector=aiohttp.TCPConnector(ssl=_SSL)
    ) as s:
        try:
            results = await _search(s, query)
        except CardError:
            raise
        except Exception as exc:
            raise CardError("upstream_error", type(exc).__name__) from exc
        if not results:
            raise CardError("not_found", "no results")
        vn = results[0]
        cover = await _cover(s, vn)
    others = [(r.get("alttitle") or r.get("title") or "")[:24] for r in results[1:3]]
    png = await asyncio.to_thread(render, vn, cover, "", others)
    return Card(png, vn.get("alttitle") or vn.get("title") or "card", vn.get("id", ""), cover is not None, others)
