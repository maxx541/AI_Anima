"""Fetch ONE small Bilibili audio file with fixed-argument subprocesses.

Why this exists: Bilibili's CDN answers a plain (non-Range) GET with 403/567,
which is what the Python HTTP clients inside yt-dlp and the bili_player plugin
send. A Range request with the Bilibili Referer works. So: yt-dlp only RESOLVES
the direct audio URL (no download), and curl.exe downloads it with
``-r 0-`` (open Range), Referer and a browser User-Agent.

Safety: argv lists only (never a shell); the only caller-controlled values are a
regex-validated BV id and a bounded page number. No credentials are read.
Standalone (no astrbot import) so it can be tested directly.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

# External programs: set the env var to a full path, or leave unset to use PATH.
YTDLP = os.environ.get("TOOLBRIDGE_YTDLP") or shutil.which("yt-dlp") or "yt-dlp"
CURL = os.environ.get("TOOLBRIDGE_CURL") or shutil.which("curl") or "curl"
FFMPEG = os.environ.get("TOOLBRIDGE_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
REFERER = "https://www.bilibili.com/"
# 92 kbps, then 66 kbps, then any m4a, then any audio (all small; 186 kbps is
# deliberately NOT preferred so 8 minutes stays under the size cap).
FORMAT = "30232/30216/ba[ext=m4a]/ba"
BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
ALLOWED_HOST_SUFFIXES = (".bilivideo.com", ".akamaized.net", ".hdslb.com", ".bilivideo.cn")
MAX_ATTEMPTS = 3


class FetchError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FetchedAudio:
    path: Path
    title: str
    uploader: str
    duration_sec: int
    size_bytes: int


async def _run(argv: list[str], timeout: float) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.DEVNULL,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:  # timeout or cancellation: never leave a child behind
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace")


def _host_ok(url: str) -> bool:
    m = re.match(r"^https://([A-Za-z0-9.-]+)(?::\d+)?/", url)
    return bool(m) and m.group(1).lower().endswith(ALLOWED_HOST_SUFFIXES)


async def resolve(bvid: str, page: int) -> tuple[int, str, str, str]:
    """Return (duration_sec, title, uploader, audio_url) via yt-dlp (no download)."""
    argv = [
        YTDLP, "--ignore-config", "--no-warnings", "--no-playlist",
        "-f", FORMAT,
        "--print", "%(duration)s", "--print", "%(title)s",
        "--print", "%(uploader)s", "--print", "urls",
        f"https://www.bilibili.com/video/{bvid}?p={page}",
    ]
    code, out = await _run(argv, 20)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if code != 0 or len(lines) < 4:
        raise FetchError("resolve_failed", "could not resolve audio")
    try:
        duration = int(float(lines[0]))
    except ValueError:
        raise FetchError("resolve_failed", "no duration") from None
    url = lines[-1]
    if not _host_ok(url):
        raise FetchError("resolve_failed", "unexpected audio host")
    return duration, lines[1][:120], lines[2][:60], url


async def fetch_audio(
    bvid: str,
    page: int,
    workdir: Path,
    *,
    max_bytes: int,
    max_seconds: int,
    min_seconds: int = 0,
    budget_seconds: float,
) -> FetchedAudio:
    if not BVID_RE.fullmatch(bvid) or not (1 <= page <= 50):
        raise FetchError("bad_args", "invalid bvid/page")
    deadline = time.monotonic() + budget_seconds
    workdir.mkdir(parents=True, exist_ok=True)
    last = "download_failed"
    for _ in range(MAX_ATTEMPTS):
        left = deadline - time.monotonic()
        if left < 6:
            break
        try:
            duration, title, uploader, url = await resolve(bvid, page)
        except FetchError as exc:
            last = exc.code  # transient resolve failure: retry within budget
            continue
        if duration < min_seconds:
            raise FetchError("too_short", f"shorter than {min_seconds} seconds")
        if duration > max_seconds:
            raise FetchError("too_long", f"longer than {max_seconds // 60} minutes")
        dest = workdir / f"{secrets.token_hex(8)}.part"
        left = deadline - time.monotonic()
        argv = [
            CURL, "-s", "-L", "--max-redirs", "2", "--proto", "=https",
            "--max-time", str(int(max(5, min(left, 30)))),
            "--max-filesize", str(max_bytes),
            "-A", UA, "-e", REFERER, "-r", "0-",
            "-o", str(dest), "-w", "%{http_code}", url,
        ]
        try:
            code, out = await _run(argv, max(6, min(left, 32)))
            status = out.strip()[-3:]
            ok = status in ("200", "206") and dest.exists()
            if ok:
                size = dest.stat().st_size
                with dest.open("rb") as fh:
                    head = fh.read(12)
                if size > max_bytes or head[4:8] != b"ftyp":
                    ok = False
                    last = "bad_file"
                else:
                    final = dest.with_suffix(".m4a")
                    dest.replace(final)
                    return FetchedAudio(final, title, uploader, duration, size)
            else:
                last = f"http_{status or 'err'}"
        finally:
            if dest.exists():
                try:
                    dest.unlink()
                except OSError:
                    pass
    raise FetchError("download_failed", last)


async def to_ogg(src: Path, dst: Path, timeout: float = 20) -> None:
    """Transcode to Ogg/Opus (Discord voice-message format). Fixed argv, no shell."""
    argv = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-vn", "-map_metadata", "-1", "-c:a", "libopus", "-b:a", "64k",
        "-ar", "48000", "-ac", "1", "-f", "ogg", str(dst),
    ]
    try:
        code, _ = await _run(argv, timeout)
    except asyncio.TimeoutError:
        dst.unlink(missing_ok=True)
        raise FetchError("convert_failed", "ogg conversion timed out") from None
    if code != 0 or not dst.exists() or dst.stat().st_size == 0:
        dst.unlink(missing_ok=True)
        raise FetchError("convert_failed", "ogg conversion failed")
