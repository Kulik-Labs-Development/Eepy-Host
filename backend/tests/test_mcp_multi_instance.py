"""Multi-instance MCP connections: several INSTANCES of one template.

A user may connect the same integration more than once (a prod + a homelab
Portainer, a personal + a work Spotify). This file covers the instance model
end to end:

- register / list / delete per instance (upsert is per instance, not per template)
- instance_key normalization (write-time validation, 422 on bad characters)
- the 3-segment proxy shape (PRIMARY instance, unchanged) vs the 4-segment
  /proxy/{template}/inst/{key}/{tool} shape (that instance's credentials)
- instance-scoped config routes (mcp-url, prefill, test, discover, usage, status)
- the per-user discovery route's {tool_count, added, removed, changed} diff
- the usage endpoint's real-numbers shape and the status states
- native MCP stream tool naming + call routing for an additional instance
"""

import json
import os
import random
import re
import sys

import pytest

TPL = "multi-instance-fake"
INSTANCE = "homelab"
# F4 fixture: a template of its own whose tools carry deliberately long names.
LONG_TPL = "f4fake"
# The maximum-length instance key. Instance keys are normalized to LOWERCASE
# at write time, so the stored key (and the tool names built from it) are the
# lowercase form.
LONG_KEY = "l" * 32
LONG_TOOL_A = "list_integration_channel_members_with_pagination_support"
LONG_TOOL_B = "create_integration_channel_membership_with_invites"

# Distinct credential values per instance: the fake upstream echoes the API key
# it was spawned with, so the echoed value proves WHICH instance's credentials
# the call resolved.
CREDS_PRIMARY = {
    "FAKE_DOMAIN_FIELD": "primary.example.com",
    "FAKE_API_KEY": "primary-key-AAA",
    "FAKE_AUTH_CODE": "primary-token-PPP",
}
CREDS_HOMELAB = {
    "FAKE_DOMAIN_FIELD": "homelab.example.com",
    "FAKE_API_KEY": "homelab-key-BBB",
    "FAKE_AUTH_CODE": "homelab-token-HHH",
}
CREDS_STATUS = {
    "FAKE_DOMAIN_FIELD": "status.example.com",
    "FAKE_API_KEY": "status-key-SSS",
    "FAKE_AUTH_CODE": "status-token-SSS",
}
# A row whose credentials the upstream rejects (empty API key -> isError), which
# is what puts last_error / the "error" status state on the table.
CREDS_BROKEN = {
    "FAKE_DOMAIN_FIELD": "broken.example.com",
    "FAKE_API_KEY": "",
    "FAKE_AUTH_CODE": "broken-token",
}


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def instance_template_id(client):
    """A stdio fake-upstream template of its own (isolated from the bridge tests)."""
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    fake_path = os.path.join(os.path.dirname(__file__), "fake_mcp_server.py")
    db = SessionLocal()
    try:
        existing = db.query(MCPTemplate).filter(MCPTemplate.id == TPL).first()
        if existing:
            db.delete(existing)
            db.commit()
        db.add(MCPTemplate(
            id=TPL,
            name="Multi Instance Fake",
            description="Test-only template served by the fake stdio MCP server.",
            config_schema={
                "category": "Test",
                "type": "object",
                "properties": {
                    "FAKE_DOMAIN_FIELD": {"type": "string", "label": "Domain", "required": True},
                    "FAKE_API_KEY": {"type": "password", "label": "API Key", "required": True},
                    "FAKE_AUTH_CODE": {"type": "password", "label": "Auth Code", "required": True},
                },
                "required": ["FAKE_DOMAIN_FIELD", "FAKE_API_KEY", "FAKE_AUTH_CODE"],
            },
            runtime="mcp-server",
            runtime_config={
                "command": [sys.executable, fake_path],
                "env": {"PYTHONUNBUFFERED": "1"},
                "env_mapping": {
                    "FAKE_DOMAIN_FIELD": "FAKE_DOMAIN",
                    "FAKE_API_KEY": "FAKE_API_KEY",
                    "FAKE_AUTH_CODE": "FAKE_API_TOKEN",
                },
                "test_tool": {"name": "list_items", "arguments": {"limit": 1}},
            },
            approved_by_admin=True,
            enabled_global=True,
        ))
        db.commit()
    finally:
        db.close()
    yield TPL
    from api import mcp_bridge
    mcp_bridge.shutdown_all_instances()


@pytest.fixture(scope="module")
def user_token(client):
    """One plain USER (no superuser powers needed for any route here)."""
    username = f"multiinst{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": "multiinst-password-1"})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "multiinst-password-1"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _register(client, token, template_id, credentials, instance_key=None, name_display=None):
    body = {"template_id": template_id, "credentials_json": credentials}
    if instance_key is not None:
        body["instance_key"] = instance_key
    if name_display is not None:
        body["name_display"] = name_display
    return client.post("/api/mcp/config/register", headers=_h(token), json=body)


def _rows(client, token):
    r = client.get("/api/mcp/config/list", headers=_h(token))
    assert r.status_code == 200, r.text
    return [c for c in r.json() if c["template_name"] == TPL]


def _row(client, token, instance_key=None):
    for row in _rows(client, token):
        if (row.get("instance_key") or None) == instance_key:
            return row
    raise AssertionError(f"no {TPL} row for instance {instance_key!r}")


# ---------------------------------------------------------------------------
# Register / list (upsert is per instance, NOT per template)
# ---------------------------------------------------------------------------
def test_register_two_instances_of_one_template(client, user_token, instance_template_id):
    r = _register(client, user_token, instance_template_id, CREDS_PRIMARY,
                  instance_key="", name_display="Prod")
    assert r.status_code == 200, r.text
    assert r.json()["instance_key"] is None
    assert r.json()["proxy_url"] == f"/api/mcp/proxy/{instance_template_id}"

    r = _register(client, user_token, instance_template_id, CREDS_HOMELAB,
                  instance_key=INSTANCE, name_display="Dev (Home Lab)")
    assert r.status_code == 200, r.text
    assert r.json()["instance_key"] == INSTANCE
    # The instance-scoped proxy URL carries the /inst/{key} segment.
    assert r.json()["proxy_url"] == f"/api/mcp/proxy/{instance_template_id}/inst/{INSTANCE}"

    rows = _rows(client, user_token)
    assert len(rows) == 2, rows
    labels = {row["instance_key"]: row["name_display"] for row in rows}
    assert labels == {None: "Prod", INSTANCE: "Dev (Home Lab)"}
    # No plaintext credentials, ever, in the list payload.
    assert all("credentials" not in row for row in rows)

    # Saving an instance AGAIN updates THAT row (upsert per instance).
    r = _register(client, user_token, instance_template_id,
                  {**CREDS_HOMELAB, "FAKE_API_KEY": "homelab-key-ROTATED"},
                  instance_key=INSTANCE, name_display="Dev renamed")
    assert r.status_code == 200, r.text
    rows = _rows(client, user_token)
    assert len(rows) == 2, rows
    assert _row(client, user_token, INSTANCE)["name_display"] == "Dev renamed"
    assert _row(client, user_token, None)["name_display"] == "Prod"


