"""Tool bridge core: whitelist registry + authenticated loopback HTTP server.

This module deliberately does not import ``astrbot`` so it can be tested
standalone. It never calls an LLM. Only tools registered with risk="read" are
accepted; there is no generic execution path (no shell, no eval, no files).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import mimetypes
import json
import logging
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import jsonschema
from aiohttp import web

log = logging.getLogger("tool_bridge")

ToolHandler = Callable[[dict[str, Any]], Awaitable[Any]]

_MEDIA_PATH_RE = re.compile(r"/mcp/media/[0-9a-f]{32}")
MEDIA_GETS_PER_MINUTE = 30
MAX_BODY_BYTES = 64 * 1024  # default per-request limit; a tool may raise it
HARD_BODY_BYTES = 2 * 1024 * 1024  # absolute ceiling enforced by aiohttp
PHONE_REQUESTS_PER_MINUTE = 400
_COOKIE = "atri_s"
_PHONE_PUBLIC = {"/mcp/phone/ui", "/mcp/phone/app/", "/mcp/phone/app/index.html"}
MAX_RESULT_BYTES = 64 * 1024
MAX_TASKS = 100
TASK_TTL_SECONDS = 3600


class ToolError(Exception):
    """Expected, user-presentable failure with a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    risk: str = "read"  # only "read" is accepted by this prototype
    timeout_seconds: float = 20.0
    max_body_bytes: int = MAX_BODY_BYTES

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "risk": self.risk,
            "timeoutSeconds": self.timeout_seconds,
        }


class ToolRegistry:
    def __init__(self, allow_media: bool = False, allow_phone: bool = False) -> None:
        self._tools: dict[str, ToolSpec] = {}
        # "media" = bounded, short-lived local file preparation. Off by default.
        # "phone" = queue items for the owner's phone app. Off by default.
        self._allowed_risks = {"read"}
        if allow_media:
            self._allowed_risks.add("media")
        if allow_phone:
            self._allowed_risks.add("phone")

    def register(self, spec: ToolSpec) -> None:
        if spec.risk not in self._allowed_risks:
            raise ValueError(f"{spec.name}: risk '{spec.risk}' is not allowed")
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool name: {spec.name}")
        jsonschema.Draft202012Validator.check_schema(spec.input_schema)
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list_public(self) -> list[dict[str, Any]]:
        return [t.public() for t in self._tools.values()]


@dataclass
class _Task:
    id: str
    tool: str
    status: str = "running"  # running | succeeded | failed | timeout
    created: float = field(default_factory=time.time)
    result: Any = None
    error: dict[str, str] | None = None


def load_or_create_token(data_dir: Path) -> str:
    """Token comes from env, else a file created once under the data dir.

    The value is never logged or returned by any endpoint.
    """
    env = os.environ.get("ASTRBOT_BRIDGE_TOKEN", "").strip()
    if len(env) >= 24:
        return env
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "bridge_token.txt"
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if len(value) >= 24:
            return value
    value = secrets.token_urlsafe(32)
    path.write_text(value, encoding="utf-8")
    return value


def _envelope(
    ok: bool,
    tool: str | None,
    started: float,
    *,
    data: Any = None,
    error: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "ok": ok,
        "tool": tool,
        "data": data,
        "error": error,
        "elapsedMs": int((time.monotonic() - started) * 1000),
    }
    if extra:
        body.update(extra)
    return body


