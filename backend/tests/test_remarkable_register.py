"""Remarkable server-side register (12-12): the form field takes the one-time
code and the host exchanges it for a device token on the server (stored
through the normal Fernet path), so no local machine is involved; a value
that is already a token (the saved JSON form or a raw JWT) is passed
through untouched, with no network call."""

import json
import random

import api.mcp_endpoints as m
from utils.crypto import decrypt_credentials


def _user(client):
    """A fresh signed-in user (the rate limiter resets per test)."""
    username = f"rmtest{random.randint(100000, 999999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": "rm-password-1"})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "rm-password-1"})
    assert r.status_code == 200, r.text
    return {"token": r.json()["access_token"], "username": username}


def _register(client, token, creds):
    return client.post(
        "/api/mcp/config/register",
        headers={"Authorization": f"Bearer {token}"},
        json={"template_id": "remarkable", "credentials_json": creds},
    )


def _creds(username: str) -> dict:
    from database import SessionLocal, User
    from models.mcp_models import UserMCPConfig

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        row = (
            db.query(UserMCPConfig)
            .filter(UserMCPConfig.owner_id == user.id, UserMCPConfig.template_name == "remarkable")
            .first()
        )
        if row:
            db.expunge(row)
        assert row is not None, "no remarkable config row was stored"
        return decrypt_credentials(row.credentials_json)
    finally:
        db.close()


class _Resp:
    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.text = text


def _no_network(monkeypatch):
    """Passthrough paths must never touch the network."""
    def boom(url, json=None, timeout=None):
        raise AssertionError("httpx.post called on a passthrough path")
    monkeypatch.setattr(m.httpx, "post", boom)


def test_register_code_is_exchanged_to_token(client, monkeypatch):
    monkeypatch.setattr(m.httpx, "post",
                        lambda url, json=None, timeout=None: _Resp(200, "device-token-123"))
    u = _user(client)
    r = _register(client, u["token"], {"REMARKABLE_TOKEN": "one-time-code-abc"})
    assert r.status_code == 200, r.text
    stored = _creds(u["username"])["REMARKABLE_TOKEN"]
    # The stored value is the token JSON (the ~/.rmapi wire form), not the code.
    assert json.loads(stored) == {"devicetoken": "device-token-123", "usertoken": ""}


def test_register_expired_code_is_rejected(client, monkeypatch):
    monkeypatch.setattr(m.httpx, "post", lambda url, json=None, timeout=None: _Resp(400, ""))
    u = _user(client)
    r = _register(client, u["token"], {"REMARKABLE_TOKEN": "stale-code"})
    assert r.status_code == 400
    assert "one-time code" in r.json()["detail"].lower()


def test_register_network_error_is_502(client, monkeypatch):
    def boom(url, json=None, timeout=None):
        raise m.httpx.HTTPError("connection refused")
    monkeypatch.setattr(m.httpx, "post", boom)
    u = _user(client)
    r = _register(client, u["token"], {"REMARKABLE_TOKEN": "code-xyz"})
    assert r.status_code == 502


def test_register_saved_token_json_passthrough(client, monkeypatch):
    _no_network(monkeypatch)
    saved = json.dumps({"devicetoken": "already-registered", "usertoken": ""})
    u = _user(client)
    r = _register(client, u["token"], {"REMARKABLE_TOKEN": saved})
    assert r.status_code == 200, r.text
    assert _creds(u["username"])["REMARKABLE_TOKEN"] == saved


def test_register_raw_jwt_passthrough(client, monkeypatch):
    _no_network(monkeypatch)
    jwt_like = "eyJhbGciOiJIUzI1NiJ9.eyJhIjoxfQ.signature"
    u = _user(client)
    r = _register(client, u["token"], {"REMARKABLE_TOKEN": jwt_like})
    assert r.status_code == 200, r.text
    assert _creds(u["username"])["REMARKABLE_TOKEN"] == jwt_like


def test_register_posts_to_device_endpoint(monkeypatch):
    calls = {}

    def fake_post(url, json=None, timeout=None):
        calls["url"] = url
        calls["json"] = json
        calls["timeout"] = timeout
        return _Resp(200, "tok")

    monkeypatch.setattr(m.httpx, "post", fake_post)
    out = m._remarkable_register_code("code-1")
    assert calls["url"] == "https://webapp-prod.cloud.remarkable.engineering/token/json/2/device/new"
    assert calls["json"]["code"] == "code-1"
    assert calls["json"]["deviceDesc"] == "desktop-linux"
    assert len(calls["json"]["deviceID"]) == 36  # a fresh uuid4 per exchange
    assert calls["timeout"] == 30
    assert json.loads(out) == {"devicetoken": "tok", "usertoken": ""}
