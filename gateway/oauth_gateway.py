"""Reference OAuth + Streamable HTTP MCP gateway for Endeavor Hands 1.2.

Deploy this module on an HTTPS host (for example mcp.example.com). ChatGPT or
another remote MCP client talks OAuth + HTTP to /mcp. The Mac runs
relay_client.py and keeps one authenticated *outbound* WebSocket to /relay/ws.
No inbound port or OpenAI Secure MCP Tunnel is required on the Mac.

This is intentionally a single-owner/single-bridge gateway. It implements:
- RFC 9728-style protected-resource metadata
- OAuth authorization-server metadata
- dynamic client registration for public PKCE clients (legacy-compatible fallback)
- Authorization Code + PKCE S256
- RFC 8707 resource/audience binding for codes and tokens
- RFC 9207 issuer identification in authorization responses
- refresh tokens + offline_access with rotation
- token revocation
- bearer-protected MCP POST proxy
- authenticated outbound bridge WebSocket

Required production environment:
  ENDEAVOR_PRODUCTION=1
  ENDEAVOR_PUBLIC_BASE_URL=https://mcp.example.com
  ENDEAVOR_OWNER_PASSWORD_HASH=<scrypt hash from make_owner_hash.py>
  ENDEAVOR_SESSION_SECRET=<independent random secret, >=32 chars>
  ENDEAVOR_RELAY_TOKEN=<independent random bridge secret, >=32 chars>
  ENDEAVOR_TRUSTED_HOSTS=mcp.example.com

Optional:
  ENDEAVOR_GATEWAY_STATE=/var/lib/endeavor-hands/oauth_gateway.sqlite3
  ENDEAVOR_ACCESS_TOKEN_TTL=3600
  ENDEAVOR_REFRESH_TOKEN_TTL=2592000
  ENDEAVOR_OWNER_SESSION_TTL=900
  ENDEAVOR_MCP_TIMEOUT=120
  ENDEAVOR_MCP_RATE_LIMIT=120

Local development may use ENDEAVOR_OWNER_SECRET instead of a password hash.
Production is fail-closed and must sit behind HTTPS (see deploy/). Never reuse
an OpenAI credential as an Endeavor password/session/relay secret.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from gateway_security import (
    SESSION_COOKIE,
    Limit,
    client_ip,
    issue_owner_session,
    limiter,
    read_owner_session,
    sign_value,
    validate_production_environment,
    verify_owner_password,
    verify_signature,
)
from gateway_store import SQLiteStateStore

app = FastAPI(title="Endeavor Hands OAuth MCP Gateway", version="1.2")

trusted_hosts = [x.strip() for x in os.getenv("ENDEAVOR_TRUSTED_HOSTS", "").split(",") if x.strip()]
if trusted_hosts:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts)

SCOPE_TOOLS = "mcp:tools"
SCOPE_OFFLINE = "offline_access"


@app.on_event("startup")
async def _validate_startup() -> None:
    validate_production_environment()
    _base_url()


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    max_bytes = int(os.getenv("ENDEAVOR_MAX_REQUEST_BYTES", str(8 * 1024 * 1024)))
    content_length = request.headers.get("content-length", "")
    if content_length.isdigit() and int(content_length) > max_bytes:
        return JSONResponse({"detail": "request body too large"}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
    if request.url.path.startswith(("/authorize", "/owner/", "/oauth/")):
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Pragma", "no-cache")
    if os.getenv("ENDEAVOR_PRODUCTION", "0") == "1":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def _rate_limit(request: Request, bucket: str, count: int, window: int) -> None:
    key = f"{bucket}:{client_ip(request)}"
    if not limiter.allow(key, Limit(count=count, window_seconds=window)):
        raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": str(window)})


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _base_url() -> str:
    value = _required("ENDEAVOR_PUBLIC_BASE_URL").rstrip("/")
    parts = urlsplit(value)
    if not parts.scheme or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise RuntimeError("ENDEAVOR_PUBLIC_BASE_URL must be an absolute origin without userinfo, query, or fragment")
    if parts.path not in {"", "/"}:
        raise RuntimeError("ENDEAVOR_PUBLIC_BASE_URL must not contain a path prefix")
    if parts.scheme != "https" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("ENDEAVOR_PUBLIC_BASE_URL must use HTTPS outside localhost")
    return value


def _now() -> int:
    return int(time.time())


def _token(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


def _state_path() -> Path:
    raw = os.getenv("ENDEAVOR_GATEWAY_STATE", "").strip()
    return Path(raw).expanduser() if raw else Path(__file__).resolve().parent / "work" / "oauth_gateway.sqlite3"


def _credential_key(value: str) -> str:
    """Never persist bearer tokens, refresh tokens, or auth codes in plaintext."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


