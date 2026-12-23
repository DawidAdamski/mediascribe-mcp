import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from test_server import FakeYT

from mediascribe_mcp.auth import SingleTokenVerifier
from mediascribe_mcp.config import load_settings
from mediascribe_mcp.http_guard import HttpGuard
from mediascribe_mcp.server import build_server, http_app

TOKEN = "s" * 40
ACCEPT = "application/json, text/event-stream"
# MCP 2026-07-28 is stateless: no initialize handshake; every request carries the
# protocol version and client capabilities in params._meta, and the same version
# and method in headers.
VERSION = "2026-07-28"
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
}


def headers(
    token: str | bytes | None = TOKEN,
    *,
    method: str = "server/discover",
    name: str | None = None,
    **extra: str,
) -> dict[str, Any]:
    h = base_headers(token)
    h.update({"MCP-Protocol-Version": VERSION, "Mcp-Method": method})
    if name is not None:
        h["Mcp-Name"] = name
    h.update(extra)
    return h


def base_headers(token: str | bytes | None = TOKEN) -> dict[str, Any]:
    h: dict[str, Any] = {"Accept": ACCEPT, "Content-Type": "application/json"}
    if isinstance(token, bytes):
        h["Authorization"] = b"Bearer " + token
    elif token is not None:
        h["Authorization"] = f"Bearer {token}"
    return h


def rpc(method: str, id_: int, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """A 2026-07-28 request: params with the per-request envelope in _meta."""
    params = dict(params or {})
    params["_meta"] = {**ENVELOPE, **params.get("_meta", {})}
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}


DISCOVER = rpc("server/discover", 1)


def body(resp: httpx.Response) -> dict[str, Any]:
    """JSON-RPC message from a JSON or SSE response."""
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:])  # type: ignore[no-any-return]
        raise AssertionError(f"no data line in {resp.text!r}")
    return resp.json()  # type: ignore[no-any-return]


@asynccontextmanager
async def serve(
    tmp_path: Path, yt: FakeYT | None = None, **env: str
) -> AsyncIterator[httpx.AsyncClient]:
    # Entered inside each test: the app lifespan must start and stop in one task.
    base = {
        "MEDIASCRIBE_CACHE_DIR": str(tmp_path / "cache"),
        "MEDIASCRIBE_WHISPER_BACKEND": "off",
        "MEDIASCRIBE_TRANSPORT": "http",
        "MEDIASCRIBE_AUTH_TOKEN": TOKEN,
    }
    base.update({f"MEDIASCRIBE_{k.upper()}": v for k, v in env.items()})
    settings = load_settings(env=base)
    app = http_app(build_server(settings, yt=yt), settings)  # type: ignore[arg-type]
    inner: Any = app.app
    async with inner.router.lifespan_context(inner):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            yield c


async def test_missing_bearer_401(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=DISCOVER, headers=headers(None))
        assert r.status_code == 401


async def test_wrong_bearer_401(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=DISCOVER, headers=headers("x" * 40))
        assert r.status_code == 401


async def test_non_ascii_bearer_401(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=DISCOVER, headers=headers("ąąą".encode()))
        assert r.status_code == 401


async def test_valid_bearer_lists_tools(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=DISCOVER, headers=headers())
        assert r.status_code == 200
        result = body(r)["result"]
        assert VERSION in result["supportedVersions"]
        assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "mediascribe"
        r = await client.post(
            "/mcp", json=rpc("tools/list", 2), headers=headers(method="tools/list")
        )
        assert r.status_code == 200
        names = {t["name"] for t in body(r)["result"]["tools"]}
        assert "get_transcript" in names and "transcribe_file" not in names


async def test_header_must_match_body(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=rpc("tools/list", 2), headers=headers(method="ping"))
        assert r.status_code == 400
        assert body(r)["error"]["code"] == -32020  # HEADER_MISMATCH


async def test_legacy_handshake_still_served(tmp_path: Path) -> None:
    """Clients on 2025-06-18 still initialize first, then send the version header."""
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=init, headers=base_headers())
        assert body(r)["result"]["serverInfo"]["name"] == "mediascribe"
        legacy = {**base_headers(), "Mcp-Protocol-Version": "2025-06-18"}
        list_tools = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        r = await client.post("/mcp", json=list_tools, headers=legacy)
        assert "get_transcript" in {t["name"] for t in body(r)["result"]["tools"]}


def sse_messages(resp: httpx.Response) -> list[dict[str, Any]]:
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


