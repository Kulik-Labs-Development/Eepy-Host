"""OAuth 2.0 authorization-code + PKCE login for hosted remote MCP templates.

Some templates authenticate against a HOSTED MCP server with a per-user OAuth
token instead of a user-entered API key (Uber / Uber Eats: the upstream has no
self-serve API keys — the user logs in to their own account and we store the
resulting tokens). Flow:

  1. Frontend POSTs /api/mcp/config/{id}/oauth/authorize (session JWT)
     -> {url}. The browser is redirected to the provider's authorize endpoint
     (authorization code + PKCE S256; the state parameter is a short-lived
     server-signed JWT binding user + template + code verifier).
  2. The provider bounces the browser to GET /api/mcp/oauth/callback?code&state.
     The callback is PUBLIC (a browser redirect carries no session) — the state
     JWT IS the authentication for it. The code is exchanged for tokens and the
     token blob is Fernet-encrypted into the user's config row (same table and
     same at-rest guarantees as every other template).
  3. Before every proxied call, ``ensure_fresh_token`` refreshes the access
     token shortly before it expires (offline_access refresh grant). A refresh
     rewrites the blob; the bridge's instance key (a hash of the exact
     credentials) rotates, so the old instance carrying the stale token is
     torn down by the existing per-credential-identity semantics — no bridge
     changes needed. The per-request Bearer header rides the url-instance
     ``headers``/``env_mapping`` machinery (the Cloudflare template shape).

OAuth config lives in the template's ``runtime_config["oauth"]``:

    {
      "authorize_endpoint": "https://auth.example.com/authorize",
      "token_endpoint":     "https://auth.example.com/token",
      "client_id":          "...",               # issued by the provider (admin-managed)
      "client_secret":      "...",               # optional; omit for public (PKCE) clients
      "client_id_field":    "CLIENT_ID",         # optional; read the client_id from the
                                                 # user's stored config (per-tenant apps)
      "discovery_field":    "MCP_URL",           # optional; per-user authorization
                                                 # server: endpoints discovered from
                                                 # the RFC 8414 metadata of the host
                                                 # of the user's stored URL; with
                                                 # "dcr": "per_user" the client comes
                                                 # from a per-user RFC 7591
                                                 # registration (state in the user's
                                                 # credentials blob)
      "resource":           "https://mcp.example.com/mcp",  # optional; sent to the authorize
                                                 # endpoint (RFC 8707 resource indicator)
      "scopes":             "openid offline_access ...",
      "auth_label":         "Provider",          # UI text
      "redirect_uri":       "https://.../api/mcp/oauth/callback"  # optional override
    }

Security notes:
- Endpoints are admin-registered static config (same trust class as the
  bridge's ``url`` templates) and get the same public-https SSRF guard, once
  per process per endpoint.
- The PKCE verifier and all tokens live only in the Fernet blob / memory.
  Nothing OAuth-related is logged.
- ``client_secret`` is NEVER read from user input; it can only come from
  runtime_config (admin surface).
"""

import asyncio
import base64
import hashlib
import os
import secrets
import time
from datetime import timedelta
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from auth import create_access_token, decode_access_token
from database import SessionLocal, User
from models.mcp_models import MCPClientRegistration, MCPTemplate, UserMCPConfig
from utils.crypto import decrypt_credentials, decrypt_secret, encrypt_credentials, encrypt_secret
from utils.logging_setup import logger
from utils.upstream import assert_public_upstream

STATE_TTL_SECONDS = 600  # login-state JWT lifetime: browser round trip, no more
REFRESH_MARGIN_SECONDS = 60  # refresh when the access token expires within this


class OAuthError(Exception):
    """OAuth flow failure with a user-safe message (no tokens, no secrets)."""


# The OAuth layer's default callback path - ONE source of truth for the
# redirect URL: the authorize URL, the callback exchange, and the DCR
# redirect_uris all derive the callback from it (the canonical base URL
# from oauth_base_url(); the per-request base URL is plain HTTP behind the
# proxy and would diverge from the registered redirect).
DEFAULT_CALLBACK_PATH = "/api/mcp/oauth/callback"

# Mercury's stable hardcoded endpoints (their 401 carries no
# resource_metadata and their PRM lives only at the root well-known path -
# no discovery; see docs.mercury.com/docs/connecting-mercury-mcp).
MERCURY_REGISTER_URL = "https://mcp.mercury.com/register"


