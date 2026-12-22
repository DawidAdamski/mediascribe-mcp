"""Plain ASGI guard in front of the MCP HTTP app: body size limit and Origin check.

Runs before authentication, so oversized or cross-site requests are refused
without touching the MCP stack. ``/health`` is passed through untouched.
"""

import json
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_LOCAL_ORIGIN = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?$")
_HEALTH_PATH = "/health"


class HttpGuard:
    def __init__(self, app: ASGIApp, max_bytes: int, allowed_origins: list[str]) -> None:
        self.app = app
        self._max_bytes = max_bytes
        self._origins = frozenset(o.rstrip("/").lower() for o in allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:  # noqa: C901 - ASGI guard: one check per request property, in order
        if scope["type"] != "http" or scope.get("path") == _HEALTH_PATH:
            await self.app(scope, receive, send)
            return

        headers = _headers(scope)
        origin = headers.get("origin")
        if origin is not None and not self._origin_allowed(origin):
            await _reply(send, 403, "Origin not allowed")
            return

        length = headers.get("content-length")
        if length is not None:
            if not (length.isascii() and length.isdigit()):
                await _reply(send, 400, "Invalid Content-Length")
                return
            if int(length) > self._max_bytes:
                await _reply(send, 413, "Request body too large")
                return

        # Buffer the body (bounded by max_bytes) so a chunked or lying request
        # is refused before the app has seen any of it.
        chunks: list[bytes] = []
        size = 0
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body = message.get("body", b"")
            size += len(body)
            if size > self._max_bytes:
                await _reply(send, 413, "Request body too large")
                return
            chunks.append(body)
            more = bool(message.get("more_body", False))

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    def _origin_allowed(self, origin: str) -> bool:
        # Scheme and host are case-insensitive (RFC 6454 serialises them lower-case).
        origin = origin.rstrip("/").lower()
        return origin in self._origins or bool(_LOCAL_ORIGIN.fullmatch(origin))


def _headers(scope: Scope) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", []):
        name = raw_name.decode("latin-1").lower()
        out[name] = raw_value.decode("latin-1").strip()
    return out


async def _reply(send: Send, status: int, message: str) -> None:
    body = json.dumps({"error": message}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