store = SQLiteStateStore(_state_path())


def _valid_redirect(uri: str) -> bool:
    try:
        p = urlsplit(uri)
    except Exception:
        return False
    if p.fragment or not p.scheme or not p.netloc or p.username or p.password:
        return False
    if p.scheme == "https":
        return True
    return p.scheme == "http" and p.hostname in {"localhost", "127.0.0.1", "::1"}


def _pkce_s256(verifier: str) -> str:
    if not 43 <= len(verifier) <= 128 or not re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier):
        raise ValueError("invalid PKCE verifier")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _parse_scopes(value: str) -> set[str]:
    return {s for s in value.split() if s}


def _scope_string(scopes: set[str]) -> str:
    order = [SCOPE_TOOLS, SCOPE_OFFLINE]
    return " ".join(s for s in order if s in scopes)


def _mcp_resource() -> str:
    """Canonical RFC 8707 resource identifier for this MCP endpoint."""
    return f"{_base_url()}/mcp"


def _resource_matches(value: str) -> bool:
    """Accept the canonical resource URI, tolerating only scheme/host case."""
    if not value:
        return False
    try:
        got = urlsplit(value)
        expected = urlsplit(_mcp_resource())
        return (
            not got.fragment
            and not got.username
            and not got.password
            and got.scheme.lower() == expected.scheme.lower()
            and (got.hostname or "").lower() == (expected.hostname or "").lower()
            and got.port == expected.port
            and got.path == expected.path
            and got.query == expected.query
        )
    except (TypeError, ValueError):
        return False


def _bearer_challenge(*, error: str = "") -> str:
    parts = [
        f'resource_metadata="{_base_url()}/.well-known/oauth-protected-resource"',
        f'scope="{SCOPE_TOOLS}"',
    ]
    if error:
        parts.insert(0, f'error="{error}"')
    return "Bearer " + ", ".join(parts)


class RelayHub:
    def __init__(self) -> None:
        self.ws: WebSocket | None = None
        self.name: str = ""
        self._send_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future] = {}

    @staticmethod
    def _key(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    async def attach(self, ws: WebSocket, name: str) -> None:
        old = self.ws
        self.ws = ws
        self.name = name
        if old and old is not ws:
            try:
                await old.close(code=1012, reason="bridge replaced")
            except Exception:
                pass

    async def detach(self, ws: WebSocket) -> None:
        if self.ws is ws:
            self.ws = None
            self.name = ""
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("local bridge disconnected"))
            self._pending.clear()

    async def receive_from_bridge(self, payload: dict[str, Any]) -> None:
        if "id" not in payload:
            return
        key = self._key(payload.get("id"))
        fut = self._pending.get(key)
        if fut and not fut.done():
            fut.set_result(payload)

    async def request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any] | None:
        ws = self.ws
        if ws is None:
            raise RuntimeError("no Endeavor Hands bridge is connected")
        if "id" not in payload:
            async with self._send_lock:
                await ws.send_text(json.dumps({"type": "mcp", "payload": payload}, separators=(",", ":")))
            return None

        key = self._key(payload.get("id"))
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        async with self._send_lock:
            if key in self._pending:
                raise RuntimeError("duplicate in-flight JSON-RPC id")
            self._pending[key] = fut
            try:
                await ws.send_text(json.dumps({"type": "mcp", "payload": payload}, separators=(",", ":")))
                return await asyncio.wait_for(fut, timeout=timeout)
            finally:
                self._pending.pop(key, None)


hub = RelayHub()


