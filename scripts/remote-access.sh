#!/usr/bin/env bash
# Reach Local AI Hub from your own devices (phone, laptop, tablet) through Tailscale.
#
#   ./scripts/remote-access.sh on      share the hub on your private tailnet (HTTPS)
#   ./scripts/remote-access.sh off     stop sharing
#   ./scripts/remote-access.sh status
#
# Only devices signed in to YOUR Tailscale account can reach it; it is not on the public
# internet (this script never uses Tailscale Funnel). The hub keeps listening on 127.0.0.1;
# `tailscale serve` forwards HTTPS from your tailnet to it. Login and API keys still apply.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/backend/.env"
PORT="${HUB_PORT:-8765}"

TS="$(command -v tailscale || true)"
[ -z "$TS" ] && [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ] && TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
if [ -z "$TS" ]; then
  echo "Tailscale is not installed. Install it (brew install --cask tailscale, or the Mac App Store),"
  echo "open it, sign in, then run this script again."
  exit 1
fi

dns_name() {
  "$TS" status --json 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'
}

set_env() {  # set_env KEY VALUE  (VALUE empty = remove)
  touch "$ENV_FILE"
  grep -v "^$1=" "$ENV_FILE" > "$ENV_FILE.tmp" || true
  [ -n "$2" ] && echo "$1=$2" >> "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
}

case "${1:-status}" in
  on)
    NAME="$(dns_name)" || { echo "Tailscale is not signed in. Open Tailscale and sign in first."; exit 1; }
    [ -z "$NAME" ] && { echo "Could not read this Mac's Tailscale name. Is Tailscale connected?"; exit 1; }
    STATUS="$(curl -s -m 3 "http://127.0.0.1:$PORT/api/auth/status" || true)"
    if [ -z "$STATUS" ]; then echo "The hub is not running on port $PORT. Start it first (./scripts/start.sh)."; exit 1; fi
    if echo "$STATUS" | grep -q '"setup_required":true'; then
      echo "Create your hub account first (open http://127.0.0.1:$PORT). Remote access is refused without a login."
      exit 1
    fi
    set_env HUB_EXTRA_HOSTS "[\"$NAME\"]"
    "$TS" serve --bg --https=443 "http://127.0.0.1:$PORT"
    echo
    echo "Shared on your tailnet. Restart the hub so it accepts the new address:"
    echo "  (stop it, then ./scripts/start.sh, or ./scripts/install-service.sh if you use the login service)"
    echo
    echo "From any of your devices signed in to Tailscale:"
    echo "  Hub UI : https://$NAME"
    echo "  API    : https://$NAME/v1     (e.g. POST https://$NAME/v1/respond)"
    ;;
  off)
    "$TS" serve --https=443 off 2>/dev/null || "$TS" serve reset
    set_env HUB_EXTRA_HOSTS ""
    echo "Remote access is off. Restart the hub to drop the Tailscale address."
    ;;
  status)
    "$TS" serve status || true
    grep '^HUB_EXTRA_HOSTS=' "$ENV_FILE" 2>/dev/null || echo "HUB_EXTRA_HOSTS not set (remote access off)"
    ;;
  *) echo "usage: $0 on|off|status"; exit 2 ;;
esac
