"""Remarkable (#25) - the self-hosted reMarkable-tablet sidecar seed shape.

The upstream (SamMorrowDrums/remarkable-mcp, pinned submodule at 5b8fa7f) is
Python/mcp 2.x with a native streamable-HTTP MCP endpoint on :8000 - no
stdio->HTTP adapter. The seed is an image sidecar (Immich/Google-Analytics-class
shape) with 1:1 env mapping and NO server-side auth gate (the upstream endpoint
has none, source-verified). No network calls in this file: the seed shape is
read from the test DB.
"""
from models.mcp_models import MCPTemplate

IMAGE = "ghcr.io/kulik-labs-development/eepy-host-remarkable:latest"
TOOL_COUNT = 14


def _template():
    from database import SessionLocal

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == "remarkable").first()
        assert t is not None, "remarkable template was not seeded"
        return t
    finally:
        db.close()


def test_remarkable_seeded(client):
    t = _template()
    assert t.approved_by_admin
    assert t.enabled_global
    assert t.name == "Remarkable"
    assert t.repo_url == "https://github.com/SamMorrowDrums/remarkable-mcp"


def test_remarkable_shape(client):
    t = _template()
    assert t.runtime == "mcp-server"
    assert t.image_tag == IMAGE.rsplit(":latest", 1)[0]
    rc = t.runtime_config
    assert rc["image"] == IMAGE
    assert rc["endpoint"] == "/mcp"
    assert rc["port"] == "8000"
    assert rc["env"] == {"PORT": "8000"}
    # Credentials ride env 1:1 (cloud transport only). No url template, no
    # oauth section, no generated gate token: the upstream endpoint has no
    # server-side auth.
    assert rc["env_mapping"] == {
        "REMARKABLE_TOKEN": "REMARKABLE_TOKEN",
    }
    assert "url" not in rc
    assert "oauth" not in rc
    assert "generated_secrets" not in rc
    assert "headers" not in rc
    # Live probe for POST /config/{id}/test.
    assert rc["test_tool"] == {"name": "remarkable_status", "arguments": {}}
    # Full tool set: 14 unique tools (cloud mode, submodule source verified).
    tools = rc["tool_names"]
    assert len(tools) == TOOL_COUNT
    assert len(set(tools)) == TOOL_COUNT
    assert "remarkable_status" in tools
    assert "remarkable_upload" in tools
    assert "remarkable_canvas" in tools
    # SSH-only tools stay out of the cloud default surface.
    assert "remarkable_author" not in tools
    assert "remarkable_refresh" not in tools


def test_remarkable_config_schema(client):
    t = _template()
    schema = t.config_schema
    assert schema["category"] == "Notes / Documents"
    assert schema["required"] == ["REMARKABLE_TOKEN"]
    assert schema["properties"]["REMARKABLE_TOKEN"]["type"] == "password"
    assert schema["properties"]["REMARKABLE_TOKEN"]["required"] is True


def test_remarkable_no_local_register_flow_in_copy(client):
    # 12-12 (a local command in the copy was ruled unacceptable): the card must
    # tell the user to run a local command. The register happens server-side;
    # the form takes the one-time code.
    t = _template()
    help_text = t.config_schema["properties"]["REMARKABLE_TOKEN"]["help"]
    desc = t.description or ""
    for blob in (help_text, desc):
        # The defect was the INSTRUCTION to run a local command (the old
        # "run `uvx remarkable-mcp --register CODE` on your own machine
        # (not the tablet)"); the negation "nothing runs on your own
        # machine" is fine copy.
        assert "uvx remarkable-mcp" not in blob
        assert "--register" not in blob
        assert "machine (not the tablet)" not in blob
        assert "~/.rmapi" not in blob