@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
async def protected_resource_metadata() -> dict[str, Any]:
    base = _base_url()
    return {
        "resource": _mcp_resource(),
        "authorization_servers": [base],
        "scopes_supported": [SCOPE_TOOLS],
        "bearer_methods_supported": ["header"],
        "resource_name": "Endeavor Hands",
    }


@app.get("/.well-known/oauth-authorization-server")
async def authorization_server_metadata() -> dict[str, Any]:
    base = _base_url()
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": [SCOPE_TOOLS, SCOPE_OFFLINE],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "authorization_response_iss_parameter_supported": True,
        # Intentionally do not advertise client_id_metadata_document_supported.
        # Supporting CIMD requires fetching client-controlled HTTPS metadata and
        # therefore a dedicated SSRF/DNS-rebinding policy for this privileged gateway.
    }


@app.post("/oauth/register")
async def register_client(request: Request) -> JSONResponse:
    _rate_limit(request, "register", 20, 3600)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "registration body must be JSON")
    redirects = body.get("redirect_uris") if isinstance(body, dict) else None
    if (
        not isinstance(redirects, list)
        or not redirects
        or len(redirects) > 10
        or not all(isinstance(x, str) and len(x) <= 2048 and _valid_redirect(x) for x in redirects)
    ):
        raise HTTPException(400, "redirect_uris must contain 1-10 valid HTTPS or localhost callback URLs")
    raw_application_type = str(body.get("application_type") or "").strip()
    if raw_application_type and raw_application_type not in {"native", "web"}:
        raise HTTPException(400, "application_type must be native or web")
    if raw_application_type:
        application_type = raw_application_type
    else:
        # Backwards-compatible inference for pre-2026-07-28 MCP clients. Current
        # MCP clients should send application_type explicitly during DCR.
        application_type = "native" if all(
            urlsplit(x).hostname in {"localhost", "127.0.0.1", "::1"} for x in redirects
        ) else "web"
    client_id = _token("cli_")
    client = {
        "client_id": client_id,
        "client_name": str(body.get("client_name") or "MCP client")[:200],
        "redirect_uris": redirects,
        "application_type": application_type,
        "created_at": _now(),
    }
    await store.mutate(lambda data: data["clients"].__setitem__(client_id, client))
    return JSONResponse({
        "client_id": client_id,
        "client_id_issued_at": client["created_at"],
        "redirect_uris": redirects,
        "application_type": application_type,
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }, status_code=201)


async def _get_client(client_id: str) -> dict[str, Any] | None:
    return await store.read(lambda data: data["clients"].get(client_id))


