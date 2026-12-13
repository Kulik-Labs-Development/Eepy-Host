"""Standalone migration script to create the MCP tables directly via PostgreSQL.

This bypasses Alembic (this repo ships no Alembic version files) and creates
the tables manually for reliability. Use this instead of `alembic upgrade head`
during initial setup or recovery scenarios. NOTE: it creates the MCP tables
only - the `users` table itself comes from Base.metadata.create_all at boot.
"""

import os
import sys

# Add backend path to imports so we can reference database models
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import create_engine, text

# Get database URL - use env variable or default for dev ✅✅🔧
database_url = os.getenv("DATABASE_URL")
if not database_url:
    raise SystemExit("DATABASE_URL environment variable is not set. See deploy/stack.env.example for configuration.")

if not database_url.startswith('postgresql'):
    print(f"❌ Invalid DATABASE_URL format. Expected postgresql://... but got: {database_url}")
    sys.exit(1)

engine = create_engine(database_url, echo=False)


def run_migration() -> None:
    """Execute all seven MCP-table creation statements directly against Postgres."""

    with engine.connect() as conn:
        print("🚀 Starting MCP tables migration... ✅⏺️❗💜🔒\n")

        # Table 1: MCPTemplates - admin approved library with config schema ✅✅✨
        create_templates_table = """
            CREATE TABLE IF NOT EXISTS mcp_templates (
                id VARCHAR PRIMARY KEY,
                name VARCHAR NOT NULL,
                description TEXT NOT NULL,

                -- Upstream MCP server repo (author credit + code-audit link)
                repo_url VARCHAR(500),

                -- JSONB for dynamic form field specifications during connection wizard 💜📝⏺️❗✅
                config_schema JSONB NOT NULL,

                image_tag VARCHAR(255),  # Optional Docker reference for proxy routing logic

                -- Modular MCP sidecar runtime (templates served by upstream MCP servers)
                runtime VARCHAR NOT NULL DEFAULT 'native',            -- 'native' | 'mcp-server'
                runtime_config JSON,                                  -- sidecar spec (image/command/env_mapping/...); never secrets
                discovered_tools JSON,                                -- tools/list output captured by admin discovery
                tools_discovered_at TIMESTAMP WITH TIME ZONE,

                approved_by_admin BOOLEAN DEFAULT FALSE NOT NULL,    -- Admin approval gate ✅✅✨
                enabled_global BOOLEAN DEFAULT TRUE NOT NULL,         -- Feature flag toggle 💰⏺️🔧

                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_mcp_templates_id ON mcp_templates(id);
        """

        conn.execute(text(create_templates_table))
        print("✅ Created 'mcp_templates' table - template library with admin approval workflow 💜🔧\n")

        # Table 2: UserMCPConfigs - ONE row per user+template combo, ENCRYPTED credentials ⚠️❗💜🔐
        create_user_configs_table = """
            CREATE TABLE IF NOT EXISTS user_mcp_configs (
                id SERIAL PRIMARY KEY,

                owner_id INTEGER REFERENCES users(id) ON DELETE CASCADE,  -- FK to User table ✅✅⏺️

                template_name VARCHAR(50) NOT NULL,   -- e.g., "happyfox", "gcal" etc.
                name_display VARCHAR(255),

                credentials_json JSONB NOT NULL,     # ENCRYPTED using Fernet + MCP_ENCRYPTION_KEY ⚠️❗⏺️🔐

                -- Multi-instance: one row per (owner, template, instance).
                -- NULL/empty instance_key = the PRIMARY instance (every legacy row);
                -- otherwise a normalized lowercase [a-z0-9-] key (max 32) that rides
                -- /api/mcp/proxy/{template}/inst/{key}/{tool} and the native MCP tool
                -- name {template}__{key}__{tool}. last_error holds the per-instance
                -- connection-test / discovery failure (NULL = clean).
                instance_key VARCHAR(32),
                last_error VARCHAR(1000),

                is_active BOOLEAN DEFAULT TRUE NOT NULL,   # Toggle on/off without deleting ✅✅✨
                last_used_at TIMESTAMP WITH TIME ZONE,      -- Usage tracking for monetization later 💰📊

                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_user_mcp_configs_owner_id ON user_mcp_configs(owner_id);
        """

        conn.execute(text(create_user_configs_table))
        print("✅ Created 'user_mcp_configs' table - encrypted credentials storage per-user ✅🔒💜⏺️\n")

        # Table 3: MCPTemplateRequests - start of monetization pipeline 💰✨🤝❗
        create_requests_table = """
            CREATE TABLE IF NOT EXISTS mcp_template_requests (
                id SERIAL PRIMARY KEY,

                requester_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                    -- FK to User for approval workflow tracking ✅⏺️ ❯

                requested_name VARCHAR(255) NOT NULL,
                description_purpose TEXT NOT NULL,

                status VARCHAR(20) DEFAULT 'pending' NOT NULL,  -- Enum: pending|approved|rejected

                admin_notes TEXT                            -- Optional feedback if rejected ✅📋💜✨

            );

            CREATE INDEX IF NOT EXISTS idx_mcp_template_requests_requester_id ON mcp_template_requests(requester_id);
        """

        conn.execute(text(create_requests_table))
        print("Created 'mcp_template_requests' table - approval workflow for monetization\n")

        # Table 4: MCPSidecars - durable record of long-lived MCP sidecar
        # containers (survives backend restarts; enables the boot-time orphan
        # sweep in api/mcp_bridge.py:sweep_orphan_sidecars).
        create_sidecars_table = """
            CREATE TABLE IF NOT EXISTS mcp_sidecars (
                key VARCHAR(255) PRIMARY KEY,          -- bridge key: user|template|sha256(creds), secret-free
                owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                template_id VARCHAR NOT NULL,
                kind VARCHAR NOT NULL DEFAULT 'docker',
                container_id VARCHAR,
                image VARCHAR(255),
                name VARCHAR(255),
                node_id VARCHAR(64),            -- backend process that owns this sidecar (boot sweep scope)
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                last_used_at TIMESTAMP WITH TIME ZONE
            );

            CREATE INDEX IF NOT EXISTS idx_mcp_sidecars_owner_id ON mcp_sidecars(owner_id);
        """

        conn.execute(text(create_sidecars_table))
        print("Created 'mcp_sidecars' table - durable sidecar tracking for the boot orphan sweep\n")

        # Table 5: MCPUserToolKeys - user-scoped Tool API Keys (eekey_...).
        # Auth uses key_hash; key_encrypted holds the Fernet copy of the
        # plaintext for the password-gated re-view route (NULL on legacy rows).
        create_tool_keys_table = """
            CREATE TABLE IF NOT EXISTS mcp_user_tool_keys (
                id SERIAL PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name VARCHAR NOT NULL DEFAULT 'Open WebUI',   -- label shown in the UI
                key_hash VARCHAR UNIQUE NOT NULL,             -- sha256 of the plaintext key
                key_prefix VARCHAR NOT NULL,                  -- first 8 chars, for UI display
                key_encrypted TEXT,                           -- Fernet copy for re-view (NULL = legacy)
                is_active BOOLEAN DEFAULT TRUE NOT NULL,
                last_used_at TIMESTAMP WITH TIME ZONE,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                revoked_at TIMESTAMP WITH TIME ZONE
            );

            CREATE INDEX IF NOT EXISTS idx_mcp_user_tool_keys_owner_id ON mcp_user_tool_keys(owner_id);
        """

        conn.execute(text(create_tool_keys_table))
        print("Created 'mcp_user_tool_keys' table - user-scoped Tool API keys (eekey_...)\n")

        # Table 6: MCPClientRegistrations - one-time RFC 7591 Dynamic Client
        # Registration per template (Mercury): the gateway registers a public
        # (PKCE) client at boot; client_id stored Fernet-encrypted, no secret.
        create_client_registrations_table = """
            CREATE TABLE IF NOT EXISTS mcp_client_registrations (
                id SERIAL PRIMARY KEY,
                template_id VARCHAR UNIQUE NOT NULL,   -- one registration per template
                client_id_enc TEXT NOT NULL,            -- Fernet token of the client_id (never plaintext)
                client_secret_enc TEXT,                 -- stays NULL for public (PKCE) clients
                registered_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_mcp_client_registrations_template_id ON mcp_client_registrations(template_id);
        """

        conn.execute(text(create_client_registrations_table))
        print("Created 'mcp_client_registrations' table - RFC 7591 dynamic client registrations\n")

        # Table 7: SystemSettings - SINGLE ROW (id=1): where the System
        # Usage page reads container stats from (Portainer today, Arcane as
        # the planned successor). API keys ride Fernet tokens, never plaintext.
        create_system_settings_table = """
            CREATE TABLE IF NOT EXISTS system_settings (
                id INTEGER PRIMARY KEY DEFAULT 1,             -- single-row table (always 1)
                backend VARCHAR(16) NOT NULL DEFAULT 'portainer',  -- 'portainer' | 'arcane'
                portainer_url TEXT,
                portainer_api_key_enc TEXT,                   -- Fernet token of the API key (never plaintext)
                portainer_tls_verify BOOLEAN NOT NULL DEFAULT TRUE,
                arcane_url TEXT,
                arcane_api_key_enc TEXT,                      -- Fernet token of the API key (never plaintext)
                environment_id VARCHAR(32),                   -- string env id (Portainer ints arrive stringified; Arcane "0"/"1"); NULL = auto
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );
        """

        conn.execute(text(create_system_settings_table))
        print("Created 'system_settings' table - single-row system data source config (Portainer / Arcane)\n")

        # Commit explicitly: SQLAlchemy 2.0 rolls back an open transaction
        # when the connection closes, so without this every CREATE TABLE
        # above is silently rolled back (an earlier version committed on
        # a fresh, idle connection, which applied nothing).
        conn.commit()

    print("🎉 Migration completed successfully! All MCP tables created. ✅✅⚠️❌ No rollback needed unless you DELETE the DB manually later!")


if __name__ == "__main__":
    try:
            run_migration()  # Execute all six table creations in one go
    except Exception as e:
        print(f"❌ Migration failed with error: {e}")
        sys.exit(1)
