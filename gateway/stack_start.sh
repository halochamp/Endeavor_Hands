#!/bin/bash
# Start gateway + relay + cloudflared in the BACKGROUND and return .
# Idempotent: a piece that already runs is left alone. Each piece logs to ~/.endeavor-hands-gateway/logs/.
# Stop: ./stack_stop.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
HOME_DIR="${ENDEAVOR_GATEWAY_HOME:-$HOME/.endeavor-hands-gateway}"
LOGS="$HOME_DIR/logs"

[[ -f "$HOME_DIR/gateway.env" && -f "$HOME_DIR/cloudflared.yml" ]] || {
  echo "setup missing in $HOME_DIR: run gateway/setup_env.sh and gateway/create_tunnel.sh first" >&2; exit 2; }
umask 077
mkdir -p "$LOGS"
cd "$ROOT"
export ENDEAVOR_GATEWAY_HOME="$HOME_DIR"

# Anchored to the real command lines (a loose substring also matches any shell whose text mentions the name).
up() { pgrep -f "$1" >/dev/null 2>&1; }

# `a || b &` would background the whole list as a subshell that keeps the CALLER's stdout/stderr open for the life
# of the service (a caller that captures output would wait forever). Background only the service, fully redirected.
launch() { nohup "$1" >> "$2" 2>&1 < /dev/null & }

up '^[^ ]*python[0-9.]* oauth_gateway\.py$' || launch ./start_gateway.sh "$LOGS/gateway.log"

# the relay and the tunnel need the gateway to answer first
for _ in $(seq 1 30); do
  curl -fs -o /dev/null "http://127.0.0.1:${PORT:-8780}/healthz" && break
  sleep 1
done
curl -fsS -o /dev/null "http://127.0.0.1:${PORT:-8780}/healthz" || { echo "gateway did not answer on :${PORT:-8780}; see $LOGS/gateway.log" >&2; exit 3; }

up '^[^ ]*python[0-9.]* relay_client\.py$' || launch ./start_relay.sh "$LOGS/relay.log"
up '^[^ ]*cloudflared tunnel .* run endeavor-hands$' || launch ./start_cloudflared.sh "$LOGS/cloudflared.log"
exit 0
