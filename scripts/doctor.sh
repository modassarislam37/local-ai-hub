#!/usr/bin/env bash
# Check (and optionally repair) Local AI Hub's database and runtime health.
#   ./scripts/doctor.sh [--full] [--fix] [--backup] [--migrate] [--json]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ -x "$ROOT/backend/.venv/bin/python" ] || { echo "Run ./scripts/setup.sh first"; exit 1; }
cd "$ROOT/backend" && exec .venv/bin/python -m hub doctor "$@"
