"""Admin Panel superuser usage routes: role enforcement + aggregate correctness.

- GET /superuser/usage/users           — one row per user with LIFETIME
  aggregates (calls, responses, errors, error_rate, last_used) read at request
  time off the raw mcp_usage_events rows.
- GET /superuser/usage/users/{user_id} — lifetime totals + first/last used,
  per-template breakdown, per-tool top list and the zero-filled 90-day daily
  calls series (the end-user 30-day card window is untouched).

Covered here: anonymous 401 + regular-user 403 on BOTH routes (role
enforcement is server-side, like every /superuser/* route), aggregate
correctness on seeded rows (counts, error rate, last-used, breakdown ordering,
top-list cap + ordering), the 90-day admin window (a 120-day-old row counts in
LIFETIME totals but NOT in the series; a 5-day-old row lands on its own slot),
zero-filling, the 404 for unknown users, and the guard that the end-user
USAGE_WINDOW_DAYS stays at 30.

The routes aggregate RAW rows, so the fixtures seed mcp_usage_events directly
(no proxy/sidecar involved — the aggregation is the unit under test).
"""

import random
from datetime import UTC, datetime, timedelta

import pytest

from database import SessionLocal, User, UserRole
from models.mcp_models import MCPUsageEvent

TPL_A = "admin-usage-tpl-a"
TPL_B = "admin-usage-tpl-b"


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _signup(client, prefix: str) -> tuple[str, str]:
    username = f"{prefix}{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": "usage-password-1"})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "usage-password-1"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"], username


def _promote(username: str) -> None:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.username == username).first()
        u.role = UserRole.SUPERUSER
        db.commit()
    finally:
        db.close()


def _user_id(username: str) -> int:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.username == username).first()
        assert u is not None, f"no user {username}"
        return u.id
    finally:
        db.close()


def _seed_events(user_id: int, events: list[tuple[str, str, bool, float]]) -> None:
    """Seed metering rows in ONE session: (template_id, tool_name, ok, days_ago).

    days_ago is a float (5 -> "today minus 5 days", the same UTC calendar-day
    bucketing the series uses).
    """
    db = SessionLocal()
    try:
        for template_id, tool_name, ok, days_ago in events:
            db.add(MCPUsageEvent(
                user_id=user_id, config_id=None, template_id=template_id,
                instance_key=None, tool_name=tool_name, ok=ok, latency_ms=7,
                created_at=datetime.now(UTC) - timedelta(days=days_ago),
            ))
        db.commit()
    finally:
        db.close()


@pytest.fixture(scope="module")
def superuser_token(client):
    token, username = _signup(client, "usageadmin")
    _promote(username)
    return token


@pytest.fixture(scope="module")
def plain_token(client):
    token, _username = _signup(client, "usageplain")
    return token


@pytest.fixture(scope="module")
def usage_user(client):
    """A dedicated user with seeded rows, + a never-called user for the zeros.

    Seeded history for usage_user:
    - TPL_A/list_items   x4 today (3 ok + 1 error)
    - TPL_A/create_item  x1 today (ok)
    - TPL_B/query_thing  x1 five days ago (ok)  -> series slot 84 of 90
    - TPL_A/ancient_tool x1 120 days ago (ok)   -> LIFETIME yes, series no
    """
    token, username = _signup(client, "usagehist")
    user_id = _user_id(username)
    _seed_events(user_id, [
        (TPL_A, "list_items", True, 0),
        (TPL_A, "list_items", True, 0),
        (TPL_A, "list_items", True, 0),
        (TPL_A, "list_items", False, 0),
        (TPL_A, "create_item", True, 0),
        (TPL_B, "query_thing", True, 5),
        (TPL_A, "ancient_tool", True, 120),
    ])

    cold_token, cold_username = _signup(client, "usagecold")
    return {
        "token": token,
        "username": username,
        "user_id": user_id,
        "cold_username": cold_username,
        "cold_user_id": _user_id(cold_username),
        "cold_token": cold_token,
    }


@pytest.fixture(scope="module")
def toplist_user(client):
    """A user with 12 distinct tools (1..12 calls each) to exercise the top-list cap."""
    token, username = _signup(client, "usagetop")
    user_id = _user_id(username)
    events = [
        (TPL_A, f"tool_{i:02d}", True, 0)
        for i in range(12)
        for _ in range(i + 1)
    ]
    _seed_events(user_id, events)
    return {"username": username, "user_id": user_id}


# ---------------------------------------------------------------------------
# Role enforcement — server-side, like every other /superuser/* route
# ---------------------------------------------------------------------------
def test_usage_routes_enforce_role_server_side(client, superuser_token, plain_token, usage_user):
    uid = usage_user["user_id"]

    # Anonymous: 401 on both routes.
    assert client.get("/superuser/usage/users").status_code == 401
    assert client.get(f"/superuser/usage/users/{uid}").status_code == 401

    # Regular user: 403 on both routes (the frontend tab gating is cosmetic;
    # the dependency is the boundary).
    r = client.get("/superuser/usage/users", headers=_h(plain_token))
    assert r.status_code == 403, r.text
    r = client.get(f"/superuser/usage/users/{uid}", headers=_h(plain_token))
    assert r.status_code == 403, r.text

    # Superuser: 200 on both.
    assert client.get("/superuser/usage/users", headers=_h(superuser_token)).status_code == 200
    assert client.get(f"/superuser/usage/users/{uid}",
                      headers=_h(superuser_token)).status_code == 200


