#!/usr/bin/env bash
# Run Local AI Hub as a per-user background service (macOS LaunchAgent): it starts at login,
# restarts if it crashes, and serves the API to every app on this Mac at 127.0.0.1:8765.
# Undo with ./scripts/uninstall-service.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.localaihub.server"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGS="$HOME/.local-ai-hub/logs"
PORT="${HUB_PORT:-8765}"

[ "$(uname)" = "Darwin" ] || { echo "This script is for macOS (use a systemd --user unit on Linux)."; exit 1; }
[ -x "$ROOT/backend/.venv/bin/python" ] || { echo "Run ./scripts/setup.sh first"; exit 1; }
[ -d "$ROOT/apps/frontend/out" ] || { echo "Frontend not built; run ./scripts/setup.sh"; exit 1; }
mkdir -p "$LOGS" "$HOME/Library/LaunchAgents"

if lsof -ti tcp:"$PORT" >/dev/null 2>&1 && ! launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  echo "Port $PORT is in use (is Local AI Hub already running from a terminal?). Stop it first."
  exit 1
fi

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT/backend/.venv/bin/python</string>
    <string>-m</string>
    <string>hub</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT/backend</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HUB_HOST</key><string>127.0.0.1</string>
    <key>HUB_PORT</key><string>$PORT</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOGS/hub.log</string>
  <key>StandardErrorPath</key><string>$LOGS/hub.log</string>
</dict>
</plist>
PLIST

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
for _ in $(seq 1 30); do
  curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null && break
  sleep 0.5
done
if curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null; then
  echo "Local AI Hub is running as a login service → http://127.0.0.1:$PORT"
  echo "API for every app on this Mac: http://127.0.0.1:$PORT/v1   (logs: $LOGS/hub.log)"
else
  echo "Service installed but not responding yet; check $LOGS/hub.log"
  exit 1
fi
