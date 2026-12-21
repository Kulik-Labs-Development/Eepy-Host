"""MCP integration endpoints - Phase 5 (HappyFox template #1) + Open WebUI Tool Server export.

Security model:
- Credentials are encrypted with Fernet (MCP_ENCRYPTION_KEY) before being written to
  the `user_mcp_configs` table. Only ciphertext is ever persisted.
- Decryption happens ONLY inside a request handler, in memory, for the duration of the
  request. Plaintext credentials are never logged, never returned to the client, and
  never written to disk.
- Every endpoint requires a valid JWT (get_current_user). The backend is the source of
  truth for authorization; the frontend is never trusted for access control.
- Proxy + connection-test endpoints (and the native MCP stream endpoint,
  POST /api/mcp/mcp) additionally accept a user-scoped, revocable Tool API Key
  (Bearer `eekey_...`). ONE key per user unlocks EVERY integration they have
  connected — this is what makes Open WebUI a single Tool Server connection and
  MCP clients (opencode, Claude Desktop, ...) a single MCP server connection.
  The key is accepted ONLY on /api/mcp/proxy/*, /api/mcp/mcp, and
  /api/mcp/config/* — never on /user/*, /auth/*, billing, or superuser routes —
  and each tool call still requires the user to have an active connection to
  the requested template. Auth uses a SHA-256 hash; a Fernet-encrypted copy of
  the plaintext is also stored so the owner can re-view the key later in the
  UI, but ONLY after re-entering their account password (POST
  /api/mcp/api-keys/{id}/reveal). The list endpoint never returns plaintext.
"""

import asyncio
import hashlib
import html
import json
import re
import secrets
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api import (
    mcp_bridge,  # absolute import: Uvicorn runs main.py top-level
    mcp_oauth,
    signed_files,
)
from auth import decode_access_token, verify_password
from database import SessionLocal, User, get_db
from models.mcp_models import (
    MCPPlatformConnection,
    MCPTemplate,
    MCPUsageEvent,
    MCPUserToolKey,
    UserMCPConfig,
)
from utils import rate_limit
from utils.crypto import decrypt_credentials, decrypt_secret, encrypt_credentials, encrypt_secret
from utils.logging_setup import logger
from utils.upstream import assert_public_upstream

router = APIRouter(prefix="/api/mcp", tags=["mcp-integrations"])

# The native MCP (streamable-HTTP) endpoint served by api/mcp_stream.py — the
# "AI Platform connector" for MCP clients (opencode, Claude Desktop, ...).
# The constant lives here because the eekey scope check below is the single
# source of truth for which paths a Tool API Key may be used on.
MCP_STREAM_PATH = "/api/mcp/mcp"


# ---------------------------------------------------------------------------
# Auth dependency (self-contained to avoid circular import with main.py)
# ---------------------------------------------------------------------------
def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authentication token")
    token = auth_header.split(" ", 1)[1]
    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    username = payload.get("sub")
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ConfigRegisterIn(BaseModel):
    template_id: str = Field("happyfox")
    display_name: str | None = None
    # Instance label shown on the dashboard card. Alias of display_name (the
    # multi-instance UI sends this name; the connect wizard sends display_name).
    name_display: str | None = None
    # Multi-instance selector: NULL/empty registers the PRIMARY instance (the
    # legacy upsert target); a key upserts THAT instance's row, so a user may
    # hold several independent connections to one template.
    instance_key: str | None = Field(None, description="Optional instance key (lowercase a-z0-9-, max 32). Empty = primary.")
    credentials_json: dict[str, str] = Field(..., description="Plaintext template credentials. Encrypted server-side.")


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    config_schema: dict[str, Any]
    image_tag: str | None = None
    repo_url: str | None = None
    approved_by_admin: bool
    enabled_global: bool

    auth_mode: str | None = None  # "oauth" = per-user OAuth login (hosted remote MCP), else None

    # Template-level facts the "My MCP Servers" cards render: the captured tool
    # count (0 until admin/user discovery stores schemas), the runtime (the
    # cards hide tool discovery for anything but a sidecar-backed mcp-server),
    # and whether the template runs as a HOSTED remote MCP (runtime_config.url:
    # no sidecar of ours to spawn - the native runtime is NOT "hosted").
    tool_count: int = 0
    runtime: str = "native"
    hosted: bool = False


class ConfigOut(BaseModel):
    id: int
    template_name: str
    name_display: str | None
    instance_key: str | None = None  # None = the primary instance
    last_error: str | None = None     # last connection-test / discovery failure (NULL = clean)
    # The per-connection tool-capture badge (F18): "captured" / "stale" /
    # "failed" / None (nothing captured or attempted yet - the card hides it).
    discovery_state: str | None = None
    # F21: the tool count this connection can ACTUALLY serve (the row's own
    # capture when it has one, else the template's official capture) and the
    # count of the ROW's own capture (None when the row has none). The card
    # renders the effective count, so the number on it is the number the
    # caller can use, and shows the official count as a delta hint when the
    # row's capture is narrower than the template's.
    effective_tool_count: int | None = None
    captured_tool_count: int | None = None
    is_active: bool
    created_at: datetime | None
    last_used_at: datetime | None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _parse_row_capture(raw: Any) -> list[dict[str, Any]] | None:
    """A config row's stored per-connection capture as a tool list, or None.

    NULL (never captured) and anything that is not a non-empty list of tool
    dicts (corrupt / legacy) both read as "no capture" so the template's
    official capture stays the effective schema.
    """
    if isinstance(raw, list) and raw:
        tools = [t for t in raw if isinstance(t, dict) and t.get("name")]
        if tools:
            return tools
    return None


def _effective_tools(row_capture: Any, template: MCPTemplate) -> list[dict[str, Any]]:
    """The tools/list schemas EFFECTIVE for one connection (F6).

    The row's own per-connection capture wins when present; otherwise the
    template's admin-discovered capture (the official one) is the schema.
    """
    capture = _parse_row_capture(row_capture)
    if capture:
        return capture
    return [t for t in (template.discovered_tools or []) if isinstance(t, dict) and t.get("name")]


def _discovery_state(cfg: UserMCPConfig, template: MCPTemplate | None) -> str | None:
    """The card's per-connection capture badge (F18): captured / stale / failed.

    captured: the row's own capture exists and is not older than the
              template's official capture.
    stale:    the template's official capture moved AFTER this row's capture
              (the upstream may have changed since - re-capture to refresh).
    failed:   the last capture attempt failed and no capture is stored.
    None:     nothing captured or attempted yet (the card hides the badge).
    """
    if _parse_row_capture(cfg.discovered_tools_json):
        disc_at = template.tools_discovered_at if template else None
        cap_at = cfg.tools_captured_at
        if disc_at is not None and cap_at is not None:
            try:
                if disc_at > cap_at:
                    return "stale"
            except TypeError:
                pass  # mixed naive/aware timestamps: treat the capture as fresh
        return "captured"
    if cfg.discovery_failed:
        return "failed"
    return None


def _config_tool_counts(cfg: UserMCPConfig,
                        template: MCPTemplate | None) -> tuple[int, int | None]:
    """(effective tool count, the row's own capture count) for one config row.

    F21: the EFFECTIVE count is what the proxy tool check, the OpenAPI spec
    entries and the native tools/list serve for this row (``_effective_tools``
    - the row's capture when present, else the template's official capture), so
    it is what the dashboard card must advertise. The second value is the row's
    own capture size, or None when the row carries no capture (the template's
    official capture is in force and the two numbers are the same).
    """
    capture = _parse_row_capture(cfg.discovered_tools_json)
    official = [t for t in ((template.discovered_tools if template else None) or [])
                if isinstance(t, dict) and t.get("name")]
    return (len(capture or official), (len(capture) if capture else None))


def _config_to_out(cfg: UserMCPConfig, template: MCPTemplate | None = None) -> ConfigOut:
    effective, captured = _config_tool_counts(cfg, template)
    return ConfigOut(
        id=cfg.id,
        template_name=cfg.template_name,
        name_display=cfg.name_display,
        instance_key=(cfg.instance_key or None),
        last_error=cfg.last_error,
        discovery_state=_discovery_state(cfg, template),
        effective_tool_count=effective,
        captured_tool_count=captured,
        is_active=cfg.is_active,
        created_at=cfg.created_at,
        last_used_at=cfg.last_used_at,
    )


# ---------------------------------------------------------------------------
# Multi-instance support
# ---------------------------------------------------------------------------
# A user may hold several INSTANCES of one template (e.g. Portainer "prod" +
# "homelab"). The instance key is a normalized slug that rides the proxy PATH
# (/api/mcp/proxy/{template}/inst/{key}/{tool}) and the native MCP tool name
# ({template}__{key}__{tool}). NULL/empty means the PRIMARY instance, which is
# what every row created before this feature holds - so the 3-segment proxy
# shape and every pre-existing URL keep resolving to the user's original
# connection.
INSTANCE_KEY_RE = re.compile(r"^[a-z0-9-]{1,32}$")


def normalize_instance_key(raw: str | None) -> str | None:
    """Validate + normalize an instance key at WRITE time (422 on anything else).

    Lowercase [a-z0-9-], max 32 chars. Empty/blank is the PRIMARY instance
    (None). The key ends up in URL paths and MCP tool names, so the alphabet is
    deliberately narrow (no separators that could collide with the '__'
    tool-name split or the path segments).
    """
    key = (raw or "").strip().lower()
    if not key:
        return None
    if not INSTANCE_KEY_RE.match(key):
        raise HTTPException(
            status_code=422,
            detail=(
                "Instance key must be 1-32 characters using lowercase letters, "
                "numbers and hyphens only (no spaces, underscores or symbols)."
            ),
        )
    return key


def _query_instance(raw: str | None) -> str | None:
    """Normalize an instance selector coming from a QUERY/PATH parameter.

    Never raises: an unknown or malformed key simply matches no row and the
    caller gets the route's 404. (Only register validates the alphabet, since
    that is where a key is created.)
    """
    key = (raw or "").strip().lower()
    return key or None


def _instance_row_for_owner(db: Session, owner_id: int, template_id: str,
                            instance: str | None = None) -> UserMCPConfig | None:
    """The config row for (owner, template, instance) - THE instance resolver.

    instance=None resolves the PRIMARY row: the UNKEYED row (NULL/empty
    instance_key), oldest first - which is every legacy row. There is NO
    fallback to a keyed row (F3): an unscoped request resolves the unkeyed row
    ONLY, and a user who only ever created keyed instances gets the caller's
    404 with explicit addressing guidance instead of a silent repoint onto an
    arbitrary instance. An explicit instance key matches that row exactly
    (404 upstream when absent).

    Keyed on the OWNER ID rather than a User object so callers that hold only
    an id - the OAuth token writer (``api.mcp_oauth.store_tokens`` runs with
    its own session, outside any request) - resolve through this ONE
    implementation instead of an ad-hoc query that can drift from it.
    """
    query = db.query(UserMCPConfig).filter(
        UserMCPConfig.owner_id == owner_id,
        UserMCPConfig.template_name == template_id,
    )
    if instance:
        return query.filter(UserMCPConfig.instance_key == instance).first()
    return (
        query.filter(or_(UserMCPConfig.instance_key.is_(None), UserMCPConfig.instance_key == ""))
        .order_by(UserMCPConfig.created_at.asc(), UserMCPConfig.id.asc())
        .first()
    )


def _instance_row(db: Session, user: User, template_id: str,
                  instance: str | None = None) -> UserMCPConfig | None:
    """The user's config row for (user, template, instance).

    Thin wrapper over ``_instance_row_for_owner`` - the resolution rules
    (primary = the unkeyed row, no keyed fallback) live there.
    """
    return _instance_row_for_owner(db, user.id, template_id, instance)


def _instance_row_for_write(db: Session, user: User, template_id: str,
                           instance: str | None = None) -> UserMCPConfig | None:
    """The row an upsert targets: EXACT instance-key match, no fallback.

    BOTH paths are unkeyed-only for the primary (NULL/empty instance_key,
    oldest first) and NEITHER falls back to a keyed row. A keyed instance is a
    separate connection with its own credentials, so a request that names no
    instance must never resolve onto one: registering the primary would
    overwrite a keyed instance's credentials, and an unscoped read would
    silently ride credentials the caller never addressed. (The read path used
    to fall back to the oldest row for legacy URLs; that fallback was removed
    - do not reintroduce it.)
    """
    query = db.query(UserMCPConfig).filter(
        UserMCPConfig.owner_id == user.id,
        UserMCPConfig.template_name == template_id,
    )
    if instance:
        return query.filter(UserMCPConfig.instance_key == instance).first()
    return (
        query.filter(or_(UserMCPConfig.instance_key.is_(None), UserMCPConfig.instance_key == ""))
        .order_by(UserMCPConfig.created_at.asc(), UserMCPConfig.id.asc())
        .first()
    )


def proxy_path_for(template_id: str, instance: str | None) -> str:
    """The REST proxy path for one instance (3 segments = primary, 5 = keyed)."""
    if instance:
        return f"/api/mcp/proxy/{template_id}/inst/{instance}"
    return f"/api/mcp/proxy/{template_id}"


def _instance_keys_for_template(db: Session, user: User, template_id: str) -> set[str]:
    """The user's keyed (non-primary) instance keys for one template."""
    rows = (
        db.query(UserMCPConfig.instance_key)
        .filter(
            UserMCPConfig.owner_id == user.id,
            UserMCPConfig.template_name == template_id,
            UserMCPConfig.instance_key.isnot(None),
        )
        .all()
    )
    return {r[0] for r in rows if r[0]}


def _load_active_creds(db: Session, user: User, template_id: str,
                       instance: str | None = None) -> dict[str, str]:
    """Return decrypted credentials for the user's active config of a template
    (one INSTANCE when ``instance`` is given, else the primary), or 404.

    A stored blob that no longer decrypts (the server's MCP_ENCRYPTION_KEY /
    SECRET_KEY changed since the user saved it) is reported as an explicit,
    actionable 409 instead of an opaque 500, and logged so it is visible in
    the backend debug console.
    """
    cfg = _instance_row(db, user, template_id, instance)
    if not cfg or not cfg.is_active:
        if instance is None and cfg is None:
            # F3: no unkeyed row and the request was unscoped - say so
            # explicitly (and how to address a keyed instance) instead of a
            # bare "no connection": the user may well HAVE connections, they
            # are just all keyed.
            keyed = sorted(_instance_keys_for_template(db, user, template_id))
            if keyed:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"No primary instance for '{template_id}': this account only has keyed "
                        f"instances ({', '.join(keyed)}). Address one via ?instance=<key> on the "
                        f"config routes, or call it at "
                        f"/api/mcp/proxy/{template_id}/inst/<key>/<tool>."
                    ),
                )
        raise HTTPException(status_code=404, detail=f"No active {template_id} connection for this user.")
    try:
        return decrypt_credentials(cfg.credentials_json)
    except InvalidToken as exc:
        # The stored blob is intact but the server's key no longer matches:
        # MCP_ENCRYPTION_KEY / SECRET_KEY changed since the user saved it.
        # (InvalidToken subclasses ValueError, so it must be caught first.)
        logger.warning(
            f"mcp: stored {template_id} credentials for user {user.username} (config id={cfg.id}) "
            f"could not be decrypted (InvalidToken) - the server encryption key "
            f"(MCP_ENCRYPTION_KEY/SECRET_KEY) likely changed since they were saved."
        )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Your saved {template_id} credentials can no longer be decrypted: the server's "
                f"encryption key changed since you saved them. Re-enter your credentials "
                f"(dashboard → MCP Servers → Connect) to fix this."
            ),
        ) from exc
    except ValueError as exc:
        # No usable key configured at all, or a corrupt stored blob (JSONDecodeError).
        logger.warning(
            f"mcp: stored {template_id} credentials for user {user.username} (config id={cfg.id}) "
            f"unreadable ({exc.__class__.__name__})."
        )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Your saved {template_id} credentials are unreadable. Re-enter your credentials "
                f"(dashboard → MCP Servers → Connect) to fix this."
            ),
        ) from exc