def test_instance_key_is_normalized_and_bad_keys_are_rejected(client, user_token, instance_template_id):
    # Uppercase + surrounding space normalize to the lowercase slug.
    r = _register(client, user_token, instance_template_id, CREDS_PRIMARY, instance_key="  OFFICE  ")
    assert r.status_code == 200, r.text
    assert r.json()["instance_key"] == "office"

    for bad in ("has space", "under_score", "emoji-✅", "a" * 33):
        r = _register(client, user_token, instance_template_id, CREDS_PRIMARY, instance_key=bad)
        assert r.status_code == 422, f"{bad!r} -> {r.status_code} {r.text}"

    # A 32-char key is the accepted maximum.
    r = _register(client, user_token, instance_template_id, CREDS_PRIMARY, instance_key="k" * 32)
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# Proxy routing: 3 segments = primary, 4 segments (/inst/{key}) = that instance
# ---------------------------------------------------------------------------
def test_proxy_resolves_credentials_per_instance(client, user_token, instance_template_id):
    for key, creds in (("", CREDS_PRIMARY), (INSTANCE, CREDS_HOMELAB)):
        r = _register(client, user_token, instance_template_id, creds, instance_key=key)
        assert r.status_code == 200, r.text

    # 3-segment shape: the PRIMARY instance (unchanged back-compat shape).
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/list_items",
                    headers=_h(user_token), json={"limit": 1})
    assert r.status_code == 200, r.text
    assert "api=primary-key-AAA" in r.json()["data"], r.text

    # 4-segment shape: the named instance's credentials.
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/{INSTANCE}/list_items",
                    headers=_h(user_token), json={"limit": 2})
    assert r.status_code == 200, r.text
    assert "api=homelab-key-BBB" in r.json()["data"], r.text
    assert "items=item-1,item-2" in r.json()["data"]

    # The same two shapes through the no-`proxy` alias keep working.
    r = client.post(f"/api/mcp/{instance_template_id}/inst/{INSTANCE}/list_items",
                    headers=_h(user_token), json={"limit": 1})
    assert r.status_code == 404, r.text  # the alias is a 2-segment shape only


def test_unknown_instance_is_404(client, user_token, instance_template_id):
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/no-such-instance/list_items",
                    headers=_h(user_token), json={"limit": 1})
    assert r.status_code == 404, r.text
    for path in (
        f"/api/mcp/config/{instance_template_id}/mcp-url?instance=nope",
        f"/api/mcp/config/{instance_template_id}/credentials/prefill?instance=nope",
        f"/api/mcp/config/{instance_template_id}/usage?instance=nope",
    ):
        assert client.get(path, headers=_h(user_token)).status_code == 404, path


# ---------------------------------------------------------------------------
# Unified OpenAPI spec: additional instances ride the PATH segment
# ---------------------------------------------------------------------------
def test_openapi_spec_publishes_instance_paths_for_the_caller(client, user_token, instance_template_id):
    """Open WebUI composes spec paths onto the pasted base URL, so an instance's
    tools must be PATH segments (never query params). The document stays public,
    so only the CALLER's own instance keys are published - an anonymous fetch
    keeps today's primary-only shape (no cross-user instance labels)."""
    # The template's OFFICIAL capture (what the superuser route stores, F6)
    # drives the anonymous document; per-row captures would drive the
    # caller's own entries. Seed the official capture directly here.
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    _db = SessionLocal()
    try:
        row = _db.query(MCPTemplate).filter(MCPTemplate.id == instance_template_id).first()
        row.discovered_tools = [
            {"name": n, "description": f"{n} tool.", "inputSchema": {"type": "object"}}
            for n in ("list_items", "create_item", "bad_item", "check_env")
        ]
        _db.commit()
    finally:
        _db.close()

    anonymous = client.get("/api/mcp/openapi.json").json()
    assert not any("/inst/" in p for p in anonymous["paths"]), "anonymous spec leaked instance paths"
    assert f"/proxy/{instance_template_id}/list_items" in anonymous["paths"]

    spec = client.get("/api/mcp/openapi.json", headers=_h(user_token)).json()
    path = f"/proxy/{instance_template_id}/inst/{INSTANCE}/list_items"
    assert path in spec["paths"], sorted(p for p in spec["paths"] if instance_template_id in p)
    op = spec["paths"][path]["post"]
    assert op["operationId"] == f"{instance_template_id}__{INSTANCE}__list_items"
    # Every published path still starts with /proxy/ (clients compose them onto
    # the pasted base URL .../api/mcp).
    assert all(p.startswith("/proxy/") for p in spec["paths"])


# ---------------------------------------------------------------------------
# Instance-scoped config routes
# ---------------------------------------------------------------------------
def test_mcp_url_and_prefill_are_instance_scoped(client, user_token, instance_template_id):
    r = client.get(f"/api/mcp/config/{instance_template_id}/mcp-url", headers=_h(user_token))
    assert r.status_code == 200 and r.json()["proxy_url"] == f"/api/mcp/proxy/{instance_template_id}"
    r = client.get(f"/api/mcp/config/{instance_template_id}/mcp-url?instance={INSTANCE}",
                   headers=_h(user_token))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "template_id": instance_template_id,
        "instance_key": INSTANCE,
        "proxy_url": f"/api/mcp/proxy/{instance_template_id}/inst/{INSTANCE}",
        "usage": r.json()["usage"],
    }

    # Prefill returns non-secret fields only, for the requested instance.
    r = client.get(f"/api/mcp/config/{instance_template_id}/credentials/prefill?instance={INSTANCE}",
                   headers=_h(user_token))
    assert r.status_code == 200, r.text
    prefill = r.json()["prefill"]
    assert prefill.get("FAKE_DOMAIN_FIELD") == "homelab.example.com"
    assert "FAKE_API_KEY" not in prefill and "FAKE_AUTH_CODE" not in prefill


def test_connection_test_is_instance_scoped(client, user_token, instance_template_id):
    r = client.post(f"/api/mcp/config/{instance_template_id}/test?instance={INSTANCE}",
                    headers=_h(user_token))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok", r.text


