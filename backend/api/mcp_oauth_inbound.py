"""Inbound MCP OAuth: Eepy Host as the authorization server for MCP clients.

The native MCP endpoint (POST /api/mcp/mcp) is a spec-compliant MCP OAuth
protected resource, so an OAuth-capable MCP client (Gemini, Claude Desktop,
Cursor, opencode) connects from the bare URL alone:

  1. Discovery: the endpoint 401s with WWW-Authenticate naming the RFC 9728
     protected-resource metadata; that names this authorization server, whose
     RFC 8414 metadata lists the authorize / token / register endpoints.
  2. The client self-registers (RFC 7591 DCR) as a PUBLIC PKCE client - no
     client_id / client_secret is ever entered by anyone (the
     "just provide the URL" contract).
  3. The browser opens /api/mcp/oauth/authorize: the user signs in to their
     OWN eepy account (a backend-served login page - eepy sessions are
     localStorage-based and this redirect lands on the API origin, so the
     dashboard session cannot be reused), approves the client, and is bounced
     back with a code.
  4. The client exchanges the code (PKCE S256) for a short-lived access JWT +
     a rotating refresh token.

The access token is a JWT marked kind="mcp-oauth": it resolves to its owning
user on the MCP proxy / stream / connection-test routes (the same per-user
surface a Tool API Key unlocks) and is rejected everywhere else - the
decode_access_token(..., allow_mcp_oauth) kwarg in auth.py is the single
choke point. Scope v1 is a single "mcp" scope; per-template scopes are a
later extension. The outbound hosted-OAuth layer (api/mcp_oauth.py, where
Eepy is the CLIENT of another provider) is untouched.
"""

import base64
import hashlib
import html
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import func
from sqlalchemy.orm import Session

import auth
from api import mcp_oauth
from database import SessionLocal, User
from models.mcp_models import MCPInboundClient, MCPOAuthRefreshToken

router = APIRouter()
# The app-level RateLimitExceeded handler (main.py) covers these.
limiter = Limiter(key_func=get_remote_address)

# --- constants -------------------------------------------------------------
SCOPE_MCP = "mcp"
KIND_ACCESS = "mcp-oauth"            # access JWTs (rejected by default decode)
KIND_SESSION = "mcp-oauth-session"   # browser cookie between login and consent
KIND_CODE = "mcp-oauth-code"         # one-time authorization code (5 min)
KIND_CTX = "mcp-oauth-ctx"           # signed form context (login/consent CSRF)
ACCESS_TOKEN_EXPIRE = timedelta(minutes=60)
CODE_EXPIRE = timedelta(minutes=5)
CTX_EXPIRE = timedelta(minutes=10)
REFRESH_TTL = timedelta(days=30)
SESSION_COOKIE = "eepy_mcp_oauth"
PRM_PATH = "/api/mcp/.well-known/oauth-protected-resource"
MCP_ENDPOINT_PATH = "/api/mcp/mcp"


def _base() -> str:
    """The canonical public base URL (ONE source of truth, shared with the
    outbound layer: MCP_OAUTH_BASE_URL or https://api.eepy.host)."""
    return mcp_oauth.oauth_base_url()


