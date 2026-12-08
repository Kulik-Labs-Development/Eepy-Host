"""Outlook (Template #26) - the per-user device-code image sidecar seeds.

Three cards share one image (outlook_personal + outlook_business +
outlook_business_employee): the cleanroom rebuild of the 12-03 outlook-mcp
(pinned submodule integrations/outlook-mcp @ e42d049) is a Python/mcp 2.x
native streamable-HTTP MCP server (stateless, :8080/mcp). Auth is device
code INSIDE the sidecar (MSAL): no gateway oauth section, no Bearer header,
no generated secrets. The personal/business cards carry the per-user Azure
client id via env_mapping into the mode-specific client-id env var; the
employee card is fieldless and rides the instance-level platform app
(OUTLOOK_MCP_PLATFORM_CLIENT_ID env, seeded into
OUTLOOK_MCP_BUSINESS_CLIENT_ID at seed time) - hidden until that env is
set (the Uber env-gate pattern: no platform id in the test env -> seeded
but not approved). No network calls in these tests: the seed shape is read
from the test DB.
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
    for t in (p, b):
        assert t.approved_by_admin
        assert t.enabled_global
        assert t.repo_url == REPO_URL
    assert p.name == "Outlook (Personal)"
    assert b.name == "Outlook (Work or School)"
    # No OUTLOOK_MCP_PLATFORM_CLIENT_ID in the test env -> the employee
    # card is seeded but hidden (the Uber env-gate pattern).
    assert e.approved_by_admin is False
    assert e.enabled_global
    assert e.repo_url == REPO_URL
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

    # Employee card: same image and surface, but the client id is the
    # instance-level platform app (static env, empty in the test env) and
    # there is no per-user field to map.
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
        "OUTLOOK_MCP_BUSINESS_CLIENT_ID": "",  # platform env unset in tests
        "OUTLOOK_MCP_CACHE_DIR": CACHE_DIR,
    }
    assert "env_mapping" not in rc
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

    # Employee card: zero config fields - the client id is the platform
    # app (tenancy env), not a per-user form field.
    schema = _template(EMPLOYEE_ID).config_schema
    assert schema["category"] == "Email"
    assert schema["type"] == "object"
    assert schema["properties"] == {}
    assert schema["required"] == []


def test_outlook_no_platform_credentials(client):
    # The per-user cards carry no platform-side Azure app: no client
    # id/secret anywhere in the seed, and no mode client-id env. (The
    # employee card is the single platform-app surface: its client id
    # rides OUTLOOK_MCP_BUSINESS_CLIENT_ID from the tenancy env - pinned
    # in test_outlook_shapes.)
    for tid in (PERSONAL_ID, BUSINESS_ID):
        rc = _template(tid).runtime_config
        assert "client_id" not in (rc.get("oauth") or {})
        assert "client_secret" not in (rc.get("oauth") or {})
        assert "url" not in rc
        assert "generated_secrets" not in rc
        assert CLIENT_FIELD not in rc["env"]
        assert "OUTLOOK_MCP_PERSONAL_CLIENT_ID" not in rc["env"]
        assert "OUTLOOK_MCP_BUSINESS_CLIENT_ID" not in rc["env"]


def test_outlook_one_image_three_cards(client):
    p = _template(PERSONAL_ID)
    b = _template(BUSINESS_ID)
    e = _template(EMPLOYEE_ID)
    assert p.runtime_config["image"] == b.runtime_config["image"] == e.runtime_config["image"] == IMAGE
