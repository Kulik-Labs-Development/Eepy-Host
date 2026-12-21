"""GET /api/mcp/templates/list: the card / info-page data path.

The superuser-curated is_certified flag (the "Eepy Certified" badge) rides
the response - NO seed template starts certified, so every named template
reports false until a superuser curates one.
"""

import random

from database import SessionLocal
from models.mcp_models import MCPTemplate

PASSWORD = "tmpl-list-password-1"


def _mk_user(client) -> str:
    username = f"tmplist{random.randint(10000, 99999)}"
    r = client.post("/auth/signup", json={
        "username": username, "email": f"{username}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_template_list_carries_is_certified_false(client):
    """No seed starts certified: the named templates report false."""
    token = _mk_user(client)
    rows = client.get("/api/mcp/templates/list", headers=_h(token)).json()
    assert rows, "the approved library should not be empty"
    by_id = {row["id"]: row for row in rows}
    for tpl in ("happyfox", "ebay"):
        assert tpl in by_id, f"{tpl} should be an approved template"
        assert by_id[tpl]["is_certified"] is False


def test_is_certified_flips_with_the_row(client):
    """The flag is a plain per-template column a superuser curates: flip one
    row and the response follows; the other templates are untouched."""
    token = _mk_user(client)
    db = SessionLocal()
    try:
        row = db.query(MCPTemplate).filter(MCPTemplate.id == "happyfox").first()
        assert row is not None
        row.is_certified = True
        db.commit()
    finally:
        db.close()
    try:
        rows = client.get("/api/mcp/templates/list", headers=_h(token)).json()
        by_id = {r["id"]: r for r in rows}
        assert by_id["happyfox"]["is_certified"] is True
        assert by_id["ebay"]["is_certified"] is False
    finally:
        # Restore: curation is a human decision, not a test fixture.
        db = SessionLocal()
        try:
            db.query(MCPTemplate).filter(MCPTemplate.id == "happyfox").update(
                {"is_certified": False}, synchronize_session=False)
            db.commit()
        finally:
            db.close()


def test_premium_derivation_data_path_unchanged(client):
    """The card's premium marker (now the cyan P badge chip) is derived
    FRONTEND-side as `runtime === 'mcp-server' && !hosted` (the sidecar
    class). Those two response fields are the badge's data path - the flag
    logic is untouched by the badge swap."""
    token = _mk_user(client)
    by_id = {row["id"]: row for row in client.get("/api/mcp/templates/list", headers=_h(token)).json()}

    # A sidecar template: the premium derivation is true.
    assert by_id["happyfox"]["runtime"] == "mcp-server"
    assert not by_id["happyfox"]["hosted"]

    # A hosted template: the derivation is false (hosted), same runtime.
    assert by_id["cloudflare"]["runtime"] == "mcp-server"
    assert by_id["cloudflare"]["hosted"] is True
