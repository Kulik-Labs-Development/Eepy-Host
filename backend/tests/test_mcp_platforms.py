"""Platform connections (/api/mcp/platforms) - the overview's
save-as-platform records: CRUD + user scoping (a neighbour's
platforms must never leak into my list, and their rows stay untouchable)."""

import random

PASSWORD = "platform-conn-password-1"


def _mk_user(client) -> str:
    username = f"platconn{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_platforms_requires_auth(client):
    r = client.get("/api/mcp/platforms")
    assert r.status_code == 401


def test_platforms_empty_for_a_fresh_account(client):
    token = _mk_user(client)
    r = client.get("/api/mcp/platforms", headers=_h(token))
    assert r.status_code == 200, r.text
    assert r.json() == []


def test_platform_save_rejects_unknown_key(client):
    token = _mk_user(client)
    r = client.post("/api/mcp/platforms", json={"platform": "not-a-platform"}, headers=_h(token))
    assert r.status_code == 400, r.text


def test_platform_crud_is_user_scoped(client):
    mine = _mk_user(client)
    other = _mk_user(client)

    # Two Claude Desktop connections = two rows (the count is per completed
    # setup, not per distinct platform).
    r = client.post("/api/mcp/platforms", json={"platform": "claude-desktop"}, headers=_h(mine))
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["platform"] == "claude-desktop"
    assert first["display_name"] == "Claude Desktop"  # the label default

    r = client.post(
        "/api/mcp/platforms",
        json={"platform": "claude-desktop", "display_name": "Claude Desktop (work)"},
        headers=_h(mine),
    )
    assert r.status_code == 201, r.text
    second = r.json()

    r = client.post("/api/mcp/platforms", json={"platform": "open-webui"}, headers=_h(mine))
    assert r.status_code == 201, r.text
    third = r.json()

    # A neighbour's save must not appear in my list.
    r = client.post("/api/mcp/platforms", json={"platform": "cursor"}, headers=_h(other))
    assert r.status_code == 201, r.text
    other_row = r.json()

    data = client.get("/api/mcp/platforms", headers=_h(mine)).json()
    assert [d["platform"] for d in data] == ["open-webui", "claude-desktop", "claude-desktop"]  # newest first
    assert [d["display_name"] for d in data] == ["Open WebUI", "Claude Desktop (work)", "Claude Desktop"]

    # Rename (the card's edit path).
    r = client.patch(f"/api/mcp/platforms/{second['id']}", json={"display_name": "Claude (work)"}, headers=_h(mine))
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Claude (work)"

    # The neighbour's row is invisible AND untouchable from my token.
    assert [d["platform"] for d in client.get("/api/mcp/platforms", headers=_h(other)).json()] == ["cursor"]
    assert client.delete(f"/api/mcp/platforms/{second['id']}", headers=_h(other)).status_code == 404
    assert client.patch(f"/api/mcp/platforms/{third['id']}", json={"display_name": "x"}, headers=_h(other)).status_code == 404

    # Delete (the card's remove path) + the row is gone from the count.
    assert client.delete(f"/api/mcp/platforms/{first['id']}", headers=_h(mine)).status_code == 200
    data = client.get("/api/mcp/platforms", headers=_h(mine)).json()
    assert [d["id"] for d in data] == [third["id"], second["id"]]
    assert client.delete(f"/api/mcp/platforms/{other_row['id']}", headers=_h(mine)).status_code == 404