# ---------------------------------------------------------------------------
# Per-user discovery (diff vs the previous capture) + usage stub + status
# ---------------------------------------------------------------------------
def test_discover_route_reports_a_diff(client, user_token, instance_template_id):
    # Start from "nothing captured" so the first capture is a pure addition.
    # The diff compares against the ROW's previous per-connection capture (F6)
    # - and the register auto-capture (F18) may have stored one already - so
    # reset the rows' own captures (other tests in this module may have
    # discovered already). The template's official capture is NOT part of the
    # diff anymore (only the superuser route writes it), so it stays untouched.
    from database import SessionLocal
    from models.mcp_models import UserMCPConfig

    _db = SessionLocal()
    try:
        cfg_rows = (
            _db.query(UserMCPConfig)
            .filter(UserMCPConfig.template_name == instance_template_id)
            .all()
        )
        for cfg_row in cfg_rows:
            cfg_row.discovered_tools_json = None
            cfg_row.tools_captured_at = None
            cfg_row.discovery_failed = None
        _db.commit()
    finally:
        _db.close()

    r = client.post(f"/api/mcp/config/{instance_template_id}/discover?instance={INSTANCE}",
                    headers=_h(user_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["template_id"] == instance_template_id
    assert body["instance_key"] == INSTANCE
    assert set(body) >= {"tool_count", "added", "removed", "changed"}
    assert body["tool_count"] == 4
    assert (body["added"], body["removed"], body["changed"]) == (4, 0, 0), body
    assert sorted(body["tools"]) == ["bad_item", "check_env", "create_item", "list_items"]

    # Re-running against an unchanged upstream is a no-op diff.
    r2 = client.post(f"/api/mcp/config/{instance_template_id}/discover?instance={INSTANCE}",
                     headers=_h(user_token))
    assert r2.status_code == 200, r2.text
    again = r2.json()
    assert (again["tool_count"], again["added"], again["removed"], again["changed"]) == (4, 0, 0, 0)

    # Discovery needs an ACTIVE config for that instance (USER auth only).
    r3 = client.post(f"/api/mcp/config/{instance_template_id}/discover?instance=never-registered",
                     headers=_h(user_token))
    assert r3.status_code == 404, r3.text


def test_usage_endpoint_reports_real_numbers_for_an_instance(client, user_token, instance_template_id):
    """The metering build fills this route with real numbers (it used to be a
    null stub). The contract asserted here is the SHAPE the dashboard stats block
    renders against: ints, never nulls, and a 30-slot series. The exact counts
    and the zero-filled window live in tests/test_mcp_metering.py, where the
    caller's history is known - this module's earlier tests call the instance, so
    its numbers are deliberately not pinned here."""
    r = client.get(f"/api/mcp/config/{instance_template_id}/usage?instance={INSTANCE}",
                   headers=_h(user_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["template_id"] == instance_template_id
    assert body["instance_key"] == INSTANCE
    assert isinstance(body["calls"], int) and isinstance(body["responses"], int)
    assert 0 <= body["responses"] <= body["calls"]
    assert len(body["series"]) == 30
    assert all(isinstance(value, int) and value >= 0 for value in body["series"])
    assert sum(body["series"]) <= body["calls"], "the chart window is inside the lifetime total"


def test_status_reports_idle_connected_and_error(client, user_token, instance_template_id):
    def state_for(instance_key):
        rows = {row["id"]: row["state"] for row in client.get(
            "/api/mcp/config/status", headers=_h(user_token)).json()}
        row = _row(client, user_token, instance_key)
        return rows.get(row["id"])

    # A configured but unused sidecar-backed instance is idle (sidecars spawn on
    # first call, so "no live handle" is the normal resting state).
    assert _register(client, user_token, instance_template_id, CREDS_STATUS,
                     instance_key="statuscheck").status_code == 200
    assert state_for("statuscheck") == "idle"

    # ... and becomes connected once a live sidecar exists for its credentials.
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/statuscheck/list_items",
                    headers=_h(user_token), json={"limit": 1})
    assert r.status_code == 200, r.text
    assert state_for("statuscheck") == "connected"

    # A failing connection test records last_error, which wins over the rest.
    assert _register(client, user_token, instance_template_id, CREDS_BROKEN,
                     instance_key="broken").status_code == 200
    r = client.post(f"/api/mcp/config/{instance_template_id}/test?instance=broken",
                    headers=_h(user_token))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "failed", r.text
    assert state_for("broken") == "error"
    assert _row(client, user_token, "broken")["last_error"]

    # A successful test clears the recorded error again.
    assert _register(client, user_token, instance_template_id, CREDS_STATUS,
                     instance_key="broken").status_code == 200
    r = client.post(f"/api/mcp/config/{instance_template_id}/test?instance=broken",
                    headers=_h(user_token))
    assert r.json()["status"] == "ok", r.text
    assert state_for("broken") == "connected" or state_for("broken") == "idle"


# ---------------------------------------------------------------------------
# Native MCP stream: instance tool naming + call routing
# ---------------------------------------------------------------------------
def _rpc(client, token, method, params=None, rid=1):
    payload = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/api/mcp/mcp", json=payload, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    })


def test_stream_names_and_routes_additional_instances(client, user_token, instance_template_id):
    r = _rpc(client, user_token, "tools/list", {})
    assert r.status_code == 200, r.text
    names = {t["name"] for t in r.json()["result"]["tools"]}
    # The primary keeps the {template}__{tool} names...
    assert f"{instance_template_id}__list_items" in names, sorted(names)
    # ...additional instances insert the instance key.
    assert f"{instance_template_id}__{INSTANCE}__list_items" in names, sorted(names)
    assert f"{instance_template_id}__homelab__create_item" in names, sorted(names)

    # A call on the instance-suffixed name routes with THAT instance's creds.
    r = _rpc(client, user_token, "tools/call", {
        "name": f"{instance_template_id}__{INSTANCE}__list_items", "arguments": {"limit": 1}})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False, result
    assert "api=homelab-key-BBB" in result["content"][0]["text"], result

    # The unsuffixed name still routes to the primary.
    r = _rpc(client, user_token, "tools/call", {
        "name": f"{instance_template_id}__list_items", "arguments": {"limit": 1}})
    assert "api=primary-key-AAA" in r.json()["result"]["content"][0]["text"]

    # eepy__status lists the instances per template.
    r = _rpc(client, user_token, "tools/call", {"name": "eepy__status", "arguments": {}})
    summary = json.loads(r.json()["result"]["content"][0]["text"])
    entry = {c["template"]: c for c in summary["connected_integrations"]}[instance_template_id]
    assert INSTANCE in entry["instances"], entry


def test_stream_unknown_instance_is_an_error_result(client, user_token, instance_template_id):
    r = _rpc(client, user_token, "tools/call", {
        "name": f"{instance_template_id}__ghost-instance__list_items", "arguments": {}})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    # Not one of the caller's instance keys, so the whole tail is read as a tool
    # name on the primary instance - which does not exist.
    assert result["isError"] is True
    assert "Unknown tool" in result["content"][0]["text"], result


# ---------------------------------------------------------------------------
# Delete: one instance goes, the others stay; sidecars only die with the last row
# ---------------------------------------------------------------------------
def test_delete_one_instance_keeps_the_other_and_the_sidecar(client, instance_template_id):
    """Deleting one instance leaves the others AND their shared sidecar; only the
    last active row for (user, template) tears the sidecar down."""
    from api import mcp_bridge
    from database import SessionLocal, User

    # A dedicated account so the row/sidecar counts are exact (other tests in
    # this module hold live sidecars for the same template under other users).
    username = f"mstdel{random.randint(10000, 99999)}"
    assert client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com",
        "password": "mstdel-password-1"}).status_code == 200
    token = client.post("/auth/login",
                        json={"username": username, "password": "mstdel-password-1"}).json()["access_token"]
    _db = SessionLocal()
    try:
        user_id = _db.query(User).filter(User.username == username).first().id
    finally:
        _db.close()

    def live_keys() -> list[str]:
        return sorted(k for k, i in mcp_bridge._REGISTRY.items()
                      if i.template_id == instance_template_id and i.user_id == user_id)

    # Two instances, and a live sidecar for the surviving instance's credentials.
    assert _register(client, token, instance_template_id, CREDS_PRIMARY,
                     instance_key="keepme").status_code == 200
    assert _register(client, token, instance_template_id, CREDS_HOMELAB,
                     instance_key="dropme").status_code == 200
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/keepme/list_items",
                    headers=_h(token), json={"limit": 1})
    assert r.status_code == 200, r.text
    live = live_keys()
    assert live, "expected a live sidecar for the surviving instance"

    r = client.delete(f"/api/mcp/config/{instance_template_id}?instance=dropme", headers=_h(token))
    assert r.status_code == 200, r.text
    assert r.json()["instances_remaining"] == 1
    keys = [row["instance_key"] for row in _rows(client, token)]
    assert "dropme" not in keys and "keepme" in keys
    # Another active row remains, so the shared sidecar is NOT torn down.
    assert live_keys() == live

    # Deleting an unknown instance 404s (nothing is destroyed by accident).
    assert client.delete(f"/api/mcp/config/{instance_template_id}?instance=nope",
                         headers=_h(token)).status_code == 404

    # The LAST row goes -> its sidecar is torn down immediately (it holds the
    # user's decrypted credentials in its env).
    r = client.delete(f"/api/mcp/config/{instance_template_id}?instance=keepme", headers=_h(token))
    assert r.status_code == 200, r.text
    assert "instances_remaining" not in r.json(), r.json()  # last row: no survivors reported
    assert _rows(client, token) == []
    assert live_keys() == []


