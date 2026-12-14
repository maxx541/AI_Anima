"""AstrBot plugin: read-only tool bridge for an external AI (no LLM calls here)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.star import Context, Star, StarTools, register

from .audio_vault import AudioVault
from .phone_box import BACKGROUNDS, EXPRESSIONS, MOTIONS, PhoneBox, PhoneError
from .core import (
    BridgeServer,
    ToolError,
    ToolRegistry,
    ToolSpec,
    load_or_create_token,
)

PLUGIN_NAME = "astrbot_plugin_tool_bridge"
# Audio limits (m4a is not re-encoded, so ~1 MiB per minute of audio).
AUDIO_MAX_MINUTES = 8
AUDIO_MIN_SECONDS = 60  # play_bilibili_song skips previews/clips shorter than this
AUDIO_MAX_BYTES = 8 * 1024 * 1024
AUDIO_MAX_PER_HOUR = 120
AUDIO_DEADLINE_SECONDS = 40
AUDIO_TTL_MIN = 10
# listen_music was renamed to bili_player in 0.2.x; accept both registered names.
PHONE_ALARM_MAX_BODY = 1_700_000  # 1 MiB audio as base64 plus JSON overhead
LISTEN_MUSIC_NAMES = ("astrbot_plugin_bili_player", "astrbot_plugin_listen_music")


def _load_phone_token(data_dir: Path) -> str:
    """Phone token file; created once, never logged or returned."""
    import secrets

    path = data_dir / "phone_token.txt"
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if len(value) >= 24:
            return value
    value = secrets.token_urlsafe(32)
    path.write_text(value, encoding="utf-8")
    return value


@register(PLUGIN_NAME, "local", "唯讀工具橋(不呼叫 LLM)", "0.1.0")
class ToolBridgePlugin(Star):
    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self._server: BridgeServer | None = None

    async def initialize(self) -> None:
        data_dir = StarTools.get_data_dir(PLUGIN_NAME)
        # Audio preparation is OFF unless this flag file exists in the data dir.
        audio_on = (Path(data_dir) / "audio_enabled.flag").exists()
        self._vault = None
        # Phone mailbox is OFF unless this flag file exists in the data dir.
        phone_on = (Path(data_dir) / "phone_enabled.flag").exists()
        self._phone = None
        registry = ToolRegistry(allow_media=audio_on, allow_phone=phone_on)
        registry.register(
            ToolSpec(
                name="ping",
                description="Health check. Returns pong. No side effects.",
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                handler=self._ping,
                timeout_seconds=5,
            )
        )
        registry.register(
            ToolSpec(
                name="search_bilibili_music",
                description=(
                    "Search Bilibili videos for a song title and return candidate "
                    "list (bvid, title). Read-only: does not send, download or "
                    "play anything."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 100},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                handler=self._search_bilibili_music,
                timeout_seconds=20,
            )
        )
        registry.register(
            ToolSpec(
                name="lookup_galgame",
                description=(
                    "Look up a Galgame / visual novel by title on VNDB and Bangumi "
                    "(public data, text only, read-only). Returns up to `limit` "
                    "matches per source: title, release date, rating, length, "
                    "developer, tags and a short spoiler-free summary. Bangumi "
                    "results include an nsfw flag."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 80},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                handler=self._lookup_galgame,
                timeout_seconds=12,
            )
        )
        empty_schema = {"type": "object", "properties": {}, "additionalProperties": False}
        registry.register(
            ToolSpec(
                name="astrbot_status",
                description=(
                    "Read-only AstrBot status: version, process uptime in seconds, "
                    "number of loaded and active plugins. No chat content."
                ),
                input_schema=empty_schema,
                handler=self._astrbot_status,
                timeout_seconds=5,
            )
        )
        registry.register(
            ToolSpec(
                name="list_plugins",
                description=(
                    "Read-only list of installed AstrBot plugins: name, version, "
                    "active flag. No plugin configuration or secrets."
                ),
                input_schema=empty_schema,
                handler=self._list_plugins,
                timeout_seconds=5,
            )
        )
        if audio_on:
            self._vault = AudioVault(
                Path(data_dir) / "audio_vault",
                max_bytes=AUDIO_MAX_BYTES,
                max_per_hour=AUDIO_MAX_PER_HOUR,
            )
            registry.register(
                ToolSpec(
                    name="galgame_card",
                    description=(
                        "Look up a Galgame on VNDB and return a PNG info card "
                        "(cover only if VNDB rates it fully safe; title, brand, "
                        "release date, platforms, length, VNDB score, tags). The "
                        "card has no commentary: send your own message text "
                        "together with the image. Returns a one-time download "
                        "path like the audio tools."
                    ),
                    input_schema={
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "minLength": 1, "maxLength": 80},
                        },
                        "required": ["query"],
                        "additionalProperties": False,
                    },
                    handler=self._galgame_card,
                    risk="media",
                    timeout_seconds=15,
                )
            )
            registry.register(
                ToolSpec(
                    name="prepare_bilibili_audio",
                    description=(
                        "Prepare ONE small audio file from a Bilibili video page "
                        "(bvid from search_bilibili_music) and return a one-time "
                        "download path. Not read-only: it downloads and stores a "
                        f"file for {AUDIO_TTL_MIN} minutes. Limits: "
                        f"{AUDIO_MAX_MINUTES} min, {AUDIO_MAX_BYTES // 1048576} MiB, "
                        f"{AUDIO_MAX_PER_HOUR}/hour, one at a time. Fetch the file "
                        "with a plain HTTPS GET on <public host>+<downloadPath> "
                        "(no token; one-time random path)."
                    ),
                    input_schema={
                        "type": "object",
                        "properties": {
                            "bvid": {"type": "string", "pattern": "^BV[0-9A-Za-z]{10}$"},
                            "page": {"type": "integer", "minimum": 1, "maximum": 50},
                        },
                        "required": ["bvid"],
                        "additionalProperties": False,
                    },
                    handler=self._prepare_bilibili_audio,
                    risk="media",
                    timeout_seconds=AUDIO_DEADLINE_SECONDS + 3,
                )
            )
            registry.register(
                ToolSpec(
                    name="play_bilibili_song",
                    description=(
                        "One-step song fetch: searches Bilibili, picks the best "
                        "candidate by fixed rules (avoids live/cover/instrumental/"
                        "remix), downloads a small audio file and returns a "
                        "one-time download path plus which video was picked and "
                        "a few alternatives. Use pick=2..5 for the next-best "
                        f"version. Same limits as prepare_bilibili_audio "
                        f"({AUDIO_MAX_MINUTES} min, {AUDIO_MAX_BYTES // 1048576} MiB, "
                        f"{AUDIO_MAX_PER_HOUR}/hour, one at a time). Fetch the file "
                        "with a plain HTTPS GET on <public host>+<downloadPath>."
                    ),
                    input_schema={
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "minLength": 1, "maxLength": 60},
                            "pick": {"type": "integer", "minimum": 1, "maximum": 5},
                            "format": {"type": "string", "enum": ["mp4", "ogg"]},
                        },
                        "required": ["query"],
                        "additionalProperties": False,
                    },
                    handler=self._play_bilibili_song,
                    risk="media",
                    timeout_seconds=AUDIO_DEADLINE_SECONDS + 3,
                )
            )
            registry.register(
                ToolSpec(
                    name="make_voice_message",
                    description=(
                        "Convert ONE short voice clip (mp3/m4a/ogg/wav passed as "
                        "base64, <=1 MiB, <=60 s) into a Discord voice-message-ready "
                        ".ogg (Opus) and return a one-time download path plus "
                        "durationSecs and a 256-point base64 waveform. To send it: "
                        "attach ONLY that .ogg, leave message content empty, set "
                        "flags=8192 and put duration_secs/waveform in the "
                        "attachment metadata. Not read-only: it stores a file for "
                        f"{AUDIO_TTL_MIN} minutes. Fetch with a plain HTTPS GET on "
                        "<public host>+<downloadPath> (no token; one-time path)."
                    ),
                    input_schema={
                        "type": "object",
                        "properties": {
                            "audio_base64": {"type": "string", "minLength": 100, "maxLength": 1_450_000},
                        },
                        "required": ["audio_base64"],
                        "additionalProperties": False,
                    },
                    handler=self._make_voice_message,
                    risk="media",
                    timeout_seconds=40,
                    max_body_bytes=PHONE_ALARM_MAX_BODY,
                )
            )
        phone_token = None
        phone_ui = None
        phone_web = None
        if phone_on:
            self._phone = PhoneBox(Path(data_dir) / "phone_box")
            phone_token = _load_phone_token(Path(data_dir))
            phone_ui = None
            phone_web = Path(__file__).parent / "phone_web"
            self._register_phone_tools(registry)
        token = load_or_create_token(data_dir)
        port = int(os.environ.get("ASTRBOT_BRIDGE_PORT", "18765"))
        self._server = BridgeServer(
            registry, token, host="127.0.0.1", port=port, vault=self._vault,
            phone=self._phone, phone_token=phone_token, phone_ui=phone_ui, phone_web=phone_web,
        )
        await self._server.start()
        logger.info(f"[tool_bridge] started on 127.0.0.1:{port}")

    async def terminate(self) -> None:
        if self._server is not None:
            await self._server.stop()
            self._server = None

    # ---- phone mailbox tools ------------------------------------------------
    def _register_phone_tools(self, registry: ToolRegistry) -> None:
        def spec(name, desc, props, required, handler, **kw):
            registry.register(
                ToolSpec(
                    name=name, description=desc, handler=handler, risk="phone",
                    input_schema={"type": "object", "properties": props,
                                  "required": required, "additionalProperties": False},
                    timeout_seconds=15, **kw,
                )
            )

        spec(
            "phone_set_state",
            "Set the owner's phone Live2D state. expression/motion/background are "
            "fixed lists; the phone fades back to neutral by itself. Cheap: call "
            "only when the expression actually changes.",
            {
                "expression": {"type": "string", "enum": list(EXPRESSIONS)},
                "intensity": {"type": "number", "minimum": 0, "maximum": 1},
                "motion": {"type": "string", "enum": list(MOTIONS)},
                "background": {"type": "string", "enum": list(BACKGROUNDS)},
                "text": {"type": "string", "maxLength": 60},
            },
            ["expression"], self._phone_set_state,
        )
        spec(
            "phone_notify",
            "Queue a short notification for the owner's phone (title<=40, "
            "text<=120). Hourly limited. Only for things the owner asked for.",
            {"title": {"type": "string", "maxLength": 40},
             "text": {"type": "string", "maxLength": 120}},
            ["title", "text"], self._phone_notify,
        )
        spec(
            "phone_alarm",
            "Schedule an alarm on the owner's phone with an optional voice clip "
            "(mp3/m4a/ogg, <=1 MiB, <=60 s, passed as base64). `time` is ISO 8601 "
            "WITH a UTC offset, in the future, within 14 days. Only on the owner's "
            "explicit instruction or an owner-approved fixed ritual. The clip is "
            "downloaded to the phone, so the alarm still rings if this PC is off.",
            {"time": {"type": "string", "minLength": 20, "maxLength": 40},
             "title": {"type": "string", "maxLength": 40},
             "audio_base64": {"type": "string", "maxLength": 1_450_000}},
            ["time"], self._phone_alarm, max_body_bytes=PHONE_ALARM_MAX_BODY,
        )
        spec(
            "phone_cancel_alarm", "Cancel a scheduled phone alarm by id.",
            {"alarm_id": {"type": "string", "pattern": "^[0-9a-f]{16}$"}},
            ["alarm_id"], self._phone_cancel_alarm,
        )
        spec(
            "phone_list_alarms",
            "List phone alarms with status (pending/received/played/dismissed/"
            "snoozed/cancelled). No audio content.",
            {}, [], self._phone_list_alarms,
        )

    async def _phone_call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except PhoneError as exc:
            raise ToolError(exc.code, exc.message) from exc

    async def _phone_set_state(self, a: dict[str, Any]) -> dict[str, Any]:
        return await self._phone_call(
            self._phone.set_state, a["expression"], a.get("intensity", 0.5),
            a.get("motion", "idle"), a.get("background"), a.get("text", ""),
        )

    async def _phone_notify(self, a: dict[str, Any]) -> dict[str, Any]:
        return await self._phone_call(self._phone.notify, a["title"], a["text"])

    async def _phone_alarm(self, a: dict[str, Any]) -> dict[str, Any]:
        import base64
        import binascii

        audio = None
        if a.get("audio_base64"):
            try:
                audio = base64.b64decode(a["audio_base64"], validate=True)
            except (binascii.Error, ValueError):
                raise ToolError("bad_audio", "audio_base64 is not valid base64") from None
        return await self._phone_call(self._phone.set_alarm, a["time"], a.get("title", ""), audio)

    async def _phone_cancel_alarm(self, a: dict[str, Any]) -> dict[str, Any]:
        return await self._phone_call(self._phone.cancel_alarm, a["alarm_id"])

    async def _phone_list_alarms(self, a: dict[str, Any]) -> dict[str, Any]:
        return await self._phone_call(self._phone.list_alarms)

    # ---- tools -----------------------------------------------------------
    async def _ping(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"pong": True}

    def _stars(self) -> list[Any]:
        return [s for s in self.context.get_all_stars() if getattr(s, "name", None)]

    async def _astrbot_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import time

        import psutil

        from astrbot.core.config.default import VERSION

        stars = self._stars()
        started = psutil.Process(os.getpid()).create_time()
        return {
            "version": VERSION,
            "uptimeSeconds": int(time.time() - started),
            "pluginsLoaded": len(stars),
            "pluginsActive": sum(1 for s in stars if getattr(s, "activated", False)),
        }

    async def _list_plugins(self, arguments: dict[str, Any]) -> dict[str, Any]:
        items = [
            {
                "name": s.name,
                "version": getattr(s, "version", None),
                "active": bool(getattr(s, "activated", False)),
            }
            for s in self._stars()
        ]
        items.sort(key=lambda x: x["name"])
        return {"count": len(items), "plugins": items}

    def _bili_plugin(self) -> Any:
        for star_name in LISTEN_MUSIC_NAMES:
            meta = self.context.get_registered_star(star_name)
            plugin = getattr(meta, "star_cls", None) if meta else None
            if plugin is not None:
                return plugin
        return None

    async def _prepare_bilibili_audio(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import asyncio

        vault = self._vault
        if vault is None:
            raise ToolError("disabled", "audio preparation is disabled")
        try:
            vault.check_rate()
        except Exception as exc:
            raise ToolError(getattr(exc, "code", "rate_limited"), str(exc)) from exc
        try:
            return await asyncio.wait_for(
                self._prepare_bilibili_audio_inner(arguments), AUDIO_DEADLINE_SECONDS
            )
        except asyncio.TimeoutError as exc:
            vault.record_failure()
            raise ToolError("timeout", "audio preparation took too long") from exc
        except ToolError as exc:
            if exc.code not in ("busy", "rate_limited"):
                vault.record_failure()
            raise

    async def _prepare_bilibili_audio_inner(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Resolve with yt-dlp, download with curl (Range+Referer), keep one file.

        Does not use bili_player or any account/cookie. See audio_fetch.py.
        """
        import re

        from .audio_fetch import FetchError, fetch_audio

        vault = self._vault
        if vault is None:
            raise ToolError("disabled", "audio preparation is disabled")
        if vault.slot.locked():
            raise ToolError("busy", "another audio is being prepared")
        async with vault.slot:
            try:
                fetched = await fetch_audio(
                    arguments["bvid"],
                    int(arguments.get("page", 1)),
                    Path(StarTools.get_data_dir(PLUGIN_NAME)) / "audio_work",
                    max_bytes=AUDIO_MAX_BYTES,
                    max_seconds=AUDIO_MAX_MINUTES * 60,
                    budget_seconds=AUDIO_DEADLINE_SECONDS - 3,
                )
            except FetchError as exc:
                logger.warning(f"[tool_bridge] audio fetch failed: {exc.code}")
                raise ToolError(exc.code, exc.message) from exc
            stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", fetched.title).strip()[:60] or "audio"
            try:
                entry = vault.add(
                    fetched.path,
                    filename=f"{stem}.mp4",  # m4a is an MP4 container; name/type only
                    mime_type="video/mp4",
                )
            except Exception as exc:
                raise ToolError(getattr(exc, "code", "vault_error"), str(exc)) from exc
            finally:
                try:
                    fetched.path.unlink()
                except OSError:
                    pass
        logger.info(f"[tool_bridge] audio prepared size={entry.size_bytes}")
        return {
            "id": entry.id,
            "filename": entry.filename,
            "mimeType": entry.mime_type,
            "sizeBytes": entry.size_bytes,
            "durationSec": fetched.duration_sec,
            "expiresInSeconds": AUDIO_TTL_MIN * 60,
            "downloadPath": f"/mcp/media/{entry.id}",
        }

    async def _make_voice_message(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import base64
        import binascii

        from .voice_msg import VoiceError, make_voice_message

        vault = self._vault
        if vault is None:
            raise ToolError("disabled", "audio preparation is disabled")
        try:
            vault.check_rate()
        except Exception as exc:
            raise ToolError(getattr(exc, "code", "rate_limited"), str(exc)) from exc
        try:
            data = base64.b64decode(arguments["audio_base64"], validate=True)
        except (binascii.Error, ValueError):
            raise ToolError("bad_audio", "audio_base64 is not valid base64") from None
        if vault.slot.locked():
            raise ToolError("busy", "another audio is being prepared")
        async with vault.slot:
            try:
                res = await make_voice_message(
                    data, Path(StarTools.get_data_dir(PLUGIN_NAME)) / "audio_work"
                )
            except VoiceError as exc:
                vault.record_failure()
                raise ToolError(exc.code, exc.message) from exc
            try:
                entry = vault.add(res.path, filename="voice-message.ogg", mime_type="audio/ogg")
            except Exception as exc:
                raise ToolError(getattr(exc, "code", "vault_error"), str(exc)) from exc
            finally:
                try:
                    res.path.unlink()
                except OSError:
                    pass
        logger.info(f"[tool_bridge] voice message prepared size={entry.size_bytes}")
        return {
            "id": entry.id,
            "filename": entry.filename,
            "mimeType": entry.mime_type,
            "sizeBytes": entry.size_bytes,
            "durationSecs": res.duration_secs,
            "waveform": res.waveform_b64,
            "expiresInSeconds": AUDIO_TTL_MIN * 60,
            "downloadPath": f"/mcp/media/{entry.id}",
        }

    async def _play_bilibili_song(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import asyncio
        import re
        import time

        from .audio_fetch import FetchError, fetch_audio
        from .song_pick import rank

        vault = self._vault
        if vault is None:
            raise ToolError("disabled", "audio preparation is disabled")
        try:
            vault.check_rate()
        except Exception as exc:
            raise ToolError(getattr(exc, "code", "rate_limited"), str(exc)) from exc
        if vault.slot.locked():
            raise ToolError("busy", "another audio is being prepared")
        started = time.monotonic()
        query = arguments["query"].strip()
        pick = int(arguments.get("pick", 1))
        client = getattr(self._bili_plugin(), "_bilibili", None)
        if client is None:
            raise ToolError("dependency_unavailable", "bili_player plugin not active")

        async def work() -> dict[str, Any]:
            async with vault.slot:
                try:
                    hits = await client.search_videos(query, limit=12)
                except Exception as exc:
                    raise ToolError("upstream_error", type(exc).__name__) from exc
                ranked = rank(query, [(v.bvid, v.title) for v in hits])
                if not ranked:
                    raise ToolError("not_found", "no search results")
                chosen = None
                tried = 0
                for bvid, title in ranked[pick - 1 : pick - 1 + 4]:
                    left = AUDIO_DEADLINE_SECONDS - 2 - (time.monotonic() - started)
                    if left < 8:
                        break
                    tried += 1
                    try:
                        fetched = await fetch_audio(
                            bvid, 1,
                            Path(StarTools.get_data_dir(PLUGIN_NAME)) / "audio_work",
                            max_bytes=AUDIO_MAX_BYTES,
                            max_seconds=AUDIO_MAX_MINUTES * 60,
                            min_seconds=AUDIO_MIN_SECONDS,
                            budget_seconds=left,
                        )
                    except FetchError as exc:
                        logger.warning(f"[tool_bridge] song candidate skipped: {exc.code}")
                        continue
                    chosen = (bvid, title, fetched)
                    break
                if chosen is None:
                    raise ToolError("no_playable", f"none of {tried} candidates could be fetched")
                bvid, title, fetched = chosen
                stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", fetched.title).strip()[:60] or "audio"
                out_path, fname, mime = fetched.path, f"{stem}.mp4", "video/mp4"
                ogg_path = fetched.path.with_suffix(".ogg")
                try:
                    if arguments.get("format") == "ogg":
                        from .audio_fetch import to_ogg

                        await to_ogg(fetched.path, ogg_path)
                        out_path, fname, mime = ogg_path, f"{stem}.ogg", "audio/ogg"
                    entry = vault.add(out_path, filename=fname, mime_type=mime)
                except FetchError as exc:
                    raise ToolError(exc.code, exc.message) from exc
                except Exception as exc:
                    raise ToolError(getattr(exc, "code", "vault_error"), str(exc)) from exc
                finally:
                    for p in (fetched.path, ogg_path):
                        try:
                            p.unlink()
                        except OSError:
                            pass
                others = [
                    {"bvid": b, "title": ti[:60]} for b, ti in ranked if b != bvid
                ][:3]
                logger.info(f"[tool_bridge] song prepared size={entry.size_bytes}")
                return {
                    "picked": {
                        "bvid": bvid,
                        "title": fetched.title,
                        "uploader": fetched.uploader,
                        "durationSec": fetched.duration_sec,
                        "rank": pick,
                    },
                    "alternatives": others,
                    "id": entry.id,
                    "filename": entry.filename,
                    "mimeType": entry.mime_type,
                    "sizeBytes": entry.size_bytes,
                    "expiresInSeconds": AUDIO_TTL_MIN * 60,
                    "downloadPath": f"/mcp/media/{entry.id}",
                }

        try:
            return await asyncio.wait_for(work(), AUDIO_DEADLINE_SECONDS)
        except asyncio.TimeoutError as exc:
            vault.record_failure()
            raise ToolError("timeout", "song preparation took too long") from exc
        except ToolError as exc:
            if exc.code not in ("busy", "rate_limited"):
                vault.record_failure()
            raise

    async def _lookup_galgame(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .galgame import lookup

        query = arguments["query"].strip()
        if not query:
            raise ToolError("bad_args", "empty query")
        result = await lookup(query, int(arguments.get("limit", 3)))
        if not result["vndb"] and not result["bangumi"]:
            code = "upstream_error" if result["errors"] else "not_found"
            raise ToolError(code, "no results" if code == "not_found" else "sources unavailable")
        return result

    async def _galgame_card(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import re

        from .galgame_card import CardError, make_card

        vault = self._vault
        if vault is None:
            raise ToolError("disabled", "media preparation is disabled")
        try:
            vault.check_rate()
        except Exception as exc:
            raise ToolError(getattr(exc, "code", "rate_limited"), str(exc)) from exc
        try:
            card = await make_card(arguments["query"].strip())
        except CardError as exc:
            raise ToolError(exc.code, exc.message) from exc
        work = Path(StarTools.get_data_dir(PLUGIN_NAME)) / "audio_work"
        work.mkdir(parents=True, exist_ok=True)
        tmp = work / f"card_{card.vndb_id}.png"
        try:
            tmp.write_bytes(card.png)
            stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", card.title).strip()[:50] or "card"
            try:
                entry = vault.add(tmp, filename=f"{stem}.png", mime_type="image/png")
            except Exception as exc:
                raise ToolError(getattr(exc, "code", "vault_error"), str(exc)) from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return {
            "title": card.title,
            "vndbId": card.vndb_id,
            "coverDrawn": card.cover_drawn,
            "otherCandidates": card.others,
            "id": entry.id,
            "filename": entry.filename,
            "mimeType": entry.mime_type,
            "sizeBytes": entry.size_bytes,
            "expiresInSeconds": AUDIO_TTL_MIN * 60,
            "downloadPath": f"/mcp/media/{entry.id}",
        }

    async def _search_bilibili_music(self, arguments: dict[str, Any]) -> dict[str, Any]:
        plugin = self._bili_plugin()
        client = getattr(plugin, "_bilibili", None)
        if client is None:
            raise ToolError("dependency_unavailable", "listen_music plugin not active")
        limit = int(arguments.get("limit", 10))
        try:
            videos = await client.search_videos(arguments["query"], limit=limit)
        except Exception as exc:
            raise ToolError("upstream_error", type(exc).__name__) from exc
        return {
            "query": arguments["query"],
            "count": len(videos),
            "candidates": [{"bvid": v.bvid, "title": v.title} for v in videos],
        }
