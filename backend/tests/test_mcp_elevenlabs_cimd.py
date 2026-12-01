"""ElevenLabs (Template #17) — the CIMD hosted-OAuth class.

ElevenLabs' own hosted remote MCP (api.elevenlabs.io, streamable HTTP at
/v1/mcp). The authorization server (api.us.elevenlabs.io) declares
client_id_metadata_document_supported and offers NO RFC 7591 registration
endpoint, so the gateway SERVES a public client ID metadata document at
GET /api/mcp/oauth/cimd/elevenlabs and the document's URL is the static
client_id (complete_config_for_user passes it through as-is — no DCR, no
client_id_field). No network calls in these tests: the CIMD document is
served by THIS gateway and the authorize URL is built locally (the SSRF
guard is monkeypatched; the authorize endpoint is never dialed by the
backend — it is a browser redirect).
"""
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException

from api import mcp_oauth

TEMPLATE_ID = "elevenlabs"
CANONICAL_BASE = "https://api.eepy.host"
CIMD_URL = f"{CANONICAL_BASE}/api/mcp/oauth/cimd/{TEMPLATE_ID}"
CANONICAL_REDIRECT = f"{CANONICAL_BASE}/api/mcp/oauth/callback"
SCOPES = (
    "convai_read convai_write text_to_speech voice_generation "
    "image_video_generation flows speech_history_read user_read"
)


def _elevenlabs_template():
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == TEMPLATE_ID).first()
        assert t is not None, "elevenlabs template was not seeded"
        return t
    finally:
        db.close()


def _lenient_guard(monkeypatch):
    def guard(url):
        if not str(url).lower().startswith("https://"):
            raise HTTPException(status_code=400, detail="Upstream host must use https.")
        host = urlparse(url).hostname or ""
        if host not in ("elevenlabs.io", "api.us.elevenlabs.io"):
            raise HTTPException(status_code=400, detail="test guard: host not allowed")

    monkeypatch.setattr(mcp_oauth, "assert_public_upstream", guard)
    mcp_oauth._guarded_endpoints.clear()


def test_cimd_document_endpoint(client):
    r = client.get(f"/api/mcp/oauth/cimd/{TEMPLATE_ID}")
    assert r.status_code == 200
    doc = r.json()
    assert doc["client_id"] == CIMD_URL  # the document URL IS the client_id
    assert doc["client_name"] == "Eepy Host"
    assert doc["redirect_uris"] == [CANONICAL_REDIRECT]
    assert doc["grant_types"] == ["authorization_code", "refresh_token"]
    assert doc["response_types"] == ["code"]
    assert doc["token_endpoint_auth_method"] == "none"
    assert doc["code_challenge_methods"] == ["S256"]
    assert doc["scope"] == SCOPES


def test_cimd_document_rejects_non_cimd_templates(client):
    # Mercury is DCR (its client_id is not a document URL) -> no document.
    assert client.get("/api/mcp/oauth/cimd/mercury").status_code == 404
    assert client.get("/api/mcp/oauth/cimd/no-such-template").status_code == 404


def test_seeded_template_shape(client):
    t = _elevenlabs_template()
    assert t.approved_by_admin
    assert t.enabled_global
    assert t.runtime == "mcp-server"
    rc = t.runtime_config
    assert rc["url"] == "https://api.elevenlabs.io"
    assert rc["endpoint"] == "/v1/mcp"
    assert rc["env_mapping"] == {"access_token": "ELEVENLABS_ACCESS_TOKEN"}
    assert rc["headers"] == {"Authorization": "Bearer {{ELEVENLABS_ACCESS_TOKEN}}"}
    oauth = rc["oauth"]
    assert oauth["authorize_endpoint"] == "https://elevenlabs.io/app/oauth/authorize"
    assert oauth["token_endpoint"] == "https://api.us.elevenlabs.io/v1/oauth/token"
    assert oauth["client_id"] == CIMD_URL
    assert not oauth.get("dcr")
    assert not oauth.get("client_id_field")
    assert oauth["scopes"] == SCOPES
    assert oauth["resource"] == "https://api.elevenlabs.io/v1/mcp"
    assert oauth["auth_label"] == "ElevenLabs"


def test_complete_config_passes_cimd_client_id(client):
    t = _elevenlabs_template()
    # user_id is irrelevant: no dcr, no client_id_field -> config as seeded.
    cfg = mcp_oauth.complete_config_for_user(t, 999999)
    assert cfg["client_id"] == CIMD_URL


def test_authorize_url_carries_cimd_client_id_resource_and_pkce(client, monkeypatch):
    _lenient_guard(monkeypatch)
    t = _elevenlabs_template()
    url = mcp_oauth.build_authorize_url(t, 999999, mcp_oauth.oauth_base_url())
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "elevenlabs.io"
    assert parsed.path == "/app/oauth/authorize"
    q = parse_qs(parsed.query)
    assert q["client_id"] == [CIMD_URL]
    # canonical base (oauth_base_url), not the test request base
    assert q["redirect_uri"] == [CANONICAL_REDIRECT]
    assert q["scope"] == [SCOPES]
    assert q["resource"] == ["https://api.elevenlabs.io/v1/mcp"]
    assert q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"]
    assert q["state"]
