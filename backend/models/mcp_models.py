from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy import text as sa_text

from database import Base


def _utcnow():
    return datetime.now(UTC)


class MCPTemplate(Base):
    """Admin-approved MCP server templates in the library. Users cannot add custom servers directly."""

    __tablename__ = 'mcp_templates'

    id = Column(String, primary_key=True)  # slug identifier (e.g., "happyfox")
    name = Column(String, nullable=False)  # Display name for UI
    description = Column(Text, nullable=False)  # Human-readable capabilities

    # Upstream MCP server repository (author credit + code-audit link shown
    # in the library info page).
    repo_url = Column(String, nullable=True)

    config_schema = Column(JSON, nullable=False)  # Form field specs: {type, properties, required}

    image_tag = Column(String, nullable=True)  # Docker reference if needed (e.g., ghcr.io/glitch3dpenguin/happyfox-mcp)

    # "native": tool map is hardcoded in the backend (reference path, e.g. the
    # original HappyFox proxy). "mcp-server": served by an external MCP server
    # sidecar described in runtime_config (the scalable path).
    runtime = Column(String, nullable=False, default="native")

    # Sidecar spec for runtime=mcp-server. JSON, e.g.:
    # {"image": "ghcr.io/.../server", "command": ["python", "server.py"],
    #  "env_mapping": {"FIELD": "UPSTREAM_ENV_VAR"}, "env": {"MCP_TRANSPORT": "..."},
    #  "subprocess_env": {"MCP_TRANSPORT": "stdio"},  # replaces env for the subprocess backend
    #  "user": "1000:1000",                            # optional non-root uid for the sidecar container
    #  "endpoint": "/mcp", "port": "8000", "test_tool": {"name": "list_x", "arguments": {}}}
    # NEVER contains secrets -- only template-level static config.
    runtime_config = Column(JSON, nullable=True)

    # tools/list output captured during admin discovery. Drives the unified
    # OpenAPI spec (and any future tool browser UI) without a live sidecar.
    discovered_tools = Column(JSON, nullable=True)
    tools_discovered_at = Column(DateTime, nullable=True)

    approved_by_admin = Column(Boolean, default=False, nullable=False)  # Admin approval gate
    enabled_global = Column(Boolean, default=True, nullable=False)       # Feature flag for global enable/disable

    # Superuser-curated certification marker: the "Eepy Certified" badge on
    # the library card corner + the template info page (the yellow hexagon,
    # frontend/public/badges/epyy-certified.png). NO seed starts True - which
    # templates are certified is a per-template curation decision, made after
    # the flag lands. Existing installs get the column from
    # sync_database_schema() in main.py (the idempotent ADD COLUMN pattern).
    is_certified = Column(Boolean, default=False, nullable=False)

    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, onupdate=_utcnow)