# ---------------------------------------------------------------------------
# Event-loop rule (AGENTS.md): sync DB-only routes stay plain `def`
# ---------------------------------------------------------------------------
def test_instance_routes_respect_the_event_loop_rule():
    import inspect

    from api import mcp_endpoints

    for name in ("mcp_config_status", "mcp_config_usage", "register_mcp_config",
                 "list_my_configs", "delete_mcp_config", "mcp_proxy_url",
                 "get_credentials_prefill", "get_instance_proxy_context",
                 "get_instance_test_context", "get_discover_context"):
        fn = getattr(mcp_endpoints, name)
        assert not inspect.iscoroutinefunction(fn), f"{name} must be a sync def (threadpool)"

    for name in ("mcp_proxy", "mcp_proxy_instance", "test_mcp_connection", "discover_mcp_config_tools"):
        fn = getattr(mcp_endpoints, name)
        assert inspect.iscoroutinefunction(fn), f"{name} awaits sidecar/network I/O"

# ---------------------------------------------------------------------------
# F17 fix-round coverage: F2 merge semantics, F3 unscoped=unkeyed-only, F4
# budget-reserved tool names, F6 per-connection capture, F7 _mark_used row
# threading, F9 partial unique indexes, + the eekey bearer on the /inst/ shape
# ---------------------------------------------------------------------------
def _mk_user(client, prefix: str) -> str:
    username = f"{prefix}{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com",
        "password": "fixround-password-1"})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "fixround-password-1"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_edit_save_merges_over_stored_creds(client, user_token, instance_template_id):
    """F2: a partial edit payload keeps EVERY stored value a blank/absent key
    would otherwise drop - optional password fields, out-of-schema keys and
    oauth token blobs alike - and a rename-only edit round-trips the blob
    byte-for-byte (decrypted)."""
    from auth import decode_access_token
    from database import SessionLocal, User
    from models.mcp_models import UserMCPConfig
    from utils.crypto import decrypt_credentials

    username = decode_access_token(user_token)["sub"]
    full = {
        **CREDS_PRIMARY,
        # Out-of-schema key + an oauth-style token blob: neither is in the
        # template's config_schema, and both must survive an edit save.
        "EXTRA_BLOB": "out-of-schema-keep-me",
        "M365_ACCESS_TOKEN": "oauth-blob-keep-me",
    }
    assert _register(client, user_token, instance_template_id, full,
                     instance_key="mergecheck", name_display="Merge Check").status_code == 200

    def stored_creds() -> dict:
        _db = SessionLocal()
        try:
            user = _db.query(User).filter(User.username == username).first()
            row = (
                _db.query(UserMCPConfig)
                .filter(UserMCPConfig.owner_id == user.id,
                        UserMCPConfig.template_name == instance_template_id,
                        UserMCPConfig.instance_key == "mergecheck")
                .first()
            )
            assert row is not None
            return decrypt_credentials(row.credentials_json)
        finally:
            _db.close()

    before = stored_creds()

    # Rename-only edit: the label changes, EVERY credential field is blank ->
    # the stored blob round-trips byte-for-byte (decrypted).
    r = _register(client, user_token, instance_template_id,
                  {"FAKE_DOMAIN_FIELD": "", "FAKE_API_KEY": "", "FAKE_AUTH_CODE": ""},
                  instance_key="mergecheck", name_display="Renamed")
    assert r.status_code == 200, r.text
    after = stored_creds()
    assert after == before, "blank fields dropped stored values"
    assert after["FAKE_API_KEY"] == "primary-key-AAA"
    assert after["EXTRA_BLOB"] == "out-of-schema-keep-me"
    assert after["M365_ACCESS_TOKEN"] == "oauth-blob-keep-me"
    assert _row(client, user_token, "mergecheck")["name_display"] == "Renamed"

    # A partial payload with ONE real value rotates just that value.
    r = _register(client, user_token, instance_template_id,
                  {"FAKE_API_KEY": "rotated-key-XYZ"}, instance_key="mergecheck")
    assert r.status_code == 200, r.text
    after2 = stored_creds()
    assert after2["FAKE_API_KEY"] == "rotated-key-XYZ"
    assert after2["FAKE_AUTH_CODE"] == "primary-token-PPP"  # untouched
    assert after2["EXTRA_BLOB"] == "out-of-schema-keep-me"
    assert after2["M365_ACCESS_TOKEN"] == "oauth-blob-keep-me"