def oauth_base_url() -> str:
    """The canonical public base URL for OAuth redirects - ONE source of
    truth shared by the DCR registration, the authorize URL, and the code
    exchange. request.base_url is NOT usable: behind the reverse proxy the
    connection is plain HTTP, so per-request derivation diverges from the
    registered redirect (Mercury rejects it: "Unregistered redirect_uri",
    seen 10-13). Self-hosted instances override via MCP_OAUTH_BASE_URL."""
    return os.environ.get("MCP_OAUTH_BASE_URL", "https://api.eepy.host").rstrip("/")


def default_redirect_uri(base_url: str) -> str:
    """The layer's default OAuth redirect for a deployment base URL."""
    return f"{base_url.rstrip('/')}{DEFAULT_CALLBACK_PATH}"


def oauth_config(template: MCPTemplate) -> dict[str, Any] | None:
    """The template's OAuth config, or None if the template is not a complete
    OAuth login (missing section, missing authorize/token endpoints, or
    neither an admin-registered client_id, a per-user client_id_field, nor a
    dcr flag - a dcr template's client_id is resolved per request from the
    gateway's one-time dynamic client registration)."""
    rc = template.runtime_config or {}
    cfg = rc.get("oauth")
    if not isinstance(cfg, dict):
        return None
    # Per-user discovery templates (Zoho) carry no static endpoints: the
    # user's stored URL names the host whose RFC 8414 metadata supplies
    # them at request time (see _discovery_config_for_user).
    if str(cfg.get("discovery_field") or "").strip():
        return cfg
    for key in ("authorize_endpoint", "token_endpoint"):
        if not str(cfg.get(key) or "").strip():
            return None
    if (
        not str(cfg.get("client_id") or "").strip()
        and not str(cfg.get("client_id_field") or "").strip()
        and not cfg.get("dcr")
    ):
        return None
    return cfg


# --- Client ID metadata documents (CIMD) -----------------------------------
# Hosted templates whose authorization server declares
# client_id_metadata_document_supported and offers NO RFC 7591 registration
# endpoint (ElevenLabs, live probes 11-30) cannot use DCR. Instead the
# gateway SERVES a public client metadata document and the document's URL is
# the client_id presented in the authorize URL (client ID by reference).
# The document is PUBLIC by design: the provider fetches it server-side
# during the user's browser sign-in, so it carries client metadata only -
# no credentials, no tokens, no user data.
CIMD_PATH_PREFIX = "/api/mcp/oauth/cimd"


def cimd_document_url(template_id: str, base_url: str | None = None) -> str:
    """The public URL at which the template's client metadata document is
    served - the static client_id for CIMD templates (derived from the same
    canonical base URL as the callback, so the registered redirect and the
    document's redirect_uris entry can never diverge)."""
    base = (base_url or oauth_base_url()).rstrip("/")
    return f"{base}{CIMD_PATH_PREFIX}/{template_id}"


def cimd_document(template_id: str) -> dict[str, Any] | None:
    """The client metadata document body for a CIMD template, or None when
    the template is not CIMD (unknown id, or its oauth client_id is not its
    own document URL - e.g. DCR or static-client templates). Fields are the
    RFC 7591 client metadata set + the client_id self-reference; the client
    is public (PKCE): token_endpoint_auth_method "none" is what the
    provider's authorization server metadata declares (ElevenLabs: none,
    client_secret_post, private_key_jwt)."""
    db: Session = SessionLocal()
    try:
        template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    finally:
        db.close()
    if not template:
        return None
    cfg = (template.runtime_config or {}).get("oauth") or {}
    if not isinstance(cfg, dict):
        return None
    doc_url = cimd_document_url(template_id)
    if str(cfg.get("client_id") or "").strip() != doc_url:
        return None
    scopes = str(cfg.get("scopes") or "").strip()
    return {
        "client_id": doc_url,
        "client_name": "Eepy Host",
        "client_uri": "https://eepy.host",
        "redirect_uris": [default_redirect_uri(oauth_base_url())],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "code_challenge_methods": ["S256"],
        **({"scope": scopes} if scopes else {}),
    }


