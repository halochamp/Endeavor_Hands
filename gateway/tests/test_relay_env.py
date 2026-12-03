"""The relay must not hand gateway secrets to the Hands process it launches."""
from __future__ import annotations

import relay_client


def test_gateway_secrets_are_removed_and_the_rest_is_kept(monkeypatch):
    secrets = {
        "ENDEAVOR_RELAY_TOKEN": "r", "ENDEAVOR_RELAY_URL": "ws://x", "ENDEAVOR_OWNER_PASSWORD_HASH": "h",
        "ENDEAVOR_OWNER_SECRET": "o", "ENDEAVOR_SESSION_SECRET": "s", "ENDEAVOR_GATEWAY_STATE": "/x",
        "ENDEAVOR_PUBLIC_BASE_URL": "https://h", "ENDEAVOR_TRUSTED_HOSTS": "h", "ENDEAVOR_TRUST_PROXY_HEADERS": "1",
        "ENDEAVOR_ACCESS_TOKEN_TTL": "1", "ENDEAVOR_REFRESH_TOKEN_TTL": "1", "ENDEAVOR_MCP_RATE_LIMIT": "1",
    }
    for key, value in secrets.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ENDEAVOR_HANDS_WORK_DIR", "/work")      # Hands' own setting stays
    monkeypatch.setenv("PATH", "/usr/bin")
    env = relay_client._hands_env()
    assert not [k for k in env if k in secrets], sorted(k for k in env if k in secrets)
    assert env["ENDEAVOR_HANDS_WORK_DIR"] == "/work" and env["PATH"] == "/usr/bin"


def test_the_launched_server_gets_the_filtered_environment(monkeypatch):
    import asyncio

    seen = {}

    async def fake_exec(*argv, **kwargs):
        seen.update(kwargs)

        class _Proc:
            returncode = None
        return _Proc()

    monkeypatch.setenv("ENDEAVOR_RELAY_TOKEN", "secret-token-value-secret-token-value")
    monkeypatch.setattr(relay_client.asyncio, "create_subprocess_exec", fake_exec)
    asyncio.run(relay_client.StdioMCPBridge().start())
    assert "ENDEAVOR_RELAY_TOKEN" not in seen["env"]
