"""Premium flag on an account (Admin Panel merge, Max 12-13 23:45).

The Admin Panel's "User Directory" and "Per-User Usage History" sections were
MERGED into one: the directory rows now carry the lifetime usage aggregates,
the premium marker rides those rows, and the drill-down holds the toggle.
Covered here:

- POST /superuser/users/{user_id}/premium — 401 anonymous, 403 regular user,
  200 superuser (role enforcement is server-side, like every /superuser/*
  route), 404 for an unknown user, and SET (not blind-flip) semantics: sending
  the wanted state twice lands on that state.
- users.is_premium — the column exists on the model with a FALSE default
  (a new account is a plain user) and the idempotent schema-sync rolls it
  forward onto existing installs.
- The merged row payload — GET /superuser/usage/users carries `is_premium` on
  EVERY row (the merged directory rows read it), the drill-down detail carries
  it too, and it flips when the superuser toggles.
"""

import inspect
import random

import pytest

from database import SessionLocal, User, UserRole


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _signup(client, prefix: str) -> tuple[str, str]:
    username = f"{prefix}{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": "premium-password-1"})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "premium-password-1"})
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


@pytest.fixture(scope="module")
def superuser_token(client):
    token, username = _signup(client, "premiumadmin")
    _promote(username)
    return token


@pytest.fixture(scope="module")
def plain_token(client):
    token, _username = _signup(client, "premiumplain")
    return token


@pytest.fixture(scope="module")
def target(client):
    """The account the toggle acts on."""
    _token, username = _signup(client, "premiumtarget")
    return {"username": username, "user_id": _user_id(username)}


def _row(client, superuser_token, username: str) -> dict:
    r = client.get("/superuser/usage/users", headers=_h(superuser_token))
    assert r.status_code == 200, r.text
    for row in r.json():
        if row["username"] == username:
            return row
    raise AssertionError(f"{username} missing from the usage rows")


# ---------------------------------------------------------------------------
# Role enforcement — server-side, like every other /superuser/* route
# ---------------------------------------------------------------------------
def test_premium_route_enforces_role_server_side(client, superuser_token, plain_token, target):
    uid = target["user_id"]

    # Anonymous: 401.
    assert client.post(f"/superuser/users/{uid}/premium", json={"is_premium": True}).status_code == 401

    # Regular user: 403 (the frontend gating is cosmetic; the dependency is the
    # boundary — a normal user must never flag another account).
    r = client.post(f"/superuser/users/{uid}/premium", json={"is_premium": True}, headers=_h(plain_token))
    assert r.status_code == 403, r.text

    # Superuser: 200.
    r = client.post(f"/superuser/users/{uid}/premium", json={"is_premium": True}, headers=_h(superuser_token))
    assert r.status_code == 200, r.text

    # Unknown user: 404 (and never a silent 200).
    r = client.post("/superuser/users/99999999/premium", json={"is_premium": True},
                    headers=_h(superuser_token))
    assert r.status_code == 404, r.text


def test_premium_route_sets_the_flag_and_reports_it(client, superuser_token, target):
    uid = target["user_id"]

    on = client.post(f"/superuser/users/{uid}/premium", json={"is_premium": True},
                     headers=_h(superuser_token))
    assert on.status_code == 200, on.text
    assert on.json() == {"user_id": uid, "username": target["username"], "is_premium": True}

    off = client.post(f"/superuser/users/{uid}/premium", json={"is_premium": False},
                      headers=_h(superuser_token))
    assert off.status_code == 200, off.text
    assert off.json()["is_premium"] is False

    # SET semantics, not a blind flip: repeating the same state is a no-op.
    again = client.post(f"/superuser/users/{uid}/premium", json={"is_premium": False},
                        headers=_h(superuser_token))
    assert again.json()["is_premium"] is False

    # A body-less request means "mark premium" (the drill-down always sends the
    # wanted state explicitly).
    bare = client.post(f"/superuser/users/{uid}/premium", headers=_h(superuser_token))
    assert bare.status_code == 200, bare.text
    assert bare.json()["is_premium"] is True

    # Leave the account plain for the payload tests below.
    client.post(f"/superuser/users/{uid}/premium", json={"is_premium": False},
                headers=_h(superuser_token))


# ---------------------------------------------------------------------------
# The column: exists, defaults FALSE, rolls forward on existing installs
# ---------------------------------------------------------------------------
def test_premium_column_defaults_false_on_a_new_account(client):
    _token, username = _signup(client, "premiumfresh")
    uid = _user_id(username)

    db = SessionLocal()
    try:
        u = db.query(User).filter(User.id == uid).first()
        assert u is not None
        assert u.is_premium is False, "a brand-new account is a plain user"
    finally:
        db.close()

    # The model declares it NOT NULL with a Python-side False default, so
    # create_all (fresh installs) and the roll-forward agree.
    col = User.__table__.columns["is_premium"]
    assert col.nullable is False
    assert col.default.arg is False


def test_schema_sync_rolls_the_column_forward():
    """The idempotent ADD COLUMN pattern carries is_premium onto existing DBs
    (and DEFAULT FALSE keeps every pre-existing account a plain user)."""
    import main

    src = inspect.getsource(main.sync_database_schema)
    assert '"is_premium"' in src, "the users roll-forward must add is_premium"
    assert "BOOLEAN DEFAULT FALSE NOT NULL" in src


# ---------------------------------------------------------------------------
# The merged row payload: is_premium rides EVERY directory/usage row
# ---------------------------------------------------------------------------
def test_usage_rows_carry_the_premium_flag(client, superuser_token, target):
    # Every row of the merged payload has the key (the directory renders the
    # chip straight off it) — including the never-toggled accounts.
    r = client.get("/superuser/usage/users", headers=_h(superuser_token))
    assert r.status_code == 200, r.text
    rows = r.json()
    assert rows, "the merged section lists every user"
    assert all("is_premium" in row for row in rows)
    assert all(isinstance(row["is_premium"], bool) for row in rows)

    # The merged row still carries the immediate stats the rows render inline.
    row = _row(client, superuser_token, target["username"])
    for key in ("user_id", "username", "email", "role", "calls", "responses",
                "errors", "error_rate", "last_used", "is_premium"):
        assert key in row, f"the merged row is missing {key}"

    # Flip it through the toggle and watch the row follow.
    assert row["is_premium"] is False
    client.post(f"/superuser/users/{target['user_id']}/premium", json={"is_premium": True},
                headers=_h(superuser_token))
    assert _row(client, superuser_token, target["username"])["is_premium"] is True

    # ... and the drill-down detail carries it too (the chip + the toggle live
    # in the drill-down header).
    d = client.get(f"/superuser/usage/users/{target['user_id']}", headers=_h(superuser_token))
    assert d.status_code == 200, d.text
    assert d.json()["is_premium"] is True

    client.post(f"/superuser/users/{target['user_id']}/premium", json={"is_premium": False},
                headers=_h(superuser_token))
    assert _row(client, superuser_token, target["username"])["is_premium"] is False
