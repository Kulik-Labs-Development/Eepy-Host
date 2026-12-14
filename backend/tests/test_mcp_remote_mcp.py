"""X (#20) / Zoho (#21) / Atlassian (#22) - the shared hosted remote-MCP class.

All three ride the ONE existing mechanism: the bridge's url instance
kind (hosted remote upstream, per-user {{FIELD}} URL + {{ENV}} header
resolution) + the hosted per-user OAuth layer (mcp_oauth.py: client_id /
client_id_field / dcr / CIMD). X's client_id is per-user
(client_id_field: X keeps ONE live OAuth grant per (app, user), so a
shared admin app is impossible); Atlassian's is the gateway-served CIMD
document URL (the ElevenLabs shape); Zoho is a per-user full-endpoint
URL + per-user OAuth discovery (the user's URL host serves its own
authorization server metadata; the client is a per-user DCR stored in
the credentials blob).
No network calls in these tests: the seed shape is read from the test
DB, the CIMD document is served by THIS gateway, and the authorize URL
is built locally with the SSRF guard monkeypatched (the authorize
endpoint is never dialed by the backend - it is a browser redirect).
"""
import asyncio
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException

from api import mcp_bridge, mcp_oauth

TEMPLATE_IDS = ("x", "zoho", "atlassian")
CANONICAL_BASE = "https://api.eepy.host"
CANONICAL_REDIRECT = f"{CANONICAL_BASE}/api/mcp/oauth/callback"
ATLASSIAN_CIMD_URL = f"{CANONICAL_BASE}/api/mcp/oauth/cimd/atlassian"
X_SCOPES = (
    "users.read users.email tweet.read tweet.write "
    "media.write follows.read mute.read like.read "
    "list.read list.write block.read block.write "
    "bookmark.read bookmark.write dm.read dm.write "
    "calls.read calls.write broadcast.read space.read "
    "offline.access"
)
ATLASSIAN_SCOPES = (
    "read:me read:account offline_access email "
    "read:jira:agent-interface write:jira:agent-interface "
    "search:jira:agent-interface "
    "read:confluence:agent-interface "
    "write:confluence:agent-interface "
    "search:confluence:agent-interface "
    "read:jsm:agent-interface write:jsm:agent-interface "
    "read:bitbucket:agent-interface "
    "write:bitbucket:agent-interface "
    "read:projects:agent-interface write:projects:agent-interface"
)

ZOHO_USER_URL = "https://user-host.example/mcp/deadbeefcafe/message"
ZOHO_ISSUER = "https://user-host.example"
ZOHO_AS_META = {
    "issuer": ZOHO_ISSUER,
    "authorization_endpoint": "https://auth.example/oauth",
    "token_endpoint": "https://auth.example/token",
    "registration_endpoint": "https://auth.example/register",
    "code_challenge_methods_supported": ["S256"],
}


def _template(tid):
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == tid).first()
        assert t is not None, f"{tid} template was not seeded"
        return t
    finally:
        db.close()


def _x_guard(monkeypatch):
    def guard(url):
        if not str(url).lower().startswith("https://"):
            raise HTTPException(status_code=400, detail="Upstream host must use https.")
        host = urlparse(url).hostname or ""
        if host not in ("x.com", "api.x.com"):
            raise HTTPException(status_code=400, detail="test guard: host not allowed")

    monkeypatch.setattr(mcp_oauth, "assert_public_upstream", guard)
    mcp_oauth._guarded_endpoints.clear()


def _zoho_guard(monkeypatch):
    def guard(url):
        if not str(url).lower().startswith("https://"):
            raise HTTPException(status_code=400, detail="Upstream host must use https.")

    monkeypatch.setattr(mcp_oauth, "assert_public_upstream", guard)
    mcp_oauth._guarded_endpoints.clear()


class _ZohoFakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _ZohoFakeClient:
    """Stands in for httpx.Client in mcp_oauth: GET = the per-user AS
    metadata, POST = a successful per-user DCR. Records POST targets."""

    posts = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, **kwargs):
        return _ZohoFakeResponse(200, ZOHO_AS_META)

    def post(self, url, **kwargs):
        _ZohoFakeClient.posts.append(url)
        return _ZohoFakeResponse(
            201, {"client_id": "test-zoho-dcr-client", "client_id_issued_at": 0})


