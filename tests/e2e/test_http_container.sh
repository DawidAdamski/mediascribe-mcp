#!/usr/bin/env bash
# End-to-end check of the hardened CPU container in HTTP mode.
# Works with Docker and with Podman's docker CLI (compose provider differences handled below).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/docker/compose.yaml")
TOKEN_FILE="$ROOT/docker/secrets/auth_token"
# Host port is overridable when 8000 is taken (compose reads YTMCP_HOST_PORT).
export YTMCP_HOST_PORT="${YTMCP_HOST_PORT:-8000}"
URL="http://127.0.0.1:$YTMCP_HOST_PORT"
# Podman builds OCI images by default, which drop HEALTHCHECK; Docker ignores this variable.
export BUILDAH_FORMAT=docker
ACCEPT="Accept: application/json, text/event-stream"
FAILED=0

cleanup() {
  "${COMPOSE[@]}" down -v >/dev/null 2>&1 || true
  rm -f "$TOKEN_FILE"
}
trap cleanup EXIT

check() { # check <description> <condition-exit-code>
  if [ "$2" -eq 0 ]; then echo "PASS: $1"; else echo "FAIL: $1"; FAILED=1; fi
}

mcp_post() { # mcp_post <json> [extra curl args...] -> prints body, then status on last line
  local body="$1"; shift
  curl -sS -m 15 -w '\n%{http_code}' -X POST "$URL/mcp" \
    -H 'Content-Type: application/json' -H "$ACCEPT" "$@" -d "$body"
}

cd "$ROOT"
docker build -t yt-transcript-mcp:local -f docker/Dockerfile .

mkdir -p docker/secrets
umask 077
openssl rand -hex 32 > "$TOKEN_FILE"
chmod 0444 "$TOKEN_FILE"  # the container user (UID 10001) must be able to read it
TOKEN="$(cat "$TOKEN_FILE")"

"${COMPOSE[@]}" up -d

# Wait for healthy (max 60 s). Docker reports .State.Health, Podman .State.Healthcheck;
# as a last resort poll /health directly.
CID="$("${COMPOSE[@]}" ps -q yt-transcript-mcp)"
healthy=1
for _ in $(seq 1 30); do
  st="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else if .State.Healthcheck}}{{.State.Healthcheck.Status}}{{end}}' "$CID" 2>/dev/null || true)"
  if [ "$st" = "healthy" ] || curl -fsS -m 2 "$URL/health" >/dev/null 2>&1; then healthy=0; break; fi
  sleep 2
done
check "container becomes healthy within 60 s" "$healthy"
[ "$healthy" -eq 0 ] || { "${COMPOSE[@]}" logs --tail 50 || true; exit 1; }

INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"e2e","version":"0"}}}'
LIST='{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'

# (a) no token -> 401
rc=0
out="$(mcp_post "$INIT")"; code="${out##*$'\n'}"
rc=0; [ "$code" = "401" ] || rc=1
check "initialize without token -> 401 (got $code)" "$rc"

# (b) with token -> tools/list has get_transcript, not transcribe_file
out="$(mcp_post "$LIST" -H "Authorization: Bearer $TOKEN")"; code="${out##*$'\n'}"
rc=0
[ "$code" = "200" ] && grep -q 'get_transcript' <<<"$out" && ! grep -q 'transcribe_file' <<<"$out" || rc=1
check "tools/list has get_transcript and hides transcribe_file (HTTP $code)" "$rc"

# (c) runs as UID 10001
uid="$("${COMPOSE[@]}" exec -T yt-transcript-mcp id -u | tr -d '\r\n')"
rc=0; [ "$uid" = "10001" ] || rc=1
check "runs as UID 10001 (got $uid)" "$rc"

# (d) read-only root filesystem
if "${COMPOSE[@]}" exec -T yt-transcript-mcp touch /app/x >/dev/null 2>&1; then rc=1; else rc=0; fi
check "touch /app/x fails (read-only rootfs)" "$rc"

# (e) foreign Origin -> 403
out="$(mcp_post "$LIST" -H "Authorization: Bearer $TOKEN" -H 'Origin: https://evil.com')"; code="${out##*$'\n'}"
rc=0; [ "$code" = "403" ] || rc=1
check "Origin https://evil.com -> 403 (got $code)" "$rc"

if [ "$FAILED" -ne 0 ]; then echo "E2E FAILED"; exit 1; fi
echo "E2E OK"
