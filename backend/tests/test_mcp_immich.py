"""Immich (#23) - the self-hosted photo-library sidecar seed shape.

The upstream (barryw/ImmichMCP, pinned submodule at 9f5bc39 = v3.3.5) is
.NET 10 with a native streamable-HTTP MCP endpoint on :5000 - no
stdio->HTTP adapter. The seed is an image sidecar (BookStack-class
shape) with 1:1 env mapping and NO server-side auth gate (the upstream
endpoint has none, source-verified). No network calls in this file: the
seed shape is read from the test DB.
"""
from models.mcp_models import MCPTemplate

IMAGE = "ghcr.io/kulik-labs-development/eepy-host-immich:latest"
TOOL_COUNT = 49


def _template():
    from database import SessionLocal

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == "immich").first()
        assert t is not None, "immich template was not seeded"
        return t
    finally:
        db.close()


def test_immich_seeded(client):
    t = _template()
    assert t.approved_by_admin
    assert t.enabled_global
    assert t.name == "Immich"
    assert t.repo_url == "https://github.com/barryw/ImmichMCP"


def test_immich_shape(client):
    t = _template()
    assert t.runtime == "mcp-server"
    assert t.image_tag == IMAGE.rsplit(":latest", 1)[0]
    rc = t.runtime_config
    assert rc["image"] == IMAGE
    assert rc["command"] == ["dotnet", "ImmichMCP.dll"]
    assert rc["endpoint"] == "/mcp"
    assert rc["port"] == "5000"
    assert rc["env"] == {
        "ASPNETCORE_URLS": "http://+:5000",
        "MCP_PORT": "5000",
    }
    # Credentials ride env 1:1 (the upstream refuses to start without
    # both). No url template, no oauth section, no generated gate token:
    # the MCP endpoint has no server-side auth.
    assert rc["env_mapping"] == {
        "IMMICH_BASE_URL": "IMMICH_BASE_URL",
        "IMMICH_API_KEY": "IMMICH_API_KEY",
    }
    assert "url" not in rc
    assert "oauth" not in rc
    assert "generated_secrets" not in rc
    assert "headers" not in rc
    # Live probe for POST /config/{id}/test.
    assert rc["test_tool"] == {"name": "immich_ping", "arguments": {}}
    # Full tool set: 49 unique tools (submodule source, verified).
    tools = rc["tool_names"]
    assert len(tools) == TOOL_COUNT
    assert len(set(tools)) == TOOL_COUNT
    assert "immich_ping" in tools


def test_immich_config_schema(client):
    t = _template()
    schema = t.config_schema
    assert schema["category"] == "Media / Photos"
    assert schema["required"] == ["IMMICH_BASE_URL", "IMMICH_API_KEY"]
    assert schema["properties"]["IMMICH_BASE_URL"]["type"] == "string"
    assert schema["properties"]["IMMICH_API_KEY"]["type"] == "password"
    assert schema["properties"]["IMMICH_BASE_URL"]["required"] is True
    assert schema["properties"]["IMMICH_API_KEY"]["required"] is True