def _happyfox_base(domain: str) -> str:
    domain = (domain or "").strip()
    if not domain:
        raise HTTPException(status_code=400, detail="HAPPYFOX_DOMAIN is empty.")
    if not domain.startswith("http"):
        domain = f"https://{domain}"
    return f"{domain.rstrip('/')}/api/1.1/json"


# The SSRF guard for the native-path dials below lives in
# utils.upstream.assert_public_upstream (shared with the bridge's url
# templates) and is imported at the top of this module.


# ---------------------------------------------------------------------------
# User-scoped Tool API Key auth (Open WebUI integration)
# ---------------------------------------------------------------------------
# The proxy + connection-test routes accept EITHER a session JWT OR a user-scoped
# Tool API Key. The key identifies ONE user and unlocks every MCP integration
# they have connected — a single Bearer token for their entire Eepy tool surface.
# It is deliberately NOT a general Eepy credential: it only works on MCP routes,
# and per-call the proxy additionally requires the user to have an ACTIVE
# connection to the requested template (see _load_active_creds), so a key can
# never reach an integration the owner hasn't connected.
def _resolve_scoped_user(request: Request, db: Session) -> User:
    """Auth for proxy + connection-test routes: accepts EITHER a session JWT OR a
    user-scoped Tool API Key.

    The key is ONLY honored on the proxy routes (canonical
    /api/mcp/proxy/{template}/{tool} and the alias /api/mcp/{template}/{tool}),
    the native MCP stream endpoint (MCP_STREAM_PATH), and
    /api/mcp/config/{template}/test. On any other route an eekey_ token is
    treated as a (invalid) JWT and rejected - so the key can never touch
    /user/*, /auth/*, /superuser/*, billing, or even other MCP management
    endpoints (keys, template list, config register/delete). Per-call, the
    proxy additionally requires the user to have an active connection to the
    requested template.
    """
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authentication token")
    token = auth_header.split(" ", 1)[1].strip()

    # Proxy shapes: the canonical /api/mcp/proxy/{template}/{tool} and the
    # backwards-compatible alias /api/mcp/{template}/{tool} (mcp_proxy_alias),
    # the native MCP stream endpoint (api/mcp_stream.py — proxy-equivalent:
    # tools/call routes through the same bridge + credential checks), and the
    # connection test. The alias regex must exclude the first segments of
    # every static two-segment MCP route so a tool key can never be honored
    # on management endpoints (config register/list, template list).
    key_allowed = bool(
        re.match(r"^/api/mcp/proxy/[\w-]+/", request.url.path)
        or re.match(r"^/api/mcp/(?!config/|templates/|api-keys/)[\w-]+/[\w-]+$", request.url.path)
        or re.match(r"^/api/mcp/config/[\w-]+/test$", request.url.path)
        or request.url.path == MCP_STREAM_PATH
    )

    if token.startswith("eekey_"):
        if not key_allowed:
            # Key presented outside its allowed routes: reject explicitly.
            raise HTTPException(status_code=401, detail="Tool API keys are only valid on the MCP proxy and connection-test routes.")
        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        key_row = (
            db.query(MCPUserToolKey)
            .filter(MCPUserToolKey.key_hash == key_hash, MCPUserToolKey.is_active == True)  # noqa: E712
            .first()
        )
        if not key_row:
            raise HTTPException(status_code=401, detail="Invalid or revoked tool API key.")
        user = db.query(User).filter(User.id == key_row.owner_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="Key owner no longer exists.")
        key_row.last_used_at = datetime.now(UTC)
        db.commit()
        return user

    # Session JWT path (also the rejection path for keys used on non-allowed routes
    # is handled above; a real JWT must decode cleanly).
    # allow_mcp_oauth=True admits the inbound MCP OAuth access tokens (kind
    # "mcp-oauth", api/mcp_oauth_inbound.py) - but ONLY on these routes, the
    # same surface a Tool API Key unlocks. Every session route keeps the
    # default decode, which rejects those tokens outright.
    payload = decode_access_token(token, allow_mcp_oauth=True)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if payload.get("kind") == "mcp-oauth" and not key_allowed:
        raise HTTPException(status_code=401, detail="MCP OAuth tokens are only valid on the MCP proxy, stream and connection-test routes.")
    username = payload.get("sub")
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def get_current_user_or_key(request: Request, db: Session = Depends(get_db)) -> User:
    """Proxy-only auth: accepts EITHER a JWT OR a scoped Tool API Key."""
    return _resolve_scoped_user(request, db)


def _proxy_context(db: Session, user: User, template_id: str,
                   instance: str | None = None) -> tuple[MCPTemplate, dict[str, str], User, UserMCPConfig | None]:
    """The shared sync core behind every proxy-shaped dependency.

    Rate limit -> template lookup -> credential decryption for one INSTANCE
    (None = the primary instance) + the RESOLVED config row (F7: the call path
    bumps last_used_at on exactly this row, never an arbitrary .first()). Sync
    on purpose: SQLAlchemy + Fernet run on the threadpool, never on the event
    loop.
    """
    # Per-user MCP budget (default 120/min, MCP_TOOL_CALLS_PER_MINUTE):
    # this is the single shared guard for every proxy-shaped
    # tool call + the connection-test route (see utils/rate_limit.py).
    # Fail before the template lookup / credential decryption.
    try:
        rate_limit.mcp_tool_call_limiter.hit(user.id)
    except rate_limit.McpRateLimited:
        raise HTTPException(
            status_code=429,
            detail="MCP request budget exceeded. Try again in a minute.",
            headers={"Retry-After": "60"},
        ) from None
    template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    if not template or not template.approved_by_admin or not template.enabled_global:
        raise HTTPException(status_code=404, detail=f"Unknown template '{template_id}'.")
    creds = _load_active_creds(db, user, template_id, instance)
    cfg_row = _instance_row(db, user, template_id, instance)
    return template, creds, user, cfg_row


def get_proxy_context(
    template_id: str,
    current_user: User = Depends(get_current_user_or_key),
    db: Session = Depends(get_db),
) -> tuple[MCPTemplate, dict[str, str], User, UserMCPConfig | None]:
    """Sync dependency (runs in the threadpool, never blocks the event loop).

    Loads the approved+enabled template and the caller's decrypted credentials
    for the proxy / connection-test routes, resolving the PRIMARY instance
    (the 3-segment proxy shape: unchanged back-compat for every URL already
    pasted into an agent). Accepts JWT or Tool API Key via
    get_current_user_or_key (eekey route scoping is enforced there).
    """
    return _proxy_context(db, current_user, template_id, None)


def get_instance_proxy_context(
    template_id: str,
    instance_key: str,
    current_user: User = Depends(get_current_user_or_key),
    db: Session = Depends(get_db),
) -> tuple[MCPTemplate, dict[str, str], User, UserMCPConfig | None]:
    """Proxy dependency for the 4-segment shape
    /api/mcp/proxy/{template}/inst/{instance_key}/{tool}.

    Same auth + budget as the 3-segment route; the instance selector comes from
    the path. An unknown instance key 404s (per-user resolution).
    """
    return _proxy_context(db, current_user, template_id, _query_instance(instance_key))


def get_instance_test_context(
    template_id: str,
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    current_user: User = Depends(get_current_user_or_key),
    db: Session = Depends(get_db),
) -> tuple[MCPTemplate, dict[str, str], User, UserMCPConfig | None]:
    """Connection-test dependency: instance-scoped via ?instance= (absent = primary)."""
    return _proxy_context(db, current_user, template_id, _query_instance(instance))