def _oauth_error_redirect(redirect_uri: str, state: str, error: str) -> RedirectResponse:
    params = {"error": error, "iss": _base_url()}
    if state:
        params["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(redirect_uri + sep + urlencode(params), status_code=302)


def _authorize_return_path(request: Request) -> str:
    query = request.url.query
    return request.url.path + ("?" + query if query else "")


def _login_html(return_to: str) -> HTMLResponse:
    signature = sign_value(return_to)
    return HTMLResponse(f"""<!doctype html><html><head><meta charset=\"utf-8\"><title>Sign in — Endeavor Hands</title>
<style>body{{font-family:-apple-system,system-ui;max-width:520px;margin:60px auto;padding:24px}}input,button{{font:inherit;padding:12px;width:100%;box-sizing:border-box;margin:8px 0}}button{{cursor:pointer}}.muted{{color:#666}}</style></head>
<body><h1>Endeavor Hands</h1><p>Authenticate as the gateway owner before reviewing this MCP authorization request.</p>
<form method=\"post\" action=\"/owner/login\">
<input type=\"hidden\" name=\"return_to\" value=\"{html.escape(return_to, quote=True)}\">
<input type=\"hidden\" name=\"return_sig\" value=\"{html.escape(signature, quote=True)}\">
<label>Owner password</label><input type=\"password\" name=\"password\" autocomplete=\"current-password\" required autofocus>
<button type=\"submit\">Sign in</button></form><p class=\"muted\">The production gateway stores only a scrypt hash of this password.</p></body></html>""")


@app.post("/owner/login")
async def owner_login(
    request: Request,
    password: str = Form(...),
    return_to: str = Form(...),
    return_sig: str = Form(...),
) -> RedirectResponse:
    _rate_limit(request, "owner-login", 8, 300)
    if not return_to.startswith("/authorize?") or len(return_to) > 8192 or not verify_signature(return_to, return_sig):
        raise HTTPException(400, "invalid login return target")
    if not verify_owner_password(password):
        raise HTTPException(403, "owner authentication failed")
    cookie, _csrf = issue_owner_session(int(os.getenv("ENDEAVOR_OWNER_SESSION_TTL", "900")))
    response = RedirectResponse(return_to, status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        cookie,
        max_age=int(os.getenv("ENDEAVOR_OWNER_SESSION_TTL", "900")),
        httponly=True,
        secure=_base_url().startswith("https://"),
        samesite="strict",
        path="/",
    )
    return response


@app.post("/owner/logout")
async def owner_logout() -> Response:
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/authorize", response_class=HTMLResponse)
async def authorize_get(
    request: Request,
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    scope: str = SCOPE_TOOLS,
    state: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
    resource: str = "",
) -> Response:
    _rate_limit(request, "authorize-get", 60, 60)
    client = await _get_client(client_id)
    if not client or redirect_uri not in client.get("redirect_uris", []):
        raise HTTPException(400, "invalid client or redirect_uri")
    if not _resource_matches(resource):
        return _oauth_error_redirect(redirect_uri, state, "invalid_target")
    resource = _mcp_resource()
    if response_type != "code":
        return _oauth_error_redirect(redirect_uri, state, "unsupported_response_type")
    if code_challenge_method != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", code_challenge):
        return _oauth_error_redirect(redirect_uri, state, "invalid_request")
    scopes = _parse_scopes(scope)
    if SCOPE_TOOLS not in scopes or not scopes.issubset({SCOPE_TOOLS, SCOPE_OFFLINE}):
        return _oauth_error_redirect(redirect_uri, state, "invalid_scope")
    session = read_owner_session(request.cookies.get(SESSION_COOKIE))
    if not session:
        return _login_html(_authorize_return_path(request))

    hidden = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": _scope_string(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "resource": resource,
        "csrf": str(session["csrf"]),
    }
    fields = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v, quote=True)}">'
        for k, v in hidden.items()
    )
    client_name = html.escape(str(client.get("client_name") or "MCP client"))
    callback_display = html.escape(redirect_uri)
    scope_display = html.escape(_scope_string(scopes))
    resource_display = html.escape(resource)
    return HTMLResponse(headers=_consent_headers(), content=f"""<!doctype html><html><head><meta charset=\"utf-8\"><title>Authorize Endeavor Hands</title>
<style>body{{font-family:-apple-system,system-ui;max-width:560px;margin:60px auto;padding:24px}}input,button{{font:inherit;padding:12px;width:100%;box-sizing:border-box;margin:8px 0}}button{{cursor:pointer}}.muted{{color:#666}}</style></head>
<body><h1>Authorize Endeavor Hands</h1><p><strong>{client_name}</strong> requests access to your local Hands MCP tools.</p>
<p><strong>Callback:</strong> {callback_display}<br><strong>Resource:</strong> {resource_display}<br><strong>Scopes:</strong> {scope_display}</p>
<p class=\"muted\">You are signed in as the gateway owner. Approve only a client you intentionally connected. Hands' tool safety gates remain active.</p>
<form method=\"post\" action=\"/authorize\">{fields}
<button name=\"decision\" value=\"approve\" type=\"submit\">Approve</button><button name=\"decision\" value=\"deny\" type=\"submit\">Deny</button></form></body></html>""")


