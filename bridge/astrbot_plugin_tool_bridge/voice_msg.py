"""Turn a short audio clip into a Discord voice-message-ready .ogg (Opus).

Standalone (no astrbot import). Discord voice messages need ONE .ogg attachment
plus duration_secs and a base64 waveform (256 points, 0-255) in the attachment
metadata, with flags=8192 and empty content. The bridge only prepares the file
and the numbers; the Discord entry point (monitor) does the actual sending.

Safety: input is sniffed by magic bytes (mp3/m4a/ogg/wav), size- and
duration-capped, converted by ffmpeg with a timeout and no shell, and the
original bytes are never executed or interpreted beyond ffprobe/ffmpeg.
"""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

FFMPEG = os.environ.get("TOOLBRIDGE_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = os.environ.get("TOOLBRIDGE_FFPROBE") or shutil.which("ffprobe") or "ffprobe"

MAX_INPUT_BYTES = 1024 * 1024
MAX_SECONDS = 60.0
WAVE_POINTS = 256
OPUS_BITRATE = "48k"
STEP_TIMEOUT = 25


class VoiceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class VoiceResult:
    path: Path
    duration_secs: float
    waveform_b64: str
    size_bytes: int


def sniff(head: bytes) -> str | None:
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    if head[:4] == b"OggS":
        return "audio/ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    return None


async def _run(cmd: list[str], *, want_stdout: bool = False) -> bytes:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if want_stdout else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise VoiceError("dependency_unavailable", "ffmpeg/ffprobe not available") from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), STEP_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        raise VoiceError("timeout", "audio conversion took too long") from None
    if proc.returncode != 0:
        raise VoiceError("bad_audio", "audio could not be decoded")
    return out or b""


def waveform_from_pcm(raw: bytes, points: int = WAVE_POINTS) -> bytes:
    """Peak amplitude per bucket, scaled to 0-255 (s16le mono samples)."""
    n = len(raw) // 2
    if n == 0:
        return b""
    samples = struct.unpack("<%dh" % n, raw[: n * 2])
    chunk = max(1, n // points)
    out = bytearray()
    for i in range(points):
        seg = samples[i * chunk : (i + 1) * chunk]
        if not seg:
            break
        out.append(min(255, int(max(abs(x) for x in seg) / 32768 * 255)))
    return bytes(out)


async def make_voice_message(data: bytes, workdir: Path) -> VoiceResult:
    if len(data) > MAX_INPUT_BYTES:
        raise VoiceError("audio_too_large", "input audio exceeds 1 MiB")
    if sniff(data[:12]) is None:
        raise VoiceError("bad_audio", "audio must be mp3, m4a, ogg or wav")
    workdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workdir) as td:
        src = Path(td) / "in.bin"
        dst = Path(td) / "voice.ogg"
        src.write_bytes(data)
        probe = await _run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(src)],
            want_stdout=True,
        )
        try:
            duration = float(probe.decode("ascii", "ignore").strip())
        except ValueError:
            raise VoiceError("bad_audio", "audio has no readable duration") from None
        if duration <= 0:
            raise VoiceError("bad_audio", "audio has no duration")
        if duration > MAX_SECONDS:
            raise VoiceError("audio_too_long", f"audio longer than {int(MAX_SECONDS)} seconds")
        await _run(
            [FFMPEG, "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "48000",
             "-c:a", "libopus", "-b:a", OPUS_BITRATE, "-f", "ogg", str(dst)]
        )
        pcm = await _run(
            [FFMPEG, "-v", "error", "-i", str(dst), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
            want_stdout=True,
        )
        wave = waveform_from_pcm(pcm)
        if not wave:
            raise VoiceError("bad_audio", "audio is silent or empty")
        final = workdir / f"voice_{os.getpid()}_{id(data) & 0xFFFFFF:x}.ogg"
        shutil.copyfile(dst, final)
    return VoiceResult(
        path=final,
        duration_secs=round(duration, 1),
        waveform_b64=base64.b64encode(wave).decode("ascii"),
        size_bytes=final.stat().st_size,
    )
