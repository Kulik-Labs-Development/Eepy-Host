"""Outlook (Template #26) - the per-user device-code image sidecar seeds.

Three cards share one image (outlook_personal + outlook_business +
outlook_business_employee): the cleanroom rebuild of the 12-03 outlook-mcp
(pinned submodule integrations/outlook-mcp @ e42d049) is a Python/mcp 2.x
native streamable-HTTP MCP server (stateless, :8080/mcp). Auth is device
code INSIDE the sidecar (MSAL): no gateway oauth section, no Bearer header,
no generated secrets. All three cards are PER-USER: the Azure client id is
a user config field (AZURE_CLIENT_ID) that rides env_mapping into the
mode-specific client-id env var. The employee card (Max + Alex 12-08: every
connection self-serve per user in the eepy UI, no universal/env/superuser
setting) shares the business card's mechanism exactly - the app is
registered by the user's organization's IT admin and the user pastes the
client ID they are given; only the help text differs. No network calls in
these tests: the seed shape is read from the test DB.
"""
from models.mcp_models import MCPTemplate

PERSONAL_ID = "outlook_personal"
BUSINESS_ID = "outlook_business"
EMPLOYEE_ID = "outlook_business_employee"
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
    e = _template(EMPLOYEE_ID)
    for t in (p, b, e):
        # All three cards are per-user self-serve: no gate (a per-user
        # connection needs no tenancy secret).
        assert t.approved_by_admin
        assert t.enabled_global
        assert t.repo_url == REPO_URL
    assert p.name == "Outlook (Personal)"
    assert b.name == "Outlook (Work or School)"
    assert e.name == "Outlook (Work or School, Employee)"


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

    # Employee card: the business card's mechanism (per-user client id via
    # env_mapping, no static client id env) with employee-facing text.
    e = _template(EMPLOYEE_ID)
    assert e.runtime == "mcp-server"
    assert e.image_tag == IMAGE.rsplit(":latest", 1)[0]
    rc = e.runtime_config
    assert rc["image"] == IMAGE
    assert rc["command"] == ["python", "-m", "microsoft_outlook_mcp.main"]
    assert rc["cwd"] == "integrations/outlook-mcp"
    assert rc["endpoint"] == "/mcp"
    assert rc["port"] == "8080"
    assert rc["env"] == {
        "OUTLOOK_MCP_MODE": "business",
        "OUTLOOK_MCP_CACHE_DIR": CACHE_DIR,
    }
    assert rc["env_mapping"] == {CLIENT_FIELD: "OUTLOOK_MCP_BUSINESS_CLIENT_ID"}
    assert "env_mapping" in rc
    assert "oauth" not in rc
    assert "headers" not in rc
    assert "generated_secrets" not in rc
    assert rc["cache_dir"] == CACHE_DIR
    assert rc["long_running_tools"] == ["authenticate"]
    assert rc["test_tool"] == {"name": "check-auth-status", "arguments": {}}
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

    # Employee card: the same single required field as the business card -
    # the client ID of the app the user's organization registered (the help
    # text is aimed at the org-app audience, not the self-registration flow).
    schema = _template(EMPLOYEE_ID).config_schema
    assert schema["category"] == "Email"
    assert schema["type"] == "object"
    assert list(schema["properties"]) == [CLIENT_FIELD]
    field = schema["properties"][CLIENT_FIELD]
    assert field["type"] == "string"
    assert field["required"] is True
    assert "IT admin" in field["help"]
    assert "devicelogin" in field["help"]
    assert schema["required"] == [CLIENT_FIELD]


def test_outlook_no_platform_credentials(client):
    # No card carries a platform-side (Eepy-owned) Azure app credential: no
    # client id/secret anywhere in a seed, and no mode client-id env. The
    # per-user AZURE_CLIENT_ID field is the user's own config, not a
    # platform credential (Max 12-08: no universal setting, per user).
    for tid in (PERSONAL_ID, BUSINESS_ID, EMPLOYEE_ID):
        rc = _template(tid).runtime_config
        assert "client_id" not in (rc.get("oauth") or {})
        assert "client_secret" not in (rc.get("oauth") or {})
        assert "url" not in rc
        assert "generated_secrets" not in rc
        assert CLIENT_FIELD not in rc["env"]
        assert "OUTLOOK_MCP_PERSONAL_CLIENT_ID" not in rc["env"]
        assert "OUTLOOK_MCP_BUSINESS_CLIENT_ID" not in rc["env"]


def test_employee_card_same_mechanism_as_business(client):
    # Shape-3 pin (Max 12-08 18:58): the employee card is the business
    # card's mechanism with different text - same runtime shape, same
    # per-user env mapping, same image, no gate.
    b = _template(BUSINESS_ID)
    e = _template(EMPLOYEE_ID)
    assert e.approved_by_admin is True
    assert e.enabled_global
    assert e.runtime_config["env"] == b.runtime_config["env"]
    assert e.runtime_config["env_mapping"] == b.runtime_config["env_mapping"]
    assert e.runtime_config["cache_dir"] == b.runtime_config["cache_dir"]
    assert e.runtime_config["tool_names"] == b.runtime_config["tool_names"]
    # The text differs: the employee field help is aimed at the org's app.
    ef = e.config_schema["properties"][CLIENT_FIELD]
    bf = b.config_schema["properties"][CLIENT_FIELD]
    assert ef["help"] != bf["help"]
    assert "IT admin" in ef["help"]


def test_outlook_one_image_three_cards(client):
    p = _template(PERSONAL_ID)
    b = _template(BUSINESS_ID)
    e = _template(EMPLOYEE_ID)
    assert p.runtime_config["image"] == b.runtime_config["image"] == e.runtime_config["image"] == IMAGE
