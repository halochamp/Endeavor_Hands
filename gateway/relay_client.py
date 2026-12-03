"""Outbound relay client for Endeavor Hands 1.2.

This process keeps the existing local MCP server unchanged. It launches server.py
as a stdio child, opens one outbound WebSocket to a public Endeavor gateway, and
forwards JSON-RPC messages between them. The Mac never needs an inbound port.

Required environment:
  ENDEAVOR_RELAY_URL      wss://.../relay/ws
  ENDEAVOR_RELAY_TOKEN    device/bridge secret issued by your gateway

Optional:
  ENDEAVOR_PYTHON         interpreter used for server.py
  ENDEAVOR_SERVER         path to server.py
  ENDEAVOR_RELAY_NAME     human-readable bridge name
  ENDEAVOR_RECONNECT_SEC  reconnect delay (default 3)

The relay token authenticates this local bridge to *your* gateway. It is not an
OpenAI API key and is never sent to ChatGPT clients.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import websockets

ROOT = Path(__file__).resolve().parent


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _relay_url() -> str:
    raw = _required_env("ENDEAVOR_RELAY_URL")
    parts = urlsplit(raw)
    if parts.scheme not in {"ws", "wss"}:
        raise RuntimeError("ENDEAVOR_RELAY_URL must use ws:// or wss://")
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    name = os.getenv("ENDEAVOR_RELAY_NAME", "Endeavor Hands")
    query["name"] = name
    # Never place the relay credential in the URL/query string: reverse proxies
    # commonly log URLs. Authentication is sent as an Authorization header.
    query.pop("token", None)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


# Everything the gateway/relay own. Hands' bash and python_exec pass their whole environment to the commands
# they run, so none of this may reach the Hands process (a prompt-injected model could print it with `env`).
_GATEWAY_ENV_PREFIXES = (
    "ENDEAVOR_RELAY_", "ENDEAVOR_OWNER_", "ENDEAVOR_SESSION_", "ENDEAVOR_GATEWAY_",
    "ENDEAVOR_PUBLIC_", "ENDEAVOR_TRUST", "ENDEAVOR_ACCESS_", "ENDEAVOR_REFRESH_", "ENDEAVOR_MCP_",
)


def _hands_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(_GATEWAY_ENV_PREFIXES)}


# One JSON-RPC message is one line on Hands' stdout. asyncio's default line limit is 64 KiB, and a single long tool
# result (a 34k-char python_exec output is ~69 KB) used to raise ValueError, drop the relay and give Gemini a 503.
# 16 MiB matches uvicorn's default WebSocket message limit on the gateway side.
_STDOUT_LINE_LIMIT = 16 * 1024 * 1024


class StdioMCPBridge:
    def __init__(self) -> None:
        python = os.getenv("ENDEAVOR_PYTHON", sys.executable)
        server = os.getenv("ENDEAVOR_SERVER", str(ROOT.parent / "server.py"))  # the main Hands server.py
        self.argv = [python, server]
        self.proc: asyncio.subprocess.Process | None = None
        self._write_lock = asyncio.Lock()

    async def start(self) -> None:
        if self.proc and self.proc.returncode is None:
            return
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv,
            cwd=str(Path(self.argv[1]).resolve().parent),  # run Hands from its own directory
            env=_hands_env(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None,
            limit=_STDOUT_LINE_LIMIT,
        )

    async def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if not proc or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=4)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    async def send(self, payload: dict) -> None:
        await self.start()
        assert self.proc and self.proc.stdin
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        async with self._write_lock:
            self.proc.stdin.write(data)
            await self.proc.stdin.drain()

    async def read(self) -> dict:
        await self.start()
        assert self.proc and self.proc.stdout
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                code = await self.proc.wait()
                raise RuntimeError(f"local MCP server exited with code {code}")
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                # stdout is reserved for MCP, but fail closed rather than forwarding junk.
                raise RuntimeError("local MCP server emitted non-JSON data on stdout")
            if isinstance(item, dict):
                return item


async def _local_to_gateway(ws, bridge: StdioMCPBridge) -> None:
    while True:
        message = await bridge.read()
        await ws.send(json.dumps({"type": "mcp", "payload": message}, separators=(",", ":")))


async def _gateway_to_local(ws, bridge: StdioMCPBridge) -> None:
    async for raw in ws:
        message = json.loads(raw)
        if not isinstance(message, dict):
            continue
        if message.get("type") == "ping":
            await ws.send(json.dumps({"type": "pong"}))
            continue
        if message.get("type") != "mcp" or not isinstance(message.get("payload"), dict):
            continue
        await bridge.send(message["payload"])


async def run_forever() -> None:
    reconnect = max(1.0, float(os.getenv("ENDEAVOR_RECONNECT_SEC", "3")))
    bridge = StdioMCPBridge()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    try:
        while not stop.is_set():
            try:
                url = _relay_url()
                print("[relay] connecting to gateway", file=sys.stderr, flush=True)
                relay_token = _required_env("ENDEAVOR_RELAY_TOKEN")
                async with websockets.connect(
                    url,
                    additional_headers={"Authorization": f"Bearer {relay_token}"},
                    open_timeout=15,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=8 * 1024 * 1024,
                ) as ws:
                    print("[relay] connected", file=sys.stderr, flush=True)
                    await bridge.start()
                    tasks = {
                        asyncio.create_task(_local_to_gateway(ws, bridge)),
                        asyncio.create_task(_gateway_to_local(ws, bridge)),
                        asyncio.create_task(stop.wait()),
                    }
                    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in pending:
                        task.cancel()
                    for task in done:
                        if task.cancelled():
                            continue
                        exc = task.exception()
                        if exc:
                            raise exc
                    if stop.is_set():
                        break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[relay] disconnected: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=reconnect)
                except asyncio.TimeoutError:
                    pass
    finally:
        await bridge.stop()


if __name__ == "__main__":
    asyncio.run(run_forever())
