"""GET /api/mcp/usage/summary - the overview's "Eepy API calls, over 30
days" stat: the account's mcp_usage_events sum over the fixed 30-day
window (every template + instance). Rows outside the window are excluded,
and other users' rows must never leak into the total."""

import random
from datetime import UTC, datetime, timedelta

from database import SessionLocal, User
from models.mcp_models import MCPUsageEvent

PASSWORD = "usage-summary-password-1"


def _mk_user(client) -> tuple[str, str]:
    username = f"usummary{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return username, r.json()["access_token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _user_id(username: str) -> int:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.username == username).first()
        assert u is not None, f"{username} not found"
        return u.id
    finally:
        db.close()


def _seed_events(owner_id: int, rows: list[tuple[str, bool, int]]) -> None:
    """rows = (template_id, ok, days_ago)."""
    db = SessionLocal()
    try:
        for template_id, ok, days_ago in rows:
            db.add(MCPUsageEvent(
                user_id=owner_id,
                template_id=template_id,
                tool_name="probe",
                ok=ok,
                latency_ms=5,
                created_at=datetime.now(UTC) - timedelta(days=days_ago),
            ))
        db.commit()
    finally:
        db.close()


def test_usage_summary_empty_for_a_fresh_account(client):
    _, token = _mk_user(client)
    r = client.get("/api/mcp/usage/summary", headers=_h(token))
    assert r.status_code == 200, r.text
    assert r.json() == {"calls": 0, "responses": 0, "errors": 0, "last_used": None}


def test_usage_summary_windows_30_days_and_scopes_to_user(client):
    mine_name, token = _mk_user(client)
    other_name, _ = _mk_user(client)
    _seed_events(_user_id(mine_name), [
        ("steam", True, 0),
        ("spotify", True, 10),
        ("spotify", False, 29),
        ("steam", True, 31),  # outside the 30-day window: excluded
    ])
    # A neighbour's traffic must not show up in my total.
    _seed_events(_user_id(other_name), [("steam", True, 0)] * 5)

    data = client.get("/api/mcp/usage/summary", headers=_h(token)).json()
    assert data["calls"] == 3
    assert data["responses"] == 2
    assert data["errors"] == 1
    assert data["last_used"] is not None
