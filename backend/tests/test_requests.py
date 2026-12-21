"""Platform requests (/api/requests): any signed-in user submits, the feed
is read-only transparency (everyone sees everyone's requests, newest first,
with the submitter's username), deletion is superuser-only, and the rows die
with the owning account (purge_user_data)."""

import random

from database import SessionLocal, User, UserRole
from models.mcp_models import UserPlatformRequest

PASSWORD = "requests-test-password-1"


def _mk_user(client, prefix: str) -> tuple[str, str]:
    """Sign up + log in a fresh account; returns (username, session JWT)."""
    username = f"{prefix}{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return username, r.json()["access_token"]


def _mk_superuser(client, prefix: str = "reqadm") -> tuple[str, str]:
    """A fresh superuser account (role set directly, the shape other suites use)."""
    username, token = _mk_user(client, prefix)
    db = SessionLocal()
    try:
        db.query(User).filter(User.username == username).first().role = UserRole.SUPERUSER
        db.commit()
    finally:
        db.close()
    return username, token


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _feed_ids(client, token: str) -> list[int]:
    rows = client.get("/api/requests", headers=_h(token)).json()
    return [row["id"] for row in rows]


def test_requires_auth(client):
    assert client.get("/api/requests").status_code == 401
    assert client.post("/api/requests", json={"platform_name": "Nextcloud"}).status_code == 401
    assert client.delete("/api/requests/1").status_code == 401


def test_create_and_appears_in_list_with_submitter(client):
    username, token = _mk_user(client, "reqsub")
    r = client.post("/api/requests", headers=_h(token),
                    json={"platform_name": "Nextcloud", "description": "Sync my files"})
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["platform_name"] == "Nextcloud"
    assert created["description"] == "Sync my files"
    assert "id" in created and "created_at" in created

    # The new row is first in the feed (newest first) and carries the
    # submitter's username from the users join.
    rows = client.get("/api/requests", headers=_h(token)).json()
    assert rows[0]["id"] == created["id"]
    assert rows[0]["platform_name"] == "Nextcloud"
    assert rows[0]["description"] == "Sync my files"
    assert rows[0]["username"] == username


def test_feed_is_shared_across_users(client):
    """Read-only transparency: a second user's request shows up in the
    first user's feed with the second user's name."""
    username_a, token_a = _mk_user(client, "reqfeeda")
    username_b, token_b = _mk_user(client, "reqfeedb")

    r = client.post("/api/requests", headers=_h(token_b), json={"platform_name": "Kopia"})
    assert r.status_code == 201, r.text
    req_id = r.json()["id"]

    rows = client.get("/api/requests", headers=_h(token_a)).json()
    match = [row for row in rows if row["id"] == req_id]
    assert len(match) == 1
    assert match[0]["username"] == username_b


def test_blank_platform_name_is_400(client):
    _, token = _mk_user(client, "reqblank")
    before = len(_feed_ids(client, token))
    for name in ("", "   "):
        r = client.post("/api/requests", headers=_h(token), json={"platform_name": name})
        assert r.status_code == 400, r.text
    # The blank attempts created nothing (feed count unchanged).
    assert len(_feed_ids(client, token)) == before


def test_overlong_description_is_rejected(client):
    _, token = _mk_user(client, "reqlong")
    before = len(_feed_ids(client, token))
    r = client.post("/api/requests", headers=_h(token),
                    json={"platform_name": "Nextcloud", "description": "x" * 2001})
    assert r.status_code == 422, r.text
    assert len(_feed_ids(client, token)) == before


def test_delete_as_regular_user_is_refused(client):
    _, user_token = _mk_user(client, "requser")
    r = client.post("/api/requests", headers=_h(user_token), json={"platform_name": "Kopia"})
    assert r.status_code == 201, r.text
    req_id = r.json()["id"]

    r = client.delete(f"/api/requests/{req_id}", headers=_h(user_token))
    assert r.status_code == 403, r.text
    # The row survived the attempt.
    assert req_id in _feed_ids(client, user_token)


def test_superuser_delete_works(client):
    _, user_token = _mk_user(client, "reqdel")
    r = client.post("/api/requests", headers=_h(user_token), json={"platform_name": "Kopia"})
    assert r.status_code == 201, r.text
    req_id = r.json()["id"]

    _, admin_token = _mk_superuser(client, "reqdeladm")
    r = client.delete(f"/api/requests/{req_id}", headers=_h(admin_token))
    assert r.status_code == 200, r.text
    # Gone from the feed; the submitter's account is untouched (only the row went).
    assert req_id not in _feed_ids(client, admin_token)
    assert client.get("/user/profile", headers=_h(user_token)).status_code == 200

    # An unknown id is a clean 404 for a superuser.
    assert client.delete(f"/api/requests/{req_id}", headers=_h(admin_token)).status_code == 404


def test_purged_account_loses_its_requests(client):
    """purge_user_data deletes the account's request rows with the account."""
    username, token = _mk_user(client, "reqpurge")
    r = client.post("/api/requests", headers=_h(token),
                    json={"platform_name": "Nextcloud", "description": "purge wiring check"})
    assert r.status_code == 201, r.text
    req_id = r.json()["id"]

    r = client.post("/auth/delete-account", headers=_h(token),
                    json={"password": PASSWORD, "confirm": "DELETE"})
    assert r.status_code == 200, r.text

    db = SessionLocal()
    try:
        assert db.query(UserPlatformRequest).filter(UserPlatformRequest.id == req_id).first() is None
        assert db.query(User).filter(User.username == username).first() is None
    finally:
        db.close()
