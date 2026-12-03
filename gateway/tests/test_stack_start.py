"""stack_start.sh must start only what is missing and detect running processes by their real command line.

Regression for two bugs found 2026-12-03: a loose `pgrep -f cloudflared.yml` was fooled by any shell whose text
contained the name (so the tunnel was never reopened), and `gateway/oauth_gateway.py` never matched the real
`python3 oauth_gateway.py` line (so every run risked a duplicate). Runs on stubs and a spare port: no internet.
"""
from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

GATEWAY_DIR = Path(__file__).resolve().parents[1]
PY = sys.executable

pytestmark = pytest.mark.skipif(not os.path.basename(PY).startswith("python"), reason="patterns match a `python*` command line")

GW = r"^[^ ]*python[0-9.]* oauth_gateway\.py$"
RELAY = r"^[^ ]*python[0-9.]* relay_client\.py$"


def _pids(pattern: str) -> list[int]:
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True).stdout
    return [int(p) for p in out.split()]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_start_is_idempotent_and_not_fooled_by_a_decoy(tmp_path):
    if _pids(GW) or _pids(RELAY):
        pytest.skip("a real gateway/relay is running; this test needs the patterns to be free")
    root, home = tmp_path / "root", tmp_path / "home"
    root.mkdir()
    home.mkdir()
    (home / "gateway.env").write_text("")
    (home / "cloudflared.yml").write_text("")
    shutil.copy(GATEWAY_DIR / "stack_start.sh", root / "stack_start.sh")
    (root / "oauth_gateway.py").write_text(
        "import http.server, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
        "    def log_message(self, *a): pass\n"
        "http.server.HTTPServer(('127.0.0.1', int(os.environ['PORT'])), H).serve_forever()\n"
    )
    (root / "relay_client.py").write_text("import time\ntime.sleep(120)\n")
    calls = tmp_path / "cf_calls"
    scripts = {
        "start_gateway.sh": f'#!/bin/bash\ncd "$(dirname "$0")"\nexec {PY} oauth_gateway.py\n',
        "start_relay.sh": f'#!/bin/bash\ncd "$(dirname "$0")"\nexec {PY} relay_client.py\n',
        "start_cloudflared.sh": f'#!/bin/bash\necho x >> "{calls}"\n',
    }
    for name, body in scripts.items():
        (root / name).write_text(body)
        (root / name).chmod(0o755)
    (root / "stack_start.sh").chmod(0o755)
    env = {**os.environ, "ENDEAVOR_GATEWAY_HOME": str(home), "PORT": str(_free_port())}
    # Two commands so bash does not exec the sleep directly and drop the text from the command line.
    decoy = subprocess.Popen(["bash", "-c", "sleep 60; true # cloudflared tunnel --config x/cloudflared.yml run endeavor-hands"])
    started: list[int] = []
    try:
        time.sleep(0.5)
        assert _pids("cloudflared.yml"), "oracle: the old loose pattern must see the decoy"
        for _ in range(2):
            run = subprocess.run([str(root / "stack_start.sh")], env=env, capture_output=True, text=True, timeout=60)
            assert run.returncode == 0, run.stderr
            time.sleep(1.5)
        started = _pids(GW) + _pids(RELAY)
        assert len(_pids(GW)) == 1 and len(_pids(RELAY)) == 1, "second run must not start duplicates"
        # The stub cloudflared start script exits at once, so each run legitimately calls it again;
        # what matters is that the decoy never made the guard skip it.
        assert calls.read_text().count("x") == 2
        # stack_stop.sh ends exactly the gateway and relay (the decoy is not a real process of the stack).
        stop = subprocess.run([str(GATEWAY_DIR / "stack_stop.sh")], capture_output=True, text=True, timeout=30)
        assert stop.returncode == 0, stop.stderr
        time.sleep(0.5)
        assert not _pids(GW) and not _pids(RELAY), "stack_stop.sh must end the stack"
        assert decoy.poll() is None, "stack_stop.sh must not touch unrelated processes"
    finally:
        for pid in started + [decoy.pid]:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        decoy.wait(timeout=5)
