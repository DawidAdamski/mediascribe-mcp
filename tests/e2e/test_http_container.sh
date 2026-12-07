#!/usr/bin/env bash
# End-to-end check of the hardened CPU container in HTTP mode.
# Works with Docker and with Podman's docker CLI (compose provider differences handled below).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# Isolated from any real deployment: dedicated compose project (own volumes) and a
# throwaway secrets directory; docker/secrets is never touched.
PROJECT="mediascribe-e2e"
SECRETS_DIR="$(mktemp -d)"
chmod 0700 "$SECRETS_DIR"
export MEDIASCRIBE_SECRETS_DIR="$SECRETS_DIR"
TOKEN_FILE="$SECRETS_DIR/auth_token"
COMPOSE=(docker compose -p "$PROJECT" -f "$ROOT/docker/compose.yaml")
# Host port is overridable when 8000 is taken (compose reads MEDIASCRIBE_HOST_PORT).
export MEDIASCRIBE_HOST_PORT="${MEDIASCRIBE_HOST_PORT:-8000}"
URL="http://127.0.0.1:$MEDIASCRIBE_HOST_PORT"
# Podman builds OCI images by default, which drop HEALTHCHECK; Docker ignores this variable.
export BUILDAH_FORMAT=docker
ACCEPT="Accept: application/json, text/event-stream"
FAILED=0

cleanup() {
  "${COMPOSE[@]}" down -v >/dev/null 2>&1 || true
  rm -rf "$SECRETS_DIR"
}
trap cleanup EXIT

check() { # check <description> <condition-exit-code>
  if [ "$2" -eq 0 ]; then echo "PASS: $1"; else echo "FAIL: $1"; FAILED=1; fi
}

mcp_post() { # mcp_post <json> [extra curl args...] -> prints body, then status on last line
  local body="$1"; shift
  curl -sS -m 15 -w '\n%{http_code}' -X POST "$URL/mcp" \
    -H 'Content-Type: application/json' -H "$ACCEPT" "$@" -d "$body" || printf '\n000'
}

cd "$ROOT"
docker build -t mediascribe-mcp:local -f docker/Dockerfile .

umask 077
openssl rand -hex 32 > "$TOKEN_FILE"
chmod 0444 "$TOKEN_FILE"  # the container user (UID 10001) must be able to read it
TOKEN="$(cat "$TOKEN_FILE")"

"${COMPOSE[@]}" up -d

# Wait for healthy (max 60 s). Docker reports .State.Health, Podman .State.Healthcheck;
# poll /health directly only when inspect reports nothing.
CID="$("${COMPOSE[@]}" ps -q mediascribe)"
healthy=1
for _ in $(seq 1 30); do
  st="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else if .State.Healthcheck}}{{.State.Healthcheck.Status}}{{end}}' "$CID" 2>/dev/null || true)"
  if [ -z "$st" ]; then
    curl -fsS -m 2 "$URL/health" >/dev/null 2>&1 && st=healthy
  fi
  if [ "$st" = "healthy" ]; then healthy=0; break; fi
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
rc=0
uid="$("${COMPOSE[@]}" exec -T mediascribe id -u 2>/dev/null | tr -d '\r\n')" || uid=""
[ "$uid" = "10001" ] || rc=1
check "runs as UID 10001 (got '${uid:-exec failed}')" "$rc"

# (d) read-only root filesystem. Each check first proves exec works (container alive), then
# requires the touch itself to fail with "Read-only file system".
in_ct() { "${COMPOSE[@]}" exec -T mediascribe "$@"; }
expect_readonly() { # expect_readonly <path> <description>
  local msg rc=0
  if ! in_ct true >/dev/null 2>&1; then check "$2 (exec failed)" 1; return; fi
  msg="$(in_ct sh -c "touch '$1' 2>&1" 2>&1)" && rc=1
  grep -qi 'read-only file system' <<<"$msg" || rc=1
  check "$2" "$rc"
}
expect_readonly /app/x "touch /app/x fails with Read-only file system"
# /data/notes is owned by UID 10001 but lives on the rootfs (no volume mounted), so only
# read_only can make this fail; /data/cache is a volume and must stay writable.
expect_readonly /data/notes/x "app-owned /data/notes on rootfs is read-only"
rc=0
in_ct touch /data/cache/ok >/dev/null 2>&1 || rc=1
check "volume /data/cache is writable" "$rc"

# (e) foreign Origin -> 403
out="$(mcp_post "$LIST" -H "Authorization: Bearer $TOKEN" -H 'Origin: https://evil.com')"; code="${out##*$'\n'}"
rc=0; [ "$code" = "403" ] || rc=1
check "Origin https://evil.com -> 403 (got $code)" "$rc"

if [ "$FAILED" -ne 0 ]; then echo "E2E FAILED"; exit 1; fi
echo "E2E OK"