class UserMCPConfig(Base):
    """User configuration mappings: one entry per user + template + INSTANCE.

    A user may hold several INSTANCES of the same template (e.g. two Portainer
    servers: "prod" and "homelab"), so multiple rows per (owner_id,
    template_name) are legal. ``instance_key`` NULL/empty marks the row as the
    PRIMARY instance of that template — every row that predates the instance
    feature is primary, which is what keeps every existing route (and every
    already-pasted proxy URL) working untouched.

    Credentials are ENCRYPTED at rest.
    """

    __tablename__ = 'user_mcp_configs'

    # F9: uniqueness is enforced by PARTIAL unique indexes, not a blanket one:
    #   - one PRIMARY (unkeyed: NULL or '') row per (owner, template)
    #   - one row per (owner, template, instance_key) for keyed instances
    # The app treats NULL and '' as the same primary, so both ride the first
    # index. Fresh installs get these from create_all (the model); existing
    # installs get them via the sync_database_schema roll-forward in main.py
    # (same names, CREATE UNIQUE INDEX IF NOT EXISTS). A duplicate register
    # (two concurrent saves of one instance) surfaces as an IntegrityError the
    # route maps to a 409 - never an arbitrary .first() later.
    __table_args__ = (
        Index(
            "uq_user_mcp_configs_primary_instance",
            "owner_id", "template_name",
            unique=True,
            sqlite_where=sa_text("(instance_key IS NULL OR instance_key = '')"),
            postgresql_where=sa_text("(instance_key IS NULL OR instance_key = '')"),
        ),
        Index(
            "uq_user_mcp_configs_instance_key",
            "owner_id", "template_name", "instance_key",
            unique=True,
            sqlite_where=sa_text("instance_key IS NOT NULL"),
            postgresql_where=sa_text("instance_key IS NOT NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)  # Reference to User table

    template_name = Column(String, nullable=False)  # e.g., "happyfox", "gcal" etc. (FK reference as string for flexibility)

    name_display = Column(String, nullable=True)    # User-given label like "My Support Queue" or defaults from MCPTemplate

    # Multi-instance selector. NULL / "" = the PRIMARY instance of this template
    # (every legacy row). Otherwise a normalized lowercase [a-z0-9-] key
    # (max 32 chars) — it rides the proxy path as
    # /api/mcp/proxy/{template}/inst/{instance_key}/{tool} and the native MCP
    # tool name as {template}__{instance_key}__{tool}.
    instance_key = Column(String(32), nullable=True)

    credentials_json = Column(Text, nullable=False)  # Fernet-encrypted blob. NEVER plaintext at rest.

    is_active = Column(Boolean, default=True, nullable=False)         # Toggle on/off without deleting config
    last_used_at = Column(DateTime, nullable=True)                     # Usage tracking for monetization later
    # Last connection-test / discovery failure for THIS instance (user-safe text,
    # never credential values). NULL = no recorded error; the dashboard renders
    # the row as "Error" while it is set. Cleared on a successful save/test/discovery.
    last_error = Column(String(1000), nullable=True)

    # Per-CONNECTION tool capture (the user-facing discover route + the
    # best-effort auto-capture after register write HERE; the superuser route
    # keeps writing the template's `discovered_tools` - the official capture).
    # When set, this row's capture is the EFFECTIVE tool schema for that
    # instance: the proxy tool check, the OpenAPI spec entries and the native
    # MCP tools/list all prefer it over the template row.
    discovered_tools_json = Column(JSON, nullable=True)
    # When this row's capture was taken (drives the card's captured/stale
    # badge: stale = the template's official capture moved after this one).
    tools_captured_at = Column(DateTime, nullable=True)
    # The last capture attempt for this row failed (auto- or manual).
    # Cleared by the next successful capture. NULL = never failed.
    discovery_failed = Column(Boolean, nullable=True)

    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, onupdate=_utcnow)


class MCPUserToolKey(Base):
    """User-scoped, revocable API keys for external tool servers (e.g. Open WebUI).

    A single key authenticates the WHOLE Eepy tool surface for one user — every
    integration they have connected (HappyFox today, future templates tomorrow).
    Users make ONE connection in Open WebUI; new Eepy servers appear automatically
    with no re-import.

    Security:
      - Long-lived but narrow: accepted ONLY on /api/mcp/proxy/* and
        /api/mcp/config/* — never on /user/*, /auth/*, /superuser/*, billing, etc.
      - Per-call the proxy still requires the user to have an active connection to
        the requested template, so a key can only ever reach integrations the
        owner has actually connected.
      - Authentication uses the SHA-256 hash. A Fernet-encrypted copy of the
        plaintext is ALSO stored so the owner can re-view the key later in the
        UI — but only after re-entering their account password (POST
        /api/mcp/api-keys/{id}/reveal). Legacy rows created before that
        feature have key_encrypted = NULL and cannot be re-viewed.
      - Revocable from the Eepy UI (soft revoke keeps the row for audit /
        re-view); revoked rows can be removed entirely (DELETE ?hard=true).
    """

    __tablename__ = 'mcp_user_tool_keys'

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)

    name = Column(String, nullable=False, default='Open WebUI')  # Label shown in the Eepy UI

    key_hash = Column(String, unique=True, index=True, nullable=False)  # sha256 of the plaintext key (used for auth)
    key_prefix = Column(String, nullable=False)  # First 8 chars of plaintext, for UI display (not secret)
    key_encrypted = Column(Text, nullable=True)  # Fernet token of the plaintext, for password-gated re-view. NULL on legacy rows.

    is_active = Column(Boolean, default=True, nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow)
    revoked_at = Column(DateTime, nullable=True)


class MCPPlatformConnection(Base):
    """The AI platforms a user has connected Eepy Host to via the setup
    wizard (the Overview's save-as-platform step, 12-20).

    One row per COMPLETED wizard run - the same platform key may repeat
    (two Claude Desktop connections are two rows: the connected-platforms
    count is per completed setup, not per distinct platform). The row is
    the count behind the Overview's "Connected platforms" stat and each
    row renders as one card in the Overview's Active Connections section.

    `platform` is a fixed key (see PLATFORM_KEYS in api/mcp_endpoints.py);
    `display_name` is the user-visible label (defaults to the key's label,
    editable - it is how two rows of the same platform tell apart). No
    credentials live here: the wizard's setup steps point at the existing
    flows (tool server / API key / OAuth URL) - this row is the connection
    RECORD, not the connection itself. Deleted with the owning account
    (purge_user_data).
    """

    __tablename__ = 'mcp_platform_connections'

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False, index=True)
    platform = Column(String, nullable=False, index=True)
    display_name = Column(String, nullable=False)
    # Backfill provenance (12-20): the tool key this row was seeded from -
    # the per-key idempotency marker. Wizard-saved rows are NULL.
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, onupdate=_utcnow)


