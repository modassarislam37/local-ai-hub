#!/usr/bin/env bash
# Start Local AI Hub: one local process serving the API and the built UI on http://127.0.0.1:8765
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ -x "$ROOT/backend/.venv/bin/python" ] || { echo "Run ./scripts/setup.sh first"; exit 1; }
[ -d "$ROOT/apps/frontend/out" ] || { echo "Frontend not built; run ./scripts/setup.sh"; exit 1; }
cd "$ROOT/backend"
echo "Local AI Hub → http://127.0.0.1:${HUB_PORT:-8765}"
exec .venv/bin/python -m hub
