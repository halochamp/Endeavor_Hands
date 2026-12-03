from __future__ import annotations

import asyncio
from pathlib import Path

from gateway_store import SQLiteStateStore


def test_sqlite_store_persists_and_mutates_atomically(tmp_path: Path):
    path = tmp_path / "gateway.sqlite3"
    store = SQLiteStateStore(path)

    async def scenario():
        await store.mutate(lambda data: data["clients"].__setitem__("client-1", {"name": "one"}))
        assert await store.read(lambda data: data["clients"]["client-1"]["name"]) == "one"
        reopened = SQLiteStateStore(path)
        assert await reopened.read(lambda data: data["clients"]["client-1"]["name"]) == "one"

        try:
            def bad(data):
                data["clients"]["client-2"] = {"name": "two"}
                raise RuntimeError("boom")
            await reopened.mutate(bad)
        except RuntimeError:
            pass
        assert await reopened.read(lambda data: "client-2" in data["clients"]) is False

    asyncio.run(scenario())
    assert path.exists()
    assert path.stat().st_mode & 0o077 == 0
