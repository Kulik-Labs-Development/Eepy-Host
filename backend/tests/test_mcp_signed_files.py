"""Tests for the signed-URL primitive (signed_files.py) + its route + interception.

The wrapper is the platform-minted short-lived signed URL: {url, size, filename}
JSON for an Immich download_original result, served by /api/mcp/asset/{token}.
The route only serves that user's OWN files (tenancy = verified signed payload).
Base64 content stays the full-fidelity path and is NOT rewritten.
"""

import json
import random
from types import SimpleNamespace

import pytest

from api import mcp_endpoints, mcp_stream, signed_files

# Distinct from the module-scope fakes — the immich seed + a registered user
# provide the fixture state.
ASSET_ID = "99ab4f82-eb19-4572-b428-fbe3cfd0dcfa"


def _h(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }


def _call(client, token: str, name: str, arguments: dict | None = None, rid: int = 1):
    payload = {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
               "params": {"name": name, "arguments": arguments or {}}}
    return client.post("/api/mcp/mcp", json=payload, headers=_h(token))


@pytest.fixture(scope="module")
def immich_user(client):
    """A registered user with the immich template connected (JWT + user id)."""
    from database import SessionLocal, User

    username = f"sigtest{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username,
        "email": f"{username}@example.com",
        "password": "bridge-password-1",
    })
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": "bridge-password-1"})
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]

    r = client.post("/api/mcp/config/register",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"template_id": "immich", "credentials_json": {
                        "IMMICH_BASE_URL": "https://immich.test/",
                        "IMMICH_API_KEY": "test-key",
                    }})
    assert r.status_code == 200, r.text

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        assert user is not None
        yield {"token": token, "user_id": user.id, "username": username}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Token mint/verify
# ---------------------------------------------------------------------------

def test_mint_verify_round_trip():
    token = signed_files.mint_token("immich", 42, "asset-1", "photo.jpg")
    payload = signed_files.verify_token(token)
    assert payload is not None
    assert payload["t"] == "immich"
    assert payload["u"] == 42
    assert payload["a"] == "asset-1"
    assert payload["n"] == "photo.jpg"


def test_verify_tamper_reject():
    token = signed_files.mint_token("immich", 42, "asset-1", "photo.jpg")
    body, _sig = token.rsplit(".", 1)
    # Flip the first character of the payload body — signature must not match.
    flipped = ("A" if body[0] != "A" else "B") + body[1:]
    assert signed_files.verify_token(f"{flipped}.{_sig}") is None


def test_verify_expiry_reject():
    token = signed_files.mint_token("immich", 42, "asset-1", "photo.jpg", ttl=-1)
    assert signed_files.verify_token(token) is None


# ---------------------------------------------------------------------------
# Route (fake upstream)
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status, body, headers):
        self.status_code = status
        self._body = body
        self.headers = headers

    async def aiter_bytes(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i:i + n]

    async def aclose(self):
        pass


class _FakeAsyncClient:
    def __init__(self, record, status, body, headers):
        self._record = record
        self._status = status
        self._body = body
        self._headers = headers

    def build_request(self, method, url, headers=None, **kwargs):
        self._record(url, headers)
        return {"method": method, "url": url, "headers": headers}

    async def send(self, request, stream=False, **kwargs):
        return _FakeResponse(self._status, self._body, self._headers)

    async def aclose(self):
        pass


def _fake_httpx(monkeypatch, status, body, headers):
    recorded = {}

    def record(url, headers_):
        recorded["url"] = url
        recorded["headers"] = headers_

    import httpx as real_httpx
    fake = SimpleNamespace(
        AsyncClient=lambda **kw: _FakeAsyncClient(record, status, body, headers),
        HTTPError=real_httpx.HTTPError,
    )
    monkeypatch.setattr(mcp_endpoints, "httpx", fake)
    return recorded


def test_route_200(client, immich_user, monkeypatch):
    body = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    headers = {"content-type": "image/jpeg", "content-length": str(len(body))}
    recorded = _fake_httpx(monkeypatch, 200, body, headers)

    token = signed_files.mint_token("immich", immich_user["user_id"], "asset-1", "photo.jpg")
    r = client.get(f"/api/mcp/asset/{token}")

    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("image/jpeg")
    assert r.headers["content-disposition"] == 'attachment; filename="photo.jpg"'
    assert r.headers["content-length"] == str(len(body))
    assert r.content == body
    assert recorded["url"] == "https://immich.test/api/assets/asset-1/original"
    assert recorded["headers"] == {"x-api-key": "test-key"}


def test_route_410_tampered(client):
    r = client.get("/api/mcp/asset/not-a-valid-token")
    assert r.status_code == 410, r.text


def test_route_410_expired(client):
    token = signed_files.mint_token("immich", 42, "asset-1", "photo.jpg", ttl=-1)
    r = client.get(f"/api/mcp/asset/{token}")
    assert r.status_code == 410, r.text


def test_route_404_unknown_template(client, immich_user):
    token = signed_files.mint_token("other", immich_user["user_id"], "asset-1", "photo.jpg")
    r = client.get(f"/api/mcp/asset/{token}")
    assert r.status_code == 404, r.text


def test_route_404_unknown_user(client):
    token = signed_files.mint_token("immich", 999999, "asset-1", "photo.jpg")
    r = client.get(f"/api/mcp/asset/{token}")
    assert r.status_code == 404, r.text


def test_route_404_upstream_404(client, immich_user, monkeypatch):
    _fake_httpx(monkeypatch, 404, b"", {})
    token = signed_files.mint_token("immich", immich_user["user_id"], "asset-1", "photo.jpg")
    r = client.get(f"/api/mcp/asset/{token}")
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# Interception (rewrite)
# ---------------------------------------------------------------------------

def test_interception_url_mode(client, immich_user, monkeypatch):
    envelope = json.dumps({"result": {
        "id": ASSET_ID,
        "original_url": f"https://immich.test/api/assets/{ASSET_ID}/original",
        "original_file_name": "IMG_3746.JPG",
        "mime_type": "image/jpeg",
        "file_size": 1992348,
    }})

    async def fake_bridge_call(user, template, creds, tool_name, arguments):
        return (envelope, False)

    monkeypatch.setattr(mcp_stream.mcp_bridge, "bridge_call", fake_bridge_call)

    r = _call(client, immich_user["token"], "immich__immich_assets_download_original",
              {"id": ASSET_ID})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False
    parsed = json.loads(result["content"][0]["text"])
    assert set(parsed.keys()) == {"url", "size", "filename"}
    assert parsed["url"].startswith("https://api.eepy.host/api/mcp/asset/")
    assert parsed["filename"] == "IMG_3746.JPG"
    assert parsed["size"] == 1992348
    token = parsed["url"].rsplit("/", 1)[1]
    payload = signed_files.verify_token(token)
    assert payload is not None
    assert payload["a"] == ASSET_ID
    assert payload["u"] == immich_user["user_id"]


def test_interception_base64_untouched(client, immich_user, monkeypatch):
    async def fake_bridge_call(user, template, creds, tool_name, arguments):
        return ("aGVsbG8gd29ybGQ=", False)

    monkeypatch.setattr(mcp_stream.mcp_bridge, "bridge_call", fake_bridge_call)

    r = _call(client, immich_user["token"], "immich__immich_assets_download_original",
              {"id": ASSET_ID})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False
    assert result["content"][0]["text"] == "aGVsbG8gd29ybGQ="