def test_unscoped_resolution_is_unkeyed_only(client, instance_template_id):
    """F3: the 3-segment proxy shape + the unscoped config routes resolve the
    UNKEYED row ONLY - a keyed-only account gets an explicit 404 with the
    addressing guidance, never a silent repoint onto an arbitrary instance.
    An unscoped DELETE can never touch a keyed row."""
    token = _mk_user(client, "msf3")

    # Only a KEYED instance exists for this account.
    assert _register(client, token, instance_template_id, CREDS_HOMELAB,
                     instance_key="onlykeyed").status_code == 200

    # 3-segment proxy shape: 404 with the explicit "no primary instance"
    # message (naming the keyed instance so the agent can address it).
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/list_items",
                    headers=_h(token), json={"limit": 1})
    assert r.status_code == 404, r.text
    assert "No primary instance" in r.json()["detail"]
    assert "onlykeyed" in r.json()["detail"]

    # The keyed shape still works (the row is reachable, just not unscoped).
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/onlykeyed/list_items",
                    headers=_h(token), json={"limit": 1})
    assert r.status_code == 200, r.text
    assert "api=homelab-key-BBB" in r.json()["data"]

    # Unscoped config routes: 404 (no silent repoint, no dead ends).
    for path in (
        f"/api/mcp/config/{instance_template_id}/mcp-url",
        f"/api/mcp/config/{instance_template_id}/credentials/prefill",
        f"/api/mcp/config/{instance_template_id}/usage",
    ):
        assert client.get(path, headers=_h(token)).status_code == 404, path
    assert client.post(f"/api/mcp/config/{instance_template_id}/test",
                       headers=_h(token)).status_code == 404
    assert client.post(f"/api/mcp/config/{instance_template_id}/discover",
                       headers=_h(token)).status_code == 404

    # Unscoped DELETE: 404 - the keyed row SURVIVES (it is never touched).
    assert client.delete(f"/api/mcp/config/{instance_template_id}",
                         headers=_h(token)).status_code == 404
    keys = [row["instance_key"] for row in _rows(client, token)]
    assert "onlykeyed" in keys


@pytest.fixture(scope="module")
def long_tools_template_id(client):
    """A fake template whose tools carry deliberately LONG names (F4): with a
    32-char instance key the {template}__{key}__{tool} composites overflow the
    64-char MCP tool-name budget - what the budget-reserved naming exists for."""
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    fake_path = os.path.join(os.path.dirname(__file__), "fake_long_tools_server.py")
    db = SessionLocal()
    try:
        existing = db.query(MCPTemplate).filter(MCPTemplate.id == LONG_TPL).first()
        if existing:
            db.delete(existing)
            db.commit()
        db.add(MCPTemplate(
            id=LONG_TPL,
            name="Long Tools Fake",
            description="Test-only template with long tool names (fake stdio server).",
            config_schema={
                "category": "Test",
                "type": "object",
                "properties": {
                    "FAKE_DOMAIN_FIELD": {"type": "string", "label": "Domain", "required": True},
                    "FAKE_API_KEY": {"type": "password", "label": "API Key", "required": True},
                    "FAKE_AUTH_CODE": {"type": "password", "label": "Auth Code", "required": True},
                },
                "required": ["FAKE_DOMAIN_FIELD", "FAKE_API_KEY", "FAKE_AUTH_CODE"],
            },
            runtime="mcp-server",
            runtime_config={
                "command": [sys.executable, fake_path],
                "env": {"PYTHONUNBUFFERED": "1"},
                "env_mapping": {
                    "FAKE_DOMAIN_FIELD": "FAKE_DOMAIN",
                    "FAKE_API_KEY": "FAKE_API_KEY",
                    "FAKE_AUTH_CODE": "FAKE_API_TOKEN",
                },
                "test_tool": {"name": LONG_TOOL_A, "arguments": {}},
            },
            approved_by_admin=True,
            enabled_global=True,
        ))
        db.commit()
    finally:
        db.close()
    yield LONG_TPL
    from api import mcp_bridge
    mcp_bridge.shutdown_all_instances()


def test_long_tool_names_get_distinct_truncated_refs_and_stay_callable(
        client, user_token, long_tools_template_id):
    """F4: a 32-char instance key + long tool names overflow the 64-char MCP
    tool-name budget. The offered names stay DISTINCT (sha256 hash tail - plain
    truncation would collide them onto one name) and CALLABLE (the call path
    remaps the truncated name to the raw upstream tool via the recomputed
    refs)."""
    assert _register(client, user_token, long_tools_template_id, CREDS_PRIMARY,
                     instance_key=LONG_KEY, name_display="Budget").status_code == 200
    # Per-connection capture: the effective schema for this row.
    r = client.post(f"/api/mcp/config/{long_tools_template_id}/discover?instance={LONG_KEY}",
                    headers=_h(user_token))
    assert r.status_code == 200, r.text
    assert r.json()["tool_count"] == 2, r.text

    r = _rpc(client, user_token, "tools/list", {})
    assert r.status_code == 200, r.text
    keyed_names = sorted(
        t["name"] for t in r.json()["result"]["tools"]
        if t["name"].startswith(f"{long_tools_template_id}__{LONG_KEY}__")
    )
    assert len(keyed_names) == 2, keyed_names
    # Within the 64-char budget, and DISTINCT (the hash tails differ).
    assert all(len(n) <= 64 for n in keyed_names), keyed_names
    assert len(set(keyed_names)) == 2, keyed_names
    # Both carry the hash tail that makes them unique ...
    for n in keyed_names:
        assert re.search(r"-[0-9a-f]{10}$", n), n
    # ... and both are CALLABLE: each remaps to a distinct raw tool, and the
    # echoed tool name proves the RAW name reached the upstream.
    echoed = set()
    for n in keyed_names:
        r = _rpc(client, user_token, "tools/call",
                 {"name": n, "arguments": {"limit": 1, "name": "x"}})
        assert r.status_code == 200, r.text
        result = r.json()["result"]
        assert result["isError"] is False, result
        text = result["content"][0]["text"]
        assert "api=primary-key-AAA" in text, text  # this instance's creds
        echoed.add(text[len("tool="):].split(" ", 1)[0])
    assert echoed == {LONG_TOOL_A, LONG_TOOL_B}, echoed