def test_all_three_seeded(client):
    for tid in TEMPLATE_IDS:
        t = _template(tid)
        assert t.approved_by_admin
        assert t.enabled_global


def test_x_shape(client):
    t = _template("x")
    assert t.runtime == "mcp-server"
    assert t.image_tag is None, "url templates have no sidecar image"
    rc = t.runtime_config
    assert rc["url"] == "https://api.x.com"
    assert rc["endpoint"] == "/mcp"
    assert rc["env_mapping"] == {"access_token": "X_ACCESS_TOKEN"}
    assert rc["headers"] == {"Authorization": "Bearer {{X_ACCESS_TOKEN}}"}
    assert "image" not in rc and "command" not in rc
    oauth = rc["oauth"]
    assert oauth["authorize_endpoint"] == "https://x.com/i/oauth2/authorize"
    assert oauth["token_endpoint"] == "https://api.x.com/2/oauth2/token"
    assert oauth["client_id_field"] == "X_CLIENT_ID"
    assert "client_id" not in oauth
    assert "client_secret" not in oauth
    assert not oauth["dcr"]
    assert oauth["scopes"] == X_SCOPES
    assert oauth["resource"] == "https://api.x.com/mcp"
    assert oauth["auth_label"] == "X"
    schema = t.config_schema
    assert schema["required"] == ["X_CLIENT_ID"]
    assert schema["properties"]["X_CLIENT_ID"]["type"] == "string"


def test_x_complete_config_requires_stored_client_id(client):
    # No stored config row for this user in the test DB: the per-user
    # client_id field is the whole point of the card, so a missing value
    # must fail loudly with the field named.
    t = _template("x")
    with pytest.raises(mcp_oauth.OAuthError) as exc:
        mcp_oauth.complete_config_for_user(t, 999999)
    assert "X_CLIENT_ID" in str(exc.value)


def test_x_authorize_url_resolves_user_client_id(client, monkeypatch):
    _x_guard(monkeypatch)
    monkeypatch.setattr(
        mcp_oauth, "_user_creds",
        lambda user_id, tid, instance_key=None: {"X_CLIENT_ID": "test-x-client-id"})
    t = _template("x")
    url = mcp_oauth.build_authorize_url(t, 999999, mcp_oauth.oauth_base_url())
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "x.com"
    assert parsed.path == "/i/oauth2/authorize"
    q = parse_qs(parsed.query)
    assert q["client_id"] == ["test-x-client-id"]
    # canonical base (oauth_base_url), not the test request base
    assert q["redirect_uri"] == [CANONICAL_REDIRECT]
    assert q["scope"] == [X_SCOPES]
    assert q["resource"] == ["https://api.x.com/mcp"]
    assert q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"]
    assert q["state"]


def test_zoho_shape(client):
    t = _template("zoho")
    assert t.runtime == "mcp-server"
    assert t.image_tag is None, "url templates have no sidecar image"
    rc = t.runtime_config
    # The console-issued URL is the full endpoint: explicit "" = no
    # /mcp suffix.
    assert rc["url"] == "{{ZOHO_MCP_URL}}"
    assert rc["endpoint"] == ""
    # The URL (its host names the per-user authorization server) and the
    # OAuth access token (Bearer header) pass through env_mapping.
    assert rc["env_mapping"] == {
        "ZOHO_MCP_URL": "ZOHO_MCP_URL",
        "access_token": "ZOHO_ACCESS_TOKEN",
    }
    assert rc["headers"] == {"Authorization": "Bearer {{ZOHO_ACCESS_TOKEN}}"}
    # Per-user authorization server: endpoints discovered from the
    # user's URL host; the client is a per-user DCR (state in the
    # credentials blob). No scopes - Zoho's consent screen presents the
    # server's configured permissions.
    oauth = rc["oauth"]
    assert oauth["discovery_field"] == "ZOHO_MCP_URL"
    assert oauth["dcr"] == "per_user"
    assert oauth["auth_label"] == "Zoho"
    assert "authorize_endpoint" not in oauth
    assert "token_endpoint" not in oauth
    assert "client_id" not in oauth
    assert "client_id_field" not in oauth
    assert "scopes" not in oauth
    assert "image" not in rc and "command" not in rc
    schema = t.config_schema
    assert schema["required"] == ["ZOHO_MCP_URL"]
    assert schema["properties"]["ZOHO_MCP_URL"]["type"] == "password"


