"""TrueNAS (#27) - the truenas/mcp sidecar seed shape.

THIN WRAP by design: this integration owns no tool code. The catalog, the
plan/confirm safety model and every handler stay upstream
(github.com/truenas/mcp, pinned submodule at tag v0.1.17 = d035798); an
upstream update is a pin bump. What the seed asserts here is the shape of
that wrap: an image sidecar whose stdio-only upstream is bridged to
streamable-HTTP by the image's own pinned supergateway adapter, with 1:1 env
mapping and the read-only default carried by upstream's own `readOnly` config
key rather than a hand-kept tool-name list.

No network calls in this file: the seed shape is read from the test DB.
"""
from models.mcp_models import MCPTemplate

IMAGE = "ghcr.io/kulik-labs-development/eepy-host-truenas:latest"
# The read-only posture is the default, so this is the read-only catalog: 69
# tools at the pin (verified against the built catalog's Role.ReadOnly
# listing). The write knob widens it to the full 133-tool set.
READ_ONLY_TOOL_COUNT = 69


def _template():
    from database import SessionLocal

    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == "truenas").first()
        assert t is not None, "truenas template was not seeded"
        return t
    finally:
        db.close()


def test_truenas_seeded(client):
    t = _template()
    assert t.approved_by_admin
    assert t.enabled_global
    assert t.name == "TrueNAS"
    assert t.repo_url == "https://github.com/truenas/mcp"


def test_truenas_shape(client):
    t = _template()
    assert t.runtime == "mcp-server"
    assert t.image_tag == IMAGE.rsplit(":latest", 1)[0]
    rc = t.runtime_config
    assert rc["image"] == IMAGE
    # Subprocess dev path only (the upstream is a Yarn 4 / Node >=22
    # workspace); production runs the image, whose CMD is the supergateway
    # stdio->streamable-HTTP adapter on :3000 at /mcp.
    assert rc["command"] == ["node", "packages/server/dist/cli.js"]
    assert rc["cwd"] == "integrations/truenas-mcp"
    assert rc["endpoint"] == "/mcp"
    assert rc["port"] == "3000"
    # Credentials ride env 1:1. The generated config NAMES the key's variable
    # (apiKeyEnv) instead of holding it, so the key never lands on disk.
    assert rc["env_mapping"] == {
        "TRUENAS_SYSTEM_NAME": "TRUENAS_SYSTEM_NAME",
        "TRUENAS_HOST": "TRUENAS_HOST",
        "TRUENAS_USERNAME": "TRUENAS_USERNAME",
        "TRUENAS_API_KEY": "TRUENAS_API_KEY",
        "TRUENAS_TLS_FINGERPRINT": "TRUENAS_TLS_FINGERPRINT",
        "TRUENAS_ALLOW_SELF_SIGNED": "TRUENAS_ALLOW_SELF_SIGNED",
        "TRUENAS_MCP_ALLOW_WRITES": "TRUENAS_MCP_ALLOW_WRITES",
    }
    # No hosted remote MCP, no OAuth leg, no per-sidecar gate token, no
    # per-request headers: the sidecar is only reachable on the internal
    # eepy-sidecars network and the unified proxy is the auth layer.
    assert "url" not in rc
    assert "oauth" not in rc
    assert "generated_secrets" not in rc
    assert "headers" not in rc
    # Live probe for POST /config/{id}/test. system_info is read-only, so the
    # test works on the card's default (read-only) posture.
    assert rc["test_tool"] == {"name": "system_info", "arguments": {}}
    # The read-only catalog the default posture advertises.
    tools = rc["tool_names"]
    assert len(tools) == READ_ONLY_TOOL_COUNT
    assert len(set(tools)) == READ_ONLY_TOOL_COUNT
    # Spot checks: the read-only defaults are present, and the destructive
    # tools are NOT - the default posture withholds every mutating tool.
    assert "system_info" in tools
    assert "system_health_report" in tools
    for mutating in ("pool_create", "system_reboot", "system_update_apply"):
        assert mutating not in tools


def test_truenas_config_schema(client):
    t = _template()
    schema = t.config_schema
    assert schema["category"] == "Storage / Infrastructure"
    assert schema["required"] == [
        "TRUENAS_SYSTEM_NAME",
        "TRUENAS_HOST",
        "TRUENAS_USERNAME",
        "TRUENAS_API_KEY",
    ]
    props = schema["properties"]
    assert props["TRUENAS_SYSTEM_NAME"]["type"] == "string"
    assert props["TRUENAS_HOST"]["type"] == "string"
    assert props["TRUENAS_USERNAME"]["type"] == "string"
    # The key is a password field: masked in the wizard, encrypted at rest.
    assert props["TRUENAS_API_KEY"]["type"] == "password"
    for key in ("TRUENAS_SYSTEM_NAME", "TRUENAS_HOST", "TRUENAS_USERNAME", "TRUENAS_API_KEY"):
        assert props[key]["required"] is True
    # The two optional knobs.
    assert props["TRUENAS_TLS_FINGERPRINT"]["type"] == "string"
    assert "required" not in props["TRUENAS_TLS_FINGERPRINT"]
    assert props["TRUENAS_ALLOW_SELF_SIGNED"]["type"] == "boolean"
    assert props["TRUENAS_MCP_ALLOW_WRITES"]["type"] == "boolean"
    assert "required" not in props["TRUENAS_MCP_ALLOW_WRITES"]


def test_truenas_write_knob_is_off_by_default(client):
    """The widen knob must be opt-in, and the early-access warning must be on
    the card: upstream marks truenas-mcp early access and asks for lab systems
    only, so the card says so rather than relying on the default alone."""
    t = _template()
    props = t.config_schema["properties"]
    help_text = props["TRUENAS_MCP_ALLOW_WRITES"]["help"]
    assert "READ-ONLY" in help_text
    assert "pool_create" in help_text
    assert "EARLY ACCESS" in t.description
    assert "lab" in t.description.lower()
