"""Durable SQLite state store for the Endeavor Hands 1.2 OAuth gateway.

The gateway is intentionally single-owner and low-throughput.  The store keeps
its simple ``read(fn)`` / ``mutate(fn)`` interface so OAuth decisions remain easy
to audit, while every mutation is protected by an SQLite ``BEGIN IMMEDIATE``
transaction.  WAL + FULL synchronous mode make a power loss far less likely to
lose an issued/revoked credential than the old JSON temp-file store.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")
_KINDS = ("clients", "codes", "access_tokens", "refresh_tokens")


class SQLiteStateStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock = asyncio.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS oauth_state (
                       kind TEXT NOT NULL,
                       key TEXT NOT NULL,
                       payload TEXT NOT NULL,
                       PRIMARY KEY(kind, key)
                   )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS oauth_state_kind_idx ON oauth_state(kind)")
        finally:
            conn.close()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _empty() -> dict[str, dict[str, Any]]:
        return {kind: {} for kind in _KINDS}

    @classmethod
    def _load_all(cls, conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        data = cls._empty()
        for kind, key, payload in conn.execute("SELECT kind, key, payload FROM oauth_state"):
            if kind not in data:
                continue
            parsed = json.loads(payload)
            if isinstance(parsed, dict):
                data[kind][key] = parsed
        return data

    @staticmethod
    def _write_all(conn: sqlite3.Connection, data: dict[str, dict[str, Any]]) -> None:
        conn.execute("DELETE FROM oauth_state")
        rows: list[tuple[str, str, str]] = []
        for kind in _KINDS:
            bucket = data.get(kind, {})
            if not isinstance(bucket, dict):
                raise RuntimeError(f"invalid OAuth state bucket: {kind}")
            for key, payload in bucket.items():
                if not isinstance(key, str) or not isinstance(payload, dict):
                    raise RuntimeError(f"invalid OAuth state record: {kind}")
                rows.append((kind, key, json.dumps(payload, separators=(",", ":"), sort_keys=True)))
        conn.executemany("INSERT INTO oauth_state(kind, key, payload) VALUES (?, ?, ?)", rows)

    @staticmethod
    def _prune_expired(data: dict[str, dict[str, Any]]) -> None:
        import time
        now = int(time.time())
        for kind in ("codes", "access_tokens", "refresh_tokens"):
            bucket = data[kind]
            for key in list(bucket):
                if int(bucket[key].get("expires_at", 0)) < now:
                    bucket.pop(key, None)

    async def mutate(self, fn: Callable[[dict[str, dict[str, Any]]], T]) -> T:
        async with self.lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                data = self._load_all(conn)
                self._prune_expired(data)
                result = fn(data)
                self._write_all(conn, data)
                conn.execute("COMMIT")
                return result
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    async def read(self, fn: Callable[[dict[str, dict[str, Any]]], T]) -> T:
        async with self.lock:
            conn = self._connect()
            try:
                data = self._load_all(conn)
                return fn(data)
            finally:
                conn.close()
