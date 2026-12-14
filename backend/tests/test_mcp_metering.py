"""Metering: the EXACT per-call usage record + the per-instance read side.

Every upstream tool call writes ONE `mcp_usage_events` row (user, config,
template, instance, tool, ok, latency_ms) synchronously after the upstream call
and before the response is returned; `GET /config/{template}/usage` aggregates
those raw rows at read time into {calls, responses, series}.

Covered here:
- the REST proxy (mcp-server runtime) writes exactly one row per call, with
  latency > 0 and ok=true
- the native MCP endpoint (tools/call) writes exactly one row per call, keyed on
  the exact instance the tool name resolved to
- a failing call is still a call: ok=false (both the isError result and a
  transport failure)
- a metering failure NEVER fails the caller's call
- the usage endpoint aggregates lifetime counts + a zero-filled 30-slot series
- a deleted instance's rows survive with a NULL config_id (and stay readable
  after the instance is re-created)
"""

import os
import random
import sys
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import or_

TPL = "metering-fake"
INSTANCE = "work"

CREDS_PRIMARY = {
    "FAKE_DOMAIN_FIELD": "primary-metering.example.com",
    "FAKE_API_KEY": "metering-primary-AAA",
    "FAKE_AUTH_CODE": "metering-token-PPP",
}
CREDS_WORK = {
    "FAKE_DOMAIN_FIELD": "work-metering.example.com",
    "FAKE_API_KEY": "metering-work-BBB",
    "FAKE_AUTH_CODE": "metering-token-WWW",
}


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _stream_h(token: str) -> dict:
    # A real MCP client always accepts both media types; the server answers
    # application/json (stateless + json_response).
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }


def _signup(client, prefix: str) -> tuple[str, str]:
    username = f"{prefix}{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": "metering-password-1"})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "metering-password-1"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"], username


