from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Text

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