# ---------------------------------------------------------------------------
# The list route: LIFETIME aggregates per user
# ---------------------------------------------------------------------------
def test_usage_list_lifetime_aggregates(client, superuser_token, usage_user):
    r = client.get("/superuser/usage/users", headers=_h(superuser_token))
    assert r.status_code == 200, r.text
    rows = {row["username"]: row for row in r.json()}

    row = rows[usage_user["username"]]
    # 7 lifetime calls: 3+1 list_items (TPL_A) + 1 create_item (TPL_A)
    # + 1 query_thing (TPL_B) + 1 ancient_tool (TPL_A, 120 days old — the
    # LIFETIME view counts it; only the chart window is windowed).
    assert row["user_id"] == usage_user["user_id"]
    assert row["calls"] == 7
    assert row["responses"] == 6, "responses = the ok=true rows only"
    assert row["errors"] == 1
    assert row["error_rate"] == round(1 / 7, 4)
    assert row["last_used"] is not None
    # The newest seeded row is "now" (today, UTC).
    assert row["last_used"][:10] == datetime.now(UTC).date().isoformat()

    # A user without a single metering row is listed with ZEROS (never nulls)
    # and last_used=None — the table is the user directory's usage twin.
    cold = rows[usage_user["cold_username"]]
    assert cold["calls"] == 0
    assert cold["responses"] == 0
    assert cold["errors"] == 0
    assert cold["error_rate"] is None, "an undefined rate is None, never a fabricated 0"
    assert cold["last_used"] is None


# ---------------------------------------------------------------------------
# The detail route: totals, breakdown, top tools, 90-day zero-filled series
# ---------------------------------------------------------------------------
def test_usage_detail_totals_breakdown_and_series(client, superuser_token, usage_user):
    uid = usage_user["user_id"]
    r = client.get(f"/superuser/usage/users/{uid}", headers=_h(superuser_token))
    assert r.status_code == 200, r.text
    data = r.json()

    assert data["user_id"] == uid
    assert data["username"] == usage_user["username"]

    # Lifetime totals (incl. the 120-day-old row).
    assert data["calls"] == 7
    assert data["responses"] == 6
    assert data["errors"] == 1
    assert data["error_rate"] == round(1 / 7, 4)
    assert data["first_used"] is not None
    assert data["last_used"] is not None
    assert data["window_days"] == 90, "the admin chart window is 90 days"

    # Per-template breakdown, most-used first: TPL_A 6 calls (5 ok + 1 error),
    # TPL_B 1 call.
    assert [t["template_id"] for t in data["templates"]] == [TPL_A, TPL_B]
    tpl_a, tpl_b = data["templates"]
    assert (tpl_a["calls"], tpl_a["responses"], tpl_a["errors"]) == (6, 5, 1)
    assert (tpl_b["calls"], tpl_b["responses"], tpl_b["errors"]) == (1, 1, 0)

    # Per-tool breakdown: list_items 4, then the three 1-call tools (ties by
    # name asc: ancient_tool, create_item, query_thing).
    tools = data["tools"]
    assert [t["tool_name"] for t in tools] == [
        "list_items", "ancient_tool", "create_item", "query_thing"]
    assert (tools[0]["calls"], tools[0]["responses"], tools[0]["errors"]) == (4, 3, 1)

    # The daily series: 90 slots, oldest -> newest, zero-filled.
    series = data["series"]
    assert len(series) == 90
    assert series[-1] == 5, "the five calls made today land on the last slot"
    assert series[84] == 1, "today-5 days is slot 84 of the 90-slot window"
    assert sum(series) == 6, "the 120-day-old row is OUTSIDE the 90-day window"
    assert all(v == 0 for i, v in enumerate(series) if i not in (84, 89)), \
        "every other day is a zero slot, not a missing slot"


def test_usage_detail_top_tools_is_capped_and_ordered(client, superuser_token, toplist_user):
    r = client.get(f"/superuser/usage/users/{toplist_user['user_id']}",
                   headers=_h(superuser_token))
    assert r.status_code == 200, r.text
    data = r.json()

    from api.mcp_endpoints import ADMIN_USAGE_TOP_TOOLS

    assert data["calls"] == sum(range(1, 13)), "lifetime counts every row"
    tools = data["tools"]
    assert len(tools) == ADMIN_USAGE_TOP_TOOLS, "the top list is capped"
    assert [t["tool_name"] for t in tools] == [f"tool_{i:02d}" for i in range(11, 1, -1)], \
        "most-used first"
    assert tools[0]["calls"] == 12
    assert tools[-1]["calls"] == 3
    assert all(t["errors"] == 0 and t["responses"] == t["calls"] for t in tools)


def test_usage_detail_unknown_user_404(client, superuser_token):
    r = client.get("/superuser/usage/users/99999999", headers=_h(superuser_token))
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# Window guard: the admin 90-day window is SEPARATE — the end-user card
# window stays fixed at 30 days (My MCP Servers stats block untouched).
# ---------------------------------------------------------------------------
def test_admin_window_is_separate_from_the_end_user_window():
    from api.mcp_endpoints import ADMIN_USAGE_WINDOW_DAYS, USAGE_WINDOW_DAYS

    assert USAGE_WINDOW_DAYS == 30, "the end-user window is fixed at 30 days"
    assert ADMIN_USAGE_WINDOW_DAYS == 90, "the admin drill-down window is 90 days"
