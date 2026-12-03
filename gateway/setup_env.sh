#!/bin/bash
# One-time production setup. Usage: ./setup_env.sh hands.example.com
# Asks for the owner password (hidden), generates the other secrets, and writes
# ~/.endeavor-hands-gateway/gateway.env (mode 600). Nothing secret is printed.
set -euo pipefail

HOST="${1:?usage: setup_env.sh <public-hostname, e.g. hands.example.com>}"
[[ "$HOST" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || { echo "invalid hostname: $HOST" >&2; exit 2; }
ROOT="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${ENDEAVOR_PYTHON:-$ROOT/../.venv/bin/python3}"
[[ -x "$PYTHON" ]] || { echo "Missing Python interpreter: $PYTHON (run install_library/install.sh from the repo root, then: .venv/bin/python -m pip install \"fastapi>=0.115\")" >&2; exit 2; }
DIR="${ENDEAVOR_GATEWAY_HOME:-$HOME/.endeavor-hands-gateway}"
ENV_FILE="$DIR/gateway.env"

[[ ! -e "$ENV_FILE" ]] || { echo "$ENV_FILE already exists. Remove it first if you really want new secrets (this signs Gemini out)." >&2; exit 2; }
umask 077
mkdir -p "$DIR"; chmod 700 "$DIR"

cd "$ROOT"
HASH="$("$PYTHON" make_owner_hash.py)"                      # prompts on the terminal; prints only the scrypt hash
[[ "$HASH" == scrypt\$* ]] || { echo "could not create the owner password hash" >&2; exit 2; }
SESSION="$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(48))')"
RELAY="$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(48))')"

{
  echo "ENDEAVOR_PRODUCTION='1'"
  echo "ENDEAVOR_PUBLIC_BASE_URL='https://$HOST'"
  echo "ENDEAVOR_TRUSTED_HOSTS='$HOST,127.0.0.1'"   # 127.0.0.1: the local relay connects over loopback
  echo "ENDEAVOR_OWNER_PASSWORD_HASH='$HASH'"
  echo "ENDEAVOR_SESSION_SECRET='$SESSION'"
  echo "ENDEAVOR_RELAY_TOKEN='$RELAY'"
  echo "ENDEAVOR_GATEWAY_STATE='$DIR/oauth_gateway.sqlite3'"
  echo "ENDEAVOR_ACCESS_TOKEN_TTL='3600'"
  echo "ENDEAVOR_REFRESH_TOKEN_TTL='604800'"
  echo "ENDEAVOR_OWNER_SESSION_TTL='900'"
  echo "ENDEAVOR_MCP_TIMEOUT='120'"
  echo "ENDEAVOR_MCP_RATE_LIMIT='120'"
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"
echo "Wrote $ENV_FILE (mode 600). Public URL for Gemini: https://$HOST/mcp"