def get_discover_context(
    template_id: str,
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> tuple[MCPTemplate, UserMCPConfig]:
    """Sync dependency for the user discovery route (F8): the template + row
    lookups run in the threadpool (SQLAlchemy off the event loop); the route
    itself stays async def because it awaits the ephemeral-sidecar capture."""
    template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    if not template or not template.approved_by_admin or not template.enabled_global:
        raise HTTPException(status_code=404, detail=f"Template '{template_id}' is not available.")
    if template.runtime != "mcp-server":
        raise HTTPException(
            status_code=400,
            detail="This integration has no upstream tool list to capture (hosted or legacy runtime).",
        )
    cfg_row = _instance_row(db, current_user, template_id, _query_instance(instance))
    if not cfg_row or not cfg_row.is_active:
        raise HTTPException(
            status_code=404,
            detail=f"No active {template_id} connection to discover tools with.",
        )
    return template, cfg_row


def _generate_tool_key() -> str:
    return "eekey_" + secrets.token_urlsafe(32)


def _tool_key_out(row: MCPUserToolKey, show_plaintext: str | None = None) -> dict[str, Any]:
    out = {
        "id": row.id,
        "name": row.name,
        "key_prefix": row.key_prefix,
        "is_active": row.is_active,
        # False for legacy rows created before the re-view feature: the UI
        # hides the "View key" option for those (reveal would 410).
        "can_reveal": bool(row.key_encrypted),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
    }
    if show_plaintext is not None:
        # Returned at creation time (the list endpoint never sets this).
        out["key"] = show_plaintext
    return out


# ---------------------------------------------------------------------------
# User Tool API Keys (single connection for Open WebUI / any external tool server)
# ---------------------------------------------------------------------------
class ToolKeyCreateIn(BaseModel):
    name: str | None = Field("Open WebUI", description="Label shown in the Eepy UI.")


@router.post("/api-keys")
def create_tool_api_key(
    body: ToolKeyCreateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a user-scoped, revocable Tool API Key (ADDs a key — never
    replaces existing ones; the user may hold several active keys at once).

    ONE key per user covers EVERY integration they have connected — this is
    what makes Open WebUI a single Tool Server connection. The plaintext key
    is returned at creation; auth uses a SHA-256 hash and a Fernet-encrypted
    copy is stored so the owner can re-view the key later (password
    re-entry). The key works only on /api/mcp/proxy/* and /api/mcp/config/*,
    and each call still requires an active connection to the requested
    template.
    """
    has_active = (
        db.query(UserMCPConfig)
        .filter(UserMCPConfig.owner_id == current_user.id, UserMCPConfig.is_active == True)  # noqa: E712
        .first()
    )
    if not has_active:
        raise HTTPException(status_code=400, detail="Connect to at least one integration first, then generate a key.")

    plaintext = _generate_tool_key()
    row = MCPUserToolKey(
        owner_id=current_user.id,
        name=body.name or "Open WebUI",
        key_hash=hashlib.sha256(plaintext.encode("utf-8")).hexdigest(),
        key_prefix=plaintext[:8],
        key_encrypted=encrypt_secret(plaintext),
        is_active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    logger.info(f"User {current_user.username} created user tool API key id={row.id}")
    return _tool_key_out(row, show_plaintext=plaintext)


@router.get("/api-keys")
def list_tool_api_keys(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List the user's tool API keys. Never returns plaintext — only a short prefix."""
    rows = (
        db.query(MCPUserToolKey)
        .filter(MCPUserToolKey.owner_id == current_user.id)
        .order_by(MCPUserToolKey.created_at.desc())
        .all()
    )
    return [_tool_key_out(r) for r in rows]


@router.delete("/api-keys/{key_id}")
def revoke_tool_api_key(
    key_id: int,
    hard: bool = Query(False, description="Physically delete the key row (default: soft revoke, the entry stays listed)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Revoke a tool API key. The next call using it will 401.

    With ?hard=true the row is deleted entirely instead of soft-revoked —
    this is the "remove entry" action for revoked keys in the UI. Only the
    owner can delete their own key.
    """
    row = (
        db.query(MCPUserToolKey)
        .filter(MCPUserToolKey.id == key_id, MCPUserToolKey.owner_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    if hard:
        db.delete(row)
        db.commit()
        logger.info(f"User {current_user.username} deleted tool API key id={row.id}")
        return {"status": "deleted", "id": key_id}
    row.is_active = False
    row.revoked_at = datetime.now(UTC)
    db.commit()
    logger.info(f"User {current_user.username} revoked tool API key id={row.id}")
    return {"status": "revoked", "id": row.id}


class ToolKeyRevealIn(BaseModel):
    password: str = Field(..., description="The account password, re-entered to re-view the key.")


@router.post("/api-keys/{key_id}/reveal")
def reveal_tool_api_key(
    key_id: int,
    body: ToolKeyRevealIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Re-view a tool key's plaintext after re-entering the account password.

    Session JWT only (Tool API Keys are scoped away from /api/mcp/api-keys/*).
    The plaintext comes from the Fernet-encrypted copy stored at creation —
    the value is returned in memory for the response and never logged.
    """
    if not verify_password(body.password[:72], current_user.hashed_password):
        logger.info(f"User {current_user.username} failed tool-key reveal (wrong password) for key id={key_id}")
        raise HTTPException(status_code=401, detail="Invalid password.")
    row = (
        db.query(MCPUserToolKey)
        .filter(MCPUserToolKey.id == key_id, MCPUserToolKey.owner_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    if not row.key_encrypted:
        raise HTTPException(
            status_code=410,
            detail="This key was created before re-viewing was available and cannot be recovered. Add a new key to get one you can re-view.",
        )
    try:
        plaintext = decrypt_secret(row.key_encrypted)
    except InvalidToken as err:
        logger.warning(
            f"mcp: stored tool key id={row.id} for user {current_user.username} could not be "
            "decrypted (InvalidToken) - the server encryption key (MCP_ENCRYPTION_KEY/SECRET_KEY) "
            "likely changed since it was created."
        )
        raise HTTPException(
            status_code=409,
            detail=(
                "This key can no longer be decrypted: the server's encryption key changed since "
                "you created it. Add a new key to replace it."
            ),
        ) from err
    logger.info(f"User {current_user.username} re-viewed tool API key id={row.id}")
    return {"id": row.id, "name": row.name, "key": plaintext}


# ---------------------------------------------------------------------------
# Platform connections (the Overview's save-as-platform)
# ---------------------------------------------------------------------------

# The wizard's fixed platform set (12-20 overview rework): the "Custom AI
# Platform" escape hatch leads, then the platforms Eepy has built-in setup
# flows for. The frontend renders one wizard card per key.
PLATFORM_KEYS = ("custom", "open-webui", "gemini", "opencode", "claude-desktop", "cursor")

PLATFORM_LABELS = {
    "custom": "Custom AI Platform",
    "open-webui": "Open WebUI",
    "gemini": "Google Gemini",
    "opencode": "Opencode",
    "claude-desktop": "Claude Desktop",
    "cursor": "Cursor",
}


class PlatformConnectionIn(BaseModel):
    platform: str = Field(..., description="One of the wizard's platform keys.")
    display_name: str | None = Field(None, max_length=60, description="Defaults to the platform's label.")


class PlatformConnectionUpdateIn(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=60)


class PlatformConnectionOut(BaseModel):
    id: int
    platform: str
    display_name: str
    created_at: datetime
    updated_at: datetime | None


# Key-name aliases for the one-time backfill seed below (the built-in
# platforms, matched case-insensitively against the user's existing
# tool-key names; no match = custom).
_PLATFORM_SEED_ALIASES = (
    ("open-webui", ("open webui",)),
    ("gemini", ("gemini",)),
    ("opencode", ("opencode",)),
    ("claude-desktop", ("claude",)),
    ("cursor", ("cursor",)),
)


def _seed_platforms_from_tool_keys(
    db: Session, user: User, existing: list[MCPPlatformConnection]
) -> bool:
    """Backfill (12-20): account for the user's existing active tool keys
    in their Active Connections list, for accounts that predate the setup
    wizard.

    Per-key idempotent: a key gets a row the first time it is seen without
    one (tool_key_id is the marker, so renaming a card never breaks the
    match), and a wizard save never blocks the remaining keys. Deleting a
    seeded card re-seeds it on the next load - accepted v1 behavior. The
    keys themselves are never touched. Returns True if any row was created
    (the caller re-queries).
    """
    seeded_key_ids = {r.tool_key_id for r in existing if r.tool_key_id is not None}
    keys = (
        db.query(MCPUserToolKey)
        .filter(MCPUserToolKey.owner_id == user.id, MCPUserToolKey.is_active == True)  # noqa: E712
        .order_by(MCPUserToolKey.id)
        .all()
    )
    added = 0
    for key in keys:
        if key.id in seeded_key_ids:
            continue
        lowered = (key.name or "").lower()
        platform = "custom"
        for platform_key, aliases in _PLATFORM_SEED_ALIASES:
            if any(alias in lowered for alias in aliases):
                platform = platform_key
                break
        db.add(MCPPlatformConnection(
            user_id=user.id,
            platform=platform,
            display_name=(key.name or "").strip() or PLATFORM_LABELS[platform],
            tool_key_id=key.id,
        ))
        added += 1
    if added:
        db.commit()
        return True
    return False


@router.get("/platforms", response_model=list[PlatformConnectionOut])
def list_platform_connections(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List the user's connected AI platforms (the Overview's Active
    Connections cards), newest first. One row per completed wizard run,
    plus one row per the user's active tool keys (the 12-20 backfill -
    per-key idempotent; the keys themselves are never touched).
    """
    rows = (
        db.query(MCPPlatformConnection)
        .filter(MCPPlatformConnection.user_id == current_user.id)
        .order_by(MCPPlatformConnection.created_at.desc(), MCPPlatformConnection.id.desc())
        .all()
    )
    if _seed_platforms_from_tool_keys(db, current_user, rows):
        rows = (
            db.query(MCPPlatformConnection)
            .filter(MCPPlatformConnection.user_id == current_user.id)
            .order_by(MCPPlatformConnection.created_at.desc(), MCPPlatformConnection.id.desc())
            .all()
        )
    return rows


@router.post("/platforms", response_model=PlatformConnectionOut, status_code=201)
def create_platform_connection(
    body: PlatformConnectionIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Record a completed setup-wizard run (save-as-platform).

    The row is a connection RECORD for the Overview (the connected-platforms
    count + the Active Connections card) - it stores no credentials, and the
    same platform key may be saved more than once.
    """
    if body.platform not in PLATFORM_KEYS:
        raise HTTPException(
            status_code=400, detail=f"Unknown platform. Expected one of: {', '.join(PLATFORM_KEYS)}"
        )
    name = (body.display_name or "").strip() or PLATFORM_LABELS[body.platform]
    row = MCPPlatformConnection(
        user_id=current_user.id,
        platform=body.platform,
        display_name=name[:60],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    logger.info(f"User {current_user.username} saved platform connection id={row.id} platform={row.platform}")
    return row


@router.patch("/platforms/{platform_id}", response_model=PlatformConnectionOut)
def update_platform_connection(
    platform_id: int,
    body: PlatformConnectionUpdateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Rename one of the user's connected platforms (the card's edit path)."""
    row = (
        db.query(MCPPlatformConnection)
        .filter(MCPPlatformConnection.id == platform_id, MCPPlatformConnection.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    row.display_name = body.display_name.strip()[:60]
    db.commit()
    db.refresh(row)
    return row


@router.delete("/platforms/{platform_id}")
def delete_platform_connection(
    platform_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove one of the user's connected platforms (the card's remove path)."""
    row = (
        db.query(MCPPlatformConnection)
        .filter(MCPPlatformConnection.id == platform_id, MCPPlatformConnection.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    db.delete(row)
    db.commit()
    logger.info(f"User {current_user.username} deleted platform connection id={platform_id}")
    return {"status": "deleted", "id": platform_id}


# ---------------------------------------------------------------------------
# Template library
# ---------------------------------------------------------------------------
@router.get("/templates/list", response_model=list[TemplateOut])
def list_templates(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all admin-approved, globally-enabled MCP templates."""
    templates = (
        db.query(MCPTemplate)
        .filter(MCPTemplate.approved_by_admin == True, MCPTemplate.enabled_global == True)  # noqa: E712
        .order_by(MCPTemplate.name)
        .all()
    )
    return [
        TemplateOut(
            id=t.id,
            name=t.name,
            description=t.description,
            config_schema=t.config_schema or {},
            image_tag=t.image_tag,
            repo_url=t.repo_url,
            approved_by_admin=t.approved_by_admin,
            enabled_global=t.enabled_global,

            auth_mode="oauth" if mcp_oauth.oauth_config(t) else None,
            # Template-level facts the "My MCP Servers" cards render: the
            # captured tool count (0 until discovery stores schemas), the
            # runtime (the cards hide tool discovery for anything but a
            # sidecar-backed mcp-server), and the HOSTED marker - only
            # runtime_config.url templates are "hosted" (F11: the native
            # runtime is NOT hosted, it is the legacy in-backend path).
            tool_count=len({
                str(x["name"]) for x in (t.discovered_tools or [])
                if isinstance(x, dict) and x.get("name")
            }),
            runtime=t.runtime,
            hosted=(t.runtime == "mcp-server"
                    and bool(str((t.runtime_config or {}).get("url") or "").strip())),
        )
        for t in templates
    ]


# ---------------------------------------------------------------------------
# Connection configuration (credential lifecycle)
# ---------------------------------------------------------------------------
def _remarkable_register_code(code: str) -> str:
    """Exchange a reMarkable one-time code for a device token, on the server.

    The device flow is a single POST (upstream remarkable_mcp.sync.
    register_device, verified at submodule 5b8fa7f): the code + a fresh
    device id in, the raw device token out. The token is returned in the
    same JSON form the upstream writes to ~/.rmapi, so the sidecar's cloud
    client consumes it unchanged (load_client_from_token). The one-time code
    is single-use and expires quickly; a bad exchange maps to a 400 with the
    user-facing cause. This is what makes the connect form server-side: the
    user pastes the code, nothing runs on their own machine (decided 12-12).
    """
    url = "https://webapp-prod.cloud.remarkable.engineering/token/json/2/device/new"
    body = {"code": code, "deviceDesc": "desktop-linux", "deviceID": str(uuid.uuid4())}
    try:
        resp = httpx.post(url, json=body, timeout=30)
    except httpx.HTTPError as err:
        raise HTTPException(
            status_code=502,
            detail=f"Could not reach the reMarkable cloud to complete the registration: {err}",
        ) from err
    if resp.status_code == 200 and resp.text.strip():
        return json.dumps({"devicetoken": resp.text.strip(), "usertoken": ""})
    raise HTTPException(
        status_code=400,
        detail=(
            "Registration with that one-time code failed. Codes are single-use and "
            "expire quickly: get a fresh one at my.remarkable.com/device/desktop/connect "
            "and try again."
        ),
    )


# ---------------------------------------------------------------------------
# Auto-discovery on register (F18): the best-effort, post-commit per-connection
# capture. The register itself NEVER waits on it and never fails because of it.
# ---------------------------------------------------------------------------
def _auto_discover_eligible(template: MCPTemplate) -> bool:
    """Should a successful register fire the background auto-capture?

    Only sidecar-backed mcp-server templates: hosted remote MCPs
    (runtime_config.url) belong to the hosted lifecycle, and per-user OAuth
    templates have NO capturable upstream at register time (the token does not
    exist until the provider login completes) - capturing then would only ever
    record a failure.
    """
    if template.runtime != "mcp-server":
        return False
    rctx = template.runtime_config or {}
    if str(rctx.get("url") or "").strip():
        return False
    if mcp_oauth.oauth_config(template) is not None:
        return False
    return True


# F20: concurrent auto-captures are deduped per (user, template, credentials) -
# the SAME identity a sidecar is keyed on. A register of one template is an
# upsert (the row count never grows and nothing else bounds it), so without
# this guard an N-deep register loop spawns N sidecars of the same image from
# the same credentials. Node-local by nature: the task runs in the process
# that took the request, and only that process can hold the capture.
_AUTO_CAPTURE_INFLIGHT: set[str] = set()


async def auto_discover_after_register(user_id: int, template_id: str,
                                       instance_key: str | None) -> None:
    """The background best-effort capture behind POST /config/register (F18).

    Runs POST-commit (the register response is already out), so it opens its
    OWN session (the request's is closed by then). A capture failure is logged
    and marked on the row (capture_tools_for_config sets discovery_failed);
    it must never surface as a register error - the connect already succeeded.

    Bounded on BOTH axes (F20), because it spawns an ephemeral sidecar holding
    the caller's decrypted credentials: it is charged to the SAME per-user MCP
    budget as the proxy/test/discover routes (over budget = skip + log; the
    connect already succeeded), and concurrent captures of one (user, template,
    credentials) collapse onto the in-flight one.
    """
    db = SessionLocal()
    dedup: str | None = None
    try:
        user = db.query(User).filter(User.id == user_id).first()
        template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
        if not user or not template:
            return
        cfg_row = _instance_row_for_write(db, user, template_id, instance_key)
        if not cfg_row or not cfg_row.is_active:
            return
        # Dedup identity: the bridge key (user + template + exact credentials)
        # for a readable blob; a row whose blob no longer decrypts dedups per
        # row instead (its capture is going to fail on the decrypt anyway).
        try:
            dedup = mcp_bridge.key_for(user_id, template_id, decrypt_credentials(cfg_row.credentials_json))
        except Exception:
            dedup = f"row:{cfg_row.id}"
        if dedup in _AUTO_CAPTURE_INFLIGHT:
            logger.info(
                f"mcp: auto-discovery after register SKIPPED (an identical capture is already "
                f"in flight) for '{template_id}' (user id={user_id}, "
                f"instance={instance_key or 'primary'})"
            )
            return
        # F20 budget: charge BEFORE spawning anything.
        try:
            rate_limit.mcp_tool_call_limiter.hit(user_id)
        except rate_limit.McpRateLimited:
            logger.info(
                f"mcp: auto-discovery after register SKIPPED (per-user MCP budget exceeded) "
                f"for '{template_id}' (user id={user_id}, instance={instance_key or 'primary'})"
            )
            return
        _AUTO_CAPTURE_INFLIGHT.add(dedup)
        try:
            await capture_tools_for_config(db, user, template, cfg_row)
        except Exception as exc:
            logger.info(
                f"mcp: auto-discovery after register failed for '{template_id}' "
                f"(user id={user_id}, instance={instance_key or 'primary'}): {exc.__class__.__name__}"
            )
        finally:
            _AUTO_CAPTURE_INFLIGHT.discard(dedup)
    except Exception:
        logger.exception("mcp: auto-discovery background task crashed")
    finally:
        db.close()


@router.post("/config/register")
def register_mcp_config(
    body: ConfigRegisterIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Encrypt credentials and store (or upsert) ONE instance of a template.

    Upsert granularity is (owner, template, instance_key) - NOT (owner,
    template): a user may hold several independent connections to the same
    integration (two Portainer servers, a personal + a work Spotify account),
    and saving one must never clobber another. No instance_key means the
    PRIMARY row, which is exactly what every pre-existing client sends, so the
    legacy upsert behavior is unchanged.
    """
    template = db.query(MCPTemplate).filter(MCPTemplate.id == body.template_id).first()
    if not template or not template.approved_by_admin or not template.enabled_global:
        raise HTTPException(status_code=404, detail=f"Template '{body.template_id}' is not available.")

    # Reject a malformed instance key here, where it is created (422) rather
    # than silently storing something that cannot appear in a URL or a tool name.
    instance = normalize_instance_key(body.instance_key)
    label = body.name_display or body.display_name
    creds = dict(body.credentials_json)

    existing = _instance_row_for_write(db, current_user, body.template_id, instance)
    old_creds: dict = {}
    if existing:
        try:
            old_creds = decrypt_credentials(existing.credentials_json)
        except Exception:
            old_creds = {}

    # Edit-save merge semantics (F2): start from the STORED credentials and
    # overwrite with every NON-BLANK received value - a blank or absent key
    # keeps the stored value, for ANY key (not just password fields or the
    # oauth client_id field), so oauth token blobs and out-of-schema keys
    # survive an edit save. The wizard cannot prefill secrets and its edit
    # mode no longer marks fields required, so a blank field means "keep".
    if old_creds:
        merged: dict[str, str] = dict(old_creds)
        for key, value in creds.items():
            if str(value if value is not None else "").strip() == "":
                continue  # blank received value: the stored one wins
            merged[key] = value
        creds = merged

    if body.template_id == "bookstack":
        # Fail-fast at connect time: the BookStack MCP server uses
        # BOOKSTACK_URL verbatim as the API base URL (it does not append
        # /api), so a URL without the /api suffix makes every tool call
        # hit the site's HTML routes and come back as the login page.
        bookstack_url = str(creds.get("BOOKSTACK_URL") or "").strip().rstrip("/")
        if bookstack_url and not bookstack_url.lower().endswith("/api"):
            raise HTTPException(
                status_code=400,
                detail=(
                    "BOOKSTACK_URL must include the /api suffix "
                    "(e.g. https://docs.example.com/api). The BookStack server "
                    "uses it verbatim as the API base URL; without /api, every "
                    "tool call returns the site's login page instead of API "
                    "responses."
                ),
            )
        # The UI submits the token as two fields (ID + secret); the sidecar
        # expects the combined token_id:token_secret form, so join here.
        # An empty pair on an EDIT keeps the stored token (the user may only
        # be changing the URL); the legacy combined form is still accepted.
        token_id = str(creds.pop("BOOKSTACK_TOKEN_ID", "") or "").strip()
        token_secret = str(creds.pop("BOOKSTACK_TOKEN_SECRET", "") or "").strip()
        combined = str(creds.pop("BOOKSTACK_TOKEN", "") or "").strip()
        if not (token_id or token_secret or combined):
            old_token = str(old_creds.get("BOOKSTACK_TOKEN") or "").strip()
            if existing and old_token:
                creds["BOOKSTACK_TOKEN"] = old_token
            else:
                raise HTTPException(
                    status_code=400,
                    detail="BookStack requires both the Token ID and the Token Secret.",
                )
        elif token_id or token_secret:
            if not (token_id and token_secret):
                raise HTTPException(
                    status_code=400,
                    detail="BookStack requires both the Token ID and the Token Secret together.",
                )
            creds["BOOKSTACK_TOKEN"] = f"{token_id}:{token_secret}"
        elif combined:
            head, sep, tail = combined.partition(":")
            if sep and head.strip() and tail.strip():
                creds["BOOKSTACK_TOKEN"] = f"{head.strip()}:{tail.strip()}"
            else:
                raise HTTPException(
                    status_code=400,
                    detail="BookStack token must be the combined token_id:token_secret form.",
                )
    elif body.template_id == "remarkable":
        # Server-side register (12-12: the local-machine register flow is
        # not acceptable for a hosted sidecar): the form field takes the
        # one-time code and the host completes the device exchange, then the
        # derived token flows through the normal Fernet path and reaches the
        # sidecar via the 1:1 env mapping unchanged. A value that is already
        # a token (the saved JSON form or a raw JWT) is passed through
        # untouched, so an already-registered token still works.
        raw_token = str(creds.get("REMARKABLE_TOKEN") or "").strip()
        if raw_token and "devicetoken" not in raw_token and not raw_token.startswith("eyJ"):
            creds["REMARKABLE_TOKEN"] = _remarkable_register_code(raw_token)

    try:
        encrypted_blob = encrypt_credentials(creds)
    except ValueError as err:
        raise HTTPException(status_code=500, detail="Credential encryption is not configured on the server.") from err

    if existing:
        existing.credentials_json = encrypted_blob
        existing.name_display = label or existing.name_display
        existing.is_active = True
        # Only a credential change clears the card's "Error" state: a
        # label-only edit-save re-sends the stored credentials unchanged
        # (the merge above keeps every blank field), so the pill must
        # survive it. Any-upsert-hit clearing wiped a live error on a
        # plain rename.
        if old_creds != creds:
            existing.last_error = None
        db.commit()
        db.refresh(existing)
        cfg = existing
    else:
        cfg = UserMCPConfig(
            owner_id=current_user.id,
            template_name=body.template_id,
            name_display=label,
            instance_key=instance,
            credentials_json=encrypted_blob,
            is_active=True,
        )
        db.add(cfg)
        try:
            db.commit()
        except IntegrityError:
            # F9: the partial unique indexes (one primary + one row per
            # (owner, template, instance)) rejected a duplicate insert - two
            # concurrent saves of the same instance raced past the upsert
            # lookup. Surface the conflict at the route instead of letting an
            # arbitrary .first() pick a row later.
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=(
                    f"A {body.template_id} connection for this instance already exists "
                    "(concurrent save?). Refresh the connection list and try again."
                ),
            ) from None
        db.refresh(cfg)

    # F15: re-registering the SAME credentials revives a retired bridge key -
    # the delete route marked it dead, and a fresh sidecar may spawn again.
    # (The key is a pure hash of user + template + credentials, so the same
    # creds recompute to the same key.) Best-effort: a failure here must never
    # fail the register.
    try:
        mcp_bridge.clear_dead(mcp_bridge.key_for(current_user.id, body.template_id, creds))
    except Exception:
        pass

    # Never log credential values. Log only which template was connected.
    logger.info(
        f"User {current_user.username} registered {body.template_id} config id={cfg.id}"
        + (f" instance={cfg.instance_key}" if cfg.instance_key else "")
    )
    # F18: best-effort per-connection auto-discovery, post-commit. The connect
    # already succeeded - the capture runs as a background task and a failure
    # is logged + marked on the row (discovery_failed), never surfaced here.
    # F20: the task charges the per-user MCP budget and dedups concurrent
    # captures of the same (user, template, credentials), so a register loop
    # cannot spawn N sidecars.
    if _auto_discover_eligible(template):
        background_tasks.add_task(
            auto_discover_after_register, current_user.id, template.id, cfg.instance_key
        )
    out = _config_to_out(cfg, template)
    # Return the unified proxy URL alongside the config so the UI can surface it
    # (instance-scoped: the keyed shape carries the /inst/{key} segment).
    return {**out.model_dump(), "proxy_url": proxy_path_for(body.template_id, cfg.instance_key or None)}


@router.get("/config/list", response_model=list[ConfigOut])
def list_my_configs(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List the current user's MCP connections (never includes credentials).

    One row per INSTANCE: several entries may share a template_name (the
    dashboard groups them into a section per integration). Each entry carries
    its instance_key (None = primary), label and last_error.
    """
    configs = (
        db.query(UserMCPConfig)
        .filter(UserMCPConfig.owner_id == current_user.id)
        .order_by(UserMCPConfig.template_name.asc(), UserMCPConfig.created_at.asc())
        .all()
    )
    templates = {t.id: t for t in db.query(MCPTemplate).all()}
    return [_config_to_out(c, templates.get(c.template_name)) for c in configs]


@router.get("/config/{template_id}/credentials/prefill")
def get_credentials_prefill(
    template_id: str,
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Non-secret credential values for the edit wizard to prefill.

    Password-type fields (per the template schema) are NEVER returned —
    secrets are write-only; the edit flow keeps them when left blank.
    Keys that are not in the current schema are also excluded (e.g. the
    legacy combined BookStack token).
    """
    cfg = _instance_row(db, current_user, template_id, _query_instance(instance))
    if not cfg:
        raise HTTPException(status_code=404, detail="Not found")
    template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    props = ((template.config_schema or {}).get("properties") or {}) if template else {}
    try:
        creds = decrypt_credentials(cfg.credentials_json)
    except Exception:
        return {"template_id": template_id, "prefill": {}}
    prefill = {
        k: str(v)
        for k, v in creds.items()
        if k in props and (props.get(k) or {}).get("type") != "password"
    }
    return {"template_id": template_id, "prefill": prefill}


@router.delete("/config/{template_id}")
def delete_mcp_config(
    template_id: str,
    instance: str | None = Query(None, description="Instance key to delete (absent = the primary instance)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete ONE instance of a template.

    Sidecar teardown is deliberately conservative: the bridge key is
    (user, template, hash-of-credentials), so two instances that happen to
    share credentials SHARE a live sidecar. Killing it while another active
    row still needs it would drop a working connection for no security gain -
    so sidecars are torn down only when this was the LAST active row for the
    (user, template) pair (the idle reaper covers the rest).
    """
    cfg = _instance_row(db, current_user, template_id, _query_instance(instance))
    if not cfg:
        raise HTTPException(status_code=404, detail="Not found")
    # F15: retire this instance's bridge key BEFORE the delete commit, so the
    # spawn-after-kill window has no hole: a concurrent call can neither reuse
    # the live sidecar nor spawn a fresh one from the deleted credentials
    # (acquire_instance refuses dead keys). The key is a pure hash of
    # user + template + credentials. It is retired ONLY when no other ACTIVE
    # row still uses it - instances that share credentials share one sidecar,
    # and a survivor must keep working. Undecryptable creds cannot have keyed
    # a sidecar in the first place, so the failure path is a no-op.
    try:
        candidate_key = mcp_bridge.key_for(
            current_user.id, template_id, decrypt_credentials(cfg.credentials_json))
        survivor_keys: set[str] = set()
        for other in (
            db.query(UserMCPConfig)
            .filter(UserMCPConfig.owner_id == current_user.id,
                    UserMCPConfig.template_name == template_id,
                    UserMCPConfig.is_active == True,  # noqa: E712
                    UserMCPConfig.id != cfg.id)
            .all()
        ):
            try:
                survivor_keys.add(mcp_bridge.key_for(
                    current_user.id, template_id, decrypt_credentials(other.credentials_json)))
            except Exception:
                pass
        if candidate_key not in survivor_keys:
            mcp_bridge.mark_dead(candidate_key)
    except Exception:
        pass
    # Metering: the usage rows OUTLIVE the connection (that is the point of the
    # SET NULL FK - the call happened and stays countable). Null config_id here
    # explicitly instead of relying on the database's ON DELETE SET NULL: the
    # declared cascade only fires where FK enforcement is on, and an explicit
    # UPDATE holds on every engine (including the SQLite test DB).
    db.query(MCPUsageEvent).filter(MCPUsageEvent.config_id == cfg.id).update(
        {MCPUsageEvent.config_id: None}, synchronize_session=False)
    db.delete(cfg)
    db.commit()
    others = (
        db.query(UserMCPConfig)
        .filter(UserMCPConfig.owner_id == current_user.id,
                UserMCPConfig.template_name == template_id,
                UserMCPConfig.is_active == True)  # noqa: E712
        .count()
    )
    if others:
        logger.info(
            f"User {current_user.username} deleted one {template_id} instance "
            f"({others} left) - sidecars kept (another instance may share them)"
        )
        return {"status": "deleted", "template_id": template_id, "instances_remaining": others}
    # The user's live sidecar (if any) still holds their DECRYPTED credentials
    # in its process env — tear it down NOW instead of letting the idle
    # reaper keep it up to EEPY_MCP_INSTANCE_IDLE_TIMEOUT more. Sync def on
    # purpose: this runs in the threadpool, where the blocking Docker/proc
    # calls are allowed.
    killed = mcp_bridge.kill_instances_for_user(current_user.id, template_id)
    logger.info(f"User {current_user.username} deleted {template_id} config (sidecars killed: {killed})")
    return {"status": "deleted", "template_id": template_id}


@router.get("/config/{template_id}/mcp-url")
def mcp_proxy_url(
    template_id: str,
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the unified proxy URL an agent should point its MCP client at.

    Per architecture: a single backend endpoint per integration, routed through
    /api/mcp/proxy/{template_id}/* (additional instances add the
    /inst/{instance_key} segment). The agent authenticates with its Eepy JWT.
    """
    cfg = _instance_row(db, current_user, template_id, _query_instance(instance))
    if not cfg or not cfg.is_active:
        raise HTTPException(status_code=404, detail=f"No active {template_id} connection.")
    return {
        "template_id": template_id,
        "instance_key": cfg.instance_key or None,
        "proxy_url": proxy_path_for(template_id, cfg.instance_key or None),
        "usage": "Send MCP tool calls to POST {proxy_url}/{tool}?params=... with your Eepy Bearer token.",
    }



# ---------------------------------------------------------------------------
# Hosted remote MCP: per-user OAuth login (Uber / Uber Eats class)
# ---------------------------------------------------------------------------
def _oauth_page(message: str, status: int = 200) -> HTMLResponse:
    """The result page shown in the browser tab the provider bounces to."""
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Eepy</title><style>body{background:#0f1115;color:#e6e6e6;"
        "font-family:system-ui,sans-serif;display:flex;align-items:center;"
        "justify-content:center;height:100vh;margin:0}"
        "div{max-width:26rem;text-align:center;line-height:1.6}"
        "</style></head><body><div>" + message + "</div></body></html>",
        status_code=status,
    )


@router.post("/config/{template_id}/oauth/authorize")
def mcp_oauth_authorize(
    template_id: str,
    request: Request,
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Start a per-user OAuth login: returns the provider's authorize URL.

    The browser opens that URL (authorization code + PKCE); after the user
    logs in, the provider bounces to GET /api/mcp/oauth/callback.

    ``?instance=`` (F19) scopes the login to ONE instance: the key rides the
    signed state, so the public callback stores the token blob on THAT row
    instead of an arbitrary one. Omit it for the primary instance.
    """
    template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    if not template or not template.approved_by_admin or not template.enabled_global:
        raise HTTPException(status_code=404, detail=f"Template '{template_id}' is not available.")
    rc = template.runtime_config or {}
    if not isinstance(rc.get("oauth"), dict):
        raise HTTPException(status_code=400, detail=f"Template '{template_id}' has no OAuth login.")
    if mcp_oauth.oauth_config(template) is None:
        raise HTTPException(
            status_code=503,
            detail="OAuth login not fully configured yet (provider client_id missing).",
        )
    try:
        url = mcp_oauth.build_authorize_url(template, current_user.id, mcp_oauth.oauth_base_url(),
                                            _query_instance(instance))
    except mcp_oauth.OAuthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"url": url}


@router.get("/oauth/cimd/{template_id}")
def mcp_oauth_cimd_document(template_id: str):
    """Public client ID metadata document (CIMD) for hosted OAuth templates
    whose authorization server supports client_id_metadata_document and has
    no dynamic client registration (ElevenLabs). The provider fetches this
    URL server-side during the user's sign-in, so it is PUBLIC by design:
    client metadata only - no credentials, no tokens, no user data, and no
    user session is needed or accepted. Unknown or non-CIMD template ids
    404 (the document body is built from the seeded template - the single
    source of truth for the redirect and scopes)."""
    doc = mcp_oauth.cimd_document(template_id)
    if doc is None:
        raise HTTPException(
            status_code=404,
            detail=f"No client metadata document for template '{template_id}'.",
        )
    return doc



def _content_disposition(filename: str) -> str:
    """Build a Content-Disposition header, sanitizing the filename.

    Strip everything except alphanumerics, space, dot, underscore and dash;
    cap at 200 chars; fall back to original.bin.
    """
    safe = "".join(c for c in (filename or "").strip() if c.isalnum() or c in " ._-")[:200] or "original.bin"
    return f'attachment; filename="{safe}"'


@router.get("/asset/{token}")
async def mcp_asset_download(token: str, db: Session = Depends(get_db)):
    """Serve a user's own asset through a signed URL.

    PUBLIC by design - the HMAC-signed token IS the bearer (same posture as
    the CIMD document route: no session needed or accepted). The verified
    payload identifies the template, user, and asset; the route only ever
    reads that user's own active config, so tenancy is enforced by the token.
    """
    payload = signed_files.verify_token(token)
    if payload is None:
        raise HTTPException(status_code=410, detail="Link expired or invalid.")
    if payload["t"] != "immich":
        raise HTTPException(status_code=404, detail="Not found.")
    user = db.query(User).filter(User.id == payload["u"]).first()
    if not user:
        raise HTTPException(status_code=404, detail="Not found.")
    creds = _load_active_creds(db, user, "immich")
    base_url = str(creds.get("IMMICH_BASE_URL") or "").strip().rstrip("/")
    api_key = str(creds.get("IMMICH_API_KEY") or "").strip()
    if not base_url or not api_key:
        raise HTTPException(status_code=404, detail="Not found.")
    target = f"{base_url}/api/assets/{payload['a']}/original"
    client = httpx.AsyncClient(timeout=30)  # NOT `async with` - body streams after return
    try:
        req = client.build_request("GET", target, headers={"x-api-key": api_key})
        r = await client.send(req, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(status_code=502, detail="Upstream unreachable.") from None
    if r.status_code == 404:
        await r.aclose()
        await client.aclose()
        raise HTTPException(status_code=404, detail="Asset not found.")
    if r.status_code != 200:
        await r.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail="Upstream error.")
    media_type = r.headers.get("content-type") or "application/octet-stream"
    headers = {"Content-Disposition": _content_disposition(payload.get("n") or "")}
    length = r.headers.get("content-length")
    if length and length.isdigit():
        headers["Content-Length"] = length

    async def gen():
        try:
            async for chunk in r.aiter_bytes(64 * 1024):
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    return StreamingResponse(gen(), status_code=200, media_type=media_type, headers=headers)


@router.get("/oauth/callback")
async def mcp_oauth_callback(
    request: Request,
    code: str = Query(default=""),
    state: str = Query(default=""),
    db: Session = Depends(get_db),
):
    """Public OAuth callback — the state JWT (not a session) authenticates it.

    Exchange the code for tokens and Fernet-encrypt them into the user's
    config row (same table and at-rest guarantees as every other template).
    Errors are rendered user-safe: no tokens, no secrets, provider text
    escaped.
    """
    payload = mcp_oauth.decode_state(state)
    if not payload:
        return _oauth_page("<b>Login state is invalid or expired.</b><br>Try connecting again.",
                           status=400)
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError):
        return _oauth_page("<b>Login state is invalid.</b><br>Try connecting again.", status=400)
    user = db.query(User).filter(User.id == user_id).first()
    template = db.query(MCPTemplate).filter(MCPTemplate.id == payload.get("tid")).first()
    if not user or not template:
        return _oauth_page("<b>Login state is invalid.</b><br>Try connecting again.", status=400)
    if not template.approved_by_admin or not template.enabled_global:
        return _oauth_page("<b>This integration is no longer available.</b>", status=400)
    if mcp_oauth.oauth_config(template) is None:
        return _oauth_page("<b>This integration is not configured for OAuth login.</b>", status=400)
    # F19: the target instance rode the signed state (the callback is public and
    # carries no session). F27: it scopes BOTH halves of the exchange - the
    # config resolution below (the client_id the authorize URL was built from,
    # read from that instance's own row) and the token write further down.
    instance_key = _query_instance(str(payload.get("ik") or "")) or None
    try:
        cfg = mcp_oauth.complete_config_for_user(template, user.id, instance_key)
    except mcp_oauth.OAuthError as exc:
        return _oauth_page(f"<b>Login failed.</b><br>{html.escape(str(exc))}", status=400)
    if not code:
        return _oauth_page("<b>Login failed: the provider did not return a code.</b>", status=400)
    redirect_uri = str(cfg.get("redirect_uri") or mcp_oauth.default_redirect_uri(mcp_oauth.oauth_base_url()))
    try:
        tokens = await asyncio.to_thread(
            mcp_oauth.exchange_code, cfg, code, payload["cv"], redirect_uri)
    except mcp_oauth.OAuthError as exc:
        return _oauth_page(f"<b>Login failed.</b><br>{html.escape(str(exc))}", status=400)
    # The token blob lands on THAT instance's row (instance_key, resolved
    # from the signed state before the code exchange).
    try:
        await asyncio.to_thread(
            mcp_oauth.store_tokens, user.id, template, mcp_oauth.tokens_to_creds(tokens),
            instance_key)
    except ValueError:
        return _oauth_page(
            "<b>Login completed, but token storage is not configured on the server.</b>",
            status=400)
    except IntegrityError:
        # Two login tabs for the same instance finished together: the second
        # insert hit the partial unique index. A clean conflict page, never a
        # 500 - the first callback's row is the live one.
        return _oauth_page(
            "<b>That connection was already completed in another tab.</b>"
            "<br>Go back to Eepy and refresh the server list.",
            status=409)
    label = html.escape(str(cfg.get("auth_label") or template.name))
    return _oauth_page(f"<b>Connected to {label}.</b><br>You can close this tab and go back to Eepy.")


# ---------------------------------------------------------------------------
# Connection test
# ---------------------------------------------------------------------------
@router.post("/config/{template_id}/test")
async def test_mcp_connection(
    template_id: str,
    # Sync dependency (threadpool): auth (JWT or Tool API Key — eekey route
    # scoping enforced there) + template lookup + credential decryption for the
    # requested INSTANCE (?instance=; absent = the primary row).
    context: tuple[MCPTemplate, dict[str, str], User] = Depends(get_instance_test_context),
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    db: Session = Depends(get_db),
):
    """Validate stored credentials against the external API (read-only call).

    The verdict is also persisted on the instance row as ``last_error`` (or
    clears it), because that column is what the dashboard renders as the
    per-instance "Error" state.
    """
    template, creds, current_user, _cfg_row = context
    result = await _connection_test(template, creds, current_user, db, _query_instance(instance))
    await asyncio.to_thread(_record_test_outcome, db, current_user, template.id, instance, result)
    return result


def _record_test_outcome(db: Session, user: User, template_id: str,
                         instance: str | None, result: dict[str, Any]) -> None:
    """Store (or clear) the connection-test verdict on the instance row.

    Only the user-safe detail text is kept (never a credential value), capped
    to the column width. Sync on purpose — called via asyncio.to_thread.
    """
    cfg = _instance_row(db, user, template_id, _query_instance(instance))
    if not cfg:
        return
    ok = str(result.get("status") or "") == "ok"
    message = None if ok else (str(result.get("detail") or "Connection test failed.") or None)
    if message:
        message = message[:1000]
    if (cfg.last_error or None) == message:
        return
    cfg.last_error = message
    db.commit()


async def _connection_test(template: MCPTemplate, creds: dict[str, str],
                           current_user: User, db: Session,
                           instance_key: str | None = None) -> dict[str, Any]:
    """Validate stored credentials against the external API (read-only call).

    mcp-server runtime: run the template's `test_tool` (a read-only tool from
    the upstream server) through a short-lived sidecar. The server's text
    output is inspected for error markers.
    native runtime: the original hardcoded HappyFox path.
    """

    if template.runtime == "mcp-server":
        rctx = template.runtime_config or {}
        test_spec = rctx.get("test_tool") or {}

        fresh = await mcp_oauth.ensure_fresh_token(current_user, template, creds, instance_key)
        if fresh is not None:
            creds = fresh
        test_name = test_spec.get("name")
        if not test_name:
            # No known-schema test tool (e.g. token-based url templates):
            # fall back to a handshake + tools/list through a short-lived
            # instance. A bad token 401s at MCP initialize and the test
            # fails cleanly; a guessed tool schema would false-fail valid
            # tokens.
            try:
                tools = await mcp_bridge.discover_tools_for_template(
                    db, current_user, template, creds)
            except HTTPException as exc:
                return {"status": "failed", "detail": str(exc.detail)[:200]}
            return {"status": "ok", "detail": f"Connected - {len(tools)} tools discovered."}
        try:
            data, is_error = await mcp_bridge.bridge_call(
                current_user, template, creds, test_name, test_spec.get("arguments") or {})
        except mcp_bridge.BridgeError as exc:
            raise HTTPException(status_code=502, detail=f"Connection test failed: {exc}") from exc
        text = (data or "") if isinstance(data, str) else str(data)
        # Upstreams that swallow HTTP failures into fixed text (isError stays
        # false) declare the failure sentence(s) in runtime_config
        # `test_error_markers` so a bad credential still fails the test.
        markers = [str(m) for m in (rctx.get("test_error_markers") or []) if str(m)]
        if (is_error or re.search(r"^\s*Error\b", text) or "401" in text[:200]
                or "403" in text[:200] or any(m in text for m in markers)):
            return {"status": "failed",
                    "detail": "Authentication or upstream failure. "
                              + (text[:200] if text else "(no response body)")}
        return {"status": "ok", "detail": f"Sidecar responded via '{test_name}'."}

    # --- native HappyFox path (reference implementation) ---
    if template.id != "happyfox":
        raise HTTPException(
            status_code=400,
            detail=f"Connection test not implemented for '{template.id}'.",
        )

    domain = creds.get("HAPPYFOX_DOMAIN", "")
    api_key = creds.get("HAPPYFOX_API_KEY", "")
    auth_code = creds.get("HAPPYFOX_AUTH_CODE", "")
    if not (domain and api_key):
        raise HTTPException(status_code=400, detail="Stored credentials are incomplete.")

    base = _happyfox_base(domain)
    await asyncio.to_thread(assert_public_upstream, base)  # SSRF guard (DNS off-loop)
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{base}/tickets/",
                auth=(api_key, auth_code),
                params={"status": "_pending", "size": 1},
            )
    except httpx.HTTPError as exc:
        logger.warning(f"HappyFox connection test failed to reach {domain}: {exc.__class__.__name__}")
        raise HTTPException(status_code=502, detail="Could not reach the HappyFox instance.") from exc

    if r.status_code == 200:
        data = r.json()
        total = data.get("page_info", {}).get("count", "unknown")
        return {"status": "ok", "detail": f"Connected to {domain}. Pending tickets: {total}."}
    if r.status_code in (401, 403):
        return {"status": "failed", "detail": "Authentication failed (bad API key / auth code)."}
    return {"status": "failed", "detail": f"HappyFox returned HTTP {r.status_code}."}


# ---------------------------------------------------------------------------
# Tool discovery (per user, per instance)
# ---------------------------------------------------------------------------
def _tool_fingerprint(tool: dict[str, Any]) -> str:
    """Stable text for one tools/list entry (what 'changed' compares)."""
    return json.dumps(
        {k: tool.get(k) for k in ("description", "inputSchema", "outputSchema")},
        sort_keys=True,
        default=str,
    )


def _tools_diff(previous: list[dict] | None, current: list[dict]) -> dict[str, list[str]]:
    """{added, removed, changed} tool NAMES between two tools/list captures."""
    def index(tools: list[dict] | None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for t in tools or []:
            if isinstance(t, dict) and t.get("name"):
                out[str(t["name"])] = t
        return out

    before, after = index(previous), index(current)
    return {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "changed": sorted(n for n in set(before) & set(after)
                          if _tool_fingerprint(before[n]) != _tool_fingerprint(after[n])),
    }


def _mark_capture_failed(db: Session, cfg_row: UserMCPConfig) -> None:
    """Record a failed capture on the row (the card's "failed" badge, F18).

    Sync + best-effort: failing to RECORD the failure must never mask the
    capture error itself. Called via asyncio.to_thread from the async capture.
    """
    try:
        cfg_row.discovery_failed = True
        db.commit()
    except Exception:
        db.rollback()


def _decrypt_for_capture(cfg_row: UserMCPConfig, template: MCPTemplate,
                         user: User) -> dict[str, str]:
    """Decrypt the row's credentials for a capture, or raise the user-safe 409.

    SYNC on purpose (F26a): Fernet is blocking work, so the async capture
    calls this through asyncio.to_thread. An undecryptable blob is an explicit,
    actionable 409 (the server encryption key changed) and is logged without
    any credential value.
    """
    try:
        return decrypt_credentials(cfg_row.credentials_json)  # memory-only
    except InvalidToken as exc:
        logger.warning(
            f"mcp: {user.username} discovery aborted - stored {template.id} credentials "
            "could not be decrypted (InvalidToken) - the server encryption key "
            "(MCP_ENCRYPTION_KEY/SECRET_KEY) likely changed since they were saved."
        )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Your saved {template.id} credentials can no longer be decrypted (the server's "
                f"encryption key changed). Re-enter them via dashboard → MCP Servers, then run "
                f"discovery again."
            ),
        ) from exc
    except Exception as exc:
        logger.warning(
            f"mcp: {user.username} discovery aborted - stored {template.id} credentials "
            f"unreadable ({exc.__class__.__name__}). Re-connect first."
        )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Your saved {template.id} credentials are unreadable. Re-enter them via "
                f"dashboard → MCP Servers, then run discovery again."
            ),
        ) from exc


def _previous_capture(cfg_row: UserMCPConfig, template: MCPTemplate,
                      per_row: bool) -> list[dict] | None:
    """The capture a new capture is diffed against (the row's own, or the
    template's official one). SYNC on purpose: called through asyncio.to_thread
    so the JSON-column parse stays off the event loop (F26a)."""
    return _parse_row_capture(cfg_row.discovered_tools_json) if per_row else template.discovered_tools


async def capture_tools_for_config(db: Session, user: User, template: MCPTemplate,
                                   cfg_row: UserMCPConfig, per_row: bool = True) -> dict[str, Any]:
    """ONE tools/list capture shared by BOTH discovery entry points.

    Spawns an EPHEMERAL sidecar with the CALLING user's own stored credentials
    (the same trust model as the proxy: creds are decrypted in memory, reach
    only the sidecar's env, and are never logged or returned), runs tools/list,
    and tears the sidecar down.

    Storage (F6): ``per_row=True`` (the user-facing route + the register auto-
    capture) writes the CALLER'S OWN row (``discovered_tools_json``) and diffs
    against that row's previous per-connection capture; ``per_row=False`` (the
    superuser route) writes the template row (``discovered_tools`` - the
    official capture). A failure marks the row's ``discovery_failed`` (the
    card's "failed" badge) before re-raising.

    Returns {tool_count, added, removed, changed} counts against the previous
    capture plus the tool names, and clears the instance's recorded error.
    """
    # F26a: EVERYTHING synchronous in here is off the event loop - the Fernet
    # decrypt, the previous-capture parse and the diff fingerprinting (one
    # json.dumps per tool in the intersection; eBay-class captures carry
    # hundreds of tools). Only the awaits below yield.
    try:
        credentials = await asyncio.to_thread(_decrypt_for_capture, cfg_row, template, user)
    except HTTPException:
        await asyncio.to_thread(_mark_capture_failed, db, cfg_row)
        raise

    previous = await asyncio.to_thread(_previous_capture, cfg_row, template, per_row)
    try:
        tools = await mcp_bridge.discover_tools_for_template(db, user, template, credentials)
    except Exception:
        if per_row:
            await asyncio.to_thread(_mark_capture_failed, db, cfg_row)
        raise
    diff = await asyncio.to_thread(_tools_diff, previous, tools)
    if per_row:
        cfg_row.discovered_tools_json = tools
        cfg_row.tools_captured_at = datetime.now(UTC)
        cfg_row.discovery_failed = False
    else:
        template.discovered_tools = tools
        template.tools_discovered_at = datetime.now(UTC)
    cfg_row.last_error = None
    # F8: the commit is sync DB work - off the event loop (the
    # _record_test_outcome pattern). The routes stay async def (they await the
    # sidecar capture); only the commit is offloaded.
    await asyncio.to_thread(db.commit)
    logger.info(
        f"User {user.username} discovered {len(tools)} tools for '{template.id}'"
        + (f" instance={cfg_row.instance_key}" if cfg_row.instance_key else "")
        + ("" if per_row else " (official/template capture)")
        + f" (+{len(diff['added'])}/-{len(diff['removed'])}/~{len(diff['changed'])})"
    )
    return {
        "template_id": template.id,
        "instance_key": cfg_row.instance_key or None,
        "tool_count": len(tools),
        "added": len(diff["added"]),
        "removed": len(diff["removed"]),
        "changed": len(diff["changed"]),
        "tools": [str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name")],
    }


@router.post("/config/{template_id}/discover")
async def discover_mcp_config_tools(
    template_id: str,
    context: tuple[MCPTemplate, UserMCPConfig] = Depends(get_discover_context),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Re-capture this integration's tool schemas using the CALLER's own creds.

    The user-facing twin of the superuser discovery route: same ephemeral
    sidecar capture (shared helper `capture_tools_for_config`), scoped to one
    instance of the template. The capture is stored on the CALLER'S OWN row
    (per-connection capture, F6) - the template's official capture is only
    written by the superuser route. It needs an ACTIVE config for that instance
    (the credentials ARE the authorization: we can only call what you connected).

    Returns the {tool_count, added, removed, changed} diff against the row's
    previous per-connection capture so the card can report what moved.
    """
    template, cfg_row = context
    # F5: discovery spawns a sidecar and calls the upstream - charge it against
    # the SAME per-user budget as the proxy and connection-test routes.
    try:
        rate_limit.mcp_tool_call_limiter.hit(current_user.id)
    except rate_limit.McpRateLimited:
        raise HTTPException(
            status_code=429,
            detail="MCP request budget exceeded. Try again in a minute.",
            headers={"Retry-After": "60"},
        ) from None
    return await capture_tools_for_config(db, current_user, template, cfg_row)


# ---------------------------------------------------------------------------
# Metering: the EXACT per-call usage record + the per-instance read side
# ---------------------------------------------------------------------------
# One row per upstream tool call (models/mcp_models.MCPUsageEvent), written
# SYNCHRONOUSLY after the upstream call and before the response is returned.
# The dashboard's per-instance stats block reads the aggregation below; the
# raw rows are the source of truth (retention >= 1 year, no aggregation table,
# no pruning job yet - see the "Metering" section in AGENTS.md).

# The chart window is FIXED at 30 days (end users never see more). Older
# rows are still counted in the two lifetime totals - only the by-day series is
# windowed.
USAGE_WINDOW_DAYS = 30


def record_usage(db: Session, user: User | None, cfg_row: UserMCPConfig | None,
                 template_id: str, instance_key: str | None,
                 tool_name: str, ok: bool, latency_ms: float) -> None:
    """Meter ONE upstream tool call: a single insert + commit. NEVER raises.

    Plain sync `def` ON PURPOSE, and called directly (no asyncio.to_thread) from
    the async proxy paths: the insert is the exactness guarantee. A queue or a
    deferred/background write can lose counts on a crash, and this is a
    billing-grade record - the ~1-2ms commit is noise against a sidecar round
    trip measured in 100ms+ (this is the one deliberate, measured exception to
    Critical Nuance #5; see AGENTS.md > Metering).

    `cfg_row` may be None (the instance was deleted mid-flight, or a caller with
    no row): the row is still written with a NULL config_id, because the call
    DID happen. `instance_key` is normalized through the same resolver the rest
    of the module uses, so the read side can group on it.

    A metering failure is logged and swallowed: billing rows matter, but a
    broken meter must never break the proxy (the caller's tool call already
    succeeded by the time this runs).
    """
    if user is None:
        logger.warning("Metering skipped: no caller resolved for %s/%s", template_id, tool_name)
        return
    try:
        db.add(MCPUsageEvent(
            user_id=user.id,
            config_id=(cfg_row.id if cfg_row is not None else None),
            template_id=template_id,
            instance_key=_query_instance(instance_key),
            tool_name=tool_name,
            ok=bool(ok),
            latency_ms=max(0, int(round(latency_ms))),
            created_at=datetime.now(UTC),
        ))
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning(
            "Usage metering failed for user %s / %s / %s (%s) - the call itself succeeded",
            getattr(user, "id", None), template_id, tool_name, exc.__class__.__name__,
        )


def _usage_instance_filter(instance_key: str | None):
    """Filter fragment for one instance's usage rows.

    NULL and '' are the SAME primary instance (the F9 convention), so an
    unscoped read counts both spellings.
    """
    if instance_key:
        return MCPUsageEvent.instance_key == instance_key
    return or_(MCPUsageEvent.instance_key.is_(None), MCPUsageEvent.instance_key == "")


def _as_day(value: Any):
    """Coerce a grouped `date(created_at)` cell to a date (dialect-safe).

    PostgreSQL hands back a `datetime.date`; SQLite hands back the 'YYYY-MM-DD'
    string the DATETIME column stored. Tests run on SQLite, production on
    PostgreSQL, so both shapes are handled here rather than by a dialect branch.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _usage_window_start() -> datetime:
    """First day of the fixed USAGE_WINDOW_DAYS stat/chart window (UTC).

    ONE source of truth so the counts and the chart can never disagree: the
    boxes and the series both start here (12-13 21:04: the stats shown on
    the cards always cover a 30-day range; end users never see more).
    """
    today = datetime.now(UTC).date()
    return datetime(today.year, today.month, today.day, tzinfo=UTC) - timedelta(
        days=USAGE_WINDOW_DAYS - 1)


def _usage_series(db: Session, user: User, template_id: str,
                  instance_key: str | None) -> list[int]:
    """Calls per day for the last USAGE_WINDOW_DAYS days, oldest -> newest.

    Zero-filled (a day with no calls is a 0, not a missing slot) so the chart's
    x axis stays 30 slots wide. Day buckets are the stored (UTC) calendar days -
    the same wall clock every other `created_at` in this schema uses.
    """
    today = datetime.now(UTC).date()
    window_start = _usage_window_start()
    counts: dict[Any, int] = {}
    for day, count in (
        db.query(func.date(MCPUsageEvent.created_at), func.count(MCPUsageEvent.id))
        .filter(
            MCPUsageEvent.user_id == user.id,
            MCPUsageEvent.template_id == template_id,
            _usage_instance_filter(instance_key),
            MCPUsageEvent.created_at >= window_start,
        )
        .group_by(func.date(MCPUsageEvent.created_at))
        .all()
    ):
        key = _as_day(day)
        if key is not None:
            counts[key] = int(count or 0)
    days = [today - timedelta(days=USAGE_WINDOW_DAYS - 1 - i) for i in range(USAGE_WINDOW_DAYS)]
    return [counts.get(day, 0) for day in days]


@router.get("/config/{template_id}/usage")
def mcp_config_usage(
    template_id: str,
    instance: str | None = Query(None, description="Instance key (absent = the primary instance)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Per-instance usage stats for the dashboard's stats block.

    - `calls` / `responses`: counts inside the fixed 30-day window
      (`responses` = the ones that came back clean). 12-13 21:04: the stats
      shown on the cards always cover a 30-day range and end users never see
      more; the raw rows still retain >= 1 year for billing, they are just not
      summed beyond the window here. Read-time aggregation over the raw metering
      rows - there is no counter column to drift.
    - `series`: calls per day for the last 30 days, oldest -> newest, zero-filled.

    The rows are keyed on (user, template, instance_key), NOT on config_id, so a
    connection whose row was deleted still shows its history (the FK is SET
    NULL precisely so this stays answerable).
    """
    cfg_row = _instance_row(db, current_user, template_id, _query_instance(instance))
    if not cfg_row:
        raise HTTPException(status_code=404, detail="Not found")
    instance_key = _query_instance(instance)
    scope = (
        db.query(MCPUsageEvent)
        .filter(
            MCPUsageEvent.user_id == current_user.id,
            MCPUsageEvent.template_id == template_id,
            _usage_instance_filter(instance_key),
        )
    )
    window_start = _usage_window_start()
    return {
        "template_id": template_id,
        "instance_key": instance_key,
        "calls": scope.filter(MCPUsageEvent.created_at >= window_start).count(),
        "responses": scope.filter(
            MCPUsageEvent.created_at >= window_start,
            MCPUsageEvent.ok.is_(True),
        ).count(),
        "series": _usage_series(db, current_user, template_id, instance_key),
    }


@router.get("/usage/summary")
def mcp_usage_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Usage totals for the overview page's stats block: the account's
    metered MCP tool calls over the fixed 30-day window (the same
    `_usage_window_start()` the per-instance cards use), summed across all
    of the caller's templates and instances.

    - `calls`: every metered MCP tool call this account has made in the
      window; `responses` = the ones that came back clean; `errors` =
      calls - responses.
    - `last_used`: the newest in-window row's created_at (None = no calls
      in the window).

    Read-time aggregation over the raw mcp_usage_events rows (the
    admin_usage_user_detail pattern scoped to the caller) - no counter
    column, no new table. The raw rows retain >= 1 year (billing); this
    just does not sum beyond the window (the per-instance contract).
    """
    window_start = _usage_window_start()
    scope = (
        db.query(MCPUsageEvent)
        .filter(
            MCPUsageEvent.user_id == current_user.id,
            MCPUsageEvent.created_at >= window_start,
        )
    )
    calls = int(scope.count() or 0)
    responses = int(scope.filter(MCPUsageEvent.ok.is_(True)).count() or 0)
    last_used = scope.with_entities(func.max(MCPUsageEvent.created_at)).scalar()
    return {
        "calls": calls,
        "responses": responses,
        "errors": calls - responses,
        "last_used": _iso_dt(_coerce_dt(last_used)),
    }


# ---------------------------------------------------------------------------
# Superuser historical usage view (Admin Panel): LIFETIME per-user aggregates
# + a 90-day daily chart. Read-time aggregation over the SAME raw
# mcp_usage_events rows the per-instance stats block reads - no counter
# column, no new table (the raw rows are the source of truth; see the
# "Metering" section in AGENTS.md). Role enforcement lives on the ROUTES
# (main.py, Depends(get_superuser) like every other /superuser/* route).
# ---------------------------------------------------------------------------

# The admin chart window is FIXED at 90 days - deliberately SEPARATE from the
# end-user window (USAGE_WINDOW_DAYS, fixed at 30): superusers get a longer
# historical drill-down in the Admin Panel, and the 30-day card window stays
# untouched.
ADMIN_USAGE_WINDOW_DAYS = 90
# Per-tool top list size in the detail view (the long tail stays in the rows).
ADMIN_USAGE_TOP_TOOLS = 10


def _coerce_dt(value: Any) -> datetime | None:
    """Coerce a DB timestamp cell to an aware datetime (dialect-safe).

    Same situation `_as_day` handles for the grouped-day cells: PostgreSQL
    hands back aware datetimes, SQLite hands back naive strings/datetimes.
    Naive cells are treated as UTC - every `created_at` in this schema is
    written with `datetime.now(UTC)`.
    """
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _iso_dt(value: datetime | None) -> str | None:
    """JSON-safe ISO-8601 timestamp (None stays None = "never")."""
    return value.isoformat() if value is not None else None


def _error_rate(calls: int, responses: int) -> float | None:
    """errors / calls as a 0..1 fraction. None when there are no calls: an
    undefined rate renders as an em dash, never as a fabricated 0%."""
    if calls <= 0:
        return None
    return round((calls - responses) / calls, 4)


def _admin_usage_series(db: Session, user_id: int) -> list[int]:
    """Calls per day for the last ADMIN_USAGE_WINDOW_DAYS days for ONE user
    (all templates), oldest -> newest, zero-filled.

    Same UTC calendar-day bucketing as the 30-day `_usage_series` above - the
    end-user window is NOT touched; this is the Admin Panel's own, longer
    window (superusers see 90 days of history per user).
    """
    today = datetime.now(UTC).date()
    window_start = datetime(today.year, today.month, today.day, tzinfo=UTC) - timedelta(
        days=ADMIN_USAGE_WINDOW_DAYS - 1)
    counts: dict[Any, int] = {}
    for day, count in (
        db.query(func.date(MCPUsageEvent.created_at), func.count(MCPUsageEvent.id))
        .filter(
            MCPUsageEvent.user_id == user_id,
            MCPUsageEvent.created_at >= window_start,
        )
        .group_by(func.date(MCPUsageEvent.created_at))
        .all()
    ):
        key = _as_day(day)
        if key is not None:
            counts[key] = int(count or 0)
    days = [
        today - timedelta(days=ADMIN_USAGE_WINDOW_DAYS - 1 - i)
        for i in range(ADMIN_USAGE_WINDOW_DAYS)
    ]
    return [counts.get(day, 0) for day in days]


def admin_usage_overview(db: Session) -> list[dict]:
    """One row per user: LIFETIME usage aggregates for the Admin Panel table.

    - `calls` / `responses` / `errors`: lifetime counts over the raw metering
      rows (`responses` = ok only; `errors` = calls - responses).
    - `error_rate`: errors / calls as a 0..1 fraction, None when never called.
    - `last_used`: the newest row's created_at (None = never called).
    - `is_premium`: the account's premium MARKER (users.is_premium) - a label
      the Admin Panel renders as the gold chip beside the name, never a gate.

    Read-time aggregation (one GROUP BY; the (user_id, template_id,
    created_at) index serves it). EVERY user is listed - users without rows
    report zeros, so the table is the user directory's usage twin.
    """
    stats = {
        row.user_id: row
        for row in db.query(
            MCPUsageEvent.user_id.label("user_id"),
            func.count(MCPUsageEvent.id).label("calls"),
            func.sum(case((MCPUsageEvent.ok.is_(True), 1), else_=0)).label("responses"),
            func.max(MCPUsageEvent.created_at).label("last_used"),
        )
        .group_by(MCPUsageEvent.user_id)
        .all()
    }
    out: list[dict] = []
    for user in db.query(User).order_by(User.id).all():
        row = stats.get(user.id)
        calls = int(row.calls) if row is not None else 0
        responses = int(row.responses or 0) if row is not None else 0
        out.append({
            "user_id": user.id,
            "username": user.username,
            "email": user.email,
            "role": str(user.role),
            "calls": calls,
            "responses": responses,
            "errors": calls - responses,
            "error_rate": _error_rate(calls, responses),
            "last_used": _iso_dt(_coerce_dt(row.last_used) if row is not None else None),
            "is_premium": bool(user.is_premium),
        })
    return out


def admin_usage_user_detail(db: Session, user_id: int) -> dict | None:
    """Full history for ONE user (the Admin Panel drill-down).

    Lifetime totals + first/last used, the per-template breakdown
    (calls/responses/errors, most-used first), the per-tool top list
    (ADMIN_USAGE_TOP_TOOLS rows, most-used first) and the zero-filled
    ADMIN_USAGE_WINDOW_DAYS daily calls series. None = no such user.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        return None
    calls = int(
        db.query(func.count(MCPUsageEvent.id))
        .filter(MCPUsageEvent.user_id == user_id)
        .scalar() or 0
    )
    responses = int(
        db.query(func.count(MCPUsageEvent.id))
        .filter(MCPUsageEvent.user_id == user_id, MCPUsageEvent.ok.is_(True))
        .scalar() or 0
    )
    first_used, last_used = (
        db.query(func.min(MCPUsageEvent.created_at), func.max(MCPUsageEvent.created_at))
        .filter(MCPUsageEvent.user_id == user_id)
        .one()
    )
    templates = [
        {
            "template_id": row.template_id,
            "calls": int(row.calls),
            "responses": int(row.responses or 0),
            "errors": int(row.calls) - int(row.responses or 0),
        }
        for row in db.query(
            MCPUsageEvent.template_id.label("template_id"),
            func.count(MCPUsageEvent.id).label("calls"),
            func.sum(case((MCPUsageEvent.ok.is_(True), 1), else_=0)).label("responses"),
        )
        .filter(MCPUsageEvent.user_id == user_id)
        .group_by(MCPUsageEvent.template_id)
        .order_by(func.count(MCPUsageEvent.id).desc(), MCPUsageEvent.template_id.asc())
        .all()
    ]
    tools = [
        {
            "tool_name": row.tool_name,
            "calls": int(row.calls),
            "responses": int(row.responses or 0),
            "errors": int(row.calls) - int(row.responses or 0),
        }
        for row in db.query(
            MCPUsageEvent.tool_name.label("tool_name"),
            func.count(MCPUsageEvent.id).label("calls"),
            func.sum(case((MCPUsageEvent.ok.is_(True), 1), else_=0)).label("responses"),
        )
        .filter(MCPUsageEvent.user_id == user_id)
        .group_by(MCPUsageEvent.tool_name)
        .order_by(func.count(MCPUsageEvent.id).desc(), MCPUsageEvent.tool_name.asc())
        .limit(ADMIN_USAGE_TOP_TOOLS)
        .all()
    ]
    return {
        "user_id": user.id,
        "username": user.username,
        "email": user.email,
        "role": str(user.role),
        "calls": calls,
        "responses": responses,
        "errors": calls - responses,
        "error_rate": _error_rate(calls, responses),
        "is_premium": bool(user.is_premium),
        "first_used": _iso_dt(_coerce_dt(first_used)),
        "last_used": _iso_dt(_coerce_dt(last_used)),
        "templates": templates,
        "tools": tools,
        "window_days": ADMIN_USAGE_WINDOW_DAYS,
        "series": _admin_usage_series(db, user_id),
    }


# ---------------------------------------------------------------------------
# Per-instance live status (the dashboard status pills)
# ---------------------------------------------------------------------------
def _sidecar_backed(template: MCPTemplate | None) -> bool:
    """True when a sidecar of OURS runs for this template.

    Hosted remote MCPs (runtime_config.url) and the legacy native runtime have
    no sidecar to hold, so they never report "idle".
    """
    if template is None or template.runtime != "mcp-server":
        return False
    return not str((template.runtime_config or {}).get("url") or "").strip()


@router.get("/config/status")
def mcp_config_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Per-active-config state for the dashboard's status pills.

    "error"     the row carries a last_error (a failed connection test or discovery)
    "connected" a live sidecar handle exists for its (user, template, credentials)
                key on THIS node - or the template is hosted (no sidecar of ours)
    "idle"      active config, no live sidecar yet (sidecars spawn on first call)

    Sidecars are node-local by design, so this is this node's view — the same
    view the dashboard's other live signals report.
    """
    rows = (
        db.query(UserMCPConfig)
        .filter(UserMCPConfig.owner_id == current_user.id, UserMCPConfig.is_active == True)  # noqa: E712
        .order_by(UserMCPConfig.template_name.asc(), UserMCPConfig.created_at.asc())
        .all()
    )
    if not rows:
        return []
    templates = {t.id: t for t in db.query(MCPTemplate).all()}
    out: list[dict[str, Any]] = []
    for row in rows:
        template = templates.get(row.template_name)
        if row.last_error:
            state = "error"
        elif not _sidecar_backed(template):
            state = "connected"
        else:
            try:
                creds = decrypt_credentials(row.credentials_json)
            except Exception:
                # Undecryptable creds cannot be keyed to a sidecar; the card's
                # last_error / re-connect flow is the actionable signal here.
                creds = None
            state = (
                "connected"
                if creds is not None and mcp_bridge.has_live_sidecar(current_user.id, template.id, creds)
                else "idle"
            )
        out.append({"id": row.id, "state": state})
    return out


# ---------------------------------------------------------------------------
# Unified MCP proxy - single backend endpoint per integration
# ---------------------------------------------------------------------------
# Per-tool parameter metadata (name, json type, description).
# GET tools take params as query strings; POST/PUT tools send a JSON body.
TOOL_PARAMS: dict[str, dict[str, dict[str, Any]]] = {
    "list_tickets": {
        "status": {"type": "string", "description": "Ticket status filter (e.g. 'open', 'pending', 'resolved')."},
        "size": {"type": "integer", "description": "Page size (default 20)."},
        "page": {"type": "integer", "description": "Page number (default 1)."},
    },
    "list_statuses": {},
    "list_staff": {},
    "get_ticket_details": {
        "ticket_id": {"type": "string", "description": "The ticket ID to fetch."},
    },
    "get_ticket_messages": {
        "ticket_id": {"type": "string", "description": "The ticket ID whose messages to fetch."},
    },
    "add_ticket_update": {
        "ticket_id": {"type": "string", "description": "The ticket ID to update."},
        "comment": {"type": "string", "description": "Text of the reply or private note."},
        "is_private": {"type": "boolean", "description": "If true, post as a private internal note (default false)."},
    },
    "create_ticket": {
        "summary": {"type": "string", "description": "Subject line of the new ticket."},
        "message": {"type": "string", "description": "Body text of the ticket."},
        "email": {"type": "string", "description": "Requester's email address."},
        "first_name": {"type": "string", "description": "Requester's first name."},
        "last_name": {"type": "string", "description": "Requester's last name."},
    },
    "rename_ticket": {
        "ticket_id": {"type": "string", "description": "The ticket ID to rename."},
        "summary": {"type": "string", "description": "New subject line for the ticket."},
    },
    "change_ticket_status": {
        "ticket_id": {"type": "string", "description": "The ticket ID to change."},
        "status": {"type": "string", "description": "New ticket status (e.g. 'resolved', 'pending', 'open')."},
    },
}

TOOL_SUMMARIES = {
    "list_tickets": "List support tickets with optional status/pagination filters.",
    "list_statuses": "List all ticket statuses in the HappyFox account.",
    "list_staff": "List staff members in the HappyFox account.",
    "get_ticket_details": "Get full details of a single ticket.",
    "get_ticket_messages": "Get all messages on a ticket thread.",
    "add_ticket_update": "Post a public reply or private note on a ticket.",
    "create_ticket": "Create a new support ticket.",
    "rename_ticket": "Change the subject line of a ticket.",
    "change_ticket_status": "Change the status of a ticket.",
}

# Registry of integrations and their tools. Each entry: template id ->
# (display name, tool map of tool_name -> (upstream method, upstream path)).
# Adding a new integration adds a new entry here and a proxy handler branch;
# the unified OpenAPI spec and the single Open WebUI connection then include
# its tools automatically - users never add a second tool server connection.
TEMPLATE_REGISTRY: dict[str, dict[str, Any]] = {
    "happyfox": {
        "display_name": "HappyFox Help Desk",
        "tool_map": {
            "list_tickets": ("GET", "/tickets/"),
            "list_statuses": ("GET", "/statuses/"),
            "list_staff": ("GET", "/staff/"),
            "get_ticket_details": ("GET", "/ticket/{ticket_id}/"),
            "get_ticket_messages": ("GET", "/ticket/{ticket_id}/"),
            "add_ticket_update": ("POST", "/ticket/{ticket_id}/update"),
            "create_ticket": ("POST", "/ticket"),
            "rename_ticket": ("PUT", "/ticket/{ticket_id}/"),
            "change_ticket_status": ("POST", "/ticket/{ticket_id}/status"),
        },
    },
}

# Backwards-compatible alias for the proxy handler below.
TOOL_MAP = TEMPLATE_REGISTRY["happyfox"]["tool_map"]


@router.api_route(
    "/proxy/{template_id}/{tool_name}",
    methods=["GET", "POST", "PUT"],
)
async def mcp_proxy(
    template_id: str,
    tool_name: str,
    request: Request,
    # Sync dependency (threadpool): auth (JWT or Tool API Key — eekey route
    # scoping enforced there) + template lookup + credential decryption.
    context: tuple[MCPTemplate, dict[str, str], User] = Depends(get_proxy_context),
    # Same shared session (FastAPI caches the dependency per request); used
    # for the usage counter after the call.
    db: Session = Depends(get_db),
):
    """Route a single MCP tool call through the user's encrypted credentials.

    Also reachable at `/api/mcp/{template_id}/{tool_name}` (no `proxy`
    segment) via the mcp_proxy_alias bound at the very end of this module:
    the unified OpenAPI spec is consumed by clients (notably Open WebUI)
    that append spec paths to the pasted base URL and ignore
    `servers[].url`, so both call shapes must hit the same handler. The
    alias MUST stay the LAST route registered on this router — it is a
    two-segment catch-all that would otherwise shadow every static
    two-segment route registered after it (including the doubled
    /openapi.json/openapi.json spec path); unknown templates 404 via
    get_proxy_context.

    `params` may arrive as query params (GET) or a JSON body (POST/PUT).
    Credentials are decrypted in memory only (on a worker thread) and never
    appear in the response path.

    Two runtimes:
      mcp-server - generic sidecar bridge: spawn/reuse the upstream MCP server
                   (per user+credentials) and forward a standard tools/call.
      native     - hardcoded in-backend tool map (reference implementation).
    """
    template, creds, current_user, cfg_row = context

    # Collect params from either the JSON body or the query string.
    params: dict[str, Any] = {}
    try:
        body = await request.json()
        if isinstance(body, dict):
            params.update(body)
    except Exception:
        pass
    if request.query_params:
        params.update(dict(request.query_params))

    if template.runtime == "mcp-server":
        return await _proxy_mcp_server(db, template, current_user, creds, tool_name, params, cfg_row)
    return await _proxy_native(db, template, current_user, creds, tool_name, params, cfg_row)


@router.api_route(
    "/proxy/{template_id}/inst/{instance_key}/{tool_name}",
    methods=["GET", "POST", "PUT"],
)
async def mcp_proxy_instance(
    template_id: str,
    instance_key: str,
    tool_name: str,
    request: Request,
    # Sync dependency (threadpool): auth + template + THIS instance's creds.
    context: tuple[MCPTemplate, dict[str, str], User, UserMCPConfig | None] = Depends(get_instance_proxy_context),
    db: Session = Depends(get_db),
):
    """Proxy shape for a NON-PRIMARY instance of a template.

    /api/mcp/proxy/{template}/inst/{instance_key}/{tool} resolves the caller's
    credentials for that instance; an unknown (or foreign) instance key 404s.
    The 3-segment shape stays bound for the primary instance, so every URL
    already pasted into an agent keeps working.

    The instance rides the PATH (not a query param) because Open WebUI builds
    call URLs by appending OpenAPI spec paths to the pasted base URL.
    """
    return await mcp_proxy(template_id, tool_name, request, context, db)


def _mark_used(db: Session, cfg: UserMCPConfig | None) -> None:
    """Bump last_used_at on the config row that SERVED the call (F7).

    Takes the RESOLVED row (the dependency's instance resolution) - a
    keyed-instance call bumps THAT instance's row only, never an arbitrary
    .first() over all of the user's rows for the template. Sync on purpose:
    called via asyncio.to_thread.
    """
    if cfg is None:
        return
    cfg.last_used_at = datetime.now(UTC)
    db.commit()


async def _proxy_mcp_server(db: Session, template: MCPTemplate, user: User,
                            creds: dict[str, str], tool_name: str,
                            params: dict[str, Any],
                            cfg_row: UserMCPConfig | None = None) -> dict[str, Any]:
    """Generic proxy: forward the call to the upstream MCP server sidecar."""
    # F6: the caller's OWN per-connection capture is the effective tool schema
    # when present; the template's official (admin-discovered) capture is the
    # fallback. One user's narrower capture never 404s another user's tools -
    # and never 404s THIS user's tools that the template row still lists...
    # (the row's capture IS this row's contract with the upstream).
    known = {str(t["name"]) for t in _effective_tools(
        cfg_row.discovered_tools_json if cfg_row is not None else None, template)}
    if known and tool_name not in known:
        raise HTTPException(status_code=404, detail=f"Unknown tool '{tool_name}'.",
                            headers={"X-Allowed-Tools": ", ".join(sorted(known))})

    fresh = await mcp_oauth.ensure_fresh_token(
        user, template, creds, cfg_row.instance_key if cfg_row is not None else None)
    if fresh is not None:
        creds = fresh
    # Metering: the clock covers the UPSTREAM call only (not the auth/decrypt
    # dependency work, not the metering insert itself).
    started = time.perf_counter()
    try:
        data, is_error = await mcp_bridge.bridge_call(user, template, creds, tool_name, params or {})
    except mcp_bridge.BridgeError as exc:
        # A failed call is still a call: meter it ok=False, then surface the 502.
        record_usage(db, user, cfg_row, template.id,
                     cfg_row.instance_key if cfg_row is not None else None,
                     tool_name, False, (time.perf_counter() - started) * 1000)
        raise HTTPException(status_code=502, detail=f"Sidecar call failed: {exc}") from exc
    latency_ms = (time.perf_counter() - started) * 1000

    # F7: bump the row that SERVED the call (the resolved instance row).
    await asyncio.to_thread(_mark_used, db, cfg_row)  # sync DB commit off the loop
    response = {"status_code": 200 if not is_error else 502,
                "tool": tool_name,
                "data": data,
                "is_error": is_error}
    # Metering: post-upstream, pre-response, synchronous on purpose (billing
    # exactness - see AGENTS.md > Metering).
    record_usage(db, user, cfg_row, template.id,
                 cfg_row.instance_key if cfg_row is not None else None,
                 tool_name, not is_error, latency_ms)
    return response


async def _proxy_native(db: Session, template: MCPTemplate, user: User, creds: dict[str, str],
                        tool_name: str, params: dict[str, Any],
                        cfg_row: UserMCPConfig | None = None) -> dict[str, Any]:
    """Native (hardcoded) proxy path - reference implementation (HappyFox)."""
    entry = TEMPLATE_REGISTRY.get(template.id)
    if not entry:
        raise HTTPException(status_code=400, detail=f"Native proxy not implemented for '{template.id}'.")
    tool_map = entry["tool_map"]
    if tool_name not in tool_map:
        raise HTTPException(status_code=404, detail=f"Unknown tool '{tool_name}'.",
                            headers={"X-Allowed-Tools": ", ".join(tool_map)})

    method, path_tpl = tool_map[tool_name]

    p = dict(params or {})
    # Pull path params out of the params dict.
    path = path_tpl
    for m in re.findall(r"\{(\w+)\}", path_tpl):
        if m in p:
            path = path.replace(f"{{{m}}}", str(p.pop(m)))
        else:
            raise HTTPException(status_code=400, detail=f"Missing required param '{m}' for {tool_name}.")

    base = _happyfox_base(creds.get("HAPPYFOX_DOMAIN", ""))
    await asyncio.to_thread(assert_public_upstream, base)  # SSRF guard (DNS off-loop)
    # Metering clock: the upstream HTTP call only.
    started = time.perf_counter()
    api_key = creds.get("HAPPYFOX_API_KEY", "")
    auth_code = creds.get("HAPPYFOX_AUTH_CODE", "")

    # GET tools take params as query string; write tools send a JSON body.
    query = {k: v for k, v in p.items()}
    json_body = p if method in ("POST", "PUT") else None
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            if method == "GET":
                r = await client.get(f"{base}{path}", auth=(api_key, auth_code), params=query)
            else:
                r = await client.request(
                    method,
                    f"{base}{path}",
                    auth=(api_key, auth_code),
                    params=query or None,
                    json=json_body,
                )
    except httpx.HTTPError as exc:
        logger.warning(f"HappyFox proxy {tool_name} network error: {exc.__class__.__name__}")
        # Metering: the dial failed before any answer - still one call, ok=False.
        record_usage(db, user, cfg_row, template.id,
                     cfg_row.instance_key if cfg_row is not None else None,
                     tool_name, False, (time.perf_counter() - started) * 1000)
        raise HTTPException(status_code=502, detail="Upstream HappyFox request failed.") from exc
    latency_ms = (time.perf_counter() - started) * 1000

    # F7: bump the row that SERVED the call (the resolved instance row).
    await asyncio.to_thread(_mark_used, db, cfg_row)  # sync DB commit off the loop

    try:
        payload = r.json()
    except Exception:
        payload = r.text

    response = {"status_code": r.status_code, "tool": tool_name, "data": payload}
    # Metering: ok = the upstream answered with a non-error status (the same
    # line the native MCP endpoint draws for isError).
    record_usage(db, user, cfg_row, template.id,
                 cfg_row.instance_key if cfg_row is not None else None,
                 tool_name, r.status_code < 400, latency_ms)
    return response


# ---------------------------------------------------------------------------
# Unified OpenAPI 3 spec - the SINGLE Open WebUI "Tool Server" connection
# ---------------------------------------------------------------------------
# Open WebUI's external Tool Server connector consumes a standard OpenAPI doc:
# it takes a URL, fetches the spec, and lists every operation as a tool the LLM
# can call, sending the configured auth (Bearer) on each request.
#
# This is ONE document covering EVERY Eepy integration. Users make a single
# connection in Open WebUI; when Eepy ships a new integration (or the user
# connects a new one), its tools appear here automatically - no re-import,
# no second tool server, no second key. The key is user-scoped, so each call
# still resolves against the caller's own active connections (404 otherwise).
# Public on purpose: contains no credentials - only tool names, parameters,
# and the base URL.


def _build_tool_operation(tool_name: str, method: str, path_tpl: str, tag: str, display_name: str,
                          op_name: str | None = None) -> dict[str, Any]:
    """Build a single OpenAPI operation object for one native (hardcoded) tool.

    ``op_name`` overrides the operation/tool id (additional instances publish
    the {template}__{key}__{tool} name - F11); the summaries keep referring to
    the raw upstream tool name.
    """
    params_meta = TOOL_PARAMS.get(tool_name, {})
    path_params = {m for m in re.findall(r"\{(\w+)\}", path_tpl)}
    required = [p for p in path_params] + [
        p for p, spec in params_meta.items() if spec.get("required")
    ]
    verb = method.lower()
    tool_id = op_name or tool_name

    if method == "GET":
        parameters = []
        for pname, spec in params_meta.items():
            parameters.append({
                "name": pname,
                "in": "query",
                "required": pname in required,
                "schema": {"type": spec["type"]},
                "description": spec.get("description", ""),
            })
        op = {
            "operationId": tool_id,
            "summary": TOOL_SUMMARIES.get(tool_name, tool_name),
            "description": f"{display_name} tool '{tool_name}' proxied by Eepy (upstream {method} {path_tpl}).",
            "tags": [tag],
            "parameters": parameters,
            "responses": {"200": {"description": "Success"}},
        }
    else:  # POST / PUT -> JSON body
        body_props: dict[str, Any] = {}
        for pname, spec in params_meta.items():
            body_props[pname] = {"type": spec["type"]}
            if spec.get("description"):
                body_props[pname]["description"] = spec["description"]
        for p in path_params:
            if p not in body_props:
                body_props[p] = {"type": "string", "description": f"{p} (path parameter)."}
        op = {
            "operationId": tool_id,
            "summary": TOOL_SUMMARIES.get(tool_name, tool_name),
            "description": f"{display_name} tool '{tool_name}' proxied by Eepy (upstream {method} {path_tpl}).",
            "tags": [tag],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": body_props,
                            "required": required or (list(body_props.keys()) if body_props else []),
                        }
                    }
                },
            },
            "responses": {"200": {"description": "Success"}},
        }
    return {verb: op}


def _build_discovered_operation(tool: dict[str, Any], tag: str, display_name: str,
                               op_name: str | None = None) -> dict[str, Any]:
    """Build an OpenAPI operation from a discovered (tools/list) tool schema.

    mcp-server templates are all invoked via POST /api/mcp/proxy/{template}/{tool}
    with a JSON arguments body - the upstream server owns the parameter schema,
    so we pass it through verbatim. ``op_name`` overrides the operation/tool id
    (additional instances publish the {template}__{key}__{tool} name).
    """
    tool_name = op_name or tool["name"]
    schema = tool.get("inputSchema") or {}
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    body_props: dict[str, Any] = {}
    for pname, spec in props.items():
        if isinstance(spec, dict):
            body_props[pname] = spec
        else:
            body_props[pname] = {"type": "string"}
    return {
        "post": {
            "operationId": tool_name,
            "summary": (tool.get("description") or tool_name).split("\n", 1)[0][:200],
            "description": (
                f"{display_name} tool '{tool_name}' served by the upstream MCP server and proxied by Eepy."
            ),
            "tags": [tag],
            "requestBody": {
                "required": bool(required or props),
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": body_props,
                            "required": [r for r in required if r in props] or (list(props.keys()) if props else []),
                        }
                    }
                },
            },
            "responses": {"200": {"description": "Success (tool text result)"}},
        }
    }


def _spec_tools_for(t: MCPTemplate, capture: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], bool]:
    """(tools, has_real_schemas) for ONE instance slot of a template (F6).

    The slot's own per-connection capture wins when present; the template's
    official (admin-discovered) capture is next; else best-effort NAMES only
    (untyped - the pre-discovery shape).
    """
    if capture:
        return capture, True
    template_tools = [x for x in (t.discovered_tools or []) if isinstance(x, dict) and x.get("name")]
    if template_tools:
        return template_tools, True
    rctx = t.runtime_config or {}
    known_names = [str(n) for n in (rctx.get("tool_names") or [])]
    if not known_names:
        entry = TEMPLATE_REGISTRY.get(t.id)
        known_names = list(entry["tool_map"].keys()) if entry else ["(run discovery)"]
    return [{"name": n} for n in known_names], False


def _build_minimal_operation(tag: str, tool_name: str, display_name: str) -> dict[str, Any]:
    """Fallback operation for an mcp-server tool that has no discovered schema yet.

    The bridge forwards the whole JSON body as the tool's arguments, so an
    untyped object schema still works at call time. Admin discovery
    (POST /superuser/mcp/templates/{id}/discover) replaces this with the real
    schema from the upstream server.
    """
    return {
        "post": {
            "operationId": tool_name,
            "summary": f"{display_name} tool '{tool_name}' (run admin discovery for the full schema)",
            "description": f"{display_name} tool proxied by Eepy. Argument schema pending admin discovery.",
            "tags": [tag],
            "requestBody": {
                "required": False,
                "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}},
            },
            "responses": {"200": {"description": "Success (tool text result)"}},
        }
    }


def _spec_caller(request: Request, db: Session) -> User | None:
    """OPTIONAL identity for the public OpenAPI document — never authorization.

    The spec is public (no credentials in it: tool names, parameters, base URL).
    Additional instances are published per CALLER, and the document lists only
    that caller's OWN instance keys: a global listing would publish every user's
    instance labels on an unauthenticated endpoint. A session JWT or a Tool API
    Key resolves the caller here; anything else (anonymous, revoked, invalid)
    yields None and the document keeps its today's primary-only shape. No route
    ever authorizes on this — every call still re-resolves credentials per user.
    """
    auth_header = request.headers.get("Authorization") or ""
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header.split(" ", 1)[1].strip()
    try:
        if token.startswith("eekey_"):
            key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            row = (
                db.query(MCPUserToolKey)
                .filter(MCPUserToolKey.key_hash == key_hash, MCPUserToolKey.is_active == True)  # noqa: E712
                .first()
            )
            return db.query(User).filter(User.id == row.owner_id).first() if row else None
        payload = decode_access_token(token)
        if not payload:
            return None
        return db.query(User).filter(User.username == payload.get("sub")).first()
    except Exception:
        return None


@router.get("/openapi.json")
@router.get("/openapi.json/openapi.json", include_in_schema=False)
def unified_openapi_spec(request: Request, db: Session = Depends(get_db)):
    """The single OpenAPI 3.0 document for the ENTIRE Eepy tool surface.

    Users import THIS one URL into Open WebUI as their only Tool Server
    connection. It lists every approved+enabled template: native integrations
    from the hardcoded registry, mcp-server integrations from their stored
    tools/list discovery. Per-user availability is enforced at call time.

    Served at BOTH /api/mcp/openapi.json and /api/mcp/openapi.json/openapi.json:
    Open WebUI's Tool Server connector appends "/openapi.json" to whatever URL
    the user pastes, so pasting the spec URL itself would hit the doubled path.
    The doubled route is the same spec — both forms work.
    """
    base_url = str(request.base_url).rstrip("/")
    # The spec is rooted at /api/mcp (the URL users paste into Open WebUI).
    # Paths below are "/proxy/{id}/{tool}" so the full call URL is the same
    # whether a client (a) concatenates spec path onto the pasted base URL —
    # Open WebUI does this and IGNORES servers[].url — or (b) composes
    # servers[0].url + path per the OpenAPI spec. Both yield
    # /api/mcp/proxy/{id}/{tool}.
    api_base = f"{base_url}/api/mcp"

    paths: dict[str, Any] = {}
    tags: list = []

    caller = _spec_caller(request, db)
    # The caller's OWN additional instances per template (empty when anonymous):
    # their tools are published at /proxy/{template}/inst/{key}/{tool} with the
    # {template}__{key}__{tool} tool name - the PATH-segment form, because Open
    # WebUI composes spec paths onto the pasted base URL (query params in spec
    # paths would be dropped).
    inst_map: dict[str, list[str]] = {}
    # F6: the caller's OWN per-connection captures ((template, instance) ->
    # tools). A row's capture is the effective schema for its spec entries
    # when present; the template's official capture (and the tool_names
    # fallback) otherwise. One query over the caller's active rows.
    cap_map: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if caller is not None:
        for row in (
            db.query(UserMCPConfig.template_name, UserMCPConfig.instance_key,
                     UserMCPConfig.discovered_tools_json)
            .filter(UserMCPConfig.owner_id == caller.id,
                    UserMCPConfig.is_active == True,  # noqa: E712
                    )
            .all()
        ):
            key = (row[1] or "").strip().lower()
            if key:
                inst_map.setdefault(row[0], []).append(key)
            capture = _parse_row_capture(row[2])
            if capture:
                cap_map[(row[0], key)] = capture

    rows = (
        db.query(MCPTemplate)
        .filter(MCPTemplate.approved_by_admin == True, MCPTemplate.enabled_global == True)  # noqa: E712
        .order_by(MCPTemplate.name)
        .all()
    )
    for t in rows:
        tags.append({"name": t.id, "description": t.name})
        if t.runtime == "mcp-server":
            # Primary slot: the caller's own capture when present (F6), else
            # the template's official capture, else best-effort names.
            tools, discovered = _spec_tools_for(t, cap_map.get((t.id, "")))
            for tool in tools:
                if discovered:
                    paths[f"/proxy/{t.id}/{tool['name']}"] = _build_discovered_operation(tool, t.id, t.name)
                else:
                    paths[f"/proxy/{t.id}/{tool['name']}"] = _build_minimal_operation(t.id, tool["name"], t.name)
            # Additional instances of this template (the caller's OWN only),
            # each published from its OWN capture when it has one (F6).
            for key in inst_map.get(t.id, []):
                key_tools, key_discovered = _spec_tools_for(t, cap_map.get((t.id, key)))
                for tool in key_tools:
                    op_name = f"{t.id}__{key}__{tool['name']}"
                    op_path = f"/proxy/{t.id}/inst/{key}/{tool['name']}"
                    if key_discovered:
                        paths[op_path] = _build_discovered_operation(tool, t.id, t.name, op_name=op_name)
                    else:
                        paths[op_path] = _build_minimal_operation(t.id, op_name, t.name)
        else:
            entry = TEMPLATE_REGISTRY.get(t.id)
            if not entry:
                continue
            for tool_name, (method, path_tpl) in entry["tool_map"].items():
                paths[f"/proxy/{t.id}/{tool_name}"] = _build_tool_operation(
                    tool_name, method, path_tpl, t.id, t.name)
            # F11: additional instances ride the same path segment + tool-name
            # convention here too (the native branch used to ignore inst_map).
            for key in inst_map.get(t.id, []):
                for tool_name, (method, path_tpl) in entry["tool_map"].items():
                    paths[f"/proxy/{t.id}/inst/{key}/{tool_name}"] = _build_tool_operation(
                        tool_name, method, path_tpl, t.id, t.name,
                        op_name=f"{t.id}__{key}__{tool_name}")

    spec = {
        "openapi": "3.0.3",
        "info": {
            "title": "Eepy Host - Unified Integration Tools",
            "version": "1.0.0",
            "description": (
                "Eepy Host managed integration tools, delivered as a SINGLE external tool server. "
                "Each operation is a tool; Eepy holds your encrypted credentials server-side and "
                "proxies the call. Authenticate with your Eepy Tool API Key (Bearer) - one key "
                "covers every integration you have connected. New Eepy integrations appear here "
                "automatically; no re-import required. Tools for integrations you have not connected "
                "return 404."
            ),
        },
        "servers": [{"url": api_base, "description": "Eepy Host API root - tool calls live under /proxy/{template}/{tool}"}],
        "tags": tags,
        "paths": paths,
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Eepy Tool API Key (starts with 'eekey_'). Generated in the Eepy dashboard, Open WebUI section.",
                }
            }
        },
        "security": [{"bearerAuth": {}}],
    }

    # F10: the body is PER-CALLER (the caller's instance paths) on a PUBLIC
    # route - it must never be cached or shared between callers.
    return JSONResponse(content=spec, media_type="application/json",
                        headers={"Cache-Control": "no-store"})


@router.api_route(
    # Two-segment catch-all - bound LAST in the module on purpose: the
    # static routes under /api/mcp/ that must not be shadowed (management
    # routes, the inbound OAuth AS, RFC 9728 well-known) are all registered
    # on routers included before this one (see main.py).
    "/{template_id}/{tool_name}",
    methods=["GET", "POST", "PUT"],
    include_in_schema=False,
)
async def mcp_proxy_alias(
    template_id: str,
    tool_name: str,
    request: Request,
    context: tuple[MCPTemplate, dict[str, str], User, UserMCPConfig | None] = Depends(get_proxy_context),
    db: Session = Depends(get_db),
):
    """Backwards-compatible proxy shape without the `proxy` segment.

    Open WebUI (and any OpenAPI client that ignores servers[].url) appends
    the spec's paths to the pasted base URL (.../api/mcp), producing
    /api/mcp/{template_id}/{tool_name}. Pre-fix spec imports call this shape,
    so it must keep working without a re-import. Bound LAST in this module on
    purpose: as a two-segment catch-all it would shadow later-registered
    static routes (e.g. /openapi.json/openapi.json) if registered earlier.
    """
    return await mcp_proxy(template_id, tool_name, request, context, db)