class MCPSidecar(Base):
    """Durable record of long-lived (non-ephemeral) sidecar containers.

    The in-memory bridge registry (_REGISTRY in api/mcp_bridge.py) is lost on
    every backend restart, so this table is what lets a restarted backend tell
    "still-running sidecars I own" (update the row) from "crashed leftover"
    (force-remove the container + delete the row) during the boot orphan
    sweep. Container names are derived from the (secret-free) key hash, so the
    table never holds credentials.
    """

    __tablename__ = 'mcp_sidecars'

    key = Column(String, primary_key=True)  # bridge key: user|template|sha256(creds)
    owner_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)
    template_id = Column(String, nullable=False)
    kind = Column(String, nullable=False)  # "docker" (only tracked kind today)
    container_id = Column(String, nullable=True)
    image = Column(String, nullable=True)
    name = Column(String, nullable=True)  # container name (eepy-mcp-<key prefix>)
    node_id = Column(String, nullable=True)  # backend process that owns this sidecar (boot sweep scope)
    created_at = Column(DateTime, default=_utcnow)
    last_used_at = Column(DateTime, nullable=True)


class MCPTemplateRequest(Base):
    """User-requested integration pipeline: start of monetization flow when approved."""

    __tablename__ = 'mcp_template_requests'

    id = Column(Integer, primary_key=True, index=True)
    requester_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)

    requested_name = Column(String, nullable=False)
    description_purpose = Column(Text, nullable=False)

    status = Column(String, default='pending', nullable=False)  # 'pending' | 'approved' | 'rejected'
    admin_notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, onupdate=_utcnow)


