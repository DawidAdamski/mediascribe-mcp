"""TEST-ONLY reverse proxy for the conformance job. Never deploy it.

The conformance suite cannot send an Authorization header, and the server has no
unauthenticated mode (and must not get one). This proxy adds the bearer token and
forwards everything else unchanged, streaming responses (SSE) as they arrive.

Usage: python conformance/auth_proxy.py --listen-port 8001 --upstream http://127.0.0.1:8000 \
    --token-file /path/to/auth_token
"""

from __future__ import annotations

import argparse
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "host",
}


def build_app(upstream: str, token: str) -> Starlette:
    client = httpx.AsyncClient(base_url=upstream, timeout=None)

    async def proxy(request: Request) -> Response:
        headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["authorization"] = f"Bearer {token}"
        url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        upstream_req = client.build_request(
            request.method, url, headers=headers, content=request.stream()
        )
        resp = await client.send(upstream_req, stream=True)
        out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in HOP_BY_HOP}
        return StreamingResponse(
            resp.aiter_raw(),
            status_code=resp.status_code,
            headers=out_headers,
            background=None,
        )

    return Starlette(
        routes=[Route("/{path:path}", proxy, methods=["GET", "POST", "DELETE", "OPTIONS"])]
    )


def main() -> None:
    ap = argparse.ArgumentParser(
        description="TEST-ONLY proxy that injects a bearer token for the conformance suite."
    )
    ap.add_argument("--listen-port", type=int, default=8001)
    ap.add_argument("--upstream", default="http://127.0.0.1:8000")
    ap.add_argument("--token-file", required=True)
    args = ap.parse_args()
    token = Path(args.token_file).read_text().strip()
    uvicorn.run(build_app(args.upstream, token), host="127.0.0.1", port=args.listen_port)


if __name__ == "__main__":
    main()