def test_per_connection_capture_does_not_leak_across_users(client, user_token, instance_template_id):
    """F6: the effective tool schema is the ROW's own capture when present -
    user A's NARROWER capture never 404s user B's tools (B falls back to the
    template's official capture)."""
    from database import SessionLocal, User
    from models.mcp_models import MCPTemplate, UserMCPConfig

    # The template's OFFICIAL capture (the superuser route's shape): all four.
    _db = SessionLocal()
    try:
        row = _db.query(MCPTemplate).filter(MCPTemplate.id == instance_template_id).first()
        row.discovered_tools = [
            {"name": n, "description": n, "inputSchema": {"type": "object"}}
            for n in ("list_items", "create_item", "bad_item", "check_env")
        ]
        _db.commit()
    finally:
        _db.close()

    # User A: an active instance whose capture gets NARROWED to one tool. The
    # key is stored lowercase (write-time normalization), so the direct query
    # uses the normalized form.
    assert _register(client, user_token, instance_template_id, CREDS_PRIMARY,
                     instance_key="narrowA").status_code == 200
    r = client.post(f"/api/mcp/config/{instance_template_id}/discover?instance=narrowA",
                    headers=_h(user_token))
    assert r.status_code == 200, r.text
    _db = SessionLocal()
    try:
        cfg = (
            _db.query(UserMCPConfig)
            .filter(UserMCPConfig.template_name == instance_template_id,
                    UserMCPConfig.instance_key == "narrowa")
            .first()
        )
        assert cfg is not None
        cfg.discovered_tools_json = [
            {"name": "list_items", "description": "list", "inputSchema": {"type": "object"}}
        ]
        _db.commit()
    finally:
        _db.close()

    # User B: a second account with its own primary row and NO per-row capture
    # (the template's official capture is B's effective schema).
    username_b = f"msf6{random.randint(10000, 99999)}"
    assert client.post("/auth/signup", json={
        "username": username_b, "email": f"{username_b}@example.com",
        "password": "msf6-password-1"}).status_code == 200
    token_b = client.post("/auth/login", json={
        "username": username_b, "password": "msf6-password-1"}).json()["access_token"]
    assert _register(client, token_b, instance_template_id, CREDS_STATUS).status_code == 200
    _db = SessionLocal()
    try:
        user_b = _db.query(User).filter(User.username == username_b).first()
        cfg_b = (
            _db.query(UserMCPConfig)
            .filter(UserMCPConfig.owner_id == user_b.id,
                    UserMCPConfig.template_name == instance_template_id)
            .first()
        )
        assert cfg_b is not None
        cfg_b.discovered_tools_json = None  # no capture -> template fallback
        _db.commit()
    finally:
        _db.close()

    # A's NARROW capture: list_items passes, create_item 404s FOR A ONLY.
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/narrowA/list_items",
                    headers=_h(user_token), json={"limit": 1})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/narrowA/create_item",
                    headers=_h(user_token), json={"name": "x"})
    assert r.status_code == 404, r.text

    # B is unaffected by A's narrower capture: the template's official capture
    # is B's effective schema -> create_item works.
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/create_item",
                    headers=_h(token_b), json={"name": "x"})
    assert r.status_code == 200, r.text
    assert "created: x" in r.json()["data"]


def test_keyed_instance_call_bumps_only_that_row(client, user_token, instance_template_id):
    """F7: a keyed-instance call bumps THAT row's last_used_at - never an
    arbitrary row of the same template (the proxy dependency threads the
    resolved row; the stream path resolves it exactly)."""
    from database import SessionLocal
    from models.mcp_models import UserMCPConfig

    assert _register(client, user_token, instance_template_id, CREDS_PRIMARY,
                     instance_key="").status_code == 200
    assert _register(client, user_token, instance_template_id, CREDS_HOMELAB,
                     instance_key="bumpme").status_code == 200

    def clear_bumps() -> None:
        _db = SessionLocal()
        try:
            for cfg in _db.query(UserMCPConfig).filter(
                    UserMCPConfig.template_name == instance_template_id).all():
                cfg.last_used_at = None
            _db.commit()
        finally:
            _db.close()

    def bumped_keys() -> set[str]:
        return {
            (row["instance_key"] or "primary")
            for row in _rows(client, user_token)
            if row["last_used_at"]
        }

    # REST proxy shape: the /inst/{key} call bumps ONLY that row.
    clear_bumps()
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/bumpme/list_items",
                    headers=_h(user_token), json={"limit": 1})
    assert r.status_code == 200, r.text
    assert bumped_keys() == {"bumpme"}, bumped_keys()

    # Native MCP stream shape: the {template}__{key}__{tool} call bumps ONLY
    # that row too.
    clear_bumps()
    r = _rpc(client, user_token, "tools/call", {
        "name": f"{instance_template_id}__bumpme__list_items", "arguments": {"limit": 1}})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False, result
    assert "api=homelab-key-BBB" in result["content"][0]["text"]
    assert bumped_keys() == {"bumpme"}, bumped_keys()


def test_duplicate_instance_register_is_a_409_not_a_silent_first(client, user_token,
                                                                 instance_template_id):
    """F9: the partial unique indexes make (owner, template) for the primary
    and (owner, template, instance_key) for keyed rows unique AT THE DB LEVEL;
    a duplicate register (a race past the upsert lookup) surfaces as a 409 at
    the route - never an arbitrary .first() later."""
    from unittest import mock

    from sqlalchemy.exc import IntegrityError

    from auth import decode_access_token
    from database import SessionLocal, User
    from models.mcp_models import UserMCPConfig

    username = decode_access_token(user_token)["sub"]

    # The indexes exist (create_all built them from the model) and are PARTIAL
    # + UNIQUE: a second unkeyed row, or a second row with the same key, is
    # rejected by the DB itself.
    _db = SessionLocal()
    try:
        user = _db.query(User).filter(User.username == username).first()
        _db.add(UserMCPConfig(owner_id=user.id, template_name=instance_template_id,
                              instance_key=None, credentials_json="x"))
        with pytest.raises(IntegrityError):
            _db.commit()
        _db.rollback()
        _db.add(UserMCPConfig(owner_id=user.id, template_name=instance_template_id,
                              instance_key=INSTANCE, credentials_json="x"))
        with pytest.raises(IntegrityError):
            _db.commit()
        _db.rollback()
    finally:
        _db.close()

    # Route level: a register that races past the upsert lookup (the row the
    # index would collide with already exists) maps the IntegrityError to a
    # 409 instead of a 500 or a silent duplicate.
    with mock.patch("api.mcp_endpoints._instance_row_for_write", return_value=None):
        r = _register(client, user_token, instance_template_id, CREDS_PRIMARY,
                      instance_key=INSTANCE)
    assert r.status_code == 409, r.text


def test_tool_key_works_on_the_inst_proxy_shape(client, instance_template_id):
    """F17: the eekey bearer is honored on the /inst/{key} proxy shape (the
    scope regex pins it) - and still rejected on management routes."""
    token = _mk_user(client, "msekey")
    assert _register(client, token, instance_template_id, CREDS_HOMELAB,
                     instance_key="keyshape").status_code == 200
    r = client.post("/api/mcp/api-keys", headers=_h(token), json={"name": "inst-shape"})
    assert r.status_code == 200, r.text
    eekey = r.json()["key"]

    # The canonical /inst/ shape accepts the Tool API Key ...
    r = client.post(f"/api/mcp/proxy/{instance_template_id}/inst/keyshape/list_items",
                    headers=_h(eekey), json={"limit": 1})
    assert r.status_code == 200, r.text
    assert "api=homelab-key-BBB" in r.json()["data"]

    # ... while management routes still reject it.
    assert client.get("/api/mcp/config/list", headers=_h(eekey)).status_code == 401

