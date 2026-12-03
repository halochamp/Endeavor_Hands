#!/bin/bash
# Create the Cloudflare named tunnel for the gateway and point a DNS name at it. Changes your Cloudflare
# account (a tunnel + one CNAME). Usage: ./create_tunnel.sh hands.example.com
set -euo pipefail

HOST="${1:?usage: create_tunnel.sh <public-hostname>}"
[[ "$HOST" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || { echo "invalid hostname" >&2; exit 2; }
CF="${CLOUDFLARED:-/opt/homebrew/bin/cloudflared}"
NAME="endeavor-hands"
DIR="${ENDEAVOR_GATEWAY_HOME:-$HOME/.endeavor-hands-gateway}"
PORT="${PORT:-8780}"
umask 077; mkdir -p "$DIR"; chmod 700 "$DIR"

if "$CF" tunnel list 2>/dev/null | awk '{print $2}' | grep -qx "$NAME"; then
  echo "tunnel $NAME already exists; reusing it"
else
  "$CF" tunnel create "$NAME" >/dev/null
fi
UUID="$("$CF" tunnel list 2>/dev/null | awk -v n="$NAME" '$2==n {print $1}')"
[[ -n "$UUID" && -f "$HOME/.cloudflared/$UUID.json" ]] || { echo "tunnel credentials for $NAME not found" >&2; exit 2; }
"$CF" tunnel route dns "$NAME" "$HOST"

cat > "$DIR/cloudflared.yml" <<YML
tunnel: $UUID
credentials-file: $HOME/.cloudflared/$UUID.json
ingress:
  - hostname: $HOST
    service: http://127.0.0.1:$PORT
  - service: http_status:404
YML
chmod 600 "$DIR/cloudflared.yml"
echo "Tunnel $NAME ($UUID) -> https://$HOST ; config: $DIR/cloudflared.yml"
