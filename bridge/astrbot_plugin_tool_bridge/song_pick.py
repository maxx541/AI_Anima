"""Deterministic ranking of Bilibili search hits for "play this song".

Pure functions, no I/O, no LLM. Only titles are available at search time, so
this prefers titles that contain the query and look like the song itself, and
pushes down live / cover / instrumental / remix / long-loop style uploads.
Duration is checked later when the audio is resolved.
"""

from __future__ import annotations

import re

# Each hit lowers the score. Matched case-insensitively as substrings.
BAD_WORDS = (
    "live", "现场", "現場", "翻唱", "cover", "dj", "remix", "伴奏", "钢琴", "鋼琴",
    "吉他", "合唱", "混剪", "手书", "手書", "reaction", "反应", "反應", "教学", "教學",
    "谱", "譜", "演奏", "串烧", "串燒", "循环", "循環", "小时", "小時", "ai ", "ai翻",
    "鬼畜", "变速", "變速", "加速", "降调", "降調", "女声版", "男声版", "纯音乐", "純音樂",
)
GOOD_WORDS = ("原曲", "原唱", "official", "mv", "pv", "歌词", "歌詞", "完整版", "op", "ed", "插入曲", "ost")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def score(query: str, title: str, index: int) -> float:
    q, t = _norm(query), _norm(title)
    s = 0.0
    compact_q = q.replace(" ", "")
    if compact_q and compact_q in t.replace(" ", ""):
        s += 5
    for token in q.split():
        if token and token in t:
            s += 2
    for w in BAD_WORDS:
        if w in t and w not in q:  # asking for "live" explicitly cancels the penalty
            s -= 4
    for w in GOOD_WORDS:
        if w in t and w not in q:
            s += 1
    return s - 0.1 * index  # Bilibili's own relevance order breaks ties


def relevant(query: str, title: str) -> bool:
    """A hit must share the query (or one of its words) with the title."""
    q, t = _norm(query), _norm(title)
    if q.replace(" ", "") in t.replace(" ", ""):
        return True
    return any(tok and tok in t for tok in q.split())


def rank(query: str, candidates: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """candidates: [(bvid, title)] in search order. Returns best first.

    Hits whose title shares nothing with the query are dropped, so a nonsense
    query yields an empty list instead of an unrelated video.
    """
    scored = [
        (score(query, title, i), i, bvid, title)
        for i, (bvid, title) in enumerate(candidates)
        if relevant(query, title)
    ]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [(bvid, title) for _, _, bvid, title in scored]
