"""Inbound MCP OAuth: Eepy Host as the authorization server for MCP clients.

Speaks the same dance a spec-compliant MCP client performs from the bare
URL: RFC 9728 / RFC 8414 discovery, RFC 7591 self-registration (public
PKCE client), the authorize -> login -> consent browser legs, and the
token endpoint (PKCE S256 code exchange + strict refresh rotation).
Closes with the access token's route scope: admitted at the native MCP
endpoint, rejected on every session route.

MCP_OAUTH_BASE_URL is read at call time (mcp_oauth.oauth_base_url); the
autouse fixture points it at http://localhost so the login Set-Cookie is
not marked Secure (the TestClient dials over http) and the discovery
documents match the assertions below.
"""

import base64
import hashlib
import random
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from api import mcp_oauth_inbound
from auth import create_access_token, decode_access_token
from database import SessionLocal
from models.mcp_models import MCPOAuthRefreshToken

BASE = "http://localhost"
PRM_PATHS = (
    "/api/mcp/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/api/mcp/mcp",
)
AS_PATH = "/.well-known/oauth-authorization-server"
REGISTER = "/api/mcp/oauth/register"
AUTHORIZE = "/api/mcp/oauth/authorize"
LOGIN = "/api/mcp/oauth/login"
CONSENT = "/api/mcp/oauth/consent"
TOKEN = "/api/mcp/oauth/token"
STREAM = "/api/mcp/mcp"
REDIRECT = "http://127.0.0.1:8765/callback"
COOKIE = mcp_oauth_inbound.SESSION_COOKIE


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@pytest.fixture(autouse=True)
def _inbound_env(monkeypatch):
    # Point the discovery base at http://localhost (call-time env read):
    # the login cookie is not Secure, the metadata matches the asserts.
    monkeypatch.setenv("MCP_OAUTH_BASE_URL", BASE)
    # The inbound module keeps its OWN slowapi limiter (conftest resets
    # only main.limiter) - the 10/min login and 30/min token budgets must
    # not leak between tests in one session.
    mcp_oauth_inbound.limiter.reset()
    yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _signup(client) -> dict:
    username = f"mcpinbound{random.randint(100000, 999999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com",
        "password": "inbound-pass-1"})
    assert r.status_code == 200, r.text
    return {"username": username, "email": f"{username}@example.com",
            "password": "inbound-pass-1"}


def _register(client, redirect: str = REDIRECT, **over) -> dict:
    body = {"client_name": "Test MCP client", "redirect_uris": [redirect],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"}
    body.update(over)
    r = client.post(REGISTER, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _authq(client_id: str, verifier: str, **over) -> str:
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
         "code_challenge": _s256(verifier), "code_challenge_method": "S256",
         "scope": "mcp", "state": "st-1"}
    q.update(over)
    return AUTHORIZE + "?" + urlencode(q)


def _ctx_from_html(body: str) -> str:
    m = re.search(r'name="ctx" value="([^"]+)"', body)
    assert m, "ctx hidden input missing from the page"
    return m.group(1)


def _login(client, user: dict, ctx: str, identifier: str | None = None):
    # follow_redirects=False: Starlette's TestClient follows 302s by
    # default, which would swallow the redirect under test (and land on
    # the consent page with the fresh cookie).
    return client.post(LOGIN, data={
        "identifier": identifier or user["username"],
        "password": user["password"],
        "ctx": ctx}, follow_redirects=False)


def _full_dance(client, user: dict, state: str = "st-1") -> dict:
    """register -> authorize (login page) -> login -> authorize (consent
    page) -> consent (approve) -> token. Returns the token body + context."""
    reg = _register(client)
    cid = reg["client_id"]
    verifier = f"verifier-{cid}"
    path = _authq(cid, verifier, state=state)
    ctx = _ctx_from_html(client.get(path).text)
    r = _login(client, user, ctx)
    assert r.status_code == 302, r.text
    cookie = r.cookies.get(COOKIE)
    assert cookie
    r = client.get(path, cookies={COOKIE: cookie})
    assert r.status_code == 200 and "Authorize client" in r.text, r.text[:200]
    ctx = _ctx_from_html(r.text)
    r = client.post(CONSENT, data={"ctx": ctx, "decision": "approve"},
                    cookies={COOKIE: cookie}, follow_redirects=False)
    assert r.status_code == 302, r.text
    parsed = urlparse(r.headers["location"])
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == REDIRECT, r.headers["location"]
    q = parse_qs(parsed.query)
    assert q["state"] == [state]
    r = client.post(TOKEN, data={
        "grant_type": "authorization_code", "code": q["code"][0],
        "code_verifier": verifier, "redirect_uri": REDIRECT, "client_id": cid})
    assert r.status_code == 200, r.text
    return {"body": r.json(), "client_id": cid, "verifier": verifier, "user": user}


def _mcp_headers(access: str) -> dict:
    # A real MCP client always accepts both media types; the server answers
    # application/json (stateless + json_response).
    return {"Authorization": f"Bearer {access}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"}


INIT_PARAMS = {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "test", "version": "1.0"}}


