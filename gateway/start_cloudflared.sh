#!/bin/bash
# Publish the gateway. Stop this process to take the gateway off the internet immediately.
set -euo pipefail
CFG="${ENDEAVOR_GATEWAY_HOME:-$HOME/.endeavor-hands-gateway}/cloudflared.yml"
[[ -f "$CFG" ]] || { echo "$CFG missing: run create_tunnel.sh <hostname> first." >&2; exit 2; }
# Edge IP version: IPv4 by default. On the Mac this was developed on, most dropped tunnel connections were on IPv6
# edge addresses (QUIC over IPv6 timed out while ping worked), so connections flapped and requests hung. If your
# network handles IPv6 well, set CLOUDFLARED_EDGE_IP_VERSION=auto (or 6). The protocol stays at cloudflared's default.
# --metrics: loopback readiness endpoint. `curl http://127.0.0.1:20781/ready` is 200 only once the tunnel has
# really registered with Cloudflare (not merely once the process exists).
exec "${CLOUDFLARED:-/opt/homebrew/bin/cloudflared}" tunnel --no-autoupdate \
  --edge-ip-version "${CLOUDFLARED_EDGE_IP_VERSION:-4}" \
  --metrics "127.0.0.1:${CLOUDFLARED_METRICS_PORT:-20781}" --config "$CFG" run endeavor-hands
