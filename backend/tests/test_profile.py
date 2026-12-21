"""GET /user/profile - the header's display fields + the premium marker.

The dashboard header renders a "subscription status: free/premium" flag from
is_premium (the users.is_premium directory marker - a label, never a gate).
"""

import random

from database import SessionLocal, User

PASSWORD = "profile-password-1"


def _mk_user(client) -> tuple[str, str]:
    """Sign up + log in a fresh account; returns (username, session JWT)."""
    username = f"profile{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return username, r.json()["access_token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_profile_carries_display_fields_and_free_default(client):
    username, token = _mk_user(client)
    r = client.get("/user/profile", headers=_h(token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["username"] == username
    assert data["email"] == f"{username}@example.com"
    assert data["is_premium"] is False


def test_profile_reflects_the_premium_marker(client):
    username, token = _mk_user(client)
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.username == username).first()
        assert u is not None
        u.is_premium = True
        db.commit()
    finally:
        db.close()
    data = client.get("/user/profile", headers=_h(token)).json()
    assert data["is_premium"] is True
