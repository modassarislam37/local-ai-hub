#!/usr/bin/env bash
# Development: backend with auto-reload on :8765 and Next.js dev server on :3000.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
.venv/bin/uvicorn hub.main:app --host 127.0.0.1 --port "${HUB_PORT:-8765}" --reload &
BACK=$!
trap 'kill $BACK 2>/dev/null' EXIT
cd "$ROOT/apps/frontend"
npm run dev
