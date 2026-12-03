#!/bin/bash
# Publish the gateway. Stop this process to take the gateway off the internet immediately.
set -euo pipefail
CFG="${ENDEAVOR_GATEWAY_HOME:-$HOME/.endeavor-hands-gateway}/cloudflared.yml"
[[ -f "$CFG" ]] || { echo "$CFG missing: run create_tunnel.sh <hostname> first." >&2; exit 2; }
# Transport flags are left at cloudflared's defaults. ENDEAVOR_API/start.sh forces `--protocol http2 --edge-ip-version 4`
# (with WARP split-tunnel exclusions) because QUIC/IPv6 was unreliable on this network; on 2026-12-03 registration also
# failed with those flags AND with the defaults ("Register tunnel error ... context deadline exceeded"), so nothing here
# shows which setting is better: change them only after measuring, not by copying.
# --metrics: loopback readiness endpoint. `curl http://127.0.0.1:20781/ready` is 200 only once the tunnel has
# really registered with Cloudflare (not merely once the process exists).
exec "${CLOUDFLARED:-/opt/homebrew/bin/cloudflared}" tunnel --no-autoupdate \
  --metrics "127.0.0.1:${CLOUDFLARED_METRICS_PORT:-20781}" --config "$CFG" run endeavor-hands