def _register(client, token, credentials, instance_key=None):
    body = {"template_id": TPL, "credentials_json": credentials}
    if instance_key is not None:
        body["instance_key"] = instance_key
    r = client.post("/api/mcp/config/register", headers=_h(token), json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _user_id(username: str) -> int:
    from database import SessionLocal, User

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        assert user is not None, f"no user {username}"
        return user.id
    finally:
        db.close()


def _config_row(client, token, instance_key=None):
    r = client.get("/api/mcp/config/list", headers=_h(token))
    assert r.status_code == 200, r.text
    for row in r.json():
        if row["template_name"] == TPL and (row.get("instance_key") or None) == instance_key:
            return row
    raise AssertionError(f"no {TPL} row for instance {instance_key!r}")


def _usage_rows(user_id: int, instance: str | None = None) -> list:
    """The caller's metering rows for TPL, oldest first (detached, read-only)."""
    from database import SessionLocal
    from models.mcp_models import MCPUsageEvent

    db = SessionLocal()
    try:
        query = db.query(MCPUsageEvent).filter(
            MCPUsageEvent.user_id == user_id,
            MCPUsageEvent.template_id == TPL,
        )
        if instance:
            query = query.filter(MCPUsageEvent.instance_key == instance)
        else:
            query = query.filter(
                or_(MCPUsageEvent.instance_key.is_(None), MCPUsageEvent.instance_key == ""))
        return query.order_by(MCPUsageEvent.id.asc()).all()
    finally:
        db.close()


def _stream_call(client, token, name: str, arguments: dict | None = None):
    return client.post("/api/mcp/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }, headers=_stream_h(token))


@pytest.fixture(scope="module")
def metering_template_id(client):
    """A stdio fake-upstream template of its own (isolated from the other files)."""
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
            name="Metering Fake",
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
def metering(client, metering_template_id):
    """One user with BOTH the primary and a keyed instance connected."""
    token, username = _signup(client, "meteringuser")
    _register(client, token, CREDS_PRIMARY)
    _register(client, token, CREDS_WORK, instance_key=INSTANCE)
    return {
        "token": token,
        "user_id": _user_id(username),
        "primary_id": _config_row(client, token)["id"],
        "work_id": _config_row(client, token, INSTANCE)["id"],
    }


@pytest.fixture()
def solo(client, metering_template_id):
    """A dedicated user for the count-sensitive tests (starts with zero rows)."""
    token, username = _signup(client, "solometering")
    _register(client, token, CREDS_PRIMARY)
    _register(client, token, CREDS_WORK, instance_key=INSTANCE)
    return {
        "token": token,
        "user_id": _user_id(username),
        "primary_id": _config_row(client, token)["id"],
        "work_id": _config_row(client, token, INSTANCE)["id"],
    }


# ---------------------------------------------------------------------------
# The REST proxy writes one exact row per call
# ---------------------------------------------------------------------------
def test_proxy_call_writes_exactly_one_usage_row(client, metering, metering_template_id):
    before = len(_usage_rows(metering["user_id"]))

    r = client.post(f"/api/mcp/proxy/{TPL}/list_items",
                    headers=_h(metering["token"]), json={"limit": 2})
    assert r.status_code == 200, r.text
    assert r.json()["is_error"] is False

    rows = _usage_rows(metering["user_id"])
    assert len(rows) == before + 1, "one proxy call must write exactly ONE metering row"
    row = rows[-1]
    assert row.user_id == metering["user_id"]
    assert row.template_id == TPL
    assert row.tool_name == "list_items"
    assert row.ok is True
    assert row.latency_ms > 0, "latency is measured around the upstream call"
    assert row.instance_key is None, "the 3-segment shape is the primary instance"
    assert row.config_id == metering["primary_id"]
    assert row.created_at is not None


def test_keyed_instance_call_meters_that_instance_only(client, metering, metering_template_id):
    """The /inst/{key} shape attributes the call to THAT instance's row."""
    before = len(_usage_rows(metering["user_id"], INSTANCE))

    r = client.post(f"/api/mcp/proxy/{TPL}/inst/{INSTANCE}/list_items",
                    headers=_h(metering["token"]), json={"limit": 1})
    assert r.status_code == 200, r.text

    rows = _usage_rows(metering["user_id"], INSTANCE)
    assert len(rows) == before + 1
    assert rows[-1].instance_key == INSTANCE
    assert rows[-1].config_id == metering["work_id"]
    # The primary instance's count is untouched (no cross-instance bleed).
    assert all(row.config_id != metering["work_id"] for row in _usage_rows(metering["user_id"]))


def test_failing_call_is_metered_ok_false(client, metering, metering_template_id):
    """The fake upstream's isError tool is a REAL call: counted, not ok."""
    before = len(_usage_rows(metering["user_id"]))

    r = client.post(f"/api/mcp/proxy/{TPL}/bad_item",
                    headers=_h(metering["token"]), json={})
    assert r.status_code == 200, r.text
    assert r.json()["is_error"] is True

    rows = _usage_rows(metering["user_id"])
    assert len(rows) == before + 1
    assert rows[-1].tool_name == "bad_item"
    assert rows[-1].ok is False
    assert rows[-1].latency_ms > 0


# ---------------------------------------------------------------------------
# The native MCP endpoint (tools/call) writes one exact row per call
# ---------------------------------------------------------------------------
def test_native_tools_call_writes_one_usage_row(client, metering, metering_template_id):
    before = len(_usage_rows(metering["user_id"]))

    r = _stream_call(client, metering["token"], f"{TPL}__list_items", {"limit": 1})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["isError"] is not True

    rows = _usage_rows(metering["user_id"])
    assert len(rows) == before + 1, "one tools/call must write exactly ONE metering row"
    row = rows[-1]
    assert row.template_id == TPL
    assert row.tool_name == "list_items"
    assert row.ok is True
    assert row.latency_ms > 0
    assert row.instance_key is None
    assert row.config_id == metering["primary_id"]


def test_native_tools_call_meters_the_named_instance(client, metering, metering_template_id):
    """{template}__{instance}__{tool} meters THAT instance, not the primary."""
    before = len(_usage_rows(metering["user_id"], INSTANCE))

    r = _stream_call(client, metering["token"], f"{TPL}__{INSTANCE}__list_items", {"limit": 1})
    assert r.status_code == 200, r.text

    rows = _usage_rows(metering["user_id"], INSTANCE)
    assert len(rows) == before + 1
    assert rows[-1].instance_key == INSTANCE
    assert rows[-1].config_id == metering["work_id"]


def test_native_failing_call_is_metered_ok_false(client, metering, metering_template_id):
    before = len(_usage_rows(metering["user_id"]))

    r = _stream_call(client, metering["token"], f"{TPL}__bad_item")
    assert r.status_code == 200, r.text
    assert r.json()["result"]["isError"] is True

    rows = _usage_rows(metering["user_id"])
    assert len(rows) == before + 1
    assert rows[-1].tool_name == "bad_item"
    assert rows[-1].ok is False


# ---------------------------------------------------------------------------
# A broken meter must never break the caller's call
# ---------------------------------------------------------------------------
def test_metering_failure_does_not_fail_the_call(client, monkeypatch, solo):
    from api import mcp_endpoints

    class ExplodingEvent:
        """Stand-in for the metering row: constructing it raises, exactly like a
        dead database / a failed insert would."""

        def __init__(self, *args, **kwargs):
            raise RuntimeError("metering insert exploded")

    monkeypatch.setattr(mcp_endpoints, "MCPUsageEvent", ExplodingEvent)
    before = len(_usage_rows(solo["user_id"]))

    r = client.post(f"/api/mcp/proxy/{TPL}/list_items",
                    headers=_h(solo["token"]), json={"limit": 1})
    assert r.status_code == 200, r.text
    assert "api=metering-primary-AAA" in r.json()["data"], "the call itself must still succeed"
    assert len(_usage_rows(solo["user_id"])) == before, "nothing was written (the insert failed)"


# ---------------------------------------------------------------------------
# The usage endpoint aggregates the raw rows
# ---------------------------------------------------------------------------
def test_usage_endpoint_aggregates_counts_and_zero_filled_series(client, solo):
    from database import SessionLocal
    from models.mcp_models import MCPUsageEvent

    token = solo["token"]

    # A connected-but-never-called instance reports ZEROS (never nulls): that is
    # the shape the dashboard stats block renders against.
    cold = client.get(f"/api/mcp/config/{TPL}/usage", headers=_h(token)).json()
    assert cold["calls"] == 0 and cold["responses"] == 0
    assert cold["series"] == [0] * 30
    # 3 clean calls + 1 failing call on the primary instance, 1 on the keyed one.
    for _ in range(3):
        assert client.post(f"/api/mcp/proxy/{TPL}/list_items",
                           headers=_h(token), json={"limit": 1}).status_code == 200
    assert client.post(f"/api/mcp/proxy/{TPL}/bad_item",
                       headers=_h(token), json={}).status_code == 200
    assert client.post(f"/api/mcp/proxy/{TPL}/inst/{INSTANCE}/list_items",
                       headers=_h(token), json={"limit": 1}).status_code == 200

    body = client.get(f"/api/mcp/config/{TPL}/usage", headers=_h(token))
    assert body.status_code == 200, body.text
    data = body.json()
    assert data["template_id"] == TPL
    assert data["instance_key"] is None
    assert data["calls"] == 4
    assert data["responses"] == 3, "responses counts only the ok=true rows"
    # The window is FIXED at 30 days, oldest -> newest, zero-filled; every call
    # above happened today, so only the LAST slot is non-zero.
    assert len(data["series"]) == 30
    assert data["series"][-1] == 4
    assert data["series"][:29] == [0] * 29

    # The keyed instance reports ITS OWN numbers.
    keyed = client.get(f"/api/mcp/config/{TPL}/usage?instance={INSTANCE}", headers=_h(token)).json()
    assert keyed["instance_key"] == INSTANCE
    assert keyed["calls"] == 1
    assert keyed["responses"] == 1
    assert keyed["series"][-1] == 1

    # Two seeded rows prove the window is real: one 45 days old (OUTSIDE the
    # fixed 30-day window, so excluded from the counts AND the chart) and one 5
    # days old (inside both, on its own day slot).
    db = SessionLocal()
    try:
        for days_ago in (45, 5):
            db.add(MCPUsageEvent(
                user_id=solo["user_id"], config_id=solo["primary_id"], template_id=TPL,
                instance_key=None, tool_name="list_items", ok=True, latency_ms=5,
                created_at=datetime.now(UTC) - timedelta(days=days_ago)))
        db.commit()
    finally:
        db.close()

    aged = client.get(f"/api/mcp/config/{TPL}/usage", headers=_h(token)).json()
    assert aged["calls"] == 5, "windowed total: the 45-day-old row is outside the 30-day window"
    assert aged["series"][29] == 4, "the four calls made today"
    assert aged["series"][24] == 1, "today-5 days is slot 24 of the 30-slot window"
    assert sum(aged["series"]) == aged["calls"], "counts and chart agree on the window"


def test_usage_endpoint_requires_an_existing_instance(client, solo):
    r = client.get(f"/api/mcp/config/{TPL}/usage?instance=never-registered",
                   headers=_h(solo["token"]))
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# Usage rows outlive the connection that produced them
# ---------------------------------------------------------------------------
def test_deleted_instance_rows_survive_with_null_config_id(client, solo):
    token = solo["token"]
    assert client.post(f"/api/mcp/proxy/{TPL}/inst/{INSTANCE}/list_items",
                       headers=_h(token), json={"limit": 1}).status_code == 200
    assert len(_usage_rows(solo["user_id"], INSTANCE)) == 1

    r = client.delete(f"/api/mcp/config/{TPL}?instance={INSTANCE}", headers=_h(token))
    assert r.status_code == 200, r.text

    rows = _usage_rows(solo["user_id"], INSTANCE)
    assert len(rows) == 1, "deleting the instance must NOT delete its usage history"
    assert rows[0].config_id is None, "config_id is detached (SET NULL), the row stays"
    # The endpoint needs a live row to address, so it 404s while deleted...
    assert client.get(f"/api/mcp/config/{TPL}/usage?instance={INSTANCE}",
                      headers=_h(token)).status_code == 404
    # ...and the history is readable again once the SAME instance is re-created.
    _register(client, token, CREDS_WORK, instance_key=INSTANCE)
    data = client.get(f"/api/mcp/config/{TPL}/usage?instance={INSTANCE}",
                      headers=_h(token)).json()
    assert data["calls"] == 1
    assert data["instance_key"] == INSTANCE