# --- Per-user authorization server discovery (RFC 8414) + per-user DCR ---
# Some hosted MCP servers (Zoho) run an authorization server that is
# per-user: the host of the user's own stored MCP URL serves the
# .well-known/oauth-authorization-server metadata (RFC 8414) and offers
# RFC 7591 dynamic client registration. The seed therefore carries no
# static endpoints and no shared client: the config is resolved per
# user at request time, discovering the metadata from the stored URL's
# host, then reusing the stored client when its issuer still matches
# or registering a fresh public (PKCE, no secret) client. The DCR state
# rides the user's own credentials blob, which also makes a rotated URL
# self-heal on the next connect or refresh.
def discover_authorization_server(url: str) -> dict[str, Any]:
    """RFC 8414 metadata for the authorization server that owns this URL's
    host: GET https://<host>/.well-known/oauth-authorization-server (https
    only). Returns the metadata dict; raises OAuthError on any failure."""
    from urllib.parse import urlparse

    parsed = urlparse(str(url))
    if parsed.scheme != "https" or not parsed.netloc:
        raise OAuthError("This login needs an https MCP URL.")
    meta_url = f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-authorization-server"
    _guard_endpoint(meta_url)
    try:
        with httpx.Client(timeout=20) as client:
            r = client.get(meta_url)
    except httpx.HTTPError as exc:
        raise OAuthError(
            f"Could not reach the provider's authorization server ({exc.__class__.__name__})."
        ) from exc
    if r.status_code != 200:
        raise OAuthError(f"Authorization server metadata lookup failed with HTTP {r.status_code}.")
    try:
        meta = r.json()
    except Exception:
        raise OAuthError("Authorization server metadata was not JSON.") from None
    for key in ("authorization_endpoint", "token_endpoint"):
        if not str(meta.get(key) or "").strip():
            raise OAuthError(f"Authorization server metadata is missing {key}.")
    return meta


