#!/usr/bin/env bash
# Run the full automated test suite (backend + frontend + type check + production build).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
echo "==> Backend tests"
cd "$ROOT/backend" && .venv/bin/python -m pytest -q
echo "==> Frontend tests"
cd "$ROOT/apps/frontend" && npm test --silent && npm run typecheck --silent
echo "==> Frontend build"
npm run build --silent >/dev/null && echo "build ok"
