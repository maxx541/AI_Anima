"""Short-lived vault for small audio files handed to an external AI.

Standalone (no astrbot import). Files live in a private directory, expire after
a TTL, are deleted after the first successful download, and creation is rate
limited. Nothing here talks to the network.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

MAX_FILES = 3
DEFAULT_TTL_SECONDS = 600
DEFAULT_MAX_PER_HOUR = 5
DEFAULT_MAX_PER_AUTHOR_HOUR = 2
MAX_FAILURES_PER_HOUR = 60
_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class VaultError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class VaultEntry:
    id: str
    path: Path
    filename: str
    mime_type: str
    size_bytes: int
    expires_at: float


class AudioVault:
    def __init__(
        self,
        directory: Path,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        max_per_hour: int = DEFAULT_MAX_PER_HOUR,
        max_per_author_hour: int = DEFAULT_MAX_PER_AUTHOR_HOUR,
        max_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self._dir = Path(directory)
        self._ttl = ttl_seconds
        self._max_per_hour = max_per_hour
        self._max_per_author = max_per_author_hour
        self._by_author: dict[str, list[float]] = {}
        self._failures: list[float] = []
        self.max_bytes = max_bytes
        self._entries: dict[str, VaultEntry] = {}
        self._created_at: list[float] = []
        self.slot = asyncio.Semaphore(1)  # one preparation at a time
        self._dir.mkdir(parents=True, exist_ok=True)
        self.purge_all()  # leftovers from a previous run

    # ---- rate limit -------------------------------------------------------
    def check_rate(self, author: str = "", now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._created_at = [t for t in self._created_at if now - t < 3600]
        self._failures = [t for t in self._failures if now - t < 3600]
        if len(self._created_at) >= self._max_per_hour:
            raise VaultError("rate_limited", "hourly audio limit reached")
        if len(self._failures) >= MAX_FAILURES_PER_HOUR:
            raise VaultError("rate_limited", "too many failed attempts this hour")
        mine = [t for t in self._by_author.get(author, []) if now - t < 3600]
        self._by_author[author] = mine
        if author and len(mine) >= self._max_per_author:
            raise VaultError("author_limited", "per-user hourly limit reached")

    def record_failure(self, now: float | None = None) -> None:
        self._failures.append(time.time() if now is None else now)

    # ---- storage ----------------------------------------------------------
    def add(
        self,
        source: Path,
        *,
        filename: str,
        mime_type: str,
        author: str = "",
        now: float | None = None,
    ) -> VaultEntry:
        now = time.time() if now is None else now
        self.gc(now)
        if len(self._entries) >= MAX_FILES:
            raise VaultError("vault_full", "too many pending files")
        size = Path(source).stat().st_size
        if size > self.max_bytes:
            raise VaultError("too_large", "audio exceeds size limit")
        entry_id = secrets.token_hex(16)
        dest = self._dir / f"{entry_id}.bin"
        shutil.copyfile(source, dest)
        entry = VaultEntry(
            id=entry_id,
            path=dest,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size,
            expires_at=now + self._ttl,
        )
        self._entries[entry_id] = entry
        self._created_at.append(now)
        if author:
            self._by_author.setdefault(author, []).append(now)
        return entry

    def take(self, entry_id: str, now: float | None = None) -> tuple[VaultEntry, bytes]:
        """Return the file bytes once, then delete it."""
        now = time.time() if now is None else now
        if not _ID_RE.fullmatch(entry_id):
            raise VaultError("not_found", "no such file")
        self.gc(now)
        entry = self._entries.get(entry_id)
        if entry is None:
            raise VaultError("not_found", "no such file or expired")
        try:
            data = entry.path.read_bytes()
        finally:
            self._discard(entry_id)
        return entry, data

    def gc(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for eid in [e.id for e in self._entries.values() if e.expires_at <= now]:
            self._discard(eid)

    def purge_all(self) -> None:
        for eid in list(self._entries):
            self._discard(eid)
        for p in self._dir.glob("*.bin"):
            try:
                p.unlink()
            except OSError:
                pass

    def _discard(self, entry_id: str) -> None:
        entry = self._entries.pop(entry_id, None)
        if entry is not None:
            try:
                entry.path.unlink()
            except OSError:
                pass

    def pending(self) -> int:
        return len(self._entries)
