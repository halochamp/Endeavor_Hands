#!/bin/bash
# Start the OAuth/MCP gateway (127.0.0.1 only). Reads ~/.endeavor-hands-gateway/gateway.env (made by setup_env.sh).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${ENDEAVOR_PYTHON:-$ROOT/../.venv/bin/python3}"
[[ -x "$PYTHON" ]] || { echo "Missing Python interpreter: $PYTHON (run install_library/install.sh from the repo root, then: .venv/bin/python -m pip install \"fastapi>=0.115\")" >&2; exit 2; }
ENV_FILE="${ENDEAVOR_GATEWAY_ENV:-$HOME/.endeavor-hands-gateway/gateway.env}"

if [[ -f "$ENV_FILE" ]]; then
  [[ "$(stat -f %Lp "$ENV_FILE")" == "600" && "$(stat -f %u "$ENV_FILE")" == "$(id -u)" ]] || {
    echo "$ENV_FILE must be mode 600 and owned by you." >&2; exit 2; }
  set -a; source "$ENV_FILE"; set +a
fi

if [[ -z "${ENDEAVOR_RELAY_TOKEN:-}" ]]; then
  echo "ENDEAVOR_RELAY_TOKEN is required (run setup_env.sh first)." >&2
  exit 2
fi
if [[ -z "${ENDEAVOR_OWNER_PASSWORD_HASH:-}" && -z "${ENDEAVOR_OWNER_SECRET:-}" ]]; then
  echo "Set ENDEAVOR_OWNER_PASSWORD_HASH (recommended) or ENDEAVOR_OWNER_SECRET (development compatibility only)." >&2
  exit 2
fi
if [[ "${ENDEAVOR_PRODUCTION:-0}" == "1" && -z "${ENDEAVOR_OWNER_PASSWORD_HASH:-}" ]]; then
  echo "Production mode requires ENDEAVOR_OWNER_PASSWORD_HASH; ENDEAVOR_OWNER_SECRET is not accepted." >&2
  exit 2
fi
export ENDEAVOR_PUBLIC_BASE_URL="${ENDEAVOR_PUBLIC_BASE_URL:-http://127.0.0.1:${PORT:-8780}}"

cd "$ROOT"
exec "$PYTHON" oauth_gateway.py
