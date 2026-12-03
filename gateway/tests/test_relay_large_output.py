"""A tool result larger than asyncio's default 64 KiB line limit must pass through the relay.

Regression: StdioMCPBridge.read() used the default StreamReader limit, so one long tool result (e.g. a 34k-char
python_exec output, ~69 KB as JSON-RPC) raised ValueError, the relay dropped its WebSocket, and Gemini got a 503.
"""
from __future__ import annotations

import asyncio
import sys

import relay_client

STUB = (
    "import json, sys\n"
    "big = 'x' * 3_000_000\n"
    "sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'text': big}}) + '\\n')\n"
    "sys.stdout.flush()\n"
)


def test_one_json_line_larger_than_64k_is_read_whole(tmp_path, monkeypatch):
    stub = tmp_path / "stub_server.py"
    stub.write_text(STUB)
    monkeypatch.setenv("ENDEAVOR_PYTHON", sys.executable)
    monkeypatch.setenv("ENDEAVOR_SERVER", str(stub))

    async def run() -> dict:
        bridge = relay_client.StdioMCPBridge()
        try:
            return await asyncio.wait_for(bridge.read(), timeout=20)
        finally:
            await bridge.stop()

    item = asyncio.run(run())
    assert item["id"] == 1 and len(item["result"]["text"]) == 3_000_000
