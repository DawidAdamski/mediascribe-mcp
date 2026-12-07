#!/usr/bin/env bash
# Run the MCP conformance suite against the hardened container, through a header-injecting
# proxy (the suite cannot send Authorization; the server has no auth-free mode).
# Works with Docker and Podman's docker CLI. Results go to conformance/results/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Pinned: --requirements exists only in the 0.2 alpha line (0.1.x has no 2026-07-28).
SUITE_VERSION="${CONFORMANCE_VERSION:-0.2.0-alpha.12}"
PROJECT="${CONFORMANCE_PROJECT:-mediascribe-conf}"
export MEDIASCRIBE_HOST_PORT="${MEDIASCRIBE_HOST_PORT:-8000}"
PROXY_PORT="${PROXY_PORT:-8001}"
export MEDIASCRIBE_RATE_LIMIT_PER_MIN=10000
export BUILDAH_FORMAT=docker
SECRETS_DIR="$(mktemp -d)"
chmod 0700 "$SECRETS_DIR"
export MEDIASCRIBE_SECRETS_DIR="$SECRETS_DIR"
COMPOSE=(docker compose -p "$PROJECT" -f "$ROOT/docker/compose.yaml")
PROXY_PID=""

cleanup() {
  [ -z "$PROXY_PID" ] || kill "$PROXY_PID" 2>/dev/null || true
  "${COMPOSE[@]}" down -v >/dev/null 2>&1 || true
  rm -rf "$SECRETS_DIR"
}
trap cleanup EXIT

cd "$ROOT"
docker build -t mediascribe-mcp:local -f docker/Dockerfile .
umask 077
openssl rand -hex 32 > "$SECRETS_DIR/auth_token"
chmod 0444 "$SECRETS_DIR/auth_token"
"${COMPOSE[@]}" up -d

for _ in $(seq 1 30); do
  curl -fsS -m 2 "http://127.0.0.1:$MEDIASCRIBE_HOST_PORT/health" >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS -m 2 "http://127.0.0.1:$MEDIASCRIBE_HOST_PORT/health" >/dev/null

uv run python conformance/auth_proxy.py --listen-port "$PROXY_PORT" \
  --upstream "http://127.0.0.1:$MEDIASCRIBE_HOST_PORT" --token-file "$SECRETS_DIR/auth_token" &
PROXY_PID=$!
for _ in $(seq 1 15); do
  curl -fsS -m 2 "http://127.0.0.1:$PROXY_PORT/health" >/dev/null 2>&1 && break
  sleep 1
done

rm -rf conformance/results
rc=0
npx -y "@modelcontextprotocol/conformance@$SUITE_VERSION" server \
  --url "http://127.0.0.1:$PROXY_PORT/mcp" \
  --requirements 2026-07-28 \
  --expected-failures conformance/expected-failures.yaml \
  --output-dir conformance/results || rc=$?
"${COMPOSE[@]}" logs --tail 80 > conformance/results/server.log 2>&1 || true
exit "$rc"
