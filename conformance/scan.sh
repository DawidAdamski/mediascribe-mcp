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
# The resources scan reads only text/plain and text/html by default; the bundled skills
# are served as text/markdown (SKILL.md) and application/json (_manifest).
MIME_TYPES="text/plain,text/html,text/markdown,application/json"
for sub in remote prompts resources instructions; do
  extra=()
  [ "$sub" = resources ] && extra=(--mime-types "$MIME_TYPES")
  uvx --from "cisco-ai-mcp-scanner==$SCANNER_VERSION" mcp-scanner \
    --analyzers yara --format detailed "$sub" \
    --server-url "$URL" --bearer-token "$TOKEN" ${extra[@]+"${extra[@]}"} 2>&1 | tee "$OUT/$sub.txt" || rc=$?
done
[ "$rc" -eq 0 ] || exit "$rc"

# Gate (fail closed): tools, prompts, resources and server instructions must all be clean
# AND the scan must show the expected positive evidence (everything scanned, nothing
# skipped or incomplete), so a prompt that cannot be fetched also fails.
EXPECTED_TOOLS="${EXPECTED_TOOLS:-8}"
EXPECTED_PROMPTS="${EXPECTED_PROMPTS:-3}"
EXPECTED_RESOURCES="${EXPECTED_RESOURCES:-6}"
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
for want in "Prompts scanned: $EXPECTED_PROMPTS" "Safe prompts: $EXPECTED_PROMPTS" \
  "Unsafe prompts: 0" "Incomplete prompts: 0"; do
  if ! grep -qx "$want" "$OUT/prompts.txt"; then
    echo "prompt scan: expected '$want'" >&2
    exit 1
  fi
done
if grep -q 'Could not fetch prompt' "$OUT/prompts.txt"; then
  echo "prompt scan: a prompt could not be fetched" >&2
  exit 1
fi
for want in "Resources found: $EXPECTED_RESOURCES" "Scanned: $EXPECTED_RESOURCES" \
  "Skipped: 0" "Failed: 0" "Safe resources: $EXPECTED_RESOURCES" "Unsafe resources: 0"; do
  if ! grep -qx "$want" "$OUT/resources.txt"; then
    echo "resource scan: expected '$want'" >&2
    exit 1
  fi
done
echo "MCP scan OK: $tools tools, $EXPECTED_PROMPTS prompts, $EXPECTED_RESOURCES resources and instructions safe"
