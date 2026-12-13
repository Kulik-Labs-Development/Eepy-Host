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
- the usage stub (nulls until the metering build) and the status states
- native MCP stream tool naming + call routing for an additional instance
"""

import json
import os
import random
import sys

import pytest

TPL = "multi-instance-fake"
INSTANCE = "homelab"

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
    # Schemas captured first so the template publishes real tool paths.
    r = client.post(f"/api/mcp/config/{instance_template_id}/discover", headers=_h(user_token))
    assert r.status_code == 200, r.text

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
    # Start from "nothing captured" so the first capture is a pure addition
    # (other tests in this module may have discovered the template already).
    from database import SessionLocal
    from models.mcp_models import MCPTemplate

    _db = SessionLocal()
    try:
        row = _db.query(MCPTemplate).filter(MCPTemplate.id == instance_template_id).first()
        row.discovered_tools = None
        row.tools_discovered_at = None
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


def test_usage_stub_is_null_until_metering(client, user_token, instance_template_id):
    r = client.get(f"/api/mcp/config/{instance_template_id}/usage?instance={INSTANCE}",
                   headers=_h(user_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["template_id"] == instance_template_id
    assert body["instance_key"] == INSTANCE
    assert body["calls"] is None and body["responses"] is None and body["series"] is None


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
                 "get_instance_test_context"):
        fn = getattr(mcp_endpoints, name)
        assert not inspect.iscoroutinefunction(fn), f"{name} must be a sync def (threadpool)"

    for name in ("mcp_proxy", "mcp_proxy_instance", "test_mcp_connection", "discover_mcp_config_tools"):
        fn = getattr(mcp_endpoints, name)
        assert inspect.iscoroutinefunction(fn), f"{name} awaits sidecar/network I/O"
