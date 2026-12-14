"""Phone mailbox: the bridge keeps pending items, the phone app pulls them.

Design rules (agreed with the owner):
- The phone never runs a server. It polls with its OWN token (separate from
  the Muse token) and can only: sync, download an alarm's audio, ack.
- Everything the phone is told to do is validated here: fixed enums for
  expression/motion/background, bounded text, audio checked by magic bytes and
  ffprobe duration, size and count limits, hourly rate limits.
- The audit log stores time, kind, id and sizes only. Never audio or text.
Standalone (no astrbot import) so it can be tested directly.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FFPROBE = os.environ.get("TOOLBRIDGE_FFPROBE") or shutil.which("ffprobe") or "ffprobe"

EXPRESSIONS = ("neutral", "smile", "proud", "head_tilt", "worried", "sad", "angry", "shy", "sleepy")
MOTIONS = ("idle", "wave", "hop", "tilt", "sigh", "nod", "look_sea", "yawn", "stretch")
BACKGROUNDS = ("seaside", "day", "night", "bedside")
ALARM_ACKS = ("received", "played", "dismissed", "snoozed")

MAX_AUDIO_BYTES = 1024 * 1024
MAX_AUDIO_SECONDS = 60
MAX_PENDING_ALARMS = 10
MAX_NOTIFICATIONS = 20
ALARM_CALLS_PER_HOUR = 20
NOTIFY_PER_HOUR = 6
STATE_PER_MINUTE = 30
MAX_AHEAD_SECONDS = 14 * 24 * 3600
KEEP_AFTER_SECONDS = 24 * 3600
AUDIT_MAX_BYTES = 200_000

_CTRL = re.compile(r"[\x00-\x1f\x7f]")


class PhoneError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _clean(text: str, limit: int) -> str:
    return _CTRL.sub(" ", text).strip()[:limit]


def sniff_audio(head: bytes) -> str | None:
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    if head[:4] == b"OggS":
        return "audio/ogg"
    return None


class PhoneBox:
    def __init__(self, directory: Path, *, clock=time.time) -> None:
        self._dir = Path(directory)
        self._audio = self._dir / "audio"
        self._audio.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._file = self._dir / "box.json"
        self.rev = 1
        self.state: dict[str, Any] = {
            "expression": "neutral", "intensity": 0.5, "motion": "idle",
            "background": "seaside", "text": "", "at": 0,
        }
        self.alarms: dict[str, dict[str, Any]] = {}
        self.notifications: list[dict[str, Any]] = []
        self._calls = {"alarm": [], "notify": [], "state": []}
        self._load()

    # ---- persistence ------------------------------------------------------
    def _load(self) -> None:
        try:
            d = json.loads(self._file.read_text(encoding="utf-8"))
            self.rev = int(d.get("rev", 1)) + 1  # a restart looks like a change
            self.state.update(d.get("state", {}))
            self.alarms = d.get("alarms", {})
            self.notifications = d.get("notifications", [])
        except Exception:
            pass
        self._gc()

    def _save(self) -> None:
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"rev": self.rev, "state": self.state, "alarms": self.alarms,
                        "notifications": self.notifications}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, self._file)

    def _bump(self) -> None:
        self.rev += 1
        self._save()

    def _audit(self, event: str, **fields: Any) -> None:
        line = json.dumps({"ts": int(self._clock()), "ev": event, **fields}, ensure_ascii=False)
        path = self._dir / "audit.jsonl"
        try:
            if path.exists() and path.stat().st_size > AUDIT_MAX_BYTES:
                path.replace(self._dir / "audit.old.jsonl")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def _rate(self, kind: str, limit: int, window: int, code: str) -> None:
        now = self._clock()
        hits = [t for t in self._calls[kind] if now - t < window]
        if len(hits) >= limit:
            self._calls[kind] = hits
            raise PhoneError(code, f"{kind} limit reached")
        hits.append(now)
        self._calls[kind] = hits

    def _gc(self) -> None:
        now = self._clock()
        changed = False
        for aid in list(self.alarms):
            a = self.alarms[aid]
            if now > a["at"] + KEEP_AFTER_SECONDS:
                self._drop_audio(aid)
                del self.alarms[aid]
                changed = True
        keep = [n for n in self.notifications if now - n["ts"] < KEEP_AFTER_SECONDS]
        if len(keep) != len(self.notifications):
            self.notifications = keep
            changed = True
        if changed:
            self._save()

    def _drop_audio(self, aid: str) -> None:
        try:
            (self._audio / f"{aid}.bin").unlink()
        except OSError:
            pass

    # ---- tools (called by Muse through the bridge) ------------------------
    def set_state(self, expression: str, intensity: float = 0.5, motion: str = "idle",
                  background: str | None = None, text: str = "") -> dict[str, Any]:
        if expression not in EXPRESSIONS:
            raise PhoneError("bad_expression", "expression not in allowed list")
        if motion not in MOTIONS:
            raise PhoneError("bad_motion", "motion not in allowed list")
        if background is not None and background not in BACKGROUNDS:
            raise PhoneError("bad_background", "background not in allowed list")
        self._rate("state", STATE_PER_MINUTE, 60, "rate_limited")
        new = {
            "expression": expression,
            "intensity": round(max(0.0, min(1.0, float(intensity))), 2),
            "motion": motion,
            "background": background or self.state["background"],
            "text": _clean(text, 60),
        }
        cur = {k: self.state[k] for k in new}
        if new == cur:
            return {"changed": False, "rev": self.rev}
        self.state.update(new, at=int(self._clock()))
        self._bump()
        self._audit("state", expression=expression)
        return {"changed": True, "rev": self.rev}

    def notify(self, title: str, text: str) -> dict[str, Any]:
        self._rate("notify", NOTIFY_PER_HOUR, 3600, "rate_limited")
        if len(self.notifications) >= MAX_NOTIFICATIONS:
            raise PhoneError("queue_full", "too many unread notifications")
        n = {"id": secrets.token_hex(6), "title": _clean(title, 40) or "ATRI",
             "text": _clean(text, 120), "ts": int(self._clock())}
        self.notifications.append(n)
        self._bump()
        self._audit("notify", id=n["id"])
        return {"id": n["id"]}

    def set_alarm(self, time_iso: str, title: str = "", audio: bytes | None = None) -> dict[str, Any]:
        self._gc()
        self._rate("alarm", ALARM_CALLS_PER_HOUR, 3600, "rate_limited")
        try:
            at_dt = datetime.fromisoformat(time_iso.replace("Z", "+00:00"))
        except ValueError:
            raise PhoneError("bad_time", "time must be ISO 8601 with a UTC offset") from None
        if at_dt.tzinfo is None:
            raise PhoneError("bad_time", "time must include a UTC offset")
        at = at_dt.astimezone(timezone.utc).timestamp()
        now = self._clock()
        if at < now + 10:
            raise PhoneError("bad_time", "time must be in the future")
        if at > now + MAX_AHEAD_SECONDS:
            raise PhoneError("bad_time", "time is more than 14 days ahead")
        pending = [a for a in self.alarms.values() if a["status"] in ("pending", "received")]
        if len(pending) >= MAX_PENDING_ALARMS:
            raise PhoneError("too_many_alarms", "pending alarm limit reached")
        aid = secrets.token_hex(8)
        info = {"id": aid, "at": at, "at_iso": at_dt.isoformat(), "title": _clean(title, 40),
                "status": "pending", "created": int(now), "bytes": 0, "duration": 0.0, "mime": ""}
        if audio:
            info.update(self._validate_audio(audio))
            (self._audio / f"{aid}.bin").write_bytes(audio)
        self.alarms[aid] = info
        self._bump()
        self._audit("alarm_set", id=aid, bytes=info["bytes"], dur=info["duration"])
        return {"alarmId": aid, "scheduledFor": info["at_iso"], "audioBytes": info["bytes"],
                "durationSec": info["duration"]}

    def _validate_audio(self, data: bytes) -> dict[str, Any]:
        if len(data) > MAX_AUDIO_BYTES:
            raise PhoneError("audio_too_large", "audio exceeds 1 MiB")
        mime = sniff_audio(data[:12])
        if mime is None:
            raise PhoneError("bad_audio", "audio must be mp3, m4a or ogg")
        with tempfile.TemporaryDirectory(dir=self._dir) as td:
            p = Path(td) / "a.bin"
            p.write_bytes(data)
            try:
                r = subprocess.run(
                    [FFPROBE, "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=nw=1:nk=1", str(p)],
                    capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                )
                dur = float(r.stdout.strip())
            except Exception:
                raise PhoneError("bad_audio", "audio could not be read") from None
        if dur <= 0:
            raise PhoneError("bad_audio", "audio has no duration")
        if dur > MAX_AUDIO_SECONDS:
            raise PhoneError("audio_too_long", f"audio longer than {MAX_AUDIO_SECONDS} seconds")
        return {"bytes": len(data), "duration": round(dur, 1), "mime": mime}

    def cancel_alarm(self, alarm_id: str) -> dict[str, Any]:
        a = self.alarms.get(alarm_id)
        if a is None:
            raise PhoneError("not_found", "no such alarm")
        a["status"] = "cancelled"
        self._drop_audio(alarm_id)
        self._bump()
        self._audit("alarm_cancel", id=alarm_id)
        return {"cancelled": alarm_id}

    def list_alarms(self) -> dict[str, Any]:
        self._gc()
        return {"alarms": [
            {"alarmId": a["id"], "scheduledFor": a["at_iso"], "title": a["title"],
             "status": a["status"], "hasAudio": a["bytes"] > 0, "durationSec": a["duration"]}
            for a in sorted(self.alarms.values(), key=lambda x: x["at"])
        ]}

    # ---- phone side (phone token) -----------------------------------------
    def sync(self, since: int) -> dict[str, Any]:
        self._gc()
        if since == self.rev:
            return {"rev": self.rev, "unchanged": True}
        return {
            "rev": self.rev, "unchanged": False, "state": self.state,
            "alarms": [
                {"id": a["id"], "at": a["at"], "title": a["title"], "status": a["status"],
                 "audio": a["bytes"] > 0, "bytes": a["bytes"], "mime": a["mime"]}
                for a in sorted(self.alarms.values(), key=lambda x: x["at"])
            ],
            "notifications": list(self.notifications),
        }

    def audio_for(self, alarm_id: str) -> tuple[bytes, str]:
        a = self.alarms.get(alarm_id)
        if a is None or a["status"] == "cancelled" or not a["bytes"]:
            raise PhoneError("not_found", "no audio")
        try:
            return (self._audio / f"{alarm_id}.bin").read_bytes(), a["mime"]
        except OSError:
            raise PhoneError("not_found", "no audio") from None

    def ack(self, kind: str, item_id: str, status: str) -> dict[str, Any]:
        if kind == "alarm":
            a = self.alarms.get(item_id)
            if a is None:
                raise PhoneError("not_found", "no such alarm")
            if status not in ALARM_ACKS:
                raise PhoneError("bad_status", "unknown status")
            if a["status"] != "cancelled":
                a["status"] = status
            self._bump()
            self._audit("alarm_ack", id=item_id, status=status)
        elif kind == "notification":
            before = len(self.notifications)
            self.notifications = [n for n in self.notifications if n["id"] != item_id]
            if len(self.notifications) != before:
                self._bump()
            self._audit("notification_ack", id=item_id)
        else:
            raise PhoneError("bad_kind", "unknown kind")
        return {"ok": True}
