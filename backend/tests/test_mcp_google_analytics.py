"""Google Analytics (Template #24) - the per-user OAuth image sidecar seed.

The upstream (googleanalytics/google-analytics-mcp, pinned submodule
integrations/google-analytics-mcp @ 5131882) is a Python/FastMCP-class
native streamable-HTTP MCP server in stateless mode (no stdio->HTTP adapter,
like Immich). It is READ-ONLY (no --allow-write): write tools stay off.

Per-user Google OAuth via the client_id_field pattern (the Outlook per-user
shape): each end user registers a FREE public-PKCE web client in their OWN
Google Cloud project and pastes the client ID - nothing platform-side is
baked in (approved=True with no admin gate). The exchanged access token rides
the Bearer Authorization header per request (the Cloudflare/Mercury shape);
the access token reaches the sidecar env only so the Bearer header template can resolve it per request. No network calls in these
tests: the seed shape is read from the test DB.
"""
from models.mcp_models import MCPTemplate

TEMPLATE_ID = "google-analytics"
CLIENT_FIELD = "GOOGLE_CLIENT_ID"
SCOPES = "https://www.googleapis.com/auth/analytics.readonly"
IMAGE = "ghcr.io/kulik-labs-development/eepy-host-google-analytics:latest"
REPO_URL = "https://github.com/googleanalytics/google-analytics-mcp"
EXPECTED_TOOLS = [
    "get_account_summaries", "list_google_ads_links", "get_property_details",
    "list_property_annotations", "list_key_events",
    "get_custom_dimensions_and_metrics", "run_report", "run_realtime_report",
    "run_funnel_report", "run_conversions_report",
]


def _template():
    from database import SessionLocal

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == TEMPLATE_ID).first()
        assert t is not None, f"{TEMPLATE_ID} template was not seeded"
        return t
    finally:
        db.close()


def test_google_analytics_seeded(client):
    t = _template()
    assert t.approved_by_admin
    assert t.enabled_global
    assert t.name == "Google Analytics"
    assert t.repo_url == REPO_URL


def test_google_analytics_shape(client):
    t = _template()
    assert t.runtime == "mcp-server"
    assert t.image_tag == IMAGE.rsplit(":latest", 1)[0]
    rc = t.runtime_config
    assert rc["image"] == IMAGE
    assert rc["command"] == ["python", "-m", "analytics_mcp.server"]
    assert rc["cwd"] == "integrations/google-analytics-mcp"
    assert rc["endpoint"] == "/mcp"
    assert rc["port"] == "8080"
    # Static env pins the stateless-HTTP listen contract; no write flag.
    assert rc["env"] == {"ANALYTICS_MCP_STATELESS_HTTP": "true", "PORT": "8080"}
    assert "ANALYTICS_MCP_ALLOW_WRITE" not in rc["env"]
    # No generated secrets: the per-user token rides a Bearer header instead.
    assert "generated_secrets" not in rc
    # Credentials: only the access token maps into env (that env var is what
    # the per-request Bearer header template resolves; the upstream reads
    # the header, not the env var).
    assert rc["env_mapping"] == {"access_token": "ANALYTICS_ACCESS_TOKEN"}
    assert rc["headers"] == {"Authorization": "Bearer {{ANALYTICS_ACCESS_TOKEN}}"}
    # Per-user OAuth (the client_id_field pattern): public PKCE, no secret.
    oauth = rc["oauth"]
    assert oauth["authorize_endpoint"] == "https://accounts.google.com/o/oauth2/v2/auth"
    assert oauth["token_endpoint"] == "https://oauth2.googleapis.com/token"
    assert oauth["client_id_field"] == CLIENT_FIELD
    assert "client_id" not in oauth
    assert "client_secret" not in oauth
    assert oauth["dcr"] is False
    assert oauth["scopes"] == SCOPES
    assert oauth["auth_label"] == "Google Analytics"
    # Read-only probe: get_account_summaries (tools/list does not 401 with
    # no token, so a bad token fails the tool result, which the test route
    # catches). No test_error_markers: the probe verified isError + the
    # "401" text heuristic catch both the missing-token and bad-token cases.
    assert rc["test_tool"] == {"name": "get_account_summaries", "arguments": {}}
    # Full read-only tool set (10 tools, from the tools/list probe).
    assert rc["tool_names"] == EXPECTED_TOOLS


def test_google_analytics_config_schema(client):
    t = _template()
    schema = t.config_schema
    assert schema["category"] == "Analytics"
    assert schema["type"] == "object"
    field = schema["properties"][CLIENT_FIELD]
    assert field["type"] == "string"
    assert field["required"] is True
    assert "api.eepy.host/api/mcp/oauth/callback" in field["help"]
    assert "Google Analytics Admin API" in field["help"]
    assert "Google Analytics Data API" in field["help"]
    assert schema["required"] == [CLIENT_FIELD]


def test_google_analytics_no_platform_credentials(client):
    # The whole point of the card: no platform-side Google credentials and
    # no admin-side app registration baked into runtime_config.
    t = _template()
    rc = t.runtime_config
    assert "client_id" not in (rc.get("oauth") or {})
    assert "client_secret" not in (rc.get("oauth") or {})
    assert "url" not in rc
    assert "generated_secrets" not in rc
    # No auth code or client id of any kind in the static env.
    assert "GOOGLE_CLIENT_ID" not in rc["env"]
    assert "GOOGLE_OAUTH_CLIENT_ID" not in rc["env"]


def test_google_analytics_authorize_url_pkce_and_readonly_scope(client, monkeypatch):
    """The per-user flow builds the authorize URL with the user's own client
    ID and the readonly scope (PKCE S256 + state JWT)."""
    from urllib.parse import parse_qs, urlparse

    from fastapi import HTTPException

    from api import mcp_oauth

    # A lenient SSRF guard (the authorize endpoint is a browser redirect and
    # never dialed by the backend).
    def guard(url):
        if not str(url).lower().startswith("https://"):
            raise HTTPException(status_code=400, detail="Upstream host must use https.")

    monkeypatch.setattr(mcp_oauth, "assert_public_upstream", guard)
    mcp_oauth._guarded_endpoints.clear()
    monkeypatch.setattr(
        mcp_oauth, "_user_creds",
        lambda user_id, tid, instance_key=None: {CLIENT_FIELD: "test-google-client-id"}
    )

    t = _template()
    url = mcp_oauth.build_authorize_url(t, 999999, mcp_oauth.oauth_base_url())
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "accounts.google.com"
    assert parsed.path == "/o/oauth2/v2/auth"
    q = parse_qs(parsed.query)
    assert q["client_id"] == ["test-google-client-id"]
    assert q["scope"] == [SCOPES]
    assert q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"]
    assert q["state"]
    assert q["redirect_uri"] == ["https://api.eepy.host/api/mcp/oauth/callback"]