def _resolve_per_user_dcr(template: MCPTemplate, user_id: int,
                          creds: dict[str, Any], as_meta: dict[str, Any],
                          instance_key: str | None = None) -> str:
    """The per-user RFC 7591 client for this authorization server: reuse
    the one stored in the user's credentials blob when its issuer still
    matches, otherwise register a fresh public client (no secret - PKCE)
    and store the result in the same blob (store_tokens merges).

    ``instance_key`` (F27) names the instance whose blob holds the DCR
    state. The write-back goes to THAT row (``store_tokens(..., key)``):
    unkeyed, a keyed-only account found no row to merge into and the
    INSERT branch manufactured a PHANTOM primary row holding nothing but
    the DCR fields - an extra card in "My MCP Servers" with no token, no
    MCP URL, while the keyed row still carried no DCR client_id and every
    refresh re-registered a fresh provider client."""
    tid = template.id
    issuer = str(as_meta.get("issuer") or "").strip()
    client_id = str(creds.get(f"{tid}_dcr_client_id") or "").strip()
    stored_issuer = str(creds.get(f"{tid}_dcr_issuer") or "").strip()
    if client_id and stored_issuer == issuer:
        return client_id
    registration_endpoint = str(as_meta.get("registration_endpoint") or "").strip()
    if not registration_endpoint:
        raise OAuthError(
            "This provider's authorization server offers no dynamic client "
            "registration endpoint."
        )
    body = {
        "client_name": "Eepy Host",
        "redirect_uris": [default_redirect_uri(oauth_base_url())],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    _guard_endpoint(registration_endpoint)
    try:
        with httpx.Client(timeout=20) as client:
            r = client.post(registration_endpoint, json=body)
    except httpx.HTTPError as exc:
        raise OAuthError(
            f"Could not reach the provider's client registration endpoint "
            f"({exc.__class__.__name__})."
        ) from exc
    if r.status_code not in (200, 201):
        raise OAuthError(f"Client registration failed with HTTP {r.status_code}.")
    try:
        data = r.json()
    except Exception:
        raise OAuthError("Client registration returned a non-JSON response.") from None
    new_client_id = str(data.get("client_id") or "").strip()
    if not new_client_id:
        raise OAuthError("Client registration returned no client_id.")
    store_tokens(user_id, template, {
        f"{tid}_dcr_client_id": new_client_id,
        f"{tid}_dcr_issuer": issuer,
    }, instance_key)
    return new_client_id


def _discovery_config_for_user(template: MCPTemplate, user_id: int,
                               cfg: dict[str, Any], discovery_field: str,
                               instance_key: str | None = None) -> dict[str, Any]:
    """The OAuth config resolved for a per-user authorization server
    (Zoho's Authorization-on-Demand shape): the user's stored URL names
    the host, the endpoints come from its RFC 8414 metadata, the client
    from a per-user DCR (state in the credentials blob). The resource
    indicator (RFC 8707) is the user's full URL.

    ``instance_key`` (F27) selects the ROW all three of those read from and
    the DCR write-back lands on: the per-user URL and the DCR state are per
    connection, so a keyed login discovers against the keyed instance's URL
    and reuses its registered client."""
    creds = _user_creds(user_id, template.id, instance_key)
    url = str(creds.get(discovery_field) or "").strip()
    if not url:
        raise OAuthError(
            f"This login needs the {discovery_field} value - connect with it "
            "before signing in."
        )
    as_meta = discover_authorization_server(url)
    resolved = {
        **cfg,
        "issuer": str(as_meta.get("issuer") or "").strip(),
        "authorize_endpoint": str(as_meta["authorization_endpoint"]).strip(),
        "token_endpoint": str(as_meta["token_endpoint"]).strip(),
        "resource": url,
    }
    if str(cfg.get("dcr") or "") == "per_user":
        resolved["client_id"] = _resolve_per_user_dcr(
            template, user_id, creds, as_meta, instance_key)
    else:
        raise OAuthError("This login has no way to resolve its OAuth client.")
    return resolved


# Endpoints already SSRF-guarded this process (admin static config — the guard
# runs once, like the bridge's per-registration url check).
_guarded_endpoints: set[str] = set()


def _guard_endpoint(url: str) -> None:
    """Same public-https guard as the bridge's url templates. The authorize
    endpoint is never dialed by the backend (browser redirect) but is checked
    too: an http:// or internal authorize URL would leak the login state."""
    url = str(url)
    if url in _guarded_endpoints:
        return
    try:
        assert_public_upstream(url)
    except HTTPException as exc:
        raise OAuthError(f"OAuth endpoint rejected: {exc.detail}") from exc
    _guarded_endpoints.add(url)


def build_authorize_url(template: MCPTemplate, user_id: int, base_url: str,
                        instance_key: str | None = None) -> str:
    """The provider authorize URL the user's browser must visit (PKCE S256,
    state = short-lived server-signed JWT carrying the code verifier).

    ``instance_key`` (F19) rides the state as ``ik``: the callback is a PUBLIC
    browser redirect with no session, so the signed state is the only place the
    target INSTANCE can survive the round trip. Omit it for the primary.

    It ALSO scopes the client resolution (F27): the URL's ``client_id`` -
    the per-tenant field, the per-user discovery host, the per-user DCR
    client - is read from that instance's own stored credentials, so the
    consent screen runs under the SAME OAuth client the row it writes to was
    configured with. Resolving it from an arbitrary row issued a keyed login
    against the primary's client_id while storing the tokens on the keyed
    row: the provider bound the refresh_token to the other app and every
    later refresh failed ``invalid_client``, which reconnect could not fix.
    """
    cfg = complete_config_for_user(template, user_id, instance_key)
    _guard_endpoint(str(cfg["authorize_endpoint"]))
    _guard_endpoint(str(cfg["token_endpoint"]))

    redirect_uri = str(cfg.get("redirect_uri") or default_redirect_uri(base_url))
    verifier = secrets.token_urlsafe(48)  # 64 urlsafe chars
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("utf-8")).digest()
    ).decode("ascii").rstrip("=")
    state = create_access_token(
        {"sub": str(user_id), "tid": template.id, "cv": verifier, "ik": (instance_key or "")},
        expires_delta=timedelta(seconds=STATE_TTL_SECONDS),
    )
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": str(cfg["client_id"]),
        "redirect_uri": redirect_uri,
        "scope": str(cfg.get("scopes") or "").strip(),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": str(cfg.get("resource") or "").strip(),
    }
    params = {k: v for k, v in params.items() if v}
    from urllib.parse import urlencode

    return f"{cfg['authorize_endpoint']}?{urlencode(params)}"


def decode_state(state: str) -> dict[str, Any] | None:
    """Validate the callback's state JWT. Returns {sub, tid, cv, ik?} or None on
    any failure (bad signature, expired, wrong shape).

    ``ik`` is the target INSTANCE key (F19); a state signed before that field
    existed carries none, which reads as the primary instance.
    """
    payload = decode_access_token(state)
    if not payload or "cv" not in payload or "tid" not in payload or "sub" not in payload:
        return None
    return payload