def test_zoho_url_instance_no_suffix(client, monkeypatch):
    """The per-user URL is the full endpoint: no /mcp suffix is appended
    (the seed's explicit empty endpoint), and a missing per-user URL fails
    loudly before anything is dialed. Runs the production env path
    (map_env + _sidecar_env), guard patched off (the URL is per-user)."""
    from database import User

    monkeypatch.setattr(mcp_bridge, "assert_public_upstream", lambda url: None)

    t = _template("zoho")
    cfg = mcp_bridge._runtime_config(t)
    env = mcp_bridge._sidecar_env(
        cfg, mcp_bridge.map_env(
            cfg, {"ZOHO_MCP_URL": "https://example.com/zoho/full-path"}))

    async def spawn():
        return await mcp_bridge.spawn_instance(t, "key-zoho", env)

    inst = asyncio.run(spawn())
    try:
        assert inst.kind == "url"
        assert inst.url == "https://example.com/zoho/full-path"
    finally:
        mcp_bridge.kill_instance("key-zoho")

    # A user who never supplied the URL: the placeholder resolution fails
    # before the guard (no network) with the field named.
    env = mcp_bridge._sidecar_env(cfg, mcp_bridge.map_env(cfg, {}))
    with pytest.raises(mcp_bridge.BridgeError) as exc:
        asyncio.run(spawn())
    assert "ZOHO_MCP_URL" in str(exc.value)
    assert "not set" in str(exc.value)
    assert User is not None  # (import parity with the url-bridge tests)


def test_zoho_complete_config_requires_stored_url(client):
    # No stored config row for this user in the test DB: the per-user
    # URL names the authorization server, so a missing value must fail
    # loudly with the field named (no network).
    t = _template("zoho")
    with pytest.raises(mcp_oauth.OAuthError) as exc:
        mcp_oauth.complete_config_for_user(t, 999999)
    assert "ZOHO_MCP_URL" in str(exc.value)


def test_zoho_discovery_and_dcr_resolve_config(client, monkeypatch):
    _zoho_guard(monkeypatch)
    monkeypatch.setattr(
        mcp_oauth, "_user_creds",
        lambda user_id, tid, instance_key=None: {"ZOHO_MCP_URL": ZOHO_USER_URL})
    _ZohoFakeClient.posts = []
    monkeypatch.setattr(mcp_oauth.httpx, "Client", _ZohoFakeClient)
    stored = []
    monkeypatch.setattr(mcp_oauth, "store_tokens",
                        lambda uid, tpl, creds, ik=None: stored.append(dict(creds)))
    t = _template("zoho")
    cfg = mcp_oauth.complete_config_for_user(t, 999999)
    assert cfg["authorize_endpoint"] == "https://auth.example/oauth"
    assert cfg["token_endpoint"] == "https://auth.example/token"
    assert cfg["client_id"] == "test-zoho-dcr-client"
    assert cfg["resource"] == ZOHO_USER_URL
    # One registration POST, to the discovered endpoint; the state keys
    # are stored in the user's credentials blob (merged by store_tokens).
    assert _ZohoFakeClient.posts == ["https://auth.example/register"]
    assert stored == [{"zoho_dcr_client_id": "test-zoho-dcr-client",
                       "zoho_dcr_issuer": ZOHO_ISSUER}]


def test_zoho_dcr_reuse_on_matching_issuer(client, monkeypatch):
    # Stored per-user client + matching issuer = reuse, zero
    # registration calls (the DCR state lives in the credentials blob).
    _zoho_guard(monkeypatch)
    monkeypatch.setattr(
        mcp_oauth, "_user_creds",
        lambda user_id, tid, instance_key=None: {
            "ZOHO_MCP_URL": ZOHO_USER_URL,
            "zoho_dcr_client_id": "stored-zoho-client",
            "zoho_dcr_issuer": ZOHO_ISSUER,
        })
    _ZohoFakeClient.posts = []
    monkeypatch.setattr(mcp_oauth.httpx, "Client", _ZohoFakeClient)
    t = _template("zoho")
    cfg = mcp_oauth.complete_config_for_user(t, 999999)
    assert cfg["client_id"] == "stored-zoho-client"
    assert _ZohoFakeClient.posts == []


