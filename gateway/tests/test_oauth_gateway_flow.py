from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import re
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient


BASE_URL = "https://mcp.example.test"
RESOURCE = f"{BASE_URL}/mcp"
CALLBACK = "http://127.0.0.1:9999/oauth/callback"


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def _load_gateway(tmp_path, monkeypatch, name: str):
    db = tmp_path / f"{name}.sqlite3"
    monkeypatch.setenv("ENDEAVOR_GATEWAY_STATE", str(db))
    monkeypatch.setenv("ENDEAVOR_PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.setenv("ENDEAVOR_OWNER_SECRET", "owner-test-secret")
    monkeypatch.setenv("ENDEAVOR_RELAY_TOKEN", "relay-test-secret")
    monkeypatch.setenv("ENDEAVOR_SESSION_SECRET", "session-secret-abcdefghijklmnopqrstuvwxyz")
    monkeypatch.delenv("ENDEAVOR_PRODUCTION", raising=False)

    import oauth_gateway

    return importlib.reload(oauth_gateway), db


def _register(client: TestClient, *, application_type: str = "native") -> str:
    registration = client.post(
        "/oauth/register",
        json={
            "client_name": "Gateway test",
            "redirect_uris": [CALLBACK],
            "application_type": application_type,
        },
    )
    assert registration.status_code == 201
    body = registration.json()
    assert body["application_type"] == application_type
    return body["client_id"]


def _login_owner(client: TestClient, authorize_path: str) -> str:
    login_page = client.get(authorize_path)
    assert login_page.status_code == 200
    assert "Owner password" in login_page.text
    return_to = re.search(r'name="return_to" value="([^"]+)"', login_page.text).group(1).replace("&amp;", "&")
    return_sig = re.search(r'name="return_sig" value="([^"]+)"', login_page.text).group(1)

    login = client.post(
        "/owner/login",
        data={
            "password": "owner-test-secret",
            "return_to": return_to,
            "return_sig": return_sig,
        },
        follow_redirects=False,
    )
    assert login.status_code == 303
    assert "httponly" in login.headers["set-cookie"].lower()
    assert "samesite=strict" in login.headers["set-cookie"].lower()
    return login.headers["location"]


def test_oauth_login_consent_pkce_resource_issuer_refresh_and_hashed_tokens(tmp_path, monkeypatch):
    gateway, db = _load_gateway(tmp_path, monkeypatch, "flow")

    with TestClient(gateway.app, base_url=BASE_URL) as client:
        as_metadata = client.get("/.well-known/oauth-authorization-server").json()
        assert as_metadata["issuer"] == BASE_URL
        assert as_metadata["authorization_response_iss_parameter_supported"] is True
        assert as_metadata["code_challenge_methods_supported"] == ["S256"]

        resource_metadata = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert resource_metadata["resource"] == RESOURCE
        assert resource_metadata["authorization_servers"] == [BASE_URL]
        assert resource_metadata["scopes_supported"] == ["mcp:tools"]

        client_id = _register(client)
        verifier = "v" * 64
        params = {
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "mcp:tools offline_access",
            "state": "state-1",
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
            "resource": RESOURCE,
        }
        authorize_path = "/authorize?" + urlencode(params)
        consent_location = _login_owner(client, authorize_path)

        consent = client.get(consent_location)
        assert consent.status_code == 200
        assert "Owner password" not in consent.text
        assert RESOURCE in consent.text
        csrf = re.search(r'name="csrf" value="([^"]+)"', consent.text).group(1)

        # RFC 8707 resource is mandatory. A bad target is rejected before an
        # authorization code can be redeemed, and RFC 9207 issuer identity is
        # included in the authorization error response.
        missing_resource = dict(params)
        missing_resource.pop("resource")
        rejected = client.get("/authorize?" + urlencode(missing_resource), follow_redirects=False)
        rejected_query = parse_qs(urlsplit(rejected.headers["location"]).query)
        assert rejected.status_code == 302
        assert rejected_query["error"] == ["invalid_target"]
        assert rejected_query["iss"] == [BASE_URL]

        denied = client.post(
            "/authorize",
            data={
                "client_id": client_id,
                "redirect_uri": CALLBACK,
                "scope": params["scope"],
                "state": params["state"],
                "code_challenge": params["code_challenge"],
                "resource": RESOURCE,
                "csrf": csrf,
                "decision": "deny",
            },
            follow_redirects=False,
        )
        denied_query = parse_qs(urlsplit(denied.headers["location"]).query)
        assert denied_query["error"] == ["access_denied"]
        assert denied_query["iss"] == [BASE_URL]

        approved = client.post(
            "/authorize",
            data={
                "client_id": client_id,
                "redirect_uri": CALLBACK,
                "scope": params["scope"],
                "state": params["state"],
                "code_challenge": params["code_challenge"],
                "resource": RESOURCE,
                "csrf": csrf,
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert approved.status_code == 302
        query = parse_qs(urlsplit(approved.headers["location"]).query)
        code = query["code"][0]
        assert query["state"] == ["state-1"]
        assert query["iss"] == [BASE_URL]

        wrong_target = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": CALLBACK,
                "code_verifier": verifier,
                "resource": f"{BASE_URL}/other",
            },
        )
        assert wrong_target.status_code == 400
        assert wrong_target.json() == {"error": "invalid_target"}

        token_response = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": CALLBACK,
                "code_verifier": verifier,
                "resource": RESOURCE,
            },
        )
        assert token_response.status_code == 200
        tokens = token_response.json()
        assert tokens["refresh_token"]

        rotated_response = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": tokens["refresh_token"],
                "resource": RESOURCE,
            },
        )
        assert rotated_response.status_code == 200
        rotated = rotated_response.json()
        assert rotated["refresh_token"] != tokens["refresh_token"]

        reused = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": tokens["refresh_token"],
                "resource": RESOURCE,
            },
        )
        assert reused.status_code == 400
        assert reused.json() == {"error": "invalid_grant"}

    conn = sqlite3.connect(db)
    try:
        serialized = "\n".join(row[0] for row in conn.execute("SELECT payload FROM oauth_state"))
        keys = "\n".join(row[0] for row in conn.execute("SELECT key FROM oauth_state"))
    finally:
        conn.close()
    assert tokens["access_token"] not in serialized + keys
    assert tokens["refresh_token"] not in serialized + keys
    assert code not in serialized + keys
    assert RESOURCE in serialized


