"""Self-service account deletion: POST /auth/delete-account.

A user can erase their OWN account and every row they own (MCP configs with
their encrypted credentials, Tool API Keys, sidecar tracking rows, template
requests) — but only with a session JWT, their re-entered password, and the
literal confirmation string DELETE.

The teardown itself is the shared `main.purge_user_data()` helper, which the
superuser delete route (DELETE /superuser/users/{user_id}) also calls; the last
block below is the regression guard that the refactor left that route's
observable behaviour untouched.
"""

import hashlib
import random

import pytest

from auth import decode_access_token
from database import SessionLocal, User, UserRole
from models.mcp_models import (
    MCPSidecar,
    MCPTemplateRequest,
    MCPUsageEvent,
    MCPUserToolKey,
    UserMCPConfig,
    UserPlatformRequest,
    UserRequestComment,
)
from utils.crypto import encrypt_secret

PASSWORD = "delete-password-1"


def _mk_user(client, prefix: str, password: str = PASSWORD) -> tuple[str, str]:
    """Sign up + log in a fresh account; returns (username, session JWT)."""
    username = f"{prefix}{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": password})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return username, r.json()["access_token"]


def _signup(client, prefix: str, password: str = PASSWORD) -> str:
    return _mk_user(client, prefix, password)[1]


def _mk_superuser(client) -> str:
    """A fresh superuser session JWT (same shape as the other suites use)."""
    token = _signup(client, "selfdeladm")
    username = decode_access_token(token)["sub"]
    db = SessionLocal()
    try:
        db.query(User).filter(User.username == username).first().role = UserRole.SUPERUSER
        db.commit()
    finally:
        db.close()
    return token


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


def _seed_tool_key(owner_id: int, plaintext: str) -> None:
    """Insert an ACTIVE Tool API Key row straight into the DB.

    POST /api/mcp/api-keys refuses to mint a key until the account has at least
    one integration connected; these tests are about what happens to the KEY,
    not about that gate, so the row is seeded directly (same trick
    test_security_audit.py uses).
    """
    db = SessionLocal()
    try:
        db.add(MCPUserToolKey(
            owner_id=owner_id,
            key_hash=hashlib.sha256(plaintext.encode("utf-8")).hexdigest(),
            key_prefix=plaintext[:8],
        ))
        db.commit()
    finally:
        db.close()


def _capture_kills(monkeypatch) -> list[tuple[int, str]]:
    """Replace the bridge's teardown with a capture list (no real sidecars)."""
    from api import mcp_bridge

    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(
        mcp_bridge, "kill_instances_for_user",
        lambda user_id, template_id: calls.append((user_id, template_id)) or 0)
    return calls


