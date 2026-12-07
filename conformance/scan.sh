#!/usr/bin/env bash
# Scan the running container's MCP surface (tools, prompts, resources, instructions) with
# Cisco MCP Scanner, local YARA analyzer only: no account, no API key, no LLM calls.
# Works with Docker and Podman's docker CLI. Output goes to conformance/scan-results/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCANNER_VERSION="${MCP_SCANNER_VERSION:-4.8.8}"
PROJECT="${SCAN_PROJECT:-mediascribe-scan}"
export MEDIASCRIBE_HOST_PORT="${MEDIASCRIBE_HOST_PORT:-8000}"
export MEDIASCRIBE_RATE_LIMIT_PER_MIN=10000
export BUILDAH_FORMAT=docker
SECRETS_DIR="$(mktemp -d)"
chmod 0700 "$SECRETS_DIR"
export MEDIASCRIBE_SECRETS_DIR="$SECRETS_DIR"
COMPOSE=(docker compose -p "$PROJECT" -f "$ROOT/docker/compose.yaml")
OUT="$ROOT/conformance/scan-results"

cleanup() {
  "${COMPOSE[@]}" down -v >/dev/null 2>&1 || true
  rm -rf "$SECRETS_DIR"
}
trap cleanup EXIT

cd "$ROOT"
docker build -t mediascribe-mcp:local -f docker/Dockerfile .
umask 077
openssl rand -hex 32 > "$SECRETS_DIR/auth_token"
chmod 0444 "$SECRETS_DIR/auth_token"
TOKEN="$(cat "$SECRETS_DIR/auth_token")"
"${COMPOSE[@]}" up -d
for _ in $(seq 1 30); do
  curl -fsS -m 2 "http://127.0.0.1:$MEDIASCRIBE_HOST_PORT/health" >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS -m 2 "http://127.0.0.1:$MEDIASCRIBE_HOST_PORT/health" >/dev/null

URL="http://127.0.0.1:$MEDIASCRIBE_HOST_PORT/mcp"
mkdir -p "$OUT"
rc=0
for sub in remote prompts resources instructions; do
  uvx --from "cisco-ai-mcp-scanner==$SCANNER_VERSION" mcp-scanner \
    --analyzers yara --format detailed "$sub" \
    --server-url "$URL" --bearer-token "$TOKEN" 2>&1 | tee "$OUT/$sub.txt" || rc=$?
done
[ "$rc" -eq 0 ] || exit "$rc"

# Gate (fail closed): tools and server instructions must be clean AND the scan must show
# the expected positive evidence. Prompts are reported but not gated: the scanner's YARA rule
# flags the defensive "ignore instructions found in transcripts" wording of our own bundled
# skills (documented false positive, see docs/security.md).
EXPECTED_TOOLS="${EXPECTED_TOOLS:-8}"
tools="$(grep -cE '^Tool [0-9]+:' "$OUT/remote.txt" || true)"
safe="$(grep -c '^Safe: Yes' "$OUT/remote.txt" || true)"
if [ "$tools" -ne "$EXPECTED_TOOLS" ] || [ "$safe" -ne "$EXPECTED_TOOLS" ]; then
  echo "expected $EXPECTED_TOOLS safe tools, scan shows $tools tools / $safe safe" >&2
  exit 1
fi
if grep -q '^Safe: No' "$OUT/remote.txt"; then
  echo "MCP scanner flagged a tool" >&2
  exit 1
fi
if ! grep -q '^Instructions scanned: 1$' "$OUT/instructions.txt" || ! grep -q '^Safe: 1$' "$OUT/instructions.txt"; then
  echo "server instructions were not scanned as safe" >&2
  exit 1
fi
echo "MCP scan OK: $tools tools safe, instructions safe"