def _user_creds(user_id: int, template_id: str,
                instance_key: str | None = None) -> dict[str, Any]:
    """The user's stored config for the template, decrypted. {} on any
    failure — a missing or unreadable row must not break the flow, only
    the fields that need it.

    INSTANCE-SCOPED (F27) and resolved with the ONE resolver every other
    OAuth path uses (`api.mcp_endpoints._instance_row_for_owner`): an
    explicit key matches that row exactly, no key resolves the UNKEYED
    primary. This used to be an unordered `.first()`, i.e. it could hand the
    authorize-side client resolution ANY row of the template - which is how a
    keyed login ended up issued against the primary's client_id while its
    tokens were stored (correctly, post-F19) on the keyed row. The read and
    the write must agree on the row.

    No-keyed-fallback (F3) applies here too: an unscoped read for a keyed-only
    account resolves no row, so the caller fails closed naming the missing
    field instead of silently riding an instance the caller never addressed.
    """
    # Function-local: api.mcp_endpoints imports this module at import time.
    from api.mcp_endpoints import _instance_row_for_owner

    key = (instance_key or "").strip() or None
    db: Session = SessionLocal()
    try:
        row = _instance_row_for_owner(db, user_id, template_id, key)
        if not row:
            return {}
        try:
            creds = decrypt_credentials(row.credentials_json)
        except Exception:
            return {}
        return creds if isinstance(creds, dict) else {}
    finally:
        db.close()


def complete_config_for_user(template: MCPTemplate, user_id: int,
                             instance_key: str | None = None) -> dict[str, Any]:
    """The template's OAuth config with the client_id resolved for this user.

    Some hosted MCP servers take the client_id per-tenant: the tenant's IT
    admin registers one public (PKCE) app and every user pastes its client
    ID into the named config field (``client_id_field``). DCR templates
    (Mercury) resolve it from the gateway's one-time dynamic client
    registration - a missing registration row raises the same 503-class
    OAuthError (an operator message: check the gateway boot log). Per-user
    discovery templates (discovery_field) resolve their
    authorization server and client from the user's stored URL (see
    _discovery_config_for_user). Otherwise the admin-registered client_id
    stands. Raises OAuthError when the needed client_id is absent.

    ``instance_key`` (F27) picks the ROW the per-user values come from - the
    authorize URL and the callback must resolve the same instance, so both
    pass the key the login was started for (the authorize route's
    ``?instance=``, the state's ``ik``)."""
    cfg = oauth_config(template)
    if not cfg:
        raise OAuthError("Template has no complete OAuth config.")
    discovery_field = str(cfg.get("discovery_field") or "").strip()
    if discovery_field:
        return _discovery_config_for_user(template, user_id, cfg, discovery_field,
                                          instance_key)
    if cfg.get("dcr"):
        # Gateway-registered client (one-time RFC 7591 DCR at boot): the
        # client_id lives in mcp_client_registrations, not in the template
        # or the user's config.
        reg = resolve_dcr_client(template.id)
        if not reg or not str(reg.get("client_id") or "").strip():
            raise OAuthError(
                "This login's gateway client is not registered yet: the one-time "
                "dynamic client registration at gateway boot has not succeeded. "
                "An operator should check the gateway boot log for the DCR line "
                "(it never crashes boot) and retry after a successful boot."
            )
        resolved = {**cfg, "client_id": reg["client_id"]}
        if reg.get("client_secret"):
            resolved["client_secret"] = reg["client_secret"]
        return resolved
    field = str(cfg.get("client_id_field") or "").strip()
    if not field:
        return cfg
    client_id = str(_user_creds(user_id, template.id, instance_key).get(field) or "").strip()
    if not client_id:
        raise OAuthError(
            f"This login needs the {field} value your IT admin registered for "
            "your tenant — connect with it before signing in."
        )
    return {**cfg, "client_id": client_id}


def resolve_dcr_client(template_id: str) -> dict[str, str | None] | None:
    """The template's stored RFC 7591 registration, Fernet-decrypted IN
    MEMORY. Returns {"client_id": ..., "client_secret": None} or None when
    the gateway has not registered a client for the template yet. The values
    are never logged and never returned in an API response body."""
    db: Session = SessionLocal()
    try:
        row = (
            db.query(MCPClientRegistration)
            .filter(MCPClientRegistration.template_id == template_id)
            .first()
        )
        if not row:
            return None
        try:
            client_id = decrypt_secret(row.client_id_enc)
        except Exception:
            return None
        client_secret = decrypt_secret(row.client_secret_enc) if row.client_secret_enc else None
        return {"client_id": client_id, "client_secret": client_secret}
    finally:
        db.close()