def test_zoho_authorize_url_resolves_user_host(client, monkeypatch):
    _zoho_guard(monkeypatch)
    monkeypatch.setattr(
        mcp_oauth, "_user_creds",
        lambda user_id, tid, instance_key=None: {
            "ZOHO_MCP_URL": ZOHO_USER_URL,
            "zoho_dcr_client_id": "stored-zoho-client",
            "zoho_dcr_issuer": ZOHO_ISSUER,
        })
    _ZohoFakeClient.posts = []
    monkeypatch.setattr(mcp_oauth.httpx, "Client", _ZohoFakeClient)
    t = _template("zoho")
    url = mcp_oauth.build_authorize_url(t, 999999, mcp_oauth.oauth_base_url())
    parsed = urlparse(url)
    # The discovered per-user endpoints, not any static seed value.
    assert parsed.scheme == "https"
    assert parsed.netloc == "auth.example"
    assert parsed.path == "/oauth"
    q = parse_qs(parsed.query)
    assert q["client_id"] == ["stored-zoho-client"]
    # canonical base (oauth_base_url), not the test request base
    assert q["redirect_uri"] == [CANONICAL_REDIRECT]
    # No scopes requested: Zoho's consent screen presents the server's
    # configured permissions.
    assert "scope" not in q
    # The resource indicator is the user's full URL (RFC 8707).
    assert q["resource"] == [ZOHO_USER_URL]
    assert q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"]
    assert q["state"]


def test_atlassian_shape(client):
    t = _template("atlassian")
    assert t.runtime == "mcp-server"
    assert t.image_tag is None, "url templates have no sidecar image"
    assert t.config_schema == {"category": "Project Management / Collaboration"}
    rc = t.runtime_config
    assert rc["url"] == "https://mcp.atlassian.com"
    assert rc["endpoint"] == "/v2/mcp?tools=all"
    assert rc["env_mapping"] == {"access_token": "ATLASSIAN_ACCESS_TOKEN"}
    assert rc["headers"] == {"Authorization": "Bearer {{ATLASSIAN_ACCESS_TOKEN}}"}
    assert "image" not in rc and "command" not in rc
    oauth = rc["oauth"]
    assert oauth["authorize_endpoint"] == "https://auth.atlassian.com/authorize"
    assert oauth["token_endpoint"] == "https://auth.atlassian.com/oauth/token"
    assert oauth["client_id"] == ATLASSIAN_CIMD_URL
    assert "client_id_field" not in oauth
    assert "client_secret" not in oauth
    assert not oauth["dcr"]
    assert oauth["scopes"] == ATLASSIAN_SCOPES
    assert oauth["resource"] == "https://mcp.atlassian.com/v2/mcp"
    assert oauth["auth_label"] == "Atlassian"


def test_atlassian_cimd_document(client):
    r = client.get("/api/mcp/oauth/cimd/atlassian")
    assert r.status_code == 200
    doc = r.json()
    assert doc["client_id"] == ATLASSIAN_CIMD_URL  # the document URL IS the client_id
    assert doc["client_name"] == "Eepy Host"
    assert doc["redirect_uris"] == [CANONICAL_REDIRECT]
    assert doc["grant_types"] == ["authorization_code", "refresh_token"]
    assert doc["response_types"] == ["code"]
    assert doc["token_endpoint_auth_method"] == "none"
    assert doc["code_challenge_methods"] == ["S256"]
    assert doc["scope"] == ATLASSIAN_SCOPES


def test_cimd_rejects_non_cimd_templates(client):
    # x is client_id_field (no document) and zoho is per-user discovery
    # (its client comes from a per-user DCR, not a served document):
    # neither serves a client metadata document.
    assert client.get("/api/mcp/oauth/cimd/x").status_code == 404
    assert client.get("/api/mcp/oauth/cimd/zoho").status_code == 404