# ---------------------------------------------------------------------------
# Fix round 2 (F19-F26): F20 budgeted+deduped auto-capture, F21 effective tool
# count on the card, F22 the official-capture propagation lever, F23 the
# superuser's own-row resolution, F26a off-loop capture halves, F26b the remap
# with an empty known set. (F19's OAuth-instance coverage lives in
# tests/test_mcp_oauth.py, where the fake provider fixtures are.)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def undeclared_template_id(client):
    """An mcp-server template with NO captured schemas but DECLARED tool names
    (F26b): tools/list offers them from runtime_config.tool_names, and with a
    32-char instance key those composites overflow the 64-char name budget."""
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    template_id = "f26bf"
    fake_path = os.path.join(os.path.dirname(__file__), "fake_long_tools_server.py")
    db = SessionLocal()
    try:
        existing = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
        if existing:
            db.delete(existing)
            db.commit()
        db.add(MCPTemplate(
            id=template_id,
            name="Undeclared Tools Fake",
            description="Test-only template: declared tool names, nothing captured.",
            config_schema={
                "category": "Test",
                "type": "object",
                "properties": {
                    "FAKE_DOMAIN_FIELD": {"type": "string", "label": "Domain", "required": True},
                    "FAKE_API_KEY": {"type": "password", "label": "API Key", "required": True},
                    "FAKE_AUTH_CODE": {"type": "password", "label": "Auth Code", "required": True},
                },
                "required": ["FAKE_DOMAIN_FIELD", "FAKE_API_KEY", "FAKE_AUTH_CODE"],
            },
            runtime="mcp-server",
            runtime_config={
                "command": [sys.executable, fake_path],
                "env": {"PYTHONUNBUFFERED": "1"},
                "env_mapping": {
                    "FAKE_DOMAIN_FIELD": "FAKE_DOMAIN",
                    "FAKE_API_KEY": "FAKE_API_KEY",
                    "FAKE_AUTH_CODE": "FAKE_API_TOKEN",
                },
                "tool_names": [LONG_TOOL_A, LONG_TOOL_B],
            },
            approved_by_admin=True,
            enabled_global=True,
        ))
        db.commit()
    finally:
        db.close()
    yield template_id
    from api import mcp_bridge
    mcp_bridge.shutdown_all_instances()


def _clear_row_captures(template_id: str, instance_key: str | None = None) -> None:
    """Drop the per-connection captures of one template's rows (the register
    auto-capture may have stored one; these tests assert on capture state)."""
    from database import SessionLocal
    from models.mcp_models import UserMCPConfig

    _db = SessionLocal()
    try:
        q = _db.query(UserMCPConfig).filter(UserMCPConfig.template_name == template_id)
        if instance_key is not None:
            q = q.filter(UserMCPConfig.instance_key == instance_key)
        for cfg_row in q.all():
            cfg_row.discovered_tools_json = None
            cfg_row.tools_captured_at = None
            cfg_row.discovery_failed = None
        _db.commit()
    finally:
        _db.close()


def test_auto_capture_dedup_and_budget(client, instance_template_id):
    """F20: the register-triggered auto-capture spawns a sidecar, so it is
    bounded on BOTH axes - concurrent captures of one (user, template,
    credentials) collapse onto the in-flight one, and the whole path is charged
    to the SAME per-user MCP budget as the proxy/test/discover routes."""
    import asyncio
    from unittest import mock

    from api import mcp_endpoints
    from database import SessionLocal, User

    username = f"msf20{random.randint(10000, 99999)}"
    assert client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com",
        "password": "msf20-password-1"}).status_code == 200
    token = client.post("/auth/login",
                        json={"username": username, "password": "msf20-password-1"}).json()["access_token"]
    assert _register(client, token, instance_template_id, CREDS_PRIMARY).status_code == 200
    _db = SessionLocal()
    try:
        user_id = _db.query(User).filter(User.username == username).first().id
    finally:
        _db.close()

    calls: list[str] = []

    async def slow_capture(db, user, template, cfg_row, per_row=True):
        calls.append(cfg_row.instance_key or "primary")
        await asyncio.sleep(0.05)  # wide enough for the siblings to interleave
        return {"template_id": template.id, "tool_count": 0, "added": 0,
                "removed": 0, "changed": 0, "tools": []}

    async def five_registers() -> None:
        await asyncio.gather(*[
            mcp_endpoints.auto_discover_after_register(user_id, instance_template_id, None)
            for _ in range(5)
        ])

    # A register LOOP is an upsert - nothing but this guard bounds it: five
    # concurrent captures of one (user, template, credentials) spawn ONE.
    with mock.patch.object(mcp_endpoints, "capture_tools_for_config", slow_capture):
        asyncio.run(five_registers())
    assert calls == ["primary"], calls

    # The in-flight marker is released afterwards (the next capture runs).
    calls.clear()
    with mock.patch.object(mcp_endpoints, "capture_tools_for_config", slow_capture):
        asyncio.run(mcp_endpoints.auto_discover_after_register(
            user_id, instance_template_id, None))
    assert calls == ["primary"], calls

    # Over the per-user MCP budget: the capture is SKIPPED (the connect
    # already succeeded - only the sidecar spawn is withheld).
    calls.clear()
    with mock.patch.object(mcp_endpoints.rate_limit.mcp_tool_call_limiter, "limit", 0):
        asyncio.run(mcp_endpoints.auto_discover_after_register(
            user_id, instance_template_id, None))
    assert calls == [], calls
    # ... and the skip did not leave the in-flight marker behind.
    assert mcp_endpoints._AUTO_CAPTURE_INFLIGHT == set()


def test_config_list_reports_the_effective_tool_count(client, user_token, instance_template_id):
    """F21: the card's number is the number the caller can CALL - the row's own
    capture when it has one, else the template's official capture - and the
    row's own capture size is reported so the UI can show the delta."""
    from database import SessionLocal
    from models.mcp_models import MCPTemplate, UserMCPConfig

    _db = SessionLocal()
    try:
        row = _db.query(MCPTemplate).filter(MCPTemplate.id == instance_template_id).first()
        row.discovered_tools = [
            {"name": n, "description": n, "inputSchema": {"type": "object"}}
            for n in ("list_items", "create_item", "bad_item", "check_env")
        ]
        _db.commit()
    finally:
        _db.close()

    assert _register(client, user_token, instance_template_id, CREDS_PRIMARY,
                     instance_key="counts").status_code == 200
    # The register auto-capture may have frozen a capture already; start from
    # "no row capture" so the template fallback is what is measured.
    _clear_row_captures(instance_template_id, "counts")
    row = _row(client, user_token, "counts")
    assert row["effective_tool_count"] == 4, row
    assert row["captured_tool_count"] is None, row

    # A NARROWER per-connection capture: the effective count follows the row.
    _db = SessionLocal()
    try:
        cfg = (
            _db.query(UserMCPConfig)
            .filter(UserMCPConfig.template_name == instance_template_id,
                    UserMCPConfig.instance_key == "counts")
            .first()
        )
        assert cfg is not None
        cfg.discovered_tools_json = [
            {"name": "list_items", "description": "list", "inputSchema": {"type": "object"}},
            {"name": "create_item", "description": "create", "inputSchema": {"type": "object"}},
        ]
        _db.commit()
    finally:
        _db.close()

    row = _row(client, user_token, "counts")
    assert row["effective_tool_count"] == 2, row
    assert row["captured_tool_count"] == 2, row