def ensure_mercury_client_registration(base_url: str, template_id: str = "mercury") -> None:
    """One-time RFC 7591 Dynamic Client Registration for a hosted remote MCP
    template (Mercury: POST https://mcp.mercury.com/register).

    Public client: the request declares token_endpoint_auth_method "none",
    so the response carries a client_id and NO secret - PKCE proves identity
    at the token endpoint (exactly the M365/eBay shape this layer runs). The
    redirect_uris entry is the layer's default callback for the canonical
    base URL (ONE source of truth - the base_url param is legacy and
    unused; see oauth_base_url()). Idempotent: a stored row means a previous boot already
    registered, so no network call happens. Failure-tolerant by design: a
    network/HTTP failure logs ONE line and returns - the template still
    seeds and its authorize 503s until a boot registers the client; a DCR
    failure must NEVER crash boot. If the response did contain a
    client_secret it is noted (never its value) and ignored."""
    if resolve_dcr_client(template_id) is not None:
        return
    body = {
        "client_name": "Eepy Host",  # Mercury rule: must not begin with "Mercury"
        "redirect_uris": [default_redirect_uri(oauth_base_url())],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    _guard_endpoint(MERCURY_REGISTER_URL)
    try:
        with httpx.Client(timeout=20) as client:
            r = client.post(MERCURY_REGISTER_URL, json=body)  # Content-Type: application/json
    except httpx.HTTPError as exc:
        logger.warning(
            f"DCR for template {template_id} failed ({exc.__class__.__name__}); the template stays "
            "seeded - authorize returns 503 until a boot registers the client."
        )
        return
    if r.status_code not in (200, 201):
        logger.warning(
            f"DCR for template {template_id} returned HTTP {r.status_code}; the template stays "
            "seeded - authorize returns 503 until a boot registers the client."
        )
        return
    try:
        data = r.json()
    except Exception:
        logger.warning(
            f"DCR for template {template_id} returned a non-JSON response; the template stays "
            "seeded - authorize returns 503 until a boot registers the client."
        )
        return
    client_id = str(data.get("client_id") or "").strip()
    if not client_id:
        logger.warning(
            f"DCR response for template {template_id} carried no client_id; the template stays "
            "seeded - authorize returns 503 until a boot registers the client."
        )
        return
    if str(data.get("client_secret") or "").strip():
        # Public client: a returned secret is noted (never its value) and
        # ignored - PKCE proves identity at the token endpoint.
        logger.info(
            f"DCR response for template {template_id} carried a client_secret; ignoring it (public client)."
        )
    db: Session = SessionLocal()
    try:
        row = (
            db.query(MCPClientRegistration)
            .filter(MCPClientRegistration.template_id == template_id)
            .first()
        )
        if row:  # a parallel boot registered first - upsert, don't duplicate
            row.client_id_enc = encrypt_secret(client_id)
        else:
            row = MCPClientRegistration(
                template_id=template_id,
                client_id_enc=encrypt_secret(client_id),
            )
            db.add(row)
        db.commit()
    finally:
        db.close()
    logger.info(f"DCR: stored client registration for template {template_id}.")


def _token_request(cfg: dict[str, str], form: dict[str, str]) -> dict[str, Any]:
    """One POST to the provider's token endpoint (form-encoded, per RFC 6749)."""
    _guard_endpoint(str(cfg["token_endpoint"]))
    secret = str(cfg.get("client_secret") or "").strip()
    if secret:
        form = {**form, "client_secret": secret}
    try:
        with httpx.Client(timeout=20) as client:
            r = client.post(str(cfg["token_endpoint"]), data=form)
    except httpx.HTTPError as exc:
        raise OAuthError(f"Could not reach the OAuth token endpoint ({exc.__class__.__name__}).") from exc
    if r.status_code != 200:
        detail = ""
        try:
            body = r.json()
            detail = str(body.get("error_description") or body.get("error") or "")
        except Exception:
            detail = r.text[:200]
        raise OAuthError(
            f"Token endpoint returned HTTP {r.status_code}" + (f": {detail[:200]}" if detail else "")
        )
    try:
        data = r.json()
    except Exception:
        raise OAuthError("Token endpoint returned a non-JSON response.") from None
    if not data.get("access_token"):
        raise OAuthError("Token endpoint returned no access_token.")
    return data


def exchange_code(cfg: dict[str, str], code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
    """authorization_code grant (PKCE). The verifier comes from the state JWT,
    never from the network."""
    return _token_request(cfg, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": str(cfg["client_id"]),
        "code_verifier": code_verifier,
    })


def refresh_tokens(cfg: dict[str, str], refresh_token: str) -> dict[str, Any]:
    """refresh_token grant (the offline_access scope)."""
    return _token_request(cfg, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": str(cfg["client_id"]),
    })