class BridgeServer:
    def __init__(
        self,
        registry: ToolRegistry,
        token: str,
        host: str = "127.0.0.1",
        port: int = 18765,
        vault: Any = None,
        phone: Any = None,
        phone_token: str | None = None,
        phone_ui: Path | None = None,
        phone_web: Path | None = None,
    ) -> None:
        self._vault = vault
        self._phone = phone
        self._phone_token = phone_token
        self._phone_ui = phone_ui
        self._phone_web = Path(phone_web).resolve() if phone_web else None
        self._phone_hits: list[float] = []
        self._media_hits: list[float] = []
        if host not in {"127.0.0.1", "::1", "localhost"} and not os.environ.get(
            "ASTRBOT_BRIDGE_ALLOW_NONLOOPBACK"
        ):
            raise ValueError("bridge must bind loopback unless explicitly allowed")
        self._registry = registry
        self._token = token
        self._host = host
        self._port = port
        self._tasks: dict[str, _Task] = {}
        self._runner: web.AppRunner | None = None

    # ---- lifecycle -------------------------------------------------------
    async def start(self) -> None:
        app = web.Application(
            middlewares=[self._auth_middleware], client_max_size=HARD_BODY_BYTES
        )
        app.add_routes(
            [
                web.get("/v1/health", self._health),
                web.get("/v1/tools", self._list_tools),
                web.post("/v1/tools/{name}/call", self._call_tool),
                web.get("/v1/tasks/{task_id}", self._get_task),
                web.get("/mcp/media/{media_id}", self._get_media),
                web.get("/mcp/phone/ui", self._phone_ui_redirect),
                web.get("/mcp/phone/app/{tail:.*}", self._phone_static),
                web.get("/mcp/phone/sync", self._phone_sync),
                web.get("/mcp/phone/audio/{alarm_id}", self._phone_audio),
                web.post("/mcp/phone/ack", self._phone_ack),
                web.post("/mcp", self._mcp),
                web.get("/mcp", self._mcp_get),
            ]
        )
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self._host, self._port).start()
        log.info("tool_bridge listening on %s:%s", self._host, self._port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ---- auth ------------------------------------------------------------
    @web.middleware
    async def _auth_middleware(self, request: web.Request, handler):
        # Only the one-shot media download is token-free: its 128-bit random id
        # is the capability. Everything else requires the Bearer token.
        if (
            self._vault is not None
            and request.method == "GET"
            and _MEDIA_PATH_RE.fullmatch(request.path)
        ):
            return await handler(request)
        header = request.headers.get("Authorization", "")
        supplied = header[7:].strip() if header.startswith("Bearer ") else ""
        if request.path.startswith("/mcp/phone/"):
            # The phone has its own token, valid ONLY under /mcp/phone/. The page
            # shell (index.html) carries no data and is public; everything else
            # needs the Bearer token or the session cookie the token earned.
            if self._phone is None or not self._phone_token:
                return self._fail(None, time.monotonic(), 404, "not_found", "disabled")
            if request.method == "GET" and request.path in _PHONE_PUBLIC:
                return await handler(request)
            bearer_ok = bool(supplied) and hmac.compare_digest(supplied, self._phone_token)
            cookie_ok = hmac.compare_digest(
                request.cookies.get(_COOKIE, ""), self._phone_session()
            )
            if not (bearer_ok or cookie_ok):
                return self._fail(None, time.monotonic(), 401, "unauthorized", "missing or bad token")
            now = time.time()
            self._phone_hits = [t for t in self._phone_hits if now - t < 60]
            if len(self._phone_hits) >= PHONE_REQUESTS_PER_MINUTE:
                return self._fail(None, time.monotonic(), 429, "rate_limited", "too many requests")
            self._phone_hits.append(now)
            resp = await handler(request)
            if bearer_ok and not cookie_ok and isinstance(resp, web.Response):
                https = request.secure or request.headers.get("X-Forwarded-Proto") == "https"
                resp.set_cookie(
                    _COOKIE, self._phone_session(), path="/mcp/phone/", httponly=True,
                    secure=https, samesite="Lax", max_age=30 * 24 * 3600,
                )
            return resp
        if not supplied or not hmac.compare_digest(supplied, self._token):
            return web.json_response(
                _envelope(
                    False,
                    None,
                    time.monotonic(),
                    error={"code": "unauthorized", "message": "missing or bad token"},
                ),
                status=401,
            )
        return await handler(request)

    # ---- handlers --------------------------------------------------------
    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response(
            _envelope(True, None, time.monotonic(), data={"status": "up"})
        )

    async def _list_tools(self, request: web.Request) -> web.Response:
        return web.json_response(
            _envelope(
                True, None, time.monotonic(), data={"tools": self._registry.list_public()}
            )
        )

    async def _call_tool(self, request: web.Request) -> web.Response:
        started = time.monotonic()
        name = request.match_info["name"]
        spec = self._registry.get(name)
        if spec is None:
            return self._fail(name, started, 404, "unknown_tool", "tool not registered")
        raw = await request.read()
        if len(raw) > spec.max_body_bytes:
            return self._fail(name, started, 413, "request_too_large", "request exceeds size limit")
        try:
            body = json.loads(raw)
        except Exception:
            return self._fail(name, started, 400, "bad_json", "body must be JSON")
        if not isinstance(body, dict):
            return self._fail(name, started, 400, "bad_json", "body must be an object")
        arguments = body.get("arguments", {})
        run_async = body.get("async", False) is True
        try:
            jsonschema.validate(arguments, spec.input_schema)
        except jsonschema.ValidationError as exc:
            return self._fail(
                name, started, 422, "invalid_arguments", exc.message[:200]
            )

        if run_async:
            self._gc_tasks()
            if len(self._tasks) >= MAX_TASKS:
                return self._fail(name, started, 429, "too_many_tasks", "task limit")
            task = _Task(id=uuid.uuid4().hex, tool=name)
            self._tasks[task.id] = task
            asyncio.create_task(self._run_task(task, spec, arguments))
            return web.json_response(
                _envelope(
                    True, name, started, data=None, extra={"taskId": task.id, "status": "running"}
                ),
                status=202,
            )

        try:
            data = await asyncio.wait_for(
                spec.handler(arguments), timeout=spec.timeout_seconds
            )
        except asyncio.TimeoutError:
            log.warning("tool=%s status=timeout", name)
            return self._fail(name, started, 504, "timeout", "tool timed out")
        except ToolError as exc:
            log.warning("tool=%s status=%s", name, exc.code)
            return self._fail(name, started, 502, exc.code, exc.message)
        except Exception:  # never leak internals or arguments
            log.exception("tool=%s status=internal_error", name)
            return self._fail(name, started, 500, "internal_error", "tool failed")
        log.info("tool=%s status=ok", name)
        return web.json_response(_envelope(True, name, started, data=data))

    async def _get_media(self, request: web.Request) -> web.Response:
        """One-shot, token-free download addressed by a random 128-bit id."""
        started = time.monotonic()
        if self._vault is None:
            return self._fail(None, started, 404, "not_found", "media disabled")
        now = time.time()
        self._media_hits = [t for t in self._media_hits if now - t < 60]
        if len(self._media_hits) >= MEDIA_GETS_PER_MINUTE:
            return self._fail(None, started, 429, "rate_limited", "too many requests")
        self._media_hits.append(now)
        try:
            entry, data = self._vault.take(request.match_info["media_id"])
        except Exception as exc:
            code = getattr(exc, "code", "not_found")
            log.warning("media status=%s", code)
            return self._fail(None, started, 404, "not_found", "no such file or expired")
        log.info("media status=ok size=%s", entry.size_bytes)
        return web.Response(
            body=data,
            content_type=entry.mime_type,
            headers={
                "Content-Disposition": "attachment",
                "X-Filename-Encoded": quote(entry.filename),
                "Cache-Control": "no-store",
            },
        )

    # ---- phone endpoints (phone token) ---------------------------------------
    def _phone_session(self) -> str:
        return hmac.new(
            (self._phone_token or "").encode(), b"atri-session-v1", hashlib.sha256
        ).hexdigest()

    async def _phone_ui_redirect(self, request: web.Request) -> web.Response:
        raise web.HTTPFound("/mcp/phone/app/")

    async def _phone_static(self, request: web.Request) -> web.Response:
        """Serve files from phone_web/ only. No traversal, no listing."""
        started = time.monotonic()
        root = self._phone_web
        if root is None or not root.is_dir():
            return self._fail(None, started, 404, "not_found", "no app")
        tail = request.match_info.get("tail", "") or "index.html"
        target = (root / tail).resolve()
        if root not in target.parents or not target.is_file():
            return self._fail(None, started, 404, "not_found", "no such file")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        cache = "no-store" if target.name == "index.html" else "private, max-age=86400"
        return web.Response(
            body=target.read_bytes(),
            content_type=ctype.split(";")[0],
            charset="utf-8" if ctype.startswith(("text/", "application/json")) else None,
            headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"},
        )

    async def _phone_sync(self, request: web.Request) -> web.Response:
        try:
            since = int(request.query.get("since", "0"))
        except ValueError:
            since = 0
        return web.json_response(self._phone.sync(since), headers={"Cache-Control": "no-store"})

    async def _phone_audio(self, request: web.Request) -> web.Response:
        try:
            data, mime = self._phone.audio_for(request.match_info["alarm_id"])
        except Exception:
            return self._fail(None, time.monotonic(), 404, "not_found", "no audio")
        return web.Response(body=data, content_type=mime, headers={"Cache-Control": "no-store"})

    async def _phone_ack(self, request: web.Request) -> web.Response:
        started = time.monotonic()
        try:
            body = await request.json()
            res = self._phone.ack(str(body["kind"]), str(body["id"]), str(body.get("status", "")))
        except Exception as exc:
            code = getattr(exc, "code", "bad_request")
            return self._fail(None, started, 400, code, "rejected")
        return web.json_response(res)

    async def _get_task(self, request: web.Request) -> web.Response:
        started = time.monotonic()
        task = self._tasks.get(request.match_info["task_id"])
        if task is None:
            return self._fail(None, started, 404, "unknown_task", "no such task")
        return web.json_response(
            _envelope(
                task.status == "succeeded",
                task.tool,
                started,
                data=task.result,
                error=task.error,
                extra={"taskId": task.id, "status": task.status},
            )
        )

    # ---- MCP (Streamable HTTP, stateless, JSON responses) ----------------
    _MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

    async def _mcp_get(self, request: web.Request) -> web.Response:
        # No server-initiated SSE stream is offered.
        return web.Response(status=405, headers={"Allow": "POST"})

    async def _mcp(self, request: web.Request) -> web.Response:
        raw = await request.read()
        try:
            payload = json.loads(raw)
        except Exception:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32700, "message": "parse error"}},
                status=400,
            )
        size = len(raw)
        batch = isinstance(payload, list)
        replies = []
        for msg in payload if batch else [payload]:
            reply = await self._mcp_one(msg, size)
            if reply is not None:
                replies.append(reply)
        if not replies:
            return web.Response(status=202)
        return web.json_response(replies if batch else replies[0])

    async def _mcp_one(self, msg: Any, size: int = 0) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "invalid request"}}
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if mid is None:  # notification: no reply
            return None

        def ok(result: Any) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def err(code: int, message: str) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

        if size > MAX_BODY_BYTES and method != "tools/call":
            return err(-32600, "request too large")
        if method == "initialize":
            asked = params.get("protocolVersion") if isinstance(params, dict) else None
            version = asked if asked in self._MCP_VERSIONS else self._MCP_VERSIONS[0]
            return ok({
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "astrbot-tool-bridge", "version": "0.2.0"},
            })
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": [
                {"name": t["name"], "description": t["description"],
                 "inputSchema": t["inputSchema"],
                 "annotations": {"readOnlyHint": t["risk"] == "read",
                                 "destructiveHint": False,
                                 "openWorldHint": True}}
                for t in self._registry.list_public()
            ]})
        if method == "tools/call":
            if not isinstance(params, dict):
                return err(-32602, "invalid params")
            spec = self._registry.get(str(params.get("name", "")))
            if spec is None:
                return err(-32602, "unknown tool")
            if size > spec.max_body_bytes:
                return err(-32602, "request too large for this tool")
            arguments = params.get("arguments") or {}
            try:
                jsonschema.validate(arguments, spec.input_schema)
            except jsonschema.ValidationError as exc:
                return err(-32602, "invalid arguments: " + exc.message[:200])
            try:
                data = await asyncio.wait_for(
                    spec.handler(arguments), timeout=spec.timeout_seconds
                )
            except asyncio.TimeoutError:
                log.warning("mcp tool=%s status=timeout", spec.name)
                return ok(self._mcp_error_result("timeout", "tool timed out"))
            except ToolError as exc:
                log.warning("mcp tool=%s status=%s", spec.name, exc.code)
                return ok(self._mcp_error_result(exc.code, exc.message))
            except Exception:
                log.exception("mcp tool=%s status=internal_error", spec.name)
                return ok(self._mcp_error_result("internal_error", "tool failed"))
            text = json.dumps(data, ensure_ascii=False)
            if len(text.encode("utf-8")) > MAX_RESULT_BYTES:
                log.warning("mcp tool=%s status=result_too_large", spec.name)
                return ok(self._mcp_error_result("result_too_large", "result exceeds size limit"))
            log.info("mcp tool=%s status=ok", spec.name)
            return ok({
                "content": [{"type": "text", "text": text}],
                "structuredContent": data if isinstance(data, dict) else {"result": data},
                "isError": False,
            })
        return err(-32601, "method not found")

    @staticmethod
    def _mcp_error_result(code: str, message: str) -> dict[str, Any]:
        body = {"error": {"code": code, "message": message}}
        return {
            "content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
            "structuredContent": body,
            "isError": True,
        }

    # ---- helpers ---------------------------------------------------------
    async def _run_task(self, task: _Task, spec: ToolSpec, arguments: dict) -> None:
        try:
            task.result = await asyncio.wait_for(
                spec.handler(arguments), timeout=spec.timeout_seconds
            )
            task.status = "succeeded"
        except asyncio.TimeoutError:
            task.status = "timeout"
            task.error = {"code": "timeout", "message": "tool timed out"}
        except ToolError as exc:
            task.status = "failed"
            task.error = {"code": exc.code, "message": exc.message}
        except Exception:
            log.exception("tool=%s task failed", task.tool)
            task.status = "failed"
            task.error = {"code": "internal_error", "message": "tool failed"}

    def _gc_tasks(self) -> None:
        cutoff = time.time() - TASK_TTL_SECONDS
        for tid in [t.id for t in self._tasks.values() if t.created < cutoff]:
            self._tasks.pop(tid, None)

    @staticmethod
    def _fail(
        tool: str | None, started: float, status: int, code: str, message: str
    ) -> web.Response:
        return web.json_response(
            _envelope(False, tool, started, error={"code": code, "message": message}),
            status=status,
        )
