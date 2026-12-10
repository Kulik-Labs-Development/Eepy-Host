"""Outlook (Template #26) - the per-user device-code image sidecar seeds.

Two cards share one image (outlook_personal + outlook_business): the
cleanroom rebuild of the 12-03 outlook-mcp (pinned submodule
integrations/outlook-mcp @ e42d049) is a Python/mcp 2.x native
streamable-HTTP MCP server (stateless, :8080/mcp). Auth is device code
INSIDE the sidecar (MSAL): no gateway oauth section, no Bearer header, no
generated secrets. Both cards are PER-USER: the Azure client id is a user
config field (AZURE_CLIENT_ID) that rides env_mapping into the
mode-specific client-id env var. No network calls in these tests: the seed
shape is read from the test DB.
"""
from models.mcp_models import MCPTemplate

PERSONAL_ID = "outlook_personal"
BUSINESS_ID = "outlook_business"
CLIENT_FIELD = "AZURE_CLIENT_ID"
IMAGE = "ghcr.io/kulik-labs-development/eepy-host-outlook:latest"
REPO_URL = "https://github.com/Glitch3dPenguin/microsoft-outlook-mcp"
CACHE_DIR = "/home/appuser/.cache/microsoft-outlook-mcp"
EXPECTED_TOOLS = [
    "about", "authenticate", "check-auth-status",
    "connect-sharepoint-start", "connect-sharepoint-complete",
    "list-folders", "create-folder", "list-emails", "search-emails",
    "read-email", "send-email", "draft-email", "mark-as-read",
    "delete-email", "move-emails", "list-rules", "create-rule",
    "edit-rule-sequence", "list-attachments", "read-attachment",
    "download-attachment",
    "list-events", "create-event", "update-event", "delete-event",
    "cancel-event", "decline-event", "check-availability",
    "onedrive-list", "onedrive-search", "onedrive-download",
    "onedrive-upload", "onedrive-upload-large", "onedrive-share",
    "onedrive-create-folder", "onedrive-delete",
]


def _template(tid):
    from database import SessionLocal

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == tid).first()
        assert t is not None, f"{tid} template was not seeded"
        return t
    finally:
        db.close()


def test_outlook_cards_seeded(client):
    p = _template(PERSONAL_ID)
    b = _template(BUSINESS_ID)
    for t in (p, b):
        # Both cards are per-user self-serve: no gate (a per-user
        # connection needs no tenancy secret).
        assert t.approved_by_admin
        assert t.enabled_global
        assert t.repo_url == REPO_URL
    assert p.name == "Outlook (Personal)"
    assert b.name == "Outlook (Work or School)"


def test_outlook_shapes(client):
    p = _template(PERSONAL_ID)
    b = _template(BUSINESS_ID)
    for t, mode, client_env in (
        (p, "personal", "OUTLOOK_MCP_PERSONAL_CLIENT_ID"),
        (b, "business", "OUTLOOK_MCP_BUSINESS_CLIENT_ID"),
    ):
        assert t.runtime == "mcp-server"
        assert t.image_tag == IMAGE.rsplit(":latest", 1)[0]
        rc = t.runtime_config
        assert rc["image"] == IMAGE
        assert rc["command"] == ["python", "-m", "microsoft_outlook_mcp.main"]
        assert rc["cwd"] == "integrations/outlook-mcp"
        assert rc["endpoint"] == "/mcp"
        assert rc["port"] == "8080"
        # Static env: the card mode + the persistent MSAL token-cache dir.
        assert rc["env"] == {"OUTLOOK_MCP_MODE": mode, "OUTLOOK_MCP_CACHE_DIR": CACHE_DIR}
        # The per-user client id rides env into the mode-specific var.
        assert rc["env_mapping"] == {CLIENT_FIELD: client_env}
        # No gateway OAuth leg and no Bearer gate: device code is in-sidecar.
        assert "oauth" not in rc
        assert "headers" not in rc
        assert "generated_secrets" not in rc
        # check-auth-status fails loudly on a missing/incomplete login.
        assert rc["test_tool"] == {"name": "check-auth-status", "arguments": {}}
        # The full 34-tool surface.
        assert rc["tool_names"] == EXPECTED_TOOLS


def test_outlook_config_schema(client):
    for tid in (PERSONAL_ID, BUSINESS_ID):
        schema = _template(tid).config_schema
        assert schema["category"] == "Email"
        assert schema["type"] == "object"
        field = schema["properties"][CLIENT_FIELD]
        assert field["type"] == "string"
        assert field["required"] is True
        assert "portal.azure.com" in field["help"]
        assert "devicelogin" in field["help"]
        assert "Mail.ReadWrite" in field["help"]
        assert schema["required"] == [CLIENT_FIELD]


def test_outlook_no_platform_credentials(client):
    # No card carries a platform-side (Eepy-owned) Azure app credential: no
    # client id/secret anywhere in a seed, and no mode client-id env. The
    # per-user AZURE_CLIENT_ID field is the user's own config, not a
    # platform credential (Max 12-08: no universal setting, per user).
    for tid in (PERSONAL_ID, BUSINESS_ID):
        rc = _template(tid).runtime_config
        assert "client_id" not in (rc.get("oauth") or {})
        assert "client_secret" not in (rc.get("oauth") or {})
        assert "url" not in rc
        assert "generated_secrets" not in rc
        assert CLIENT_FIELD not in rc["env"]
        assert "OUTLOOK_MCP_PERSONAL_CLIENT_ID" not in rc["env"]
        assert "OUTLOOK_MCP_BUSINESS_CLIENT_ID" not in rc["env"]


def test_outlook_one_image_two_cards(client):
    p = _template(PERSONAL_ID)
    b = _template(BUSINESS_ID)
    assert p.runtime_config["image"] == b.runtime_config["image"] == IMAGE