def tokens_to_creds(tokens: dict[str, Any]) -> dict[str, str]:
    """Token-endpoint response -> the stored credentials blob. All values are
    strings, matching every other template's credentials shape (the bridge's
    env_mapping / header resolution only deals in strings)."""
    blob: dict[str, str] = {"access_token": str(tokens["access_token"])}
    if tokens.get("expires_in") is not None:
        try:
            blob["expires_at"] = str(int(time.time()) + int(tokens["expires_in"]))
        except (TypeError, ValueError):
            pass
    for key in ("refresh_token", "scope"):
        if tokens.get(key):
            blob[key] = str(tokens[key])
    return blob


def store_tokens(user_id: int, template: MCPTemplate, creds: dict[str, str],
                 instance_key: str | None = None) -> None:
    """Encrypt + upsert the user's config row for the template with the token
    blob, MERGED over any stored config fields (per-tenant values like the
    Microsoft 365 client ID must survive the token round trip).

    INSTANCE-SCOPED (F19): ``instance_key`` names the instance the login was
    started for (it rides the signed OAuth state, which is all the public
    callback has to go on). The target row is resolved with the SAME resolver
    every other path uses - ``api.mcp_endpoints._instance_row_for_owner``:
    the keyed row for a named instance, the UNKEYED primary otherwise. Never
    an arbitrary ``.first()``: that repointed an existing connection at the
    new account's tokens and left the new row credential-less. A keyed login
    whose row does not exist yet CREATES that keyed row.

    Raises ValueError when no encryption key is configured (the caller
    surfaces a clean error instead of a 500). An IntegrityError from the
    partial unique index (two concurrent callbacks for one instance) is left
    to propagate - the caller turns it into a clean conflict page.
    """
    # Function-local: api.mcp_endpoints imports this module at import time.
    from api.mcp_endpoints import _instance_row_for_owner

    key = (instance_key or "").strip() or None
    db: Session = SessionLocal()
    try:
        row = _instance_row_for_owner(db, user_id, template.id, key)
        if row:
            # Merge (never replace): per-tenant config fields (e.g. the
            # Microsoft 365 client ID) live in the same blob and must
            # survive the token round trip.
            try:
                merged = decrypt_credentials(row.credentials_json)
                if not isinstance(merged, dict):
                    merged = {}
            except Exception:
                merged = {}
            merged.update(creds)
            row.credentials_json = encrypt_credentials(merged)
            row.is_active = True
        else:
            row = UserMCPConfig(
                owner_id=user_id,
                template_name=template.id,
                instance_key=key,
                name_display=f"{template.name} login",
                credentials_json=encrypt_credentials(creds),
                is_active=True,
            )
            db.add(row)
        db.commit()
    finally:
        db.close()
    # Log the event, never the values.
    logger.info(
        f"OAuth: stored tokens for user {user_id} template {template.id}"
        + (f" instance={key}" if key else "")
    )


_refresh_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _refresh_lock(user_id: int, template_id: str) -> asyncio.Lock:
    key = (user_id, template_id)
    lock = _refresh_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _refresh_locks[key] = lock
    return lock


def _refresh_detail(template: MCPTemplate) -> str:
    label = str((template.runtime_config or {}).get("oauth", {}).get("auth_label") or template.name)
    return (
        f"Your {label} login has expired and could not be refreshed. "
        "Reconnect (dashboard -> MCP Servers -> Connect)."
    )