# ---------------------------------------------------------------------------
# Rejections: confirmation string, password, credential class, role
# ---------------------------------------------------------------------------
class TestRejections:
    def test_wrong_password_returns_401(self, client):
        token = _signup(client, "selfdelpw")
        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": "not-the-password", "confirm": "DELETE"})
        assert r.status_code == 401, r.text
        # ...and the account survived it.
        assert client.get("/user/profile", headers=_h(token)).status_code == 200

    @pytest.mark.parametrize("confirm", ["delete", "Delete", "DELETE ", "deleted", "", "DELETED"])
    def test_confirm_mismatch_returns_422(self, client, confirm):
        """The confirmation is the literal, case-sensitive string DELETE."""
        token = _signup(client, "selfdelcf")
        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": PASSWORD, "confirm": confirm})
        assert r.status_code == 422, r.text
        assert client.get("/user/profile", headers=_h(token)).status_code == 200

    def test_missing_fields_return_422(self, client):
        token = _signup(client, "selfdelbd")
        assert client.post("/auth/delete-account", headers=_h(token),
                           json={}).status_code == 422
        assert client.post("/auth/delete-account", headers=_h(token),
                           json={"password": PASSWORD}).status_code == 422

    def test_tool_api_key_bearer_is_rejected(self, client):
        """A Tool API Key must NEVER be able to delete an account: the route is
        session-JWT-only (Depends(get_current_user)), so an eekey_ bearer is
        rejected before the body is even looked at."""
        username, token = _mk_user(client, "selfdelkey")
        eekey = "eekey_selfdelete bearer must not work"
        _seed_tool_key(_user_id(username), eekey)

        r = client.post("/auth/delete-account", headers=_h(eekey),
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code in (401, 403), r.text
        # The account and its key are both still there.
        assert client.get("/user/profile", headers=_h(token)).status_code == 200
        assert client.get("/api/mcp/api-keys", headers=_h(token)).status_code == 200

    def test_no_token_is_rejected(self, client):
        r = client.post("/auth/delete-account",
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code == 401, r.text

    def test_superuser_self_delete_returns_400(self, client):
        """Deleting the last superuser would orphan the admin path."""
        token = _mk_superuser(client)
        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code == 400, r.text
        # Still alive.
        assert client.get("/user/profile", headers=_h(token)).status_code == 200


# ---------------------------------------------------------------------------
# Happy path: everything the account owns goes, sidecars die first
# ---------------------------------------------------------------------------
class TestSelfDelete:
    def test_purges_every_row_and_kills_sidecars(self, client, monkeypatch):
        username, token = _mk_user(client, "selfdelown")
        uid = _user_id(username)

        # Two config rows, two different templates: the kill runs once per
        # config row's template, exactly like the admin route always did.
        kill_calls = _capture_kills(monkeypatch)

        db = SessionLocal()
        try:
            victim = db.query(User).filter(User.id == uid).first()
            # The avatar lives in a COLUMN on the user row (base64 data-URI),
            # not on disk — it goes with the row, there is no file to unlink.
            victim.profile_picture = "data:image/png;base64,aGVsbG8="
            db.add(UserMCPConfig(owner_id=uid, template_name="selfdel-tmpl-a",
                                 credentials_json=encrypt_secret("creds-a")))
            db.add(UserMCPConfig(owner_id=uid, template_name="selfdel-tmpl-b",
                                 credentials_json=encrypt_secret("creds-b")))
            db.add(MCPUserToolKey(owner_id=uid, key_hash="b" * 64, key_prefix="bbaabbcc"))
            db.add(MCPSidecar(key=f"{uid}|selfdel-tmpl-a|" + "0" * 64,
                              owner_id=uid, template_id="selfdel-tmpl-a", kind="docker"))
            db.add(MCPTemplateRequest(requester_id=uid, requested_name="selfdel-tmpl-a",
                                      description_purpose="self-delete test row"))
            db.commit()
        finally:
            db.close()

        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code == 200, r.text
        assert r.json() == {"message": "Account deleted."}

        db = SessionLocal()
        try:
            assert db.query(User).filter(User.id == uid).first() is None
            assert db.query(UserMCPConfig).filter(UserMCPConfig.owner_id == uid).count() == 0
            assert db.query(MCPUserToolKey).filter(MCPUserToolKey.owner_id == uid).count() == 0
            assert db.query(MCPSidecar).filter(MCPSidecar.owner_id == uid).count() == 0
            assert db.query(MCPTemplateRequest).filter(MCPTemplateRequest.requester_id == uid).count() == 0
        finally:
            db.close()

        # Every one of the user's config templates got torn down (those sidecars
        # hold their DECRYPTED credentials in the process env).
        assert sorted(kill_calls) == [(uid, "selfdel-tmpl-a"), (uid, "selfdel-tmpl-b")], kill_calls

    def test_avatar_goes_with_the_row(self, client):
        """No avatar file exists to unlink: POST /user/avatar stores a base64
        data-URI in users.profile_picture, so the purge removes it with the row."""
        username, token = _mk_user(client, "selfdelav")

        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000b49444154789c6360000200000500017a5eab3f0000000049454e44ae426082"
        )
        r = client.post("/user/avatar", headers=_h(token),
                        files={"file": ("avatar.png", png, "image/png")})
        assert r.status_code == 200, r.text

        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code == 200, r.text
        # The avatar column is gone because the row it lived on is gone.
        assert client.get("/user/profile", headers=_h(token)).status_code != 200
        db = SessionLocal()
        try:
            assert db.query(User).filter(User.username == username).first() is None
        finally:
            db.close()

    def test_old_jwt_is_rejected_after_deletion(self, client):
        """No token blacklist: invalidation IS the failed `sub` lookup. The old
        JWT stays signed and unexpired, but it no longer resolves to an account.

        NOTE: get_current_user answers an unresolvable sub with 404 "User not
        found" (that dependency's pre-existing behaviour, deliberately left
        alone here), so the assertion is "the token no longer gets through"
        rather than one specific code — the Tool API Key test below is the path
        that answers a clean 401.
        """
        token = _signup(client, "selfdeljwt")
        assert client.get("/user/profile", headers=_h(token)).status_code == 200

        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code == 200, r.text

        r = client.get("/user/profile", headers=_h(token))
        assert r.status_code != 200, r.text
        assert r.status_code in (401, 404), r.text
        # Scoped MCP routes refuse it too (the JWT no longer resolves).
        assert client.post("/api/mcp/config/happyfox/test",
                           headers=_h(token)).status_code in (401, 404)

    def test_deleted_users_tool_key_is_rejected_with_401(self, client):
        """The eekey row is purged with the account, so the key path answers a
        clean 401 instead of resolving a ghost owner."""
        username, token = _mk_user(client, "selfdelkk")
        eekey = "eekey_selfdelete key row must go too"
        _seed_tool_key(_user_id(username), eekey)

        r = client.post("/auth/delete-account", headers=_h(token),
                        json={"password": PASSWORD, "confirm": "DELETE"})
        assert r.status_code == 200, r.text

        db = SessionLocal()
        try:
            assert db.query(MCPUserToolKey).filter(
                MCPUserToolKey.key_hash == hashlib.sha256(eekey.encode()).hexdigest()).count() == 0
        finally:
            db.close()

        # 401: unknown / revoked tool API key.
        r = client.post("/api/mcp/config/happyfox/test", headers=_h(eekey))
        assert r.status_code == 401, r.text


# ---------------------------------------------------------------------------
# Regression: the shared-helper refactor did not change the admin route
# ---------------------------------------------------------------------------
class TestAdminRouteUnchanged:
    def test_admin_delete_messages_and_guards(self, client):
        admin_token = _mk_superuser(client)
        admin_id = _user_id(decode_access_token(admin_token)["sub"])

        # 404 for an unknown id, message unchanged.
        r = client.delete("/superuser/users/999999", headers=_h(admin_token))
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == "User not found"

        # 400 for your own account, message unchanged.
        r = client.delete(f"/superuser/users/{admin_id}", headers=_h(admin_token))
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "You cannot delete your own superuser account"

        # 200 success message unchanged (username echoed, as before).
        victim, _ = _mk_user(client, "selfdeladmin")
        victim_id = _user_id(victim)

        r = client.delete(f"/superuser/users/{victim_id}", headers=_h(admin_token))
        assert r.status_code == 200, r.text
        assert r.json() == {"message": f"User {victim} has been removed from the system"}

        db = SessionLocal()
        try:
            assert db.query(User).filter(User.id == victim_id).first() is None
        finally:
            db.close()

    def test_admin_delete_cascades_requests_comments_and_tenancy(self, client, monkeypatch):
        """The admin path shares purge_user_data(): the account's platform
        request rows, the request comments on them, and at least one other
        dependent table (tool keys + metering rows) all die with the
        account."""
        admin_token = _mk_superuser(client)

        victim, _ = _mk_user(client, "selfdelcasc")
        victim_id = _user_id(victim)
        kill_calls = _capture_kills(monkeypatch)

        db = SessionLocal()
        try:
            req = UserPlatformRequest(user_id=victim_id, platform_name="CascadeCheck")
            db.add(req)
            db.flush()
            cmt = UserRequestComment(request_id=req.id, user_id=victim_id,
                                     body="dies with the account")
            db.add(cmt)
            db.add(MCPUserToolKey(owner_id=victim_id, key_hash="d" * 64, key_prefix="ddccaabbee"))
            db.add(MCPUsageEvent(user_id=victim_id, template_id="selfdel-casc-tmpl",
                                 tool_name="cascade_probe", ok=True, latency_ms=5))
            db.commit()
            req_id = req.id
            cmt_id = cmt.id
        finally:
            db.close()

        r = client.delete(f"/superuser/users/{victim_id}", headers=_h(admin_token))
        assert r.status_code == 200, r.text

        db = SessionLocal()
        try:
            assert db.query(User).filter(User.id == victim_id).first() is None
            assert db.query(UserPlatformRequest).filter(UserPlatformRequest.id == req_id).first() is None
            assert db.query(UserRequestComment).filter(UserRequestComment.id == cmt_id).first() is None
            assert db.query(MCPUserToolKey).filter(MCPUserToolKey.owner_id == victim_id).count() == 0
            assert db.query(MCPUsageEvent).filter(MCPUsageEvent.user_id == victim_id).count() == 0
        finally:
            db.close()

        # No config rows seeded, so no sidecar teardown was due.
        assert kill_calls == []

    def test_admin_delete_refuses_a_non_superuser(self, client):
        victim, victim_token = _mk_user(client, "selfdelns")
        victim_id = _user_id(victim)

        r = client.delete(f"/superuser/users/{victim_id}", headers=_h(victim_token))
        assert r.status_code == 403, r.text
        # The account survived the attempt.
        assert client.get("/user/profile", headers=_h(victim_token)).status_code == 200

    def test_admin_route_still_purges_tenancy_rows(self, client, monkeypatch):
        """The admin path shares purge_user_data(), so it still tears the
        sidecars down per config template (registry capture, not a real spawn)."""
        admin_token = _mk_superuser(client)
        admin_id = _user_id(decode_access_token(admin_token)["sub"])

        victim, _ = _mk_user(client, "selfdeladm2")
        victim_id = _user_id(victim)
        kill_calls = _capture_kills(monkeypatch)

        db = SessionLocal()
        try:
            db.add(UserMCPConfig(owner_id=victim_id, template_name="selfdel-adm-tmpl",
                                 credentials_json=encrypt_secret("adm-creds")))
            db.commit()
        finally:
            db.close()

        r = client.delete(f"/superuser/users/{victim_id}", headers=_h(admin_token))
        assert r.status_code == 200, r.text
        assert kill_calls == [(victim_id, "selfdel-adm-tmpl")], kill_calls

        # The admin themself survived the purge.
        db = SessionLocal()
        try:
            assert db.query(User).filter(User.id == admin_id).first() is not None
        finally:
            db.close()