def _consent_headers() -> dict[str, str]:
    """CSP for the consent page: no `form-action` at all.

    A browser applies `form-action` to the whole redirect chain that follows the form POST, not only the first hop.
    Approve redirects to the client's callback (for Gemini: oauth-redirect.googleusercontent.com), which itself
    redirects on to the app page. With `'self'` (or `'self'` plus the callback origin) Chrome blocks the next hop and
    the page just sits on Approve. The page has no user-supplied markup (every value is HTML-escaped) and keeps
    `default-src 'none'`, `frame-ancestors 'none'` and `base-uri 'none'`."""
    return {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"}


@app.post("/authorize")
async def authorize_post(
    request: Request,
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    scope: str = Form(...),
    state: str = Form(""),
    code_challenge: str = Form(...),
    resource: str = Form(...),
    csrf: str = Form(...),
    decision: str = Form("deny"),
) -> RedirectResponse:
    _rate_limit(request, "authorize-post", 30, 60)
    session = read_owner_session(request.cookies.get(SESSION_COOKIE))
    if not session or not hmac.compare_digest(str(session.get("csrf", "")), csrf):
        raise HTTPException(403, "owner session or CSRF validation failed")
    client = await _get_client(client_id)
    if not client or redirect_uri not in client.get("redirect_uris", []):
        raise HTTPException(400, "invalid client or redirect_uri")
    if not _resource_matches(resource):
        raise HTTPException(400, "invalid_target")
    resource = _mcp_resource()
    if decision != "approve":
        return _oauth_error_redirect(redirect_uri, state, "access_denied")
    scopes = _parse_scopes(scope)
    if SCOPE_TOOLS not in scopes or not scopes.issubset({SCOPE_TOOLS, SCOPE_OFFLINE}):
        raise HTTPException(400, "unsupported scope")
    code = _token("code_")
    record = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": _scope_string(scopes),
        "code_challenge": code_challenge,
        "resource": resource,
        "expires_at": _now() + 300,
    }
    await store.mutate(lambda data: data["codes"].__setitem__(_credential_key(code), record))
    params = {"code": code, "iss": _base_url()}
    if state:
        params["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(redirect_uri + sep + urlencode(params), status_code=302)


def _issue_tokens(
    data: dict[str, Any],
    client_id: str,
    scope: str,
    resource: str,
    include_refresh: bool,
) -> dict[str, Any]:
    now = _now()
    access_ttl = int(os.getenv("ENDEAVOR_ACCESS_TOKEN_TTL", "3600"))
    access = _token("atk_")
    data["access_tokens"][_credential_key(access)] = {
        "client_id": client_id,
        "scope": scope,
        "resource": resource,
        "expires_at": now + access_ttl,
    }
    result = {"access_token": access, "token_type": "Bearer", "expires_in": access_ttl, "scope": scope}
    if include_refresh:
        refresh_ttl = int(os.getenv("ENDEAVOR_REFRESH_TOKEN_TTL", "2592000"))
        refresh = _token("rtk_")
        data["refresh_tokens"][_credential_key(refresh)] = {
            "client_id": client_id,
            "scope": scope,
            "resource": resource,
            "expires_at": now + refresh_ttl,
        }
        result["refresh_token"] = refresh
    return result


@app.post("/oauth/token")
async def token_endpoint(
    request: Request,
    grant_type: str = Form(...),
    client_id: str = Form(...),
    code: str = Form(""),
    redirect_uri: str = Form(""),
    code_verifier: str = Form(""),
    refresh_token: str = Form(""),
    resource: str = Form(""),
) -> JSONResponse:
    _rate_limit(request, "token", 60, 60)
    if not _resource_matches(resource):
        return JSONResponse({"error": "invalid_target"}, status_code=400)
    resource = _mcp_resource()

    if grant_type == "authorization_code":
        if not code or not code_verifier:
            return JSONResponse({"error": "invalid_request"}, status_code=400)

        def exchange(data):
            rec = data["codes"].pop(_credential_key(code), None)
            if not rec or rec.get("expires_at", 0) < _now():
                return None
            if (
                rec.get("client_id") != client_id
                or rec.get("redirect_uri") != redirect_uri
                or rec.get("resource") != resource
            ):
                return None
            try:
                actual = _pkce_s256(code_verifier)
            except Exception:
                return None
            if not hmac.compare_digest(actual, str(rec.get("code_challenge", ""))):
                return None
            scopes = _parse_scopes(str(rec.get("scope", "")))
            return _issue_tokens(
                data,
                client_id,
                _scope_string(scopes),
                resource,
                SCOPE_OFFLINE in scopes,
            )

        result = await store.mutate(exchange)
        if not result:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        return JSONResponse(result)

    if grant_type == "refresh_token":
        if not refresh_token:
            return JSONResponse({"error": "invalid_request"}, status_code=400)

        def refresh(data):
            key = _credential_key(refresh_token)
            rec = data["refresh_tokens"].pop(key, None)
            if (
                not rec
                or rec.get("expires_at", 0) < _now()
                or rec.get("client_id") != client_id
                or rec.get("resource") != resource
            ):
                return None
            # Public-client refresh tokens are single-use and rotated on every
            # successful exchange, preserving the original resource binding.
            return _issue_tokens(
                data,
                client_id,
                str(rec.get("scope", SCOPE_TOOLS)),
                resource,
                True,
            )

        result = await store.mutate(refresh)
        if not result:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        return JSONResponse(result)

    return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)


