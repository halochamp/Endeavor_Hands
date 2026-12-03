#!/bin/bash
# Start the relay: it connects OUT to the gateway and launches the main Hands server.py for each session.
# It reads ONLY the relay token from the env file (never the owner hash or session secret), and relay_client.py
# removes every gateway variable from the environment of the Hands process.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${ENDEAVOR_PYTHON:-$ROOT/../.venv/bin/python3}"
[[ -x "$PYTHON" ]] || { echo "Missing Python interpreter: $PYTHON (run install_library/install.sh from the repo root, then: .venv/bin/python -m pip install \"fastapi>=0.115\")" >&2; exit 2; }
ENV_FILE="${ENDEAVOR_GATEWAY_ENV:-$HOME/.endeavor-hands-gateway/gateway.env}"

if [[ -z "${ENDEAVOR_RELAY_TOKEN:-}" && -f "$ENV_FILE" ]]; then
  [[ "$(stat -f %Lp "$ENV_FILE")" == "600" && "$(stat -f %u "$ENV_FILE")" == "$(id -u)" ]] || {
    echo "$ENV_FILE must be mode 600 and owned by you." >&2; exit 2; }
  ENDEAVOR_RELAY_TOKEN="$(sed -n "s/^ENDEAVOR_RELAY_TOKEN='\(.*\)'$/\1/p" "$ENV_FILE")"
  export ENDEAVOR_RELAY_TOKEN
fi
if [[ -z "${ENDEAVOR_RELAY_TOKEN:-}" ]]; then
  echo "ENDEAVOR_RELAY_TOKEN is required (run setup_env.sh first)." >&2
  exit 2
fi
export ENDEAVOR_RELAY_URL="${ENDEAVOR_RELAY_URL:-ws://127.0.0.1:8780/relay/ws}"

cd "$ROOT"
exec "$PYTHON" relay_client.py
