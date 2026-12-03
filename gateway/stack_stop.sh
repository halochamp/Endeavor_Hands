#!/bin/bash
# Stop gateway + relay (and the Hands process the relay launched) + cloudflared. The tunnel goes first, so the
# exposure to the internet ends at once. Uses the same anchored command-line patterns as stack_start.sh.
# Safe to run when nothing is running.
set -uo pipefail

CF='^[^ ]*cloudflared tunnel .* run endeavor-hands$'
GW='^[^ ]*python[0-9.]* oauth_gateway\.py$'
RELAY='^[^ ]*python[0-9.]* relay_client\.py$'

stop() {  # stop <pid>...: SIGTERM, wait up to 5 s, then SIGKILL
  [[ $# -gt 0 ]] || return 0
  kill "$@" 2>/dev/null || true
  for _ in $(seq 1 25); do
    alive=0
    for p in "$@"; do kill -0 "$p" 2>/dev/null && alive=1; done
    [[ $alive == 0 ]] && return 0
    sleep 0.2
  done
  kill -9 "$@" 2>/dev/null || true
}

stop $(pgrep -f "$CF")
relays=$(pgrep -f "$RELAY")
children=""
for r in $relays; do children="$children $(pgrep -P "$r")"; done
stop $children $relays
stop $(pgrep -f "$GW")
echo "gateway stack stopped"
