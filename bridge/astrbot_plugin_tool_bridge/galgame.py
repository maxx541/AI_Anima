"""Read-only Galgame / visual-novel lookup (VNDB + Bangumi). Text only.

Fixed HTTPS hosts, no credentials, no redirects, bounded time and size. Image
URLs are never returned. Standalone so it can be tested without astrbot.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import ssl

import aiohttp

try:  # the bundled Python has no system CA path; use certifi when present
    import certifi

    _SSL = ssl.create_default_context(cafile=certifi.where())
except Exception:  # pragma: no cover
    _SSL = ssl.create_default_context()

VNDB_URL = "https://api.vndb.org/kana/vn"
BGM_URL = "https://api.bgm.tv/v0/search/subjects"
BGM_SUBJECT = "https://api.bgm.tv/v0/subjects/{}"
UA = "atri-tool-bridge/1.0 (private, read-only lookup)"
PER_SOURCE_TIMEOUT = 8
MAX_BYTES = 400_000
DESC_CHARS = 220

_BB_URL = re.compile(r"\[url=[^\]]*\](.*?)\[/url\]", re.S | re.I)
_BB_SPOILER = re.compile(r"\[spoiler\].*?\[/spoiler\]", re.S | re.I)
_BB_TAG = re.compile(r"\[/?[a-z]+(?:=[^\]]*)?\]", re.I)
_FROM = re.compile(r"\[From .*?\]", re.S | re.I)


def clean_text(text: str | None, limit: int = DESC_CHARS) -> str:
    if not text:
        return ""
    t = _BB_SPOILER.sub("", text)
    t = _BB_URL.sub(r"\1", t)
    t = _FROM.sub("", t)
    t = _BB_TAG.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit] + ("…" if len(t) > limit else "")


async def _read_json(resp: aiohttp.ClientResponse) -> Any:
    if resp.status != 200:
        raise RuntimeError(f"http {resp.status}")
    if (resp.content_length or 0) > MAX_BYTES:
        raise RuntimeError("response too large")
    chunks, total = [], 0
    async for chunk in resp.content.iter_chunked(65536):
        total += len(chunk)
        if total > MAX_BYTES:
            raise RuntimeError("response too large")
        chunks.append(chunk)
    body = b"".join(chunks)
    import json

    return json.loads(body.decode("utf-8", "replace"))


async def _vndb(session: aiohttp.ClientSession, query: str, limit: int) -> list[dict]:
    payload = {
        "filters": ["search", "=", query],
        "fields": (
            "title,alttitle,olang,released,rating,votecount,length_minutes,"
            "description,developers.name,platforms"
        ),
        "results": limit,
        "sort": "searchrank",
    }
    async with session.post(VNDB_URL, json=payload, allow_redirects=False) as r:
        data = await _read_json(r)
    out = []
    for v in data.get("results", [])[:limit]:
        out.append(
            {
                "source": "vndb",
                "id": v.get("id"),
                "title": v.get("title"),
                "altTitle": v.get("alttitle"),
                "released": v.get("released"),
                "rating100": v.get("rating"),
                "votes": v.get("votecount"),
                "lengthHours": (
                    round(v["length_minutes"] / 60, 1) if v.get("length_minutes") else None
                ),
                "developers": [d.get("name") for d in v.get("developers", [])][:3],
                "platforms": (v.get("platforms") or [])[:6],
                "summary": clean_text(v.get("description")),
                "url": f"https://vndb.org/{v.get('id')}",
            }
        )
    return out


async def _bangumi(session: aiohttp.ClientSession, query: str, limit: int) -> list[dict]:
    payload = {"keyword": query, "filter": {"type": [4]}}
    async with session.post(
        BGM_URL, params={"limit": limit}, json=payload, allow_redirects=False
    ) as r:
        data = await _read_json(r)
    out = []
    for s in data.get("data", [])[:limit]:
        rating = s.get("rating") or {}
        tags = [t.get("name") for t in (s.get("tags") or [])[:8] if t.get("name")]
        out.append(
            {
                "source": "bangumi",
                "id": s.get("id"),
                "title": s.get("name_cn") or s.get("name"),
                "originalTitle": s.get("name"),
                "released": s.get("date"),
                "score10": rating.get("score") or None,
                "rank": rating.get("rank") or None,
                "votes": rating.get("total"),
                "tags": tags,
                "nsfw": bool(s.get("nsfw")),
                "summary": clean_text(s.get("summary")),
                "url": f"https://bgm.tv/subject/{s.get('id')}",
            }
        )
    return out


async def lookup(query: str, limit: int = 3) -> dict[str, Any]:
    limit = max(1, min(limit, 5))
    timeout = aiohttp.ClientTimeout(total=PER_SOURCE_TIMEOUT)
    headers = {"User-Agent": UA, "Accept": "application/json"}
    async with aiohttp.ClientSession(
        timeout=timeout, headers=headers, connector=aiohttp.TCPConnector(ssl=_SSL)
    ) as session:
        results = await asyncio.gather(
            _vndb(session, query, limit),
            _bangumi(session, query, limit),
            return_exceptions=True,
        )
    vndb, bgm = results
    errors = {
        name: type(r).__name__
        for name, r in (("vndb", vndb), ("bangumi", bgm))
        if isinstance(r, BaseException)
    }
    return {
        "vndb": [] if isinstance(vndb, BaseException) else vndb,
        "bangumi": [] if isinstance(bgm, BaseException) else bgm,
        "errors": errors,
    }