def test_superuser_official_capture_resolves_the_unkeyed_row(client, auth_user, fake_template_id):
    """The superuser's OFFICIAL capture (the schema every user falls back to)
    comes from their PRIMARY connection even when they also hold a KEYED
    instance - and even when that keyed row is the OLDER one, so only the
    unkeyed preference can make this pass.

    The sort key is the BOOLEAN `instance_key IS NULL` (TRUE for the unkeyed
    row), ordered DESC - flipping it to ASC puts a keyed row first and publishes
    that instance's upstream schema as everyone's official default. This test is
    the pin on that direction (F23 was filed on an inverted reading of it)."""
    from datetime import UTC, datetime, timedelta
    from unittest import mock

    from conftest import FAKE_CREDS

    from database import SessionLocal
    from models.mcp_models import UserMCPConfig

    # A keyed instance of the same template, backdated so created_at ordering
    # would also pick it.
    assert _register(client, auth_user["token"], fake_template_id,
                     {**FAKE_CREDS, "FAKE_API_KEY": "keyed-instance-key"},
                     instance_key="sukeyed").status_code == 200
    _db = SessionLocal()
    try:
        keyed = (
            _db.query(UserMCPConfig)
            .filter(UserMCPConfig.template_name == fake_template_id,
                    UserMCPConfig.instance_key == "sukeyed")
            .first()
        )
        assert keyed is not None
        keyed.created_at = datetime.now(UTC) - timedelta(days=7)
        _db.commit()
    finally:
        _db.close()

    seen: dict = {}

    async def spy_capture(db, user, template, cfg_row, per_row=True):
        seen["instance_key"] = cfg_row.instance_key
        seen["per_row"] = per_row
        return {"template_id": template.id, "instance_key": cfg_row.instance_key,
                "tool_count": 0, "added": 0, "removed": 0, "changed": 0, "tools": []}

    with mock.patch("api.mcp_endpoints.capture_tools_for_config", spy_capture):
        r = client.post(f"/superuser/mcp/templates/{fake_template_id}/discover",
                        headers=_h(auth_user["token"]))
    assert r.status_code == 200, r.text
    assert seen["instance_key"] is None, seen
    assert seen["per_row"] is False, seen


def test_superuser_discover_refresh_rows_clears_row_captures(client, auth_user, fake_template_id):
    """F22: the official capture is a FALLBACK, so re-running discovery alone
    changes nothing for a connection that captured its own tools. The
    ?refresh_rows=true lever clears the per-connection captures (they fall back
    to the new official capture) and reports how many rows it cleared."""
    from datetime import datetime

    from database import SessionLocal, User
    from models.mcp_models import UserMCPConfig

    _db = SessionLocal()
    try:
        user = _db.query(User).filter(User.username == auth_user["username"]).first()
        cfg = (
            _db.query(UserMCPConfig)
            .filter(UserMCPConfig.owner_id == user.id,
                    UserMCPConfig.template_name == fake_template_id,
                    UserMCPConfig.instance_key.is_(None))
            .first()
        )
        assert cfg is not None
        cfg.discovered_tools_json = [
            {"name": "stale_tool", "description": "stale", "inputSchema": {"type": "object"}}
        ]
        cfg.tools_captured_at = datetime(2020, 1, 1)
        cfg.discovery_failed = None
        _db.commit()
        cfg_id = cfg.id
    finally:
        _db.close()

    # Without the lever: the row's own capture SURVIVES the official capture.
    r = client.post(f"/superuser/mcp/templates/{fake_template_id}/discover",
                    headers=_h(auth_user["token"]))
    assert r.status_code == 200, r.text
    assert r.json()["rows_refreshed"] == 0, r.text
    _db = SessionLocal()
    try:
        assert _db.get(UserMCPConfig, cfg_id).discovered_tools_json is not None
    finally:
        _db.close()

    # With it: every row capture for the template is cleared (the official
    # capture is now in force) and the count is reported.
    r = client.post(f"/superuser/mcp/templates/{fake_template_id}/discover?refresh_rows=true",
                    headers=_h(auth_user["token"]))
    assert r.status_code == 200, r.text
    assert r.json()["rows_refreshed"] >= 1, r.text
    _db = SessionLocal()
    try:
        row = _db.get(UserMCPConfig, cfg_id)
        assert row.discovered_tools_json is None
        assert row.tools_captured_at is None
    finally:
        _db.close()


def test_capture_offloads_its_sync_halves_off_the_event_loop():
    """F26a: the Fernet decrypt, the previous-capture parse and the diff
    fingerprinting (one json.dumps per tool) are sync CPU work inside an
    `async def` route - they must run in a worker thread, and the helpers must
    stay plain `def` so they can be offloaded."""
    import inspect

    from api import mcp_endpoints

    src = inspect.getsource(mcp_endpoints.capture_tools_for_config)
    assert "to_thread(_decrypt_for_capture" in src
    assert "to_thread(_previous_capture" in src
    assert "to_thread(_tools_diff" in src
    assert "decrypt_credentials(" not in src, "the decrypt moved into _decrypt_for_capture"

    for fn in (mcp_endpoints._decrypt_for_capture, mcp_endpoints._previous_capture,
               mcp_endpoints._tools_diff, mcp_endpoints._mark_capture_failed):
        assert not inspect.iscoroutinefunction(fn), f"{fn.__name__} must be a sync def"


def test_undiscovered_template_remaps_an_overflowing_name(client, user_token, undeclared_template_id):
    """F26b: with NO captured schemas the offered names come from
    runtime_config.tool_names; a name that overflows the 64-char budget still
    carries the hash tail, and the call path must remap it to the RAW upstream
    tool. The old `if known` guard skipped the remap on an empty known set and
    forwarded the truncated+tail name to the upstream verbatim."""
    assert _register(client, user_token, undeclared_template_id, CREDS_PRIMARY,
                     instance_key=LONG_KEY).status_code == 200
    # Nothing captured anywhere: the declared names are the whole schema.
    _clear_row_captures(undeclared_template_id)

    r = _rpc(client, user_token, "tools/list", {})
    assert r.status_code == 200, r.text
    offered = sorted(
        t["name"] for t in r.json()["result"]["tools"]
        if t["name"].startswith(f"{undeclared_template_id}__{LONG_KEY}__")
    )
    assert len(offered) == 2, offered
    assert all(len(n) <= 64 for n in offered), offered
    assert all(re.search(r"-[0-9a-f]{10}$", n) for n in offered), offered

    echoed = set()
    for n in offered:
        r = _rpc(client, user_token, "tools/call",
                 {"name": n, "arguments": {"limit": 1, "name": "x"}})
        assert r.status_code == 200, r.text
        result = r.json()["result"]
        assert result["isError"] is False, result
        text = result["content"][0]["text"]
        assert "api=primary-key-AAA" in text, text
        # The RAW upstream tool name reached the sidecar (not the truncated one).
        echoed.add(text[len("tool="):].split(" ", 1)[0])
    assert echoed == {LONG_TOOL_A, LONG_TOOL_B}, echoed
