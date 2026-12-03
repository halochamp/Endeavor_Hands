"""Security helpers for Endeavor Hands 1.2 OAuth gateway."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Deque

SESSION_COOKIE = "endeavor_owner_session"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def make_password_hash(password: str, *, salt: bytes | None = None) -> str:
    """Return a portable stdlib scrypt password hash string."""
    if not password:
        raise ValueError("password must not be empty")
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${_b64(salt)}${_b64(derived)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = encoded.split("$", 5)
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(_unb64(expected)),
        )
        return hmac.compare_digest(derived, _unb64(expected))
    except (ValueError, TypeError):
        return False


def verify_owner_password(password: str) -> bool:
    encoded = os.getenv("ENDEAVOR_OWNER_PASSWORD_HASH", "").strip()
    if encoded:
        return verify_password(password, encoded)
    # Development compatibility only. Production validation rejects this fallback.
    legacy = os.getenv("ENDEAVOR_OWNER_SECRET", "")
    return bool(legacy) and hmac.compare_digest(password, legacy)


def session_secret() -> bytes:
    value = os.getenv("ENDEAVOR_SESSION_SECRET", "").encode("utf-8")
    if not value:
        # Development compatibility: derive a separate key from the legacy owner secret.
        legacy = os.getenv("ENDEAVOR_OWNER_SECRET", "").encode("utf-8")
        if not legacy:
            raise RuntimeError("ENDEAVOR_SESSION_SECRET is required")
        value = hashlib.sha256(b"endeavor-session\0" + legacy).digest()
    return value


def sign_value(value: str) -> str:
    sig = hmac.new(session_secret(), value.encode("utf-8"), hashlib.sha256).digest()
    return _b64(sig)


def verify_signature(value: str, signature: str) -> bool:
    try:
        return hmac.compare_digest(sign_value(value), signature)
    except Exception:
        return False


def issue_owner_session(ttl: int = 900) -> tuple[str, str]:
    payload = {
        "exp": int(time.time()) + max(60, ttl),
        "csrf": secrets.token_urlsafe(24),
        "nonce": secrets.token_urlsafe(12),
    }
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return body + "." + sign_value(body), payload["csrf"]


def read_owner_session(cookie: str | None) -> dict | None:
    if not cookie or "." not in cookie:
        return None
    body, signature = cookie.rsplit(".", 1)
    if not verify_signature(body, signature):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) < int(time.time()):
        return None
    if not isinstance(payload.get("csrf"), str):
        return None
    return payload


@dataclass(frozen=True)
class Limit:
    count: int
    window_seconds: int


class SlidingWindowLimiter:
    """Small process-local limiter; production should still rate-limit at the edge."""

    def __init__(self) -> None:
        self._events: dict[str, Deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: Limit) -> bool:
        now = time.monotonic()
        q = self._events[key]
        cutoff = now - limit.window_seconds
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit.count:
            return False
        q.append(now)
        return True


limiter = SlidingWindowLimiter()


def client_ip(request) -> str:
    # Trust proxy headers only when explicitly enabled and a reverse proxy is configured.
    if os.getenv("ENDEAVOR_TRUST_PROXY_HEADERS", "0") == "1":
        forwarded = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else "unknown"


def validate_production_environment() -> None:
    if os.getenv("ENDEAVOR_PRODUCTION", "0") != "1":
        return
    base = os.getenv("ENDEAVOR_PUBLIC_BASE_URL", "")
    if not base.startswith("https://"):
        raise RuntimeError("production requires ENDEAVOR_PUBLIC_BASE_URL=https://...")
    if not os.getenv("ENDEAVOR_OWNER_PASSWORD_HASH", "").startswith("scrypt$"):
        raise RuntimeError("production requires ENDEAVOR_OWNER_PASSWORD_HASH; do not use ENDEAVOR_OWNER_SECRET")
    if len(os.getenv("ENDEAVOR_SESSION_SECRET", "")) < 32:
        raise RuntimeError("production requires ENDEAVOR_SESSION_SECRET with at least 32 characters")
    if len(os.getenv("ENDEAVOR_RELAY_TOKEN", "")) < 32:
        raise RuntimeError("production requires ENDEAVOR_RELAY_TOKEN with at least 32 characters")
    if not os.getenv("ENDEAVOR_TRUSTED_HOSTS", "").strip():
        raise RuntimeError("production requires ENDEAVOR_TRUSTED_HOSTS")
