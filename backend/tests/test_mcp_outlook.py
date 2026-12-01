"""Outlook (Templates #18/#19) - the hosted per-user OAuth sidecar class.

ONE image (eepy-host-outlook, built from the integrations/outlook-mcp
submodule) serves BOTH template configs; ONE Azure app registration
(public PKCE client, /common endpoints) serves both sign-ins. The
provider-issued client ID arrives via the OUTLOOK_MCP_CLIENT_ID stack
env: until it deploys the rows seed UNAPPROVED (hidden from the library)
with an empty static client_id, and the flag rolls back on the next boot
if it is removed (the Uber mechanism). No network calls in these tests:
the seed shape is read from the test DB and the authorize URL is built
locally (the SSRF guard is monkeypatched; the authorize endpoint is
never dialed by the backend - it is a browser redirect).
"""
import os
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


def _expected_client_id():
    return os.getenv("OUTLOOK_MCP_CLIENT_ID", "").strip()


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


def test_authorize_url_common_endpoints_pkce_and_canonical_redirect(client, monkeypatch):
    _lenient_guard(monkeypatch)
    t = _template("outlook_personal")
    # In-memory mutation only (no DB write): the seed carries an empty
    # static client_id until OUTLOOK_MCP_CLIENT_ID deploys.
    t.runtime_config["oauth"]["client_id"] = "test-client-id"
    url = mcp_oauth.build_authorize_url(t, 999999, mcp_oauth.oauth_base_url())
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "login.microsoftonline.com"
    assert parsed.path == "/common/oauth2/v2.0/authorize"
    q = parse_qs(parsed.query)
    assert q["client_id"] == ["test-client-id"]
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
    expected_client_id = _expected_client_id()
    assert t.runtime == "mcp-server"
    assert t.enabled_global
    assert t.approved_by_admin == bool(expected_client_id)
    assert t.config_schema == {}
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
    assert rc["env_mapping"] == {
        "access_token": "OUTLOOK_ACCESS_TOKEN",
        "refresh_token": "OUTLOOK_REFRESH_TOKEN",
        "expires_at": "OUTLOOK_EXPIRES_AT",
    }
    # Static sidecar env: the upstream's own public-client refresh path.
    assert rc["env"]["MS_CLIENT_ID"] == expected_client_id
    assert rc["env"]["MS_SCOPES"] == SCOPES
    oauth = rc["oauth"]
    assert oauth["authorize_endpoint"] == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    )
    assert oauth["token_endpoint"] == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    )
    assert oauth["client_id"] == expected_client_id
    assert "client_id_field" not in oauth
    assert "dcr" not in oauth
    assert "client_secret" not in oauth
    assert oauth["scopes"] == SCOPES
    assert oauth["auth_label"] in ("Outlook Personal", "Outlook Business/School")
