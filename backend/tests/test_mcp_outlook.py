"""Outlook (Templates #18/#19) - the hosted per-user OAuth sidecar class.

ONE image (eepy-host-outlook, built from the integrations/outlook-mcp
submodule) serves BOTH template configs. The client_id is PER USER
(client_id_field AZURE_CLIENT_ID, the X/Spotify shape): each end user
registers a free public-PKCE app in their own Microsoft account (this is
a public open source repo, so nothing platform-side is baked in) and
pastes the Application (client) ID into the card. The gateway flow
resolves it from the user's stored config; the identity env_mapping
passes it to the sidecar as MS_CLIENT_ID (the upstream's own refresh
path). No network calls in these tests: the seed shape is read from the
test DB and the authorize URL is built locally (the SSRF guard is
monkeypatched; the authorize endpoint is never dialed by the backend -
it is a browser redirect).
"""
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException

from api import mcp_oauth

TEMPLATE_IDS = ("outlook_personal", "outlook_business")
CANONICAL_BASE = "https://api.eepy.host"
CANONICAL_REDIRECT = f"{CANONICAL_BASE}/api/mcp/oauth/callback"
SCOPES = (
    "offline_access User.Read Mail.Read Mail.ReadWrite Mail.Send "
    "Calendars.Read Calendars.ReadWrite Files.Read Files.ReadWrite"
)
IMAGE = "ghcr.io/kulik-labs-development/eepy-host-outlook:latest"
REPO_URL = "https://github.com/ryaker/outlook-mcp"
AZURE_FIELD = "AZURE_CLIENT_ID"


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


def test_templates_seeded_and_m365_removed(client):
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    db = SessionLocal()
    try:
        for tid in TEMPLATE_IDS:
            t = db.query(MCPTemplate).filter(MCPTemplate.id == tid).first()
            assert t is not None, f"{tid} template was not seeded"
        # The old Microsoft 365 (work/school) template was removed: a fresh
        # test DB must not seed it (the live-DB row cleanup is a deploy
        # step, not a code change).
        assert (
            db.query(MCPTemplate).filter(MCPTemplate.id == "microsoft-365").first()
            is None
        )
    finally:
        db.close()


def _lenient_guard(monkeypatch):
    def guard(url):
        if not str(url).lower().startswith("https://"):
            raise HTTPException(status_code=400, detail="Upstream host must use https.")
        host = urlparse(url).hostname or ""
        if host != "login.microsoftonline.com":
            raise HTTPException(status_code=400, detail="test guard: host not allowed")

    monkeypatch.setattr(mcp_oauth, "assert_public_upstream", guard)
    mcp_oauth._guarded_endpoints.clear()


def test_complete_config_requires_stored_client_id(client):
    # No stored config row for this user in the test DB: the per-user
    # client_id field is the whole point of the card, so a missing value
    # must fail loudly with the field named.
    t = _template("outlook_personal")
    with pytest.raises(mcp_oauth.OAuthError) as exc:
        mcp_oauth.complete_config_for_user(t, 999999)
    assert AZURE_FIELD in str(exc.value)


def test_authorize_url_common_endpoints_pkce_and_canonical_redirect(client, monkeypatch):
    _lenient_guard(monkeypatch)
    monkeypatch.setattr(
        mcp_oauth, "_user_creds",
        lambda user_id, tid: {AZURE_FIELD: "test-azure-client-id"})
    t = _template("outlook_personal")
    url = mcp_oauth.build_authorize_url(t, 999999, mcp_oauth.oauth_base_url())
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "login.microsoftonline.com"
    assert parsed.path == "/common/oauth2/v2.0/authorize"
    q = parse_qs(parsed.query)
    # the per-user field resolved into the query client_id
    assert q["client_id"] == ["test-azure-client-id"]
    # canonical base (oauth_base_url), not the test request base
    assert q["redirect_uri"] == [CANONICAL_REDIRECT]
    assert q["scope"] == [SCOPES]
    assert q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"]
    assert q["state"]


@pytest.mark.parametrize("tid", TEMPLATE_IDS)
def test_seeded_template_shape(client, tid):
    t = _template(tid)
    assert t.runtime == "mcp-server"
    assert t.enabled_global
    # Per-user card: always approved (nothing platform-side to gate on).
    assert t.approved_by_admin is True
    # config_schema: the one per-user field, required, with the portal
    # steps + our callback in the help text.
    schema = t.config_schema
    assert schema["category"] == "Email / Productivity"
    assert schema["type"] == "object"
    field = schema["properties"][AZURE_FIELD]
    assert field["type"] == "string"
    assert field["required"] is True
    assert "Application (client) ID" in field["help"]
    assert "api.eepy.host/api/mcp/oauth/callback" in field["help"]
    # The full setup shape: the 9 delegated scopes + admin consent.
    assert "Mail.ReadWrite" in field["help"]
    assert "admin consent" in field["help"]
    assert schema["required"] == [AZURE_FIELD]
    # image_tag without the :latest suffix (the runtime_config image has it).
    assert t.image_tag == "ghcr.io/kulik-labs-development/eepy-host-outlook"
    assert t.repo_url == REPO_URL
    rc = t.runtime_config
    assert rc["image"] == IMAGE
    assert rc["command"] == ["node", "index.js"]
    assert rc["cwd"] == "integrations/outlook-mcp"
    assert rc["endpoint"] == "/mcp"
    assert rc["port"] == "3000"
    assert rc["subprocess_env"] == {}
    # Identity mapping: the per-user client ID reaches the sidecar env.
    assert rc["env_mapping"] == {
        AZURE_FIELD: "MS_CLIENT_ID",
        "access_token": "OUTLOOK_ACCESS_TOKEN",
        "refresh_token": "OUTLOOK_REFRESH_TOKEN",
        "expires_at": "OUTLOOK_EXPIRES_AT",
    }
    # Static sidecar env: the shared scopes only (no per-user values).
    assert rc["env"] == {"MS_SCOPES": SCOPES}
    oauth = rc["oauth"]
    assert oauth["authorize_endpoint"] == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    )
    assert oauth["token_endpoint"] == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    )
    assert oauth["client_id_field"] == AZURE_FIELD
    assert "client_id" not in oauth
    assert oauth["dcr"] is False
    assert "client_secret" not in oauth
    assert oauth["scopes"] == SCOPES
    assert oauth["auth_label"] in ("Outlook Personal", "Outlook Business/School")
