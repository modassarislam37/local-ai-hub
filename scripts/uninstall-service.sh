#!/usr/bin/env bash
# Stop and remove the Local AI Hub login service. Your data (~/.local-ai-hub) is kept.
set -euo pipefail
LABEL="com.localaihub.server"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Local AI Hub service removed. Data in ~/.local-ai-hub is unchanged."
