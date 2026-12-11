#!/usr/bin/env bash
# Run real end-to-end CLI tests against a live local FastAPI server (no HTTP mocks).
# Usage: scripts/cli_e2e.sh [extra pytest args...]
set -euo pipefail
cd "$(dirname "$0")/.."

export VS_GATE_REMOTE=0

# Reuse an existing PostgreSQL on :55432 (Docker Compose or host PG17); otherwise try Docker Compose.
if ! nc -z 127.0.0.1 55432 2>/dev/null; then
  if command -v docker >/dev/null 2>&1; then
    echo "== starting postgres + redis via docker compose"
    docker compose up -d --wait postgres redis >/dev/null || true
  fi
fi

if ! nc -z 127.0.0.1 55432 2>/dev/null; then
  echo "error: PostgreSQL is not reachable on 127.0.0.1:55432 (or set VS_TEST_DATABASE_URL)" >&2
  exit 1
fi

echo "== running CLI E2E tests (tests/e2e_cli)"
uv run pytest -q -m e2e tests/e2e_cli "$@"