@app.post("/oauth/revoke")
async def revoke_endpoint(request: Request, token: str = Form(...)) -> Response:
    _rate_limit(request, "revoke", 60, 60)
    def revoke(data):
        key = _credential_key(token)
        data["access_tokens"].pop(key, None)
        data["refresh_tokens"].pop(key, None)
    await store.mutate(revoke)
    return Response(status_code=200)


async def _authenticate(authorization: str | None) -> dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            401,
            "Bearer token required",
            headers={"WWW-Authenticate": _bearer_challenge()},
        )
    token = authorization[7:].strip()
    rec = await store.read(lambda data: data["access_tokens"].get(_credential_key(token)))
    if (
        not rec
        or rec.get("expires_at", 0) < _now()
        or not _resource_matches(str(rec.get("resource", "")))
    ):
        raise HTTPException(
            401,
            "invalid_token",
            headers={"WWW-Authenticate": _bearer_challenge(error="invalid_token")},
        )
    if SCOPE_TOOLS not in _parse_scopes(str(rec.get("scope", ""))):
        raise HTTPException(
            403,
            "insufficient_scope",
            headers={"WWW-Authenticate": _bearer_challenge(error="insufficient_scope")},
        )
    return rec


@app.post("/mcp")
async def mcp_endpoint(request: Request, authorization: str | None = Header(default=None)) -> Response:
    _rate_limit(request, "mcp", int(os.getenv("ENDEAVOR_MCP_RATE_LIMIT", "120")), 60)
    await _authenticate(authorization)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "MCP request body must be JSON")
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
        raise HTTPException(400, "invalid JSON-RPC request")
    try:
        result = await hub.request(payload, timeout=float(os.getenv("ENDEAVOR_MCP_TIMEOUT", "120")))
    except asyncio.TimeoutError:
        raise HTTPException(504, "local MCP request timed out")
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))
    if result is None:
        return Response(status_code=202)
    return JSONResponse(result, media_type="application/json")


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"ok": True, "bridge_connected": hub.ws is not None, "bridge_name": hub.name or None}


@app.websocket("/relay/ws")
async def relay_ws(websocket: WebSocket, token: str = Query(""), name: str = Query("Endeavor Hands")) -> None:
    peer = websocket.client.host if websocket.client else "unknown"
    if not limiter.allow(f"relay:{peer}", Limit(count=20, window_seconds=60)):
        await websocket.close(code=4429, reason="rate limited")
        return
    authorization = websocket.headers.get("authorization", "")
    supplied = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    if not supplied and os.getenv("ENDEAVOR_PRODUCTION", "0") != "1":
        supplied = token  # legacy local-test compatibility only; production rejects URL secrets.
    if not supplied or not hmac.compare_digest(supplied, _required("ENDEAVOR_RELAY_TOKEN")):
        await websocket.close(code=4401, reason="unauthorized")
        return
    await websocket.accept()
    await hub.attach(websocket, name[:200])
    try:
        while True:
            raw = await websocket.receive_text()
            message = json.loads(raw)
            if not isinstance(message, dict):
                continue
            if message.get("type") == "pong":
                continue
            payload = message.get("payload")
            if message.get("type") == "mcp" and isinstance(payload, dict):
                await hub.receive_from_bridge(payload)
    except (WebSocketDisconnect, json.JSONDecodeError):
        pass
    finally:
        await hub.detach(websocket)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8780")), log_level="info")
