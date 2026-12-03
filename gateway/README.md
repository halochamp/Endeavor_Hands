# Gemini Web gateway (optional)

Lets **Gemini Web** — or any remote MCP client that speaks OAuth 2.1 + Streamable HTTP — use the **same** Endeavor
Hands `server.py` that ChatGPT uses. Thai walkthrough: [`../docs/GEMINI_SETUP_TH.md`](../docs/GEMINI_SETUP_TH.md).

This is **separate from the ChatGPT path** and **optional**. The ChatGPT path (`start_tunnel.sh`, OpenAI Secure MCP
Tunnel, stdio only) is unchanged and still opens no inbound path. This gateway is different: it publishes an HTTPS
URL on your own domain.

```
Gemini --HTTPS+OAuth--> Cloudflare Tunnel --> oauth_gateway.py (127.0.0.1:8780)
                                                   ^ outbound WebSocket from your Mac
                                             relay_client.py --stdio--> ../server.py (a second Hands instance)
```

## Exposure warning — read this first

Every Hands tool is exposed (`bash`, `bash_bg`, `python_exec`, `edit`, `write_file`, `computer`, ...). **Whoever holds a
valid OAuth token has the same power over this Mac that ChatGPT has.** Run it only while you need it and stop it
afterwards (`./stack_stop.sh` takes it off the internet at once).

What protects it: owner login (scrypt password hash) + a consent page you approve, PKCE (S256), tokens bound to the
resource (RFC 8707), 1 h access tokens, 7 d rotating refresh tokens, rate limits, Host-header check, the gateway
listens on `127.0.0.1` only, and the relay removes every gateway variable from the Hands process (Hands' `bash`
passes its whole environment to the commands it runs). Anyone who guesses or phishes the owner password can still
approve a client: choose a long, unique one (14+ characters are required).

Two Hands instances (ChatGPT's and this one) can both use `computer` (mouse/keyboard) at the same time: avoid
giving both agents screen tasks together.

## Requirements

- macOS Apple Silicon with Endeavor Hands installed (`install_library/install.sh` creates `.venv`).
- One extra Python package in that venv: `.venv/bin/python -m pip install "fastapi>=0.115"` (everything else the
  gateway needs — starlette, uvicorn, websockets, httpx, python-multipart — is already a Hands dependency).
- A domain on Cloudflare and [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)
  (`brew install cloudflared`, then `cloudflared tunnel login` once).
- A personal Google account for the Gemini app (Settings > Connected apps > Custom apps).

## One-time setup

Run these from this directory, in a real terminal (step 1 asks for a hidden password).

1. `./setup_env.sh hands.<your-domain>` — asks for the owner password, generates the other secrets and writes
   `~/.endeavor-hands-gateway/gateway.env` (mode 600, outside the repo). It refuses to overwrite an existing file.
2. `./create_tunnel.sh hands.<your-domain>` — creates the named Cloudflare tunnel `endeavor-hands` and the DNS
   record (this changes your Cloudflare account) and writes `~/.endeavor-hands-gateway/cloudflared.yml`.

## Run and stop

```bash
./stack_start.sh    # gateway + relay + cloudflared, detached; starts only what is missing
curl -s https://hands.<your-domain>/healthz     # {"ok":true,"bridge_connected":true,...}
./stack_stop.sh     # tunnel first, then relay (and its Hands process), then gateway
```

Logs: `~/.endeavor-hands-gateway/logs/` (`gateway.log`, `relay.log`, `cloudflared.log`). The tunnel exposes a loopback
readiness endpoint: `curl http://127.0.0.1:20781/ready` is `200` only once it has really registered with Cloudflare.
The tunnel connects to Cloudflare over IPv4 by default (flaky IPv6/QUIC paths made connections drop and requests hang); set `CLOUDFLARED_EDGE_IP_VERSION=auto` to let cloudflared choose.
To run the three pieces in separate terminals instead: `./start_gateway.sh`, `./start_relay.sh`, `./start_cloudflared.sh`.

## Add it to Gemini

Gemini > Settings > Connected apps > Custom apps > Add a custom app > `https://hands.<your-domain>/mcp`. Sign in
with the owner password on the page that opens, then approve. It should show *Connected*.

## Rollback / revoke

| Goal | Do |
|---|---|
| Off the internet now | `./stack_stop.sh` |
| Invalidate every token | delete `~/.endeavor-hands-gateway/oauth_gateway.sqlite3` |
| Change the password and all secrets | delete `gateway.env`, run `./setup_env.sh` again, re-add the app in Gemini |

## Tests

```bash
.venv/bin/python -m pip install pytest "fastapi>=0.115"   # once
cd gateway && ../.venv/bin/python -m pytest -p no:cacheprovider -q tests
```

13 tests, no network and no model: OAuth flow (DCR, PKCE, owner login, consent, resource binding, rotation),
token/secret hashing, the relay's environment scrubbing, the consent page's CSP, long tool results through the relay, and `stack_start.sh`/`stack_stop.sh`
on stubs (spare port, no internet). `test_stack_start.py` skips itself if a real gateway is running, because
`stack_stop.sh` would stop it.

## Files

| File | Role |
|---|---|
| `oauth_gateway.py` | FastAPI app: OAuth endpoints, consent page, `/mcp`, relay WebSocket, `/healthz` |
| `relay_client.py` | outbound WebSocket to the gateway, launches `../server.py` over stdio |
| `gateway_security.py`, `gateway_store.py` | password/secret hashing, rate limits, durable SQLite OAuth state |
| `setup_env.sh`, `create_tunnel.sh` | one-time setup |
| `stack_start.sh`, `stack_stop.sh` | detached start / stop of the three processes |
| `start_gateway.sh`, `start_relay.sh`, `start_cloudflared.sh` | the three processes, foreground |