# ---------------------------------------------------------------------------
# Discovery (RFC 9728 PRM + RFC 8414 AS metadata)
# ---------------------------------------------------------------------------
def test_prm_metadata(client):
    expected = {
        "resource": f"{BASE}/api/mcp/mcp",
        "authorization_servers": [BASE],
        "scopes_supported": ["mcp"],
        "bearer_methods_supported": ["header"],
    }
    for path in PRM_PATHS:
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)
        assert r.json() == expected, path


def test_as_metadata(client):
    expected = {
        "issuer": BASE,
        "authorization_endpoint": f"{BASE}/api/mcp/oauth/authorize",
        "token_endpoint": f"{BASE}/api/mcp/oauth/token",
        "registration_endpoint": f"{BASE}/api/mcp/oauth/register",
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "response_types_supported": ["code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["mcp"],
    }
    r = client.get(AS_PATH)
    assert r.status_code == 200, r.text
    assert r.json() == expected


# ---------------------------------------------------------------------------
# RFC 7591 dynamic client registration
# ---------------------------------------------------------------------------
def test_dcr_roundtrip(client):
    body = _register(client)
    assert body["client_id"].startswith("mcpoc_")
    assert body["client_name"] == "Test MCP client"
    assert body["redirect_uris"] == [REDIRECT]
    assert body["grant_types"] == ["authorization_code", "refresh_token"]
    assert body["response_types"] == ["code"]
    assert body["token_endpoint_auth_method"] == "none"
    assert isinstance(body["client_id_issued_at"], int)
    second = _register(client, client_name="Other client")
    assert second["client_id"] != body["client_id"]


def test_dcr_rejects_confidential_clients(client):
    r = client.post(REGISTER, json={
        "client_name": "X", "redirect_uris": [REDIRECT],
        "token_endpoint_auth_method": "client_secret_basic",
        "client_secret": "shh"})
    assert r.status_code == 400


def test_dcr_redirect_rules(client):
    for bad in (["ftp://x/cb"], ["http://example.com/cb"], [], "not-a-list"):
        r = client.post(REGISTER, json={"redirect_uris": bad})
        assert r.status_code == 400, bad
    # Loopback http (native-client pattern) + https are both accepted.
    r = client.post(REGISTER, json={
        "redirect_uris": ["http://127.0.0.1:9000/cb",
                          "http://localhost:9000/cb",
                          "https://app.example.com/cb"]})
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------------------
# Authorize endpoint
# ---------------------------------------------------------------------------
def test_authorize_parameter_validation(client):
    cid = _register(client)["client_id"]
    # Unknown client.
    assert client.get(_authq("mcpoc_does-not-exist", "v")).status_code == 401
    # Missing PKCE challenge.
    r = client.get(AUTHORIZE + "?" + urlencode({
        "response_type": "code", "client_id": cid, "redirect_uri": REDIRECT,
        "code_challenge_method": "S256", "scope": "mcp", "state": "s"}))
    assert r.status_code == 400
    # PKCE method other than S256.
    assert client.get(_authq(cid, "v", code_challenge_method="plain")).status_code == 400
    # Unknown scope (v1 is the single mcp scope).
    assert client.get(_authq(cid, "v", scope="openid")).status_code == 400
    # Redirect URI not registered for the client.
    assert client.get(_authq(cid, "v",
                             redirect_uri="http://127.0.0.1:9999/other")).status_code == 400
    # Wrong response type.
    assert client.get(_authq(cid, "v", response_type="token")).status_code == 400


def test_authorize_no_session_renders_login(client):
    cid = _register(client)["client_id"]
    r = client.get(_authq(cid, "verifier-a"))
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Sign in" in r.text
    payload = decode_access_token(_ctx_from_html(r.text))
    assert payload["kind"] == mcp_oauth_inbound.KIND_CTX
    assert payload["cid"] == cid and payload["ru"] == REDIRECT
    assert payload["cc"] == _s256("verifier-a")


def test_authorize_with_session_renders_consent(client):
    user = _signup(client)
    cid = _register(client)["client_id"]
    path = _authq(cid, "verifier-b")
    ctx = _ctx_from_html(client.get(path).text)
    r = _login(client, user, ctx)
    cookie = r.cookies.get(COOKIE)
    r = client.get(path, cookies={COOKIE: cookie})
    assert r.status_code == 200
    assert "Authorize client" in r.text
    assert "Test MCP client" in r.text
    assert _ctx_from_html(r.text)


# ---------------------------------------------------------------------------
# Login (API-origin, form POST)
# ---------------------------------------------------------------------------
def test_login_wrong_password(client):
    user = _signup(client)
    ctx = _ctx_from_html(client.get(_authq(_register(client)["client_id"], "v")).text)
    r = client.post(LOGIN, data={"identifier": user["username"],
                                 "password": "nope-wrong", "ctx": ctx})
    assert r.status_code == 200 and "Invalid username or password" in r.text
    # Unknown users get the same message (timing-equalized surface).
    r = client.post(LOGIN, data={"identifier": "ghost-user-xyz",
                                 "password": "x", "ctx": ctx})
    assert r.status_code == 200 and "Invalid username or password" in r.text


def test_login_ok_redirects_and_sets_cookie(client):
    user = _signup(client)
    cid = _register(client)["client_id"]
    ctx = _ctx_from_html(client.get(_authq(cid, "v", state="st-9")).text)
    # Login by EMAIL as well as username is supported.
    r = _login(client, user, ctx, identifier=user["email"])
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert loc.startswith("/api/mcp/oauth/authorize?")
    q = parse_qs(urlparse(loc).query)
    assert q["client_id"] == [cid]
    assert q["state"] == ["st-9"]
    assert q["code_challenge"] == [_s256("v")]
    set_cookie = r.headers["set-cookie"].lower()
    assert COOKIE in set_cookie and "httponly" in set_cookie
    assert "secure" not in set_cookie  # http://localhost base in tests
    payload = decode_access_token(r.cookies.get(COOKIE))
    assert payload["kind"] == mcp_oauth_inbound.KIND_SESSION
    assert payload["sub"] == user["username"]


def test_login_invalid_ctx_renders_login_not_500(client):
    r = client.post(LOGIN, data={"identifier": "u", "password": "p", "ctx": "garbage"})
    assert r.status_code == 200 and "no longer valid" in r.text
    expired = create_access_token(
        {"cid": "mcpoc_x", "ru": REDIRECT, "cc": "c", "state": "", "scope": "mcp",
         "kind": mcp_oauth_inbound.KIND_CTX},
        timedelta(minutes=-1))
    r = client.post(LOGIN, data={"identifier": "u", "password": "p", "ctx": expired})
    assert r.status_code == 200 and "no longer valid" in r.text


# ---------------------------------------------------------------------------
# Consent
# ---------------------------------------------------------------------------
def _to_consent_page(client, user: dict, verifier: str = "verifier-c"):
    """Dance up to the consent page; returns (client_id, cookie, consent_ctx)."""
    cid = _register(client)["client_id"]
    path = _authq(cid, verifier)
    ctx = _ctx_from_html(client.get(path).text)
    r = _login(client, user, ctx)
    assert r.status_code == 302, r.text
    cookie = r.cookies.get(COOKIE)
    r = client.get(path, cookies={COOKIE: cookie})
    assert r.status_code == 200 and "Authorize client" in r.text
    return cid, cookie, _ctx_from_html(r.text), verifier


def test_consent_approve_redirects_with_code(client):
    user = _signup(client)
    cid, cookie, ctx, verifier = _to_consent_page(client, user)
    r = client.post(CONSENT, data={"ctx": ctx, "decision": "approve"},
                    cookies={COOKIE: cookie}, follow_redirects=False)
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert loc.startswith(REDIRECT)
    q = parse_qs(urlparse(loc).query)
    assert q["state"] == ["st-1"] and "error" not in q
    payload = decode_access_token(q["code"][0])
    assert payload["kind"] == mcp_oauth_inbound.KIND_CODE
    assert payload["sub"] == user["username"]
    assert payload["cid"] == cid and payload["ru"] == REDIRECT
    assert payload["cc"] == _s256(verifier)


def test_consent_deny_redirects_with_error(client):
    user = _signup(client)
    cid, cookie, ctx, _ = _to_consent_page(client, user)
    r = client.post(CONSENT, data={"ctx": ctx, "decision": "deny"},
                    cookies={COOKIE: cookie}, follow_redirects=False)
    assert r.status_code == 302, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["error"] == ["access_denied"]
    assert q["state"] == ["st-1"]
    assert "code" not in q


def test_consent_without_session_renders_login(client):
    ctx = _ctx_from_html(client.get(_authq(_register(client)["client_id"], "v")).text)
    r = client.post(CONSENT, data={"ctx": ctx, "decision": "approve"})
    assert r.status_code == 200 and "Sign in to continue" in r.text


def test_consent_unknown_decision_400(client):
    user = _signup(client)
    cid, cookie, ctx, _ = _to_consent_page(client, user)
    r = client.post(CONSENT, data={"ctx": ctx, "decision": "maybe"},
                    cookies={COOKIE: cookie})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Token endpoint
# ---------------------------------------------------------------------------
def test_token_code_grant_success(client):
    user = _signup(client)
    res = _full_dance(client, user)
    body = res["body"]
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 3600
    assert body["scope"] == "mcp"
    assert body["refresh_token"].startswith("mcprt_")
    access = body["access_token"]
    # The access token is a signed JWT marked kind="mcp-oauth" ...
    payload = decode_access_token(access, allow_mcp_oauth=True)
    assert payload["kind"] == mcp_oauth_inbound.KIND_ACCESS
    assert payload["sub"] == user["username"]
    assert payload["scope"] == "mcp" and "jti" in payload
    # ... and the DEFAULT decode rejects it (the route-scope choke point).
    assert decode_access_token(access) is None


def test_token_code_grant_rejections(client):
    user = _signup(client)
    cid = _register(client)["client_id"]
    verifier = "real-verifier"
    code = create_access_token(
        {"sub": user["username"], "cid": cid, "ru": REDIRECT,
         "cc": _s256(verifier), "scope": "mcp",
         "kind": mcp_oauth_inbound.KIND_CODE},
        timedelta(minutes=5))
    # PKCE verifier mismatch.
    r = client.post(TOKEN, data={"grant_type": "authorization_code", "code": code,
                                 "code_verifier": "attacker-verifier",
                                 "redirect_uri": REDIRECT, "client_id": cid})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # Garbage code.
    r = client.post(TOKEN, data={"grant_type": "authorization_code",
                                 "code": "not-a-code", "code_verifier": verifier,
                                 "redirect_uri": REDIRECT, "client_id": cid})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # Redirect URI mismatch.
    r = client.post(TOKEN, data={"grant_type": "authorization_code", "code": code,
                                 "code_verifier": verifier,
                                 "redirect_uri": "http://127.0.0.1:9/cb",
                                 "client_id": cid})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # Unsupported grant type.
    r = client.post(TOKEN, data={"grant_type": "password"})
    assert r.status_code == 400 and r.json()["error"] == "unsupported_grant_type"
    # Refresh grant without a token.
    r = client.post(TOKEN, data={"grant_type": "refresh_token"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"


def test_refresh_rotation_strict(client):
    user = _signup(client)
    res = _full_dance(client, user)
    rt1 = res["body"]["refresh_token"]
    # Use: retires rt1, mints a fresh pair.
    r = client.post(TOKEN, data={"grant_type": "refresh_token",
                                 "refresh_token": rt1})
    assert r.status_code == 200, r.text
    body2 = r.json()
    rt2 = body2["refresh_token"]
    assert rt2 != rt1
    assert body2["access_token"] != res["body"]["access_token"]
    # Replay of the used token is dead.
    r = client.post(TOKEN, data={"grant_type": "refresh_token",
                                 "refresh_token": rt1})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # The fresh token works.
    r = client.post(TOKEN, data={"grant_type": "refresh_token",
                                 "refresh_token": rt2})
    assert r.status_code == 200


def test_refresh_expiry_revokes(client):
    user = _signup(client)
    res = _full_dance(client, user)
    rt1 = res["body"]["refresh_token"]
    token_hash = hashlib.sha256(rt1.encode("utf-8")).hexdigest()
    db = SessionLocal()
    try:
        row = db.query(MCPOAuthRefreshToken).filter(
            MCPOAuthRefreshToken.token_hash == token_hash).first()
        assert row is not None and not row.revoked
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    finally:
        db.close()
    r = client.post(TOKEN, data={"grant_type": "refresh_token",
                                 "refresh_token": rt1})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    db = SessionLocal()
    try:
        row = db.query(MCPOAuthRefreshToken).filter(
            MCPOAuthRefreshToken.token_hash == token_hash).first()
        assert row.revoked
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Route scope of the access token (the single choke point)
# ---------------------------------------------------------------------------
def test_access_token_accepted_at_mcp_endpoint(client):
    user = _signup(client)
    access = _full_dance(client, user)["body"]["access_token"]
    h = _mcp_headers(access)
    r = client.post(STREAM, headers=h, json={"jsonrpc": "2.0", "id": 1,
                                             "method": "initialize",
                                             "params": INIT_PARAMS})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "eepy-host"
    r = client.post(STREAM, headers=h, json={"jsonrpc": "2.0", "id": 2,
                                             "method": "tools/list", "params": {}})
    assert r.status_code == 200, r.text
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert "eepy__status" in names
    r = client.post(STREAM, headers=h, json={"jsonrpc": "2.0", "id": 3,
                                             "method": "tools/call",
                                             "params": {"name": "eepy__status",
                                                        "arguments": {}}})
    assert r.status_code == 200, r.text
    assert "result" in r.json()


def test_access_token_rejected_off_mcp_routes(client):
    user = _signup(client)
    access = _full_dance(client, user)["body"]["access_token"]
    h = {"Authorization": f"Bearer {access}"}
    # Session routes: the default decode rejects kind="mcp-oauth".
    assert client.get("/user/profile", headers=h).status_code == 401
    # MCP management routes: outside the key_allowed surface.
    assert client.get("/api/mcp/templates/list", headers=h).status_code == 401


def test_stream_401_carries_resource_metadata(client):
    h = {"Content-Type": "application/json",
         "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": INIT_PARAMS}
    expected = f'Bearer resource_metadata="{BASE}/api/mcp/.well-known/oauth-protected-resource"'
    # No token at all.
    r = client.post(STREAM, json=body, headers=h)
    assert r.status_code == 401
    assert r.headers.get("www-authenticate") == expected
    assert "detail" in r.json()
    # A token the resolver rejects gets the same discovery header.
    r = client.post(STREAM, json=body, headers={**h, "Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401
    assert r.headers.get("www-authenticate") == expected
