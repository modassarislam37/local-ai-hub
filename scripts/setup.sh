#!/usr/bin/env bash
# One-time setup: Python venv + backend deps, frontend deps + production build.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys; exit(0 if (3,11) <= sys.version_info[:2] < (3,14) else 1)'; then PY="$c"; break; fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.11-3.13 is required"; exit 1; }
command -v npm >/dev/null || { echo "Node.js 20+ (npm) is required"; exit 1; }

echo "==> Backend ($($PY --version))"
"$PY" -m venv "$ROOT/backend/.venv"
"$ROOT/backend/.venv/bin/pip" install -q --upgrade pip
"$ROOT/backend/.venv/bin/pip" install -q -r "$ROOT/backend/requirements-dev.txt"

echo "==> Frontend"
cd "$ROOT/apps/frontend"
npm install --no-audit --no-fund
npm run build

echo
echo "Setup complete. Start Local AI Hub with: ./scripts/start.sh"
