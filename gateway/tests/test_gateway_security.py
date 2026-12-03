from __future__ import annotations

import os

from gateway_security import (
    make_password_hash,
    verify_password,
    issue_owner_session,
    read_owner_session,
    sign_value,
    verify_signature,
    validate_production_environment,
)


def test_scrypt_password_hash_round_trip():
    encoded = make_password_hash("correct horse battery staple")
    assert encoded.startswith("scrypt$")
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("wrong", encoded)


def test_signed_owner_session_and_tamper_detection(monkeypatch):
    monkeypatch.setenv("ENDEAVOR_SESSION_SECRET", "s" * 40)
    cookie, csrf = issue_owner_session(120)
    parsed = read_owner_session(cookie)
    assert parsed is not None
    assert parsed["csrf"] == csrf
    assert read_owner_session(cookie + "x") is None
    value = "/authorize?client_id=x"
    sig = sign_value(value)
    assert verify_signature(value, sig)
    assert not verify_signature(value + "y", sig)


def test_production_environment_requires_hardened_secrets(monkeypatch):
    monkeypatch.setenv("ENDEAVOR_PRODUCTION", "1")
    monkeypatch.setenv("ENDEAVOR_PUBLIC_BASE_URL", "https://mcp.example.com")
    monkeypatch.setenv("ENDEAVOR_OWNER_PASSWORD_HASH", make_password_hash("owner-password"))
    monkeypatch.setenv("ENDEAVOR_SESSION_SECRET", "a" * 40)
    monkeypatch.setenv("ENDEAVOR_RELAY_TOKEN", "b" * 40)
    monkeypatch.setenv("ENDEAVOR_TRUSTED_HOSTS", "mcp.example.com")
    validate_production_environment()
