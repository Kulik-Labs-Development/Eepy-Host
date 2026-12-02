"""Signed file URLs - the generic signed-URL + metadata primitive.

Mints a short-lived HMAC-signed bearer token whose payload identifies the
template, the user, the asset, and the original filename. The token never
carries file bytes or upstream URLs - only the identifiers. The public route
in mcp_endpoints.py verifies the token, loads that user's own active config,
fetches the asset from upstream, and streams the bytes.
"""

import base64
import hashlib
import hmac
import json
import time

from auth import SECRET_KEY

_TTL_S = 900  # 15 minutes


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes | None:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception:
        return None


def mint_token(template_id: str, user_id: int, asset_id: str, filename: str, ttl: int = _TTL_S) -> str:
    """Mint a signed token for a user's asset. TTL defaults to 15 minutes."""
    payload = {
        "t": template_id,
        "u": int(user_id),
        "a": asset_id,
        "n": filename or "",
        "exp": int(time.time()) + ttl,
    }
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(SECRET_KEY.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).digest()
    return f"{body}.{_b64url(sig)}"


def verify_token(token: str) -> dict | None:
    """Verify a signed token. Returns the payload dict, or None if invalid or expired."""
    try:
        body, sig = str(token).rsplit(".", 1)
    except ValueError:
        return None
    expected = _b64url(hmac.new(SECRET_KEY.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        return None
    raw = _b64url_decode(body)
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    t, u, a, exp = payload.get("t"), payload.get("u"), payload.get("a"), payload.get("exp")
    if not (isinstance(t, str) and type(u) is int and isinstance(a, str) and type(exp) is int):
        return None
    if exp < int(time.time()):
        return None
    return payload