async def test_progress_notification_over_stateless_http(tmp_path: Path) -> None:
    """A blocking tools/call with a progressToken gets notifications/progress on its
    own SSE response stream, before the result (no session needed)."""
    async with serve(tmp_path, yt=FakeYT()) as client:
        h = headers(method="tools/call", name="get_transcript")
        call = rpc(
            "tools/call",
            2,
            {
                "name": "get_transcript",
                "arguments": {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
                "_meta": {"progressToken": "p1"},
            },
        )
        r = await client.post("/mcp", json=call, headers=h)
        assert r.status_code == 200
        msgs = sse_messages(r)
        methods = [m.get("method") for m in msgs]
        assert methods == ["notifications/progress", None], msgs
        assert msgs[0]["params"]["progressToken"] == "p1"
        assert msgs[0]["params"]["message"] == "captions"
        assert msgs[1]["id"] == 2 and not msgs[1]["result"].get("isError")


async def test_body_too_large_413(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        big = rpc("ping", 1, {"pad": "x" * 2_000_000})
        r = await client.post("/mcp", json=big, headers=headers(method="ping"))
        assert r.status_code == 413


async def test_body_too_large_without_content_length_413(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:

        async def chunks() -> AsyncIterator[bytes]:
            for _ in range(3):
                yield b"x" * 600_000

        r = await client.post("/mcp", content=chunks(), headers=headers())
        assert r.status_code == 413


async def test_foreign_origin_403(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.post("/mcp", json=DISCOVER, headers=headers(Origin="https://evil.com"))
        assert r.status_code == 403
        local = headers(Origin="http://localhost:6274")
        r = await client.post("/mcp", json=DISCOVER, headers=local)
        assert r.status_code == 200


async def test_allowed_origin_from_settings(tmp_path: Path) -> None:
    async with serve(tmp_path, allowed_origins="https://app.example.org") as c:
        r = await c.post("/mcp", json=DISCOVER, headers=headers(Origin="https://app.example.org"))
        assert r.status_code == 200


async def test_health_no_auth(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        r = await client.get("/health")
        assert r.status_code == 200
        assert r.json() == {"ok": True}


async def test_rate_limit(tmp_path: Path) -> None:
    limit = 3
    async with serve(tmp_path, rate_limit_per_min=str(limit)) as c:
        r = await c.post("/mcp", json=DISCOVER, headers=headers())  # request 1
        assert "result" in body(r)
        h = headers(method="tools/list")
        for n in range(2, limit + 1):  # requests 2..N succeed
            r = await c.post("/mcp", json=rpc("tools/list", n), headers=h)
            assert "result" in body(r), n
        r = await c.post("/mcp", json=rpc("tools/list", limit + 1), headers=h)  # N+1
        err = body(r)["error"]
        assert "Rate limit exceeded" in err["message"]


async def test_verifier_compares_all_tokens() -> None:
    v = SingleTokenVerifier(["a" * 32, "b" * 32])
    assert (await v.verify_token("b" * 32)) is not None
    tok = await v.verify_token("a" * 32)
    assert tok is not None and tok.client_id == "owner" and tok.scopes == []
    assert await v.verify_token("c" * 32) is None
    assert await v.verify_token("\udcff") is None  # unencodable: None, not an exception


async def test_guard_passes_lifespan_and_health() -> None:
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["type"])

    guard = HttpGuard(app, max_bytes=10, allowed_origins=[])
    await guard({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    await guard(
        {"type": "http", "path": "/health", "headers": [(b"content-length", b"999")]},
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
    )
    assert seen == ["lifespan", "http"]


async def _guard_status(headers_: list[tuple[bytes, bytes]], origins: list[str]) -> int:
    sent: list[dict[str, Any]] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    guard = HttpGuard(app, max_bytes=10, allowed_origins=origins)
    await guard({"type": "http", "path": "/mcp", "headers": headers_}, receive, send)
    return int(sent[0]["status"])


async def test_non_ascii_content_length_400() -> None:
    # "²" and Arabic-Indic digits pass str.isdigit() but are not a valid length.
    for value in (b"\xb2", "²".encode(), "١٢".encode()):
        assert await _guard_status([(b"content-length", value)], []) == 400


async def test_origin_case_insensitive() -> None:
    h = [(b"origin", b"HTTPS://App.Example.org")]
    assert await _guard_status(h, ["https://app.example.ORG/"]) == 200
    assert (
        await _guard_status([(b"origin", b"https://evil.com")], ["https://app.example.org"]) == 403
    )