def test_dcr_application_type_validation_and_legacy_inference(tmp_path, monkeypatch):
    gateway, _db = _load_gateway(tmp_path, monkeypatch, "dcr")

    with TestClient(gateway.app, base_url=BASE_URL) as client:
        invalid = client.post(
            "/oauth/register",
            json={
                "client_name": "bad",
                "redirect_uris": [CALLBACK],
                "application_type": "desktop",
            },
        )
        assert invalid.status_code == 400

        legacy = client.post(
            "/oauth/register",
            json={"client_name": "legacy", "redirect_uris": [CALLBACK]},
        )
        assert legacy.status_code == 201
        assert legacy.json()["application_type"] == "native"


def test_mcp_rejects_access_token_bound_to_another_resource(tmp_path, monkeypatch):
    gateway, _db = _load_gateway(tmp_path, monkeypatch, "audience")
    token = "atk_test_wrong_audience"

    async def seed() -> None:
        await gateway.store.mutate(
            lambda data: data["access_tokens"].__setitem__(
                gateway._credential_key(token),
                {
                    "client_id": "cli_test",
                    "scope": "mcp:tools",
                    "resource": f"{BASE_URL}/other",
                    "expires_at": gateway._now() + 60,
                },
            )
        )

    asyncio.run(seed())

    with TestClient(gateway.app, base_url=BASE_URL) as client:
        response = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert response.status_code == 401
        challenge = response.headers["www-authenticate"]
        assert 'error="invalid_token"' in challenge
        assert f'resource_metadata="{BASE_URL}/.well-known/oauth-protected-resource"' in challenge
        assert 'scope="mcp:tools"' in challenge



def test_mcp_reports_insufficient_scope_with_step_up_challenge(tmp_path, monkeypatch):
    gateway, _db = _load_gateway(tmp_path, monkeypatch, "scope")
    token = "atk_test_insufficient_scope"

    async def seed() -> None:
        await gateway.store.mutate(
            lambda data: data["access_tokens"].__setitem__(
                gateway._credential_key(token),
                {
                    "client_id": "cli_test",
                    "scope": "",
                    "resource": RESOURCE,
                    "expires_at": gateway._now() + 60,
                },
            )
        )

    asyncio.run(seed())

    with TestClient(gateway.app, base_url=BASE_URL) as client:
        response = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert response.status_code == 403
        challenge = response.headers["www-authenticate"]
        assert 'error="insufficient_scope"' in challenge
        assert 'scope="mcp:tools"' in challenge
        assert f'resource_metadata="{BASE_URL}/.well-known/oauth-protected-resource"' in challenge


def test_consent_page_has_no_form_action_so_the_redirect_chain_can_finish(tmp_path, monkeypatch):
    """Chrome applies CSP form-action to every hop of the redirect chain after the form POST. Gemini's callback
    (googleusercontent.com) redirects on to the app, so any form-action on the consent page leaves the user stuck
    on Approve. The login page (same-origin form + redirect) keeps `form-action 'self'`."""
    gateway, _ = _load_gateway(tmp_path, monkeypatch, "csp")
    with TestClient(gateway.app, base_url=BASE_URL) as client:
        client_id = _register(client)
        params = {
            "client_id": client_id, "redirect_uri": CALLBACK, "response_type": "code", "scope": "mcp:tools",
            "state": "s", "code_challenge": _challenge("v" * 64), "code_challenge_method": "S256", "resource": RESOURCE,
        }
        authorize_path = "/authorize?" + urlencode(params)
        login_page = client.get(authorize_path)
        assert "form-action 'self';" in login_page.headers["content-security-policy"]
        consent = client.get(_login_owner(client, authorize_path))
        csp = consent.headers["content-security-policy"]
        assert "form-action" not in csp
        assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
        assert "*" not in csp and "script-src" not in csp