# --- discovery documents ----------------------------------------------------
def protected_resource_metadata() -> dict:
    """RFC 9728: what this MCP resource is and which AS protects it."""
    base = _base()
    return {
        "resource": f"{base}{MCP_ENDPOINT_PATH}",
        "authorization_servers": [base],
        "scopes_supported": [SCOPE_MCP],
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata() -> dict:
    """RFC 8414: the AS endpoints. Public PKCE clients only."""
    base = _base()
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/api/mcp/oauth/authorize",
        "token_endpoint": f"{base}/api/mcp/oauth/token",
        "registration_endpoint": f"{base}/api/mcp/oauth/register",
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "response_types_supported": ["code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [SCOPE_MCP],
    }


# --- helpers -----------------------------------------------------------------
def _s256(verifier: str) -> str:
    """RFC 7636 S256: BASE64URL(SHA256(ASCII(verifier))), unpadded."""
    digest = hashlib.sha256(verifier.encode("ascii", "ignore")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _issue_ctx(client_id: str, redirect_uri: str, code_challenge: str, state: str, scope: str) -> str:
    """The signed form context: a short-lived JWT that carries the authorize
    parameters through the login/consent forms (and IS the CSRF token)."""
    return auth.create_access_token(
        {"cid": client_id, "ru": redirect_uri, "cc": code_challenge,
         "state": state or "", "scope": scope, "kind": KIND_CTX},
        CTX_EXPIRE,
    )


def _read_ctx(ctx: str) -> dict | None:
    payload = auth.decode_access_token(ctx)
    if not payload or payload.get("kind") != KIND_CTX:
        return None
    return payload


def _session_payload(request: Request) -> dict | None:
    """The login cookie's JWT payload, or None on any failure."""
    value = request.cookies.get(SESSION_COOKIE, "")
    if not value:
        return None
    payload = auth.decode_access_token(value)
    if not payload or payload.get("kind") != KIND_SESSION:
        return None
    return payload


def _aware(dt: datetime) -> datetime:
    """Columns are plain DateTime: SQLite (and timestamptz-less Postgres)
    round-trip stored values NAIVE even though the writes are aware UTC
    (the models._utcnow convention) - normalize before comparing."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _issue_tokens(db: Session, user: User, client_id: str) -> tuple[str, str]:
    """Mint the (refresh, access) pair for a grant: the refresh token is
    opaque and stored HASHED; the access token is the kind="mcp-oauth" JWT
    that _resolve_scoped_user admits on the MCP routes only."""
    refresh = "mcprt_" + secrets.token_urlsafe(48)
    db.add(MCPOAuthRefreshToken(
        user_id=user.id,
        client_id=client_id,
        token_hash=hashlib.sha256(refresh.encode("utf-8")).hexdigest(),
        expires_at=datetime.now(UTC) + REFRESH_TTL,
    ))
    db.commit()
    access = auth.create_access_token(
        {"sub": user.username, "scope": SCOPE_MCP, "kind": KIND_ACCESS,
         "jti": uuid.uuid4().hex},
        ACCESS_TOKEN_EXPIRE,
    )
    return refresh, access


# --- minimal pages (no external assets; the API origin serves them itself) ---
_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - Eepy Host</title>
<style>
body {{ background:#14121a; color:#e8e4f0; font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; display:flex; min-height:100vh; margin:0; align-items:center; justify-content:center; }}
.panel {{ background:#1d1926; border:2px solid #3a3350; box-shadow:6px 6px 0 #0c0a10; padding:28px 26px; width:360px; }}
h1 {{ font-size:15px; letter-spacing:.12em; text-transform:uppercase; margin:0 0 6px; color:#f2a7c3; }}
p {{ font-size:12px; line-height:1.55; color:#a89fb8; margin:0 0 16px; }}
label {{ display:block; font-size:11px; letter-spacing:.08em; text-transform:uppercase; color:#a89fb8; margin:12px 0 4px; }}
input[type=text], input[type=password] {{ width:100%; box-sizing:border-box; background:#14121a; border:2px solid #3a3350; color:#e8e4f0; font:inherit; font-size:13px; padding:9px 10px; }}
.row {{ display:flex; gap:10px; margin-top:20px; }}
button {{ flex:1; font:inherit; font-size:12px; letter-spacing:.1em; text-transform:uppercase; padding:10px; border:2px solid; cursor:pointer; }}
.blush {{ background:#e2549e; border-color:#e2549e; color:#14121a; }}
.ghost {{ background:transparent; border-color:#3a3350; color:#a89fb8; }}
.err {{ border:2px solid #e2549e; background:#2a1522; color:#f2a7c3; font-size:12px; padding:8px 10px; margin-bottom:14px; }}
code {{ color:#e8e4f0; }}
</style></head>
<body><div class="panel">{body}</div></body></html>
"""


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(title=html.escape(title), body=body))


def _login_body(ctx: str, error: str | None = None) -> str:
    err = f'<div class="err">{html.escape(error)}</div>' if error else ""
    return f"""{err}
<h1>Sign in</h1>
<p>Eepy Host needs to confirm it is you before this client can use the tools you have connected.</p>
<form method="post" action="/api/mcp/oauth/login">
  <input type="hidden" name="ctx" value="{html.escape(ctx)}">
  <label for="id">Username or email</label>
  <input type="text" id="id" name="identifier" autocomplete="username" required>
  <label for="pw">Password</label>
  <input type="password" id="pw" name="password" autocomplete="current-password" required>
  <div class="row"><button type="submit" class="blush">Sign in</button></div>
</form>
<label>4 - how to get here</label>
<p>In Gemini, open "Connect to an MCP server" and drop this link into the MCP Server URL field - that is the only step on your side.</p>
<p><code>{_base()}{MCP_ENDPOINT_PATH}</code></p>
"""


def _consent_body(ctx: str, client_name: str, scope: str) -> str:
    return f"""
<h1>Authorize client</h1>
<p><code>{html.escape(client_name)}</code> is asking to use the tools you have connected to Eepy Host, through its MCP endpoint.</p>
<p>Scope: <code>{html.escape(scope)}</code> - your connected tools only, as your account. Tokens expire on their own; you can disconnect the client at any time.</p>
<form method="post" action="/api/mcp/oauth/consent">
  <input type="hidden" name="ctx" value="{html.escape(ctx)}">
  <div class="row">
    <button type="submit" name="decision" value="deny" class="ghost">Deny</button>
    <button type="submit" name="decision" value="approve" class="blush">Approve</button>
  </div>
</form>"""


def _authorize_url_from_ctx(ctx_payload: dict) -> str:
    """Rebuild the original authorize URL from the signed form context
    (the login page's form cannot carry the client's full query itself)."""
    return "/api/mcp/oauth/authorize?" + urlencode({
        "response_type": "code",
        "client_id": ctx_payload["cid"],
        "redirect_uri": ctx_payload["ru"],
        "code_challenge": ctx_payload["cc"],
        "code_challenge_method": "S256",
        "scope": ctx_payload["scope"],
        "state": ctx_payload.get("state", ""),
    })


# --- RFC 7591: dynamic client registration ----------------------------------
@router.post("/api/mcp/oauth/register")
def register_client(client_metadata: dict):
    """Public PKCE clients only: the client registers itself at connect time,
    which is the piece that makes the whole flow URL-only (nobody enters a
    client id or secret).

    The JSON body is parsed by FastAPI (a malformed body gets the app's
    request-validation 422); a valid object with bad metadata gets the
    RFC 7591 400 invalid_client_metadata shape below.
    """
    body = client_metadata
    if body.get("token_endpoint_auth_method", "none") != "none":
        raise HTTPException(status_code=400, detail="Only public PKCE clients (token_endpoint_auth_method \"none\") are supported.")
    redirect_uris = body.get("redirect_uris") or []
    if not isinstance(redirect_uris, list) or not redirect_uris:
        raise HTTPException(status_code=400, detail="redirect_uris must be a non-empty list of URLs.")
    for uri in redirect_uris:
        if not isinstance(uri, str):
            raise HTTPException(status_code=400, detail="redirect_uris entries must be strings.")
        if uri.startswith("https://"):
            continue
        if uri.startswith("http://"):
            # Loopback redirects for native clients (the MCP spec's local
            # server pattern); anything else must be https.
            host = uri.split("//", 1)[1].split("/", 1)[0].split(":")[0].lower()
            if host not in ("localhost", "127.0.0.1", "[::1]", "::1"):
                raise HTTPException(status_code=400, detail="Non-loopback redirect_uris must be https.")
        else:
            raise HTTPException(status_code=400, detail="redirect_uris must be http(s) URLs.")
    db: Session = SessionLocal()
    try:
        client = MCPInboundClient(
            client_id="mcpoc_" + secrets.token_urlsafe(24),
            client_name=str(body.get("client_name") or "MCP client")[:120],
            redirect_uris=redirect_uris,
            grant_types=[g for g in (body.get("grant_types") or []) if g in ("authorization_code", "refresh_token")]
            or ["authorization_code", "refresh_token"],
            response_types=[r for r in (body.get("response_types") or []) if r == "code"] or ["code"],
            token_endpoint_auth_method="none",
        )
        db.add(client)
        db.commit()
        return JSONResponse(status_code=201, content={
            "client_id": client.client_id,
            "client_name": client.client_name,
            "redirect_uris": client.redirect_uris,
            "grant_types": client.grant_types,
            "response_types": client.response_types,
            "token_endpoint_auth_method": "none",
            "client_id_issued_at": int(datetime.now(UTC).timestamp()),
        })
    finally:
        db.close()


# --- browser legs: authorize / login / consent --------------------------------
@router.get("/api/mcp/oauth/authorize")
def authorize(request: Request):
    q = request.query_params
    if q.get("response_type") != "code":
        raise HTTPException(status_code=400, detail="unsupported_response_type")
    code_challenge = q.get("code_challenge") or ""
    if not code_challenge or q.get("code_challenge_method") != "S256":
        raise HTTPException(status_code=400, detail="PKCE with code_challenge_method=S256 is required")
    scope = q.get("scope") or SCOPE_MCP
    if scope != SCOPE_MCP:
        raise HTTPException(status_code=400, detail="unsupported_scope")
    client_id = q.get("client_id") or ""
    redirect_uri = q.get("redirect_uri") or ""
    db: Session = SessionLocal()
    try:
        client = db.query(MCPInboundClient).filter(MCPInboundClient.client_id == client_id).first()
        if not client:
            raise HTTPException(status_code=401, detail="unknown client_id")
        if redirect_uri not in (client.redirect_uris or []):
            raise HTTPException(status_code=400, detail="unregistered redirect_uri")
        client_name = client.client_name
    finally:
        db.close()
    ctx = _issue_ctx(client_id, redirect_uri, code_challenge, q.get("state") or "", scope)
    session_payload = _session_payload(request)
    if not session_payload:
        return _page("Sign in", _login_body(ctx))
    db: Session = SessionLocal()
    try:
        user = db.query(User).filter(User.username == session_payload.get("sub")).first()
    finally:
        db.close()
    if not user:
        return _page("Sign in", _login_body(ctx, "Your session is stale. Sign in again."))
    return _page("Authorize client", _consent_body(ctx, client_name, scope))


@limiter.limit("10/minute")
@router.post("/api/mcp/oauth/login")
def oauth_login(request: Request, identifier: str = Form(""), password: str = Form(""), ctx: str = Form("")):
    """The API-origin login step (eepy sessions are localStorage-based, so the
    dashboard session is not reusable here). Same identifier rules and
    timing-equalized rejection as /auth/login."""
    ctx_payload = _read_ctx(ctx)
    if not ctx_payload:
        return _page("Sign in", _login_body(ctx, "This sign-in link is no longer valid. Go back to the client and try again."))
    invalid = "Invalid username or password."
    db: Session = SessionLocal()
    try:
        user = db.query(User).filter(
            (func.lower(User.username) == identifier.lower())
            | (func.lower(User.email) == identifier.lower())
        ).first()
        if not user:
            auth.verify_password(password[:72], auth.DUMMY_HASH)
            return _page("Sign in", _login_body(ctx, invalid))
        if not auth.verify_password(password[:72], user.hashed_password):
            return _page("Sign in", _login_body(ctx, invalid))
        session_jwt = auth.create_access_token({"sub": user.username, "kind": KIND_SESSION}, CTX_EXPIRE)
    finally:
        db.close()
    resp = RedirectResponse(_authorize_url_from_ctx(ctx_payload), status_code=302)
    resp.set_cookie(
        SESSION_COOKIE, session_jwt,
        max_age=int(CTX_EXPIRE.total_seconds()),
        httponly=True, samesite="lax",
        secure=_base().startswith("https"),
    )
    return resp


@router.post("/api/mcp/oauth/consent")
def oauth_consent(request: Request, ctx: str = Form(""), decision: str = Form("")):
    ctx_payload = _read_ctx(ctx)
    if not ctx_payload:
        return _page("Authorize client", "<div class=\"err\">This link is no longer valid. Go back to the client and try again.</div>")
    session_payload = _session_payload(request)
    if not session_payload:
        return _page("Sign in", _login_body(_issue_ctx(ctx_payload["cid"], ctx_payload["ru"], ctx_payload["cc"], ctx_payload.get("state", ""), ctx_payload["scope"]), "Sign in to continue."))
    if decision == "deny":
        location = f"{ctx_payload['ru']}?error=access_denied&state={quote(ctx_payload.get('state', ''), safe='')}"
        resp = RedirectResponse(location, status_code=302)
        resp.delete_cookie(SESSION_COOKIE)
        return resp
    if decision != "approve":
        raise HTTPException(status_code=400, detail="decision must be approve or deny")
    code = auth.create_access_token(
        {"sub": session_payload["sub"], "cid": ctx_payload["cid"], "ru": ctx_payload["ru"],
         "cc": ctx_payload["cc"], "scope": ctx_payload["scope"], "kind": KIND_CODE},
        CODE_EXPIRE,
    )
    location = f"{ctx_payload['ru']}?code={quote(code, safe='')}&state={quote(ctx_payload.get('state', ''), safe='')}"
    resp = RedirectResponse(location, status_code=302)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# --- token endpoint ------------------------------------------------------------
@limiter.limit("30/minute")
@router.post("/api/mcp/oauth/token")
def oauth_token(
    request: Request,
    grant_type: str = Form(""),
    code: str = Form(""),
    code_verifier: str = Form(""),
    redirect_uri: str = Form(""),
    client_id: str = Form(""),
    refresh_token: str = Form(""),
):
    if grant_type == "authorization_code":
        return _grant_code(code, code_verifier, redirect_uri, client_id)
    if grant_type == "refresh_token":
        return _grant_refresh(refresh_token)
    return JSONResponse(status_code=400, content={"error": "unsupported_grant_type"})


def _grant_code(code: str, code_verifier: str, redirect_uri: str, client_id: str):
    payload = auth.decode_access_token(code)
    if not payload or payload.get("kind") != KIND_CODE:
        return JSONResponse(status_code=400, content={
            "error": "invalid_grant",
            "error_description": "The authorization code is invalid or expired.",
        })
    if not code_verifier or payload.get("cc") != _s256(code_verifier):
        return JSONResponse(status_code=400, content={
            "error": "invalid_grant",
            "error_description": "PKCE verification failed.",
        })
    if payload.get("ru") != redirect_uri or payload.get("cid") != client_id:
        return JSONResponse(status_code=400, content={
            "error": "invalid_grant",
            "error_description": "The code was issued for a different client or redirect_uri.",
        })
    db: Session = SessionLocal()
    try:
        user = db.query(User).filter(User.username == payload.get("sub")).first()
        if not user:
            return JSONResponse(status_code=400, content={"error": "invalid_grant"})
        client = db.query(MCPInboundClient).filter(MCPInboundClient.client_id == client_id).first()
        if client:
            client.last_used_at = datetime.now(UTC)
        refresh, access = _issue_tokens(db, user, client_id)
        db.commit()
    finally:
        db.close()
    return JSONResponse(content={
        "access_token": access,
        "token_type": "bearer",
        "expires_in": int(ACCESS_TOKEN_EXPIRE.total_seconds()),
        "refresh_token": refresh,
        "scope": SCOPE_MCP,
    })


def _grant_refresh(token: str):
    if not token:
        return JSONResponse(status_code=400, content={"error": "invalid_request"})
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    db: Session = SessionLocal()
    try:
        row = db.query(MCPOAuthRefreshToken).filter(MCPOAuthRefreshToken.token_hash == token_hash).first()
        if not row or row.revoked:
            return JSONResponse(status_code=400, content={
                "error": "invalid_grant",
                "error_description": "The refresh token is not valid (rotated or revoked).",
            })
        if _aware(row.expires_at) < datetime.now(UTC):
            row.revoked = True
            db.commit()
            return JSONResponse(status_code=400, content={
                "error": "invalid_grant",
                "error_description": "The refresh token has expired. Authorize again.",
            })
        user = db.query(User).filter(User.id == row.user_id).first()
        if not user:
            return JSONResponse(status_code=400, content={"error": "invalid_grant"})
        # Strict rotation: using a token retires it; a replay is dead.
        row.revoked = True
        refresh, access = _issue_tokens(db, user, row.client_id)
        db.commit()
    finally:
        db.close()
    return JSONResponse(content={
        "access_token": access,
        "token_type": "bearer",
        "expires_in": int(ACCESS_TOKEN_EXPIRE.total_seconds()),
        "refresh_token": refresh,
        "scope": SCOPE_MCP,
    })