async def ensure_fresh_token(user: User, template: MCPTemplate,
                             creds: dict[str, str],
                             instance_key: str | None = None) -> dict[str, str] | None:
    """Refresh the stored OAuth access token shortly before it expires.

    Returns the NEW credentials dict when a refresh happened, or None when no
    refresh was needed (non-OAuth blob, no expiry data, still fresh). Raises
    HTTPException 409 when the token is expired but unrefreshable (the stored
    blob is unusable — the same status class the decrypt-failure path uses).

    ``instance_key`` (F19) names the instance whose token is being refreshed:
    the row is re-read and re-written under that exact key, so a keyed
    instance's refresh can never land on the primary row.
    """
    cfg = oauth_config(template)
    if not cfg or not creds.get("access_token"):
        return None
    expires_at = creds.get("expires_at")
    if expires_at is None:
        return None
    try:
        exp = float(expires_at)
    except (TypeError, ValueError):
        return None
    if exp - time.time() > REFRESH_MARGIN_SECONDS:
        return None

    async with _refresh_lock(user.id, template.id):
        # Double-check under the lock: a parallel call may have just refreshed.
        # Function-local import (api.mcp_endpoints imports this module).
        from api.mcp_endpoints import _instance_row_for_owner

        db: Session = SessionLocal()
        row: UserMCPConfig | None = None
        current: dict[str, str] = {}
        try:
            row = _instance_row_for_owner(db, user.id, template.id, instance_key or None)
            if row and row.is_active:
                current = decrypt_credentials(row.credentials_json)
        finally:
            db.close()

        try:
            current_exp = float(current.get("expires_at") or 0)
        except (TypeError, ValueError):
            current_exp = 0.0
        if current_exp - time.time() > REFRESH_MARGIN_SECONDS:
            return None

        refresh_token = current.get("refresh_token")
        if not refresh_token:
            raise HTTPException(status_code=409, detail=_refresh_detail(template))
        # Per-tenant templates take the client_id from the user's stored
        # config (client_id_field) - resolve it from the fresh blob. DCR
        # templates (Mercury) take it from the gateway's one-time dynamic
        # client registration. Per-user discovery templates (Zoho) resolve
        # their authorization server + client from the fresh blob's own
        # URL: re-discovery is self-healing when the user's URL rotates
        # (refresh is rare). Otherwise the admin-registered client_id
        # stands.
        discovery_field = str(cfg.get("discovery_field") or "").strip()
        if discovery_field:
            url = str(current.get(discovery_field) or "").strip()
            client_id = ""
            if url:
                try:
                    as_meta = discover_authorization_server(url)
                    cfg = {**cfg,
                           "authorize_endpoint": as_meta["authorization_endpoint"],
                           "token_endpoint": as_meta["token_endpoint"],
                           "resource": url}
                    if str(cfg.get("dcr") or "") == "per_user":
                        # F27: the DCR write-back lands on the SAME row this
                        # refresh read (and will write), never on a primary row
                        # manufactured for a keyed-only account.
                        client_id = _resolve_per_user_dcr(
                            template, user.id, current, as_meta, instance_key or None)
                except OAuthError:
                    client_id = ""
        else:
            field = str(cfg.get("client_id_field") or "").strip()
            if field:
                client_id = str(current.get(field) or "").strip()
            elif cfg.get("dcr"):
                reg = resolve_dcr_client(template.id)
                client_id = str((reg or {}).get("client_id") or "").strip()
                if reg and reg.get("client_secret"):
                    cfg = {**cfg, "client_secret": reg["client_secret"]}
            else:
                client_id = str(cfg.get("client_id") or "").strip()
        if not client_id:
            raise HTTPException(status_code=409, detail=_refresh_detail(template))
        cfg = {**cfg, "client_id": client_id}
        try:
            tokens = await asyncio.to_thread(refresh_tokens, cfg, refresh_token)
        except OAuthError as exc:
            logger.warning(f"OAuth: refresh failed for user {user.id} template {template.id}: {exc}")
            raise HTTPException(status_code=409, detail=_refresh_detail(template)) from exc
        fresh = tokens_to_creds(tokens)
        # Delete-vs-refresh race: the instance row can be removed by the
        # delete route while the token-endpoint round trip was in flight.
        # store_tokens would happily recreate it (the fresh-login path),
        # resurrecting a zombie row with a live token blob and no sidecar.
        # Re-read and discard the refresh if the row is gone.
        recheck_db: Session = SessionLocal()
        try:
            still_there = (
                _instance_row_for_owner(recheck_db, user.id, template.id,
                                        instance_key or None) is not None
            )
        finally:
            recheck_db.close()
        if not still_there:
            logger.info(
                f"OAuth: refresh result discarded, instance deleted mid-refresh "
                f"(user {user.id} template {template.id})"
            )
            raise HTTPException(status_code=409, detail=_refresh_detail(template))
        store_tokens(user.id, template, fresh, instance_key)
        # Return the merged blob, not the token-only dict: every caller
        # passes this straight to bridge_call, and url-templated sidecars
        # (Zoho) resolve their endpoint from a non-token field in the
        # stored credentials (discovery_field). A token-only return left
        # that env var unset on the first call after every expiry.
        return {**current, **fresh}