class MCPUsageEvent(Base):
    """EXACT per-call metering row - one row per upstream MCP tool call.

    Billing-grade by design (the retention rule is at least 1 year of data per
    user, model choice delegated): an exact, non-repudiable record per call, written
    SYNCHRONOUSLY on the request path after the upstream call completes and
    BEFORE the response is returned. There is deliberately no in-process queue
    or batcher - a crash must not lose counts, and the insert (1-2ms) is
    noise next to a sidecar round trip measured in 100ms+.

    Retention: raw rows are kept >= 365 days and ARE the source of truth; the
    dashboard aggregates at READ time (see the usage route in
    api/mcp_endpoints.py). No aggregation table, no pruning job yet.

    `config_id` is SET NULL on instance delete ON PURPOSE: the usage row
    outlives the connection that produced it (the row keeps its own
    `template_id` + `instance_key`, so history is still attributable and still
    visible after a re-connect of the same instance).

    What is NOT counted: sidecar spawns/teardowns, config-management routes
    (register/list/delete/test/discover), the connection test and tool
    discovery. Only real upstream tool calls are metered.
    """

    __tablename__ = 'mcp_usage_events'

    # Indexes: the (user, template, created_at) triple is what the usage route
    # aggregates over; (config, created_at) serves per-connection telemetry.
    # Fresh installs get these from create_all (the model); existing installs
    # get them via sync_database_schema() in main.py (same names,
    # CREATE INDEX IF NOT EXISTS - the F9 roll-forward pattern).
    __table_args__ = (
        Index("ix_mcp_usage_events_user_template_created", "user_id", "template_id", "created_at"),
        Index("ix_mcp_usage_events_config_created", "config_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)
    # NULL when the config row was deleted (SET NULL) - the call still happened.
    config_id = Column(Integer, ForeignKey('user_mcp_configs.id', ondelete="SET NULL"), nullable=True)

    # Denormalized on purpose: the row must stay readable after its config row
    # is gone, and these two are what the usage route groups by.
    template_id = Column(String, nullable=False)  # MCPTemplate.id (string ref, like UserMCPConfig)
    instance_key = Column(String(32), nullable=True)  # normalized; NULL = the primary instance

    # The upstream tool name AS SENT: the REST proxy's path segment already is
    # the upstream name; the native MCP endpoint records it after its
    # truncated-name remap, so the value is always the real upstream tool.
    tool_name = Column(String, nullable=False)
    ok = Column(Boolean, nullable=False)  # upstream answered cleanly (no transport error, not isError)
    latency_ms = Column(Integer, nullable=False)  # wall-clock ms of the UPSTREAM call only

    created_at = Column(DateTime, default=_utcnow, nullable=False)


class MCPClientRegistration(Base):
    """One-time RFC 7591 Dynamic Client Registration per template (Mercury).

    The gateway registers a public (PKCE) client for the hosted remote MCP at
    boot (token_endpoint_auth_method "none" — no client_secret: PKCE proves
    identity at the token endpoint). The client_id is Fernet-encrypted at
    rest and decrypted only in memory during request handling (never logged,
    never returned in an API response body). client_secret_enc stays NULL for
    public clients; the DCR path ignores a returned secret if one ever
    appears.
    """

    __tablename__ = 'mcp_client_registrations'

    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(String, unique=True, nullable=False)  # one registration per template
    client_id_enc = Column(Text, nullable=False)  # Fernet token of the client_id
    client_secret_enc = Column(Text, nullable=True)  # stays NULL for public (PKCE) clients
    registered_at = Column(DateTime, default=_utcnow)


class MCPInboundClient(Base):
    """An INBOUND MCP OAuth client registered via RFC 7591 DCR against our
    own authorization server (api/mcp_oauth_inbound.py): the Gemini /
    Claude-Desktop / Cursor class of MCP client self-registers as a public
    PKCE client when it connects to POST /api/mcp/mcp. No secrets are
    issued or stored (token_endpoint_auth_method "none" only); the
    redirect_uris list is the registration-time allowlist the code exchange
    must match."""

    __tablename__ = 'mcp_inbound_clients'

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, unique=True, index=True, nullable=False)
    client_name = Column(String, nullable=False, default='')
    redirect_uris = Column(JSON, nullable=False)  # list[str]
    grant_types = Column(JSON, nullable=False, default=list)
    response_types = Column(JSON, nullable=False, default=list)
    token_endpoint_auth_method = Column(String, nullable=False, default='none')
    created_at = Column(DateTime, default=_utcnow)
    last_used_at = Column(DateTime, nullable=True)


class MCPOAuthRefreshToken(Base):
    """One rotating refresh token for an inbound MCP OAuth grant (user,
    client). Stored HASHED at rest (SHA-256, the eekey pattern); rotation is
    strict - a use revokes the row and inserts its successor, so a replayed
    token is dead. Deleted with the owning account (purge_user_data)."""

    __tablename__ = 'mcp_oauth_refresh_tokens'

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    client_id = Column(String, nullable=False, index=True)
    token_hash = Column(String, nullable=False, unique=True)
    created_at = Column(DateTime, default=_utcnow)
    expires_at = Column(DateTime, nullable=False)
    revoked = Column(Boolean, default=False, nullable=False)


class UserPlatformRequest(Base):
    """A user's request for a platform they want natively supported.

    Open to every account tier (the submit route is a plain USER route); the
    feed is read-only transparency (any signed-in user sees what others have
    asked for) and deletion is superuser-only (the Admin Panel's cleanup).
    Deleted with the owning account (purge_user_data in main.py).
    """

    __tablename__ = 'user_platform_requests'

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False, index=True)
    platform_name = Column(String(80), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class UserRequestComment(Base):
    """A comment on ONE platform request: the per-request thread between the
    submitter and the superuser(s).

    Privacy by route, not by row: the comment endpoints (GET/POST
    /api/requests/{id}/comments in api/requests_endpoints.py) admit only the
    request's submitter and superusers, so a thread is NEVER rendered on the
    shared feed. Deleted with the request it sits on (request_id CASCADE)
    and with the commenting account (user_id CASCADE; purge_user_data in
    main.py also deletes the rows explicitly, like every other user-owned
    table). The body cap is the API's (2000 chars, the request-description
    shape) - the column is plain Text, like UserPlatformRequest.description.
    """

    __tablename__ = 'user_request_comments'

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(Integer, ForeignKey('user_platform_requests.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=_utcnow)
