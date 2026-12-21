import base64
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from auth import DUMMY_HASH, create_access_token, decode_access_token, get_password_hash, verify_password
from database import Base, SessionLocal, User, UserRole, engine, get_db
from models import (
    mcp_models,  # noqa: F401  - register MCP tables on the shared Base so create_all builds them
)
from models import (
    system_settings as _system_settings,  # noqa: F401  - same: boot create_all must see the table (the api modules import it lazily; the alias dodges their in-function from-imports)
)
from models.mcp_models import MCPTemplate
from schemas import PasswordResetIn, UserCreate, UserLogin
from utils.logging_setup import MemoryLogHandler, logger

# Build a dedicated handler instance for the superuser log endpoint so the
# buffer is decoupled from any module-level shared handler.
memory_handler = MemoryLogHandler()
memory_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
logger.addHandler(memory_handler)

# Avatars are stored as base64 data-URIs in the `users.profile_picture` TEXT
# column and returned in full on every profile read, so cap uploads at a
# realistic photo size. Anything larger is a storage/DoS vector, not an avatar.
MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5 MB

# Raster image types only: image/svg+xml passes a naive `image/*` check but an
# SVG data-URI can reference external resources and bloat at render time.
ALLOWED_AVATAR_CONTENT_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def sync_database_schema():
    try:
        with engine.connect() as conn:
            # users table columns (existing behavior).
            result = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='users'"))
            existing_columns = {row[0] for row in result}

            required_columns = {
                "full_name": "VARCHAR",
                "profile_picture": "TEXT",
                "total_requests": "INTEGER DEFAULT 0 NOT NULL",
                # Premium marker on the merged Admin Panel directory rows
                # (label, not a gate - DESIGN.md section 2). DEFAULT FALSE keeps
                # every pre-existing account a plain user on the roll-forward.
                "is_premium": "BOOLEAN DEFAULT FALSE NOT NULL",
            }

            for col, col_type in required_columns.items():
                if col not in existing_columns:
                    logger.info(f"Adding missing column {col} to users table...")
                    conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {col_type}"))

            # Case-insensitive username uniqueness, rolled forward onto existing
            # installs (fresh installs get the index from the model via
            # create_all). If clashing rows already exist ("User123" +
            # "user123") the unique index cannot be created: report the
            # offending usernames and skip it until an operator renames one of
            # each pair; the app-level check in /auth/signup keeps blocking
            # NEW clashes either way.
            clash_rows = conn.execute(text(
                "SELECT min(username) FROM users GROUP BY lower(username) HAVING count(*) > 1"
            )).fetchall()
            if clash_rows:
                logger.error(
                    "Case-insensitive username uniqueness NOT enforced: the users table "
                    f"already contains clashing usernames: {[row[0] for row in clash_rows]}. "
                    "Rename one of each pair (e.g. via SQL) and restart the backend - "
                    "the unique index is created automatically on the next boot."
                )
            else:
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower_key ON users (lower(username))"
                ))

            # mcp_templates columns for the modular MCP sidecar runtime.
            result = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='mcp_templates'"))
            template_cols = {row[0] for row in result}
            template_required = {
                "runtime": "VARCHAR NOT NULL DEFAULT 'native'",
                "runtime_config": "JSON",
                "discovered_tools": "JSON",
                "tools_discovered_at": "TIMESTAMP WITH TIME ZONE",
                # Upstream repo for the author credit / code-audit link.
                "repo_url": "VARCHAR(500)",
            }
            for col, col_type in template_required.items():
                if col not in template_cols:
                    logger.info(f"Adding missing column {col} to mcp_templates table...")
                    conn.execute(text(f"ALTER TABLE mcp_templates ADD COLUMN {col} {col_type}"))

            # mcp_sidecars.node_id scopes the boot orphan sweep to the node
            # that owns a sidecar (single-host, multi-replica safe).
            result = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='mcp_sidecars'"))
            sidecar_cols = {row[0] for row in result}
            if sidecar_cols and "node_id" not in sidecar_cols:
                logger.info("Adding missing column node_id to mcp_sidecars table...")
                conn.execute(text("ALTER TABLE mcp_sidecars ADD COLUMN node_id VARCHAR(64)"))

            # mcp_platform_connections.tool_key_id: backfill provenance for
            # the Active Connections seed (12-20) - a row seeded from a tool
            # key carries the key's id (the per-key idempotency marker);
            # wizard-saved rows are NULL. v1-seeded rows (created before the
            # column existed) are adopted in the same step by key-name match.
            result = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='mcp_platform_connections'"))
            platform_cols = {row[0] for row in result}
            if platform_cols and "tool_key_id" not in platform_cols:
                logger.info("Adding missing column tool_key_id to mcp_platform_connections table...")
                conn.execute(text(
                    "ALTER TABLE mcp_platform_connections ADD COLUMN tool_key_id INTEGER "
                    "REFERENCES mcp_user_tool_keys(id) ON DELETE SET NULL"
                ))
                conn.execute(text(
                    "UPDATE mcp_platform_connections p SET tool_key_id = k.id "
                    "FROM mcp_user_tool_keys k WHERE p.tool_key_id IS NULL "
                    "AND p.user_id = k.owner_id AND lower(p.display_name) = lower(k.name) "
                    "AND k.is_active AND NOT EXISTS "
                    "(SELECT 1 FROM mcp_platform_connections p2 WHERE p2.tool_key_id = k.id)"
                ))

            # user_mcp_configs multi-instance roll-forward: instance_key turns
            # the one-row-per-(user, template) table into one row per INSTANCE
            # (NULL/empty = the primary instance, i.e. every pre-existing row).
            # last_error carries the per-instance connection-test/discovery
            # failure the dashboard renders as the "Error" state.
            result = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='user_mcp_configs'"))
            config_cols = {row[0] for row in result}
            config_required = {
                "instance_key": "VARCHAR(32)",
                "last_error": "VARCHAR(1000)",
                # F6: per-CONNECTION tool capture - the user-facing discover
                # route and the register auto-capture write the ROW's capture
                # here (the superuser route keeps the template row as the
                # official capture). tools_captured_at + discovery_failed
                # drive the card's captured/stale/failed badge (F18).
                "discovered_tools_json": "JSON",
                "tools_captured_at": "TIMESTAMP WITH TIME ZONE",
                "discovery_failed": "BOOLEAN",
            }
            for col, col_type in config_required.items():
                if config_cols and col not in config_cols:
                    logger.info(f"Adding missing column {col} to user_mcp_configs table...")
                    conn.execute(text(f"ALTER TABLE user_mcp_configs ADD COLUMN {col} {col_type}"))

            # F9: partial unique indexes for the multi-instance upsert target:
            # one PRIMARY (unkeyed: NULL or '') row per (owner, template) and
            # one row per (owner, template, instance_key). Idempotent (the
            # names match the model's indexes, so fresh installs - created by
            # create_all - are no-ops here). If pre-existing duplicate rows
            # block creation, report and skip until an operator deduplicates
            # (same pattern as the username index above); the app-level upsert
            # and the register route's IntegrityError -> 409 keep blocking NEW
            # duplicates either way.
            if config_cols:
                primary_clashes = conn.execute(text(
                    "SELECT owner_id, template_name FROM user_mcp_configs "
                    "WHERE instance_key IS NULL OR instance_key = '' "
                    "GROUP BY owner_id, template_name HAVING count(*) > 1"
                )).fetchall()
                if primary_clashes:
                    logger.error(
                        "user_mcp_configs primary-instance uniqueness NOT enforced: duplicate "
                        f"unkeyed rows exist for {[(r[0], r[1]) for r in primary_clashes]}. "
                        "Deduplicate (e.g. via SQL) and restart the backend - the unique index "
                        "is created automatically on the next boot."
                    )
                else:
                    conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_mcp_configs_primary_instance "
                        "ON user_mcp_configs (owner_id, template_name) "
                        "WHERE instance_key IS NULL OR instance_key = ''"
                    ))
                keyed_clashes = conn.execute(text(
                    "SELECT owner_id, template_name, instance_key FROM user_mcp_configs "
                    "WHERE instance_key IS NOT NULL "
                    "GROUP BY owner_id, template_name, instance_key HAVING count(*) > 1"
                )).fetchall()
                if keyed_clashes:
                    logger.error(
                        "user_mcp_configs instance-key uniqueness NOT enforced: duplicate keyed "
                        f"rows exist for {[(r[0], r[1], r[2]) for r in keyed_clashes]}. "
                        "Deduplicate (e.g. via SQL) and restart the backend - the unique index "
                        "is created automatically on the next boot."
                    )
                else:
                    conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_mcp_configs_instance_key "
                        "ON user_mcp_configs (owner_id, template_name, instance_key) "
                        "WHERE instance_key IS NOT NULL"
                    ))

            # Metering: mcp_usage_events is a NEW table, so a fresh install gets
            # it (and its indexes) from create_all. This is the roll-forward for
            # installs where the table already exists WITHOUT those indexes (a
            # manually created / older-path table): idempotent CREATE INDEX, the
            # same pattern as the F9 indexes above.
            usage_table = conn.execute(text(
                "SELECT 1 FROM information_schema.tables WHERE table_name='mcp_usage_events'"
            )).fetchone()
            if usage_table:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_mcp_usage_events_user_template_created "
                    "ON mcp_usage_events (user_id, template_id, created_at)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_mcp_usage_events_config_created "
                    "ON mcp_usage_events (config_id, created_at)"
                ))

            # mcp_user_tool_keys.key_encrypted holds the Fernet token of the
            # plaintext tool key so the owner can re-view it later (password
            # re-entry required). Legacy rows keep NULL (not re-viewable).
            result = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='mcp_user_tool_keys'"))
            toolkey_cols = {row[0] for row in result}
            if toolkey_cols and "key_encrypted" not in toolkey_cols:
                logger.info("Adding missing column key_encrypted to mcp_user_tool_keys table...")
                conn.execute(text("ALTER TABLE mcp_user_tool_keys ADD COLUMN key_encrypted TEXT"))

            # FK cascade roll-forward: the models now declare ON DELETE CASCADE
            # on the users FKs, but tables created before that declaration
            # still carry the original NO ACTION FK (live-verified on the ep20
            # prod DB 2026-11-27: confdeltype 'a' on all four). Without this,
            # a user who ever connected an integration is undeletable through
            # the admin API (IntegrityError -> 500).
            for _table, _conname, _col in (
                ("user_mcp_configs", "user_mcp_configs_owner_id_fkey", "owner_id"),
                ("mcp_user_tool_keys", "mcp_user_tool_keys_owner_id_fkey", "owner_id"),
                ("mcp_sidecars", "mcp_sidecars_owner_id_fkey", "owner_id"),
                ("mcp_template_requests", "mcp_template_requests_requester_id_fkey", "requester_id"),
            ):
                _fk = conn.execute(text(
                    "SELECT confdeltype FROM pg_constraint WHERE conname = :n"
                ), {"n": _conname}).fetchone()
                if _fk is None:
                    continue  # table not created yet
                if _fk[0] != "c":
                    logger.info(f"Rolling {_table}.{_conname} forward to ON DELETE CASCADE...")
                    conn.execute(text(f"ALTER TABLE {_table} DROP CONSTRAINT {_conname}"))
                    conn.execute(text(f"ALTER TABLE {_table} ADD CONSTRAINT {_conname} "
                                      f"FOREIGN KEY ({_col}) REFERENCES users (id) ON DELETE CASCADE"))
            conn.commit()
            logger.info("Database columns synchronized.")
    except Exception as e:
        logger.error(f"Schema column synchronization failed: {e}")


def bootstrap_superuser() -> None:
    """Optional first-boot bootstrap: promote the account named in the
    SUPERUSER_USERNAME env var to superuser (the initial admin).

    Runs at EVERY boot (idempotent) AND opportunistically at login (see
    ``login``): the account may only be created after the first boot, and a
    boot that ran before Postgres was ready (or before the account existed)
    would otherwise leave the configured admin a plain USER — with the
    result that e.g. the Debug Log console 403s and the operator assumes
    the log stream is empty.
    """
    bootstrap_username = os.getenv("SUPERUSER_USERNAME", "").strip()
    if not bootstrap_username:
        return
    db = SessionLocal()
    try:
        user = db.query(User).filter(func.lower(User.username) == bootstrap_username.lower()).first()
        if user:
            if user.role != UserRole.SUPERUSER:
                logger.info(f"Promoting {bootstrap_username} to superuser...")
                user.role = UserRole.SUPERUSER
                db.commit()
                logger.info(f"User {bootstrap_username} promoted to superuser successfully.")
        # No warning when the account does not exist yet: it may be the very
        # first signup. The login-time hook below picks it up.
    except Exception as e:
        logger.error(f"Superuser promotion failed: {e}")
    finally:
        db.close()

def seed_mcp_templates():
    """Seed the admin-approved templates (HappyFox #1, eBay #2, Portainer #3,
    Warden #4, Proxmox VE #5, Tactical RMM #6 read-only + #7 read/command,
    Microsoft Clarity #8, BookStack #9, Cloudflare #10 Code Mode + #11 Full
    Endpoint Tools, Spotify #12, Mercury Bank #13, Ghost Blog #14, Backblaze B2 #15,
    Invoice Ninja #16, ElevenLabs #17,
    X #20, Zoho #21, Atlassian #22) into the library.

    Each integration's MCP server code lives OUTSIDE this backend, in its own
    git submodule under integrations/ (happyfox-mcp →
    github.com/Glitch3dPenguin/happyfox-mcp, ebay-mcp →
    github.com/YosefHayim/ebay-mcp, portainer-mcp →
    github.com/portainer/portainer-mcp, warden-mcp →
    github.com/icoretech/warden-mcp, proxmox-mcp →
    github.com/RekklesNA/ProxmoxMCP-Plus, trmm-mcp →
    github.com/shin2344234/trmm-mcp, clarity-mcp →
    github.com/microsoft/clarity-mcp-server, bookstack-mcp →
    github.com/pnocera/bookstack-mcp-server, spotify-mcp →
    github.com/marcelmarais/spotify-mcp-server, ghost-blog-mcp →
    github.com/Glitch3dPenguin/ghost-blog-mcp). These rows only register *how
    to run* them:

    - docker backend (production/Portainer): CI builds each submodule into its
      eepy-host-<name> GHCR sidecar image on every push (the submodule pin in
      git = exactly that code).
    - subprocess backend (local dev): runs the submodule in-repo directly.
    - hosted remote upstreams (runtime_config "url", e.g. the Cloudflare MCP
      server): no sidecar at all — the bridge registers the fixed URL and
      dials it with the user's per-request headers.

    Updating an integration = update its submodule ref + re-run admin
    discovery; never edit its code inside the backend.
    """
    from models.mcp_models import MCPTemplate

    happyfox = MCPTemplate(
        id="happyfox",
        name="HappyFox Help Desk",
        repo_url="https://github.com/Glitch3dPenguin/happyfox-mcp",
        description=(
            "Manage, read, and respond to support tickets in your HappyFox Help Desk. "
            "Agents can triage queues, read threads, post replies and private notes, "
            "change ticket status, and download attachments. All traffic is routed "
            "through the Eepy unified proxy with credentials encrypted at rest."
        ),
        config_schema={
            "category": "Support / Ticketing",
            "type": "object",
            "properties": {
                "HAPPYFOX_DOMAIN": {
                    "type": "string",
                    "label": "HappyFox Domain",
                    "placeholder": "yourcompany.happyfox.com",
                    "help": "The domain of your HappyFox instance.",
                    "required": True,
                },
                "HAPPYFOX_API_KEY": {
                    "type": "password",
                    "label": "API Key",
                    "help": "From HappyFox dashboard: Settings > Integrations > API Key.",
                    "required": True,
                },
                "HAPPYFOX_AUTH_CODE": {
                    "type": "password",
                    "label": "Auth Code",
                    "help": "Second API credential from the same panel.",
                    "required": True,
                },
            },
            "required": ["HAPPYFOX_DOMAIN", "HAPPYFOX_API_KEY", "HAPPYFOX_AUTH_CODE"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-happyfox",
        runtime="mcp-server",
        # Modular sidecar spec. Production (docker backend): CI builds the
        # integrations/happyfox-mcp submodule into the image below on every
        # push, so the sidecar always runs exactly the upstream commit this
        # repo pins. Local (subprocess backend): the command + cwd run the
        # submodule's server straight from the repo (stdio transport).
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-happyfox:latest",
            "command": ["python", "happyfox_mcp.py"],
            "cwd": "integrations/happyfox-mcp",
            # Docker backend env: the sidecar serves streamable-HTTP so the
            # bridge can dial it on its loopback-bound host port.
            "env": {
                "MCP_TRANSPORT": "streamable-http",
                "PORT": "8000",
            },
            # Subprocess backend env (local dev): the bridge speaks stdio to
            # subprocess sidecars, so the server must run in stdio mode.
            # Without this override the docker-oriented env above would make
            # the sidecar bind 0.0.0.0:8000 in HTTP mode and the stdio
            # handshake fail (port clash + no stdio traffic).
            "subprocess_env": {"MCP_TRANSPORT": "stdio"},
            "endpoint": "/",
            "port": "8000",
            "env_mapping": {
                "HAPPYFOX_DOMAIN": "HAPPYFOX_DOMAIN",
                "HAPPYFOX_API_KEY": "HAPPYFOX_API_KEY",
                "HAPPYFOX_AUTH_CODE": "HAPPYFOX_AUTH_CODE",
            },
            # Read-only tool used by POST /config/{id}/test. The server returns
            # "Error ..." as tool text on auth failure, so the test inspects it.
            "test_tool": {"name": "list_tickets", "arguments": {"status": "_pending", "size": 1}},
            # Best-effort tool list for the OpenAPI spec until admin discovery
            # stores the authoritative tools/list (from the upstream repo).
            # Kept in sync with integrations/happyfox-mcp (23 tools at submodule
            # commit 6570351, verified through the subprocess sidecar path).
            "tool_names": [
                "check_connection", "list_tickets", "get_ticket_details",
                "get_ticket_messages", "get_ticket_attachments",
                "download_attachment", "list_statuses", "list_categories",
                "list_priorities", "list_staff", "list_ticket_custom_fields",
                "list_contacts", "get_contact", "add_ticket_update",
                "create_ticket", "suggest_ticket_rename",
                "change_ticket_status", "assign_ticket",
                "change_ticket_priority", "change_ticket_category",
                "update_ticket_tags", "set_ticket_due_date",
                "update_ticket_custom_fields",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    invoiceninja = MCPTemplate(
        id="invoiceninja",
        name="Invoice Ninja",
        repo_url="https://github.com/Glitch3dPenguin/Invoice-Ninja-MCP",
        description=(
            "Manage an Invoice Ninja instance across 91 tools: clients, "
            "invoices, quotes, payments, products, tasks, recurring invoices "
            "(CRUD + start/stop), projects, credits, vendors, expenses, and "
            "all 31 report endpoints (accounts receivable, client balances, "
            "sales, tax summaries and more). Runs against YOUR Invoice Ninja "
            "instance (self-hosted or hosted) with your own API token - "
            "credentials stay encrypted at rest and are proxied through the "
            "Eepy unified proxy."
        ),
        config_schema={
            "category": "Finance / Invoicing",
            "type": "object",
            "properties": {
                "INVOICE_NINJA_URL": {
                    "type": "string",
                    "label": "Invoice Ninja URL",
                    "placeholder": "https://invoices.example.com",
                    "help": "The base URL of your Invoice Ninja instance (self-hosted or hosted).",
                    "required": True,
                },
                "INVOICE_NINJA_TOKEN": {
                    "type": "password",
                    "label": "API Token",
                    "help": "Invoice Ninja: Settings > API > Tokens > Add New. Grant the scopes the agent needs (clients, invoices, quotes, payments, tasks, recurring, reports, projects, credits, vendors, expenses).",
                    "required": True,
                },
                "INVOICE_NINJA_COMPANY_ID": {
                    "type": "string",
                    "label": "Company ID (optional)",
                    "help": "Optional. Only needed for multi-company instances (sent as the X-API-Company-Id header).",
                    "required": False,
                },
            },
            "required": ["INVOICE_NINJA_URL", "INVOICE_NINJA_TOKEN"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-invoiceninja",
        runtime="mcp-server",
        # Modular sidecar spec (same shape as happyfox/ghost): CI builds the
        # integrations/invoiceninja-mcp submodule into the image below on
        # every push, so the sidecar always runs exactly the upstream commit
        # this repo pins. Transport = streamable-HTTP on :8000 at /mcp
        # (stateless - the bridge dials http://<container>:8000/mcp per
        # request on the internal eepy-sidecars network, so no auth gate and
        # no Host allowlist, b2/happyfox precedent). The sidecar answers the
        # bridge's spawn probe on GET / (200 JSON). Credentials ride env at
        # spawn (env_mapping); the token is a password field (masked +
        # encrypted at rest by the backend). Local dev (subprocess backend):
        # stdio transport via subprocess_env; one-time
        # `npm ci && npm run build` inside integrations/invoiceninja-mcp.
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-invoiceninja:latest",
            "command": ["node", "build/index.js"],
            "cwd": "integrations/invoiceninja-mcp",
            "env": {
                "MCP_TRANSPORT": "streamable-http",
                "PORT": "8000",
            },
            "subprocess_env": {"MCP_TRANSPORT": "stdio"},
            "endpoint": "/mcp",
            "port": "8000",
            "env_mapping": {
                "INVOICE_NINJA_URL": "INVOICE_NINJA_URL",
                "INVOICE_NINJA_TOKEN": "INVOICE_NINJA_TOKEN",
                "INVOICE_NINJA_COMPANY_ID": "INVOICE_NINJA_COMPANY_ID",
            },
            # Read-only probe for POST /config/{id}/test: hits the IN
            # /api/v1/companies endpoint, so a bad token or URL fails loudly.
            "test_tool": {"name": "test_connection", "arguments": {}},
            # Best-effort tool list (91 tools at the submodule pin; admin
            # discovery overwrites this with the authoritative tools/list).
            "tool_names": [
                "approve_quote", "convert_quote_to_invoice", "create_client", "create_credit",
                "create_expense", "create_invoice", "create_product", "create_project",
                "create_quote", "create_recurring_invoice", "create_task", "create_vendor",
                "credit_action", "delete_client", "delete_credit", "delete_expense",
                "delete_invoice", "delete_project", "delete_quote", "delete_recurring_invoice",
                "delete_task", "delete_vendor", "get_accounts_receivable_detail_report", "get_accounts_receivable_summary_report",
                "get_activities_report", "get_client", "get_client_balance_report", "get_client_contacts_report",
                "get_client_locations_report", "get_client_sales_report", "get_clients_report", "get_contacts_report",
                "get_credit", "get_credits_report", "get_documents_report", "get_expense",
                "get_expenses_report", "get_invoice", "get_invoice_items_report", "get_invoices_report",
                "get_locations_report", "get_payment", "get_payments_report", "get_product_sales_report",
                "get_products_report", "get_profitloss_report", "get_project", "get_projects_report",
                "get_purchase_order_items_report", "get_purchase_orders_report", "get_quote", "get_quote_items_report",
                "get_quotes_report", "get_recurring_invoice", "get_recurring_invoice_items_report", "get_recurring_invoices_report",
                "get_task", "get_tasks_report", "get_tax_period_report", "get_tax_summary_report",
                "get_user_sales_report", "get_vendor", "get_vendors_report", "list_clients",
                "list_credits", "list_expenses", "list_invoices", "list_payments",
                "list_products", "list_projects", "list_quotes", "list_recurring_invoices",
                "list_tasks", "list_vendors", "log_task_time", "mark_invoice_paid",
                "mark_invoice_sent", "search_clients", "send_invoice_email", "send_quote_email",
                "start_recurring_invoice", "start_task", "stop_recurring_invoice", "stop_task",
                "test_connection", "update_credit", "update_expense", "update_project",
                "update_recurring_invoice", "update_task", "update_vendor",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    ebay = MCPTemplate(
        id="ebay",
        name="eBay Sell",
        repo_url="https://github.com/YosefHayim/ebay-mcp",
        description=(
            "Manage your eBay seller account across 299 tools over eBay's Sell APIs: "
            "inventory and offers, orders and fulfillment, promoted-listings marketing, "
            "seller analytics, and buyer messaging. Runs against sandbox or production "
            "with your own eBay Developer keys; credentials stay encrypted at rest and "
            "are proxied through the Eepy unified proxy."
        ),
        config_schema={
            "category": "E-commerce / Marketplace",
            "type": "object",
            "properties": {
                "EBAY_CLIENT_ID": {
                    "type": "string",
                    "label": "Client ID (App ID)",
                    "help": "eBay Developer Portal (developer.ebay.com > My apps > Keys): the App ID.",
                    "required": True,
                },
                "EBAY_CLIENT_SECRET": {
                    "type": "password",
                    "label": "Client Secret",
                    "help": (
                        "The Client ID from the same Keys panel — eBay labels the OAuth "
                        "secret 'Client ID' (the Cert ID / Private Key are NOT used by "
                        "this server)."
                    ),
                    "required": True,
                },
                "EBAY_ENVIRONMENT": {
                    "type": "string",
                    "label": "Environment",
                    "placeholder": "sandbox",
                    "help": "sandbox (test data) or production (live seller data).",
                    "required": True,
                },
                "EBAY_REDIRECT_URI": {
                    "type": "string",
                    "label": "Redirect URI",
                    "placeholder": "https://api.eepy.host/api/mcp/oauth/callback",
                    "help": (
                        "Register this exact URL in the portal (My Apps → your app → User "
                        "Tokens (eBay Sign-In) → Redirect URIs). It must match exactly; "
                        "HTTPS is mandatory."
                    ),
                    "required": True,
                },
                "EBAY_MARKETPLACE_ID": {
                    "type": "string",
                    "label": "Marketplace ID",
                    "placeholder": "EBAY_US",
                    "help": "Optional. Defaults to EBAY_US (e.g. EBAY_GB, EBAY_DE, EBAY_AU).",
                    "required": False,
                },
                "EBAY_USER_REFRESH_TOKEN": {
                    "type": "password",
                    "label": "User Refresh Token",
                    "help": "Optional. An existing eBay OAuth refresh token raises rate limits from 1k to 10k-50k requests/day.",
                    "required": False,
                },
            },
            "required": [
                "EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "EBAY_ENVIRONMENT",
                "EBAY_REDIRECT_URI",
            ],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-ebay",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the HappyFox reference).
        # Production (docker backend): CI builds the integrations/ebay-mcp
        # submodule into the image below on every push. The upstream HTTP
        # entrypoint serves streamable-HTTP on :3000; OAUTH_ENABLED=false
        # disables the upstream bearer middleware because the sidecar is only
        # reachable on the internal eepy-sidecars docker network and the Eepy
        # unified proxy is the auth layer.
        # MCP_HOST must be explicit: upstream binds localhost when PORT is
        # unset, which the docker port mapping cannot reach.
        # Local (subprocess backend): stdio entrypoint; needs a one-time
        # `pnpm install && pnpm run build` inside integrations/ebay-mcp.
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-ebay:latest",
            "command": ["node", "build/index.js"],
            "cwd": "integrations/ebay-mcp",
            "env": {
                "OAUTH_ENABLED": "false",
                "MCP_HOST": "0.0.0.0",
                "MCP_PORT": "3000",
            },
            # The stdio entrypoint needs none of the HTTP transport vars.
            "subprocess_env": {},
            "endpoint": "/",
            "port": "3000",
            "env_mapping": {
                "EBAY_CLIENT_ID": "EBAY_CLIENT_ID",
                "EBAY_CLIENT_SECRET": "EBAY_CLIENT_SECRET",
                "EBAY_ENVIRONMENT": "EBAY_ENVIRONMENT",
                "EBAY_REDIRECT_URI": "EBAY_REDIRECT_URI",
                "EBAY_MARKETPLACE_ID": "EBAY_MARKETPLACE_ID",
                "EBAY_USER_REFRESH_TOKEN": "EBAY_USER_REFRESH_TOKEN",
                # Hosted per-user OAuth (the "oauth" section below): the
                # exchanged token blob rides the same sidecar env as the
                # manual paste path — dict order means a fresh OAuth
                # refresh_token wins over a stale pasted one.
                "refresh_token": "EBAY_USER_REFRESH_TOKEN",
                "access_token": "EBAY_USER_ACCESS_TOKEN",
            },
            # Hosted per-user OAuth (the Spotify/M365 shape): the browser
            # login runs authorization code + PKCE against the USER's own
            # eBay app — the client_id comes from their stored EBAY_CLIENT_ID
            # (client_id_field), and the exchanged tokens are merged into
            # their credentials blob (env_mapping feeds the sidecar).
            # Endpoints + scopes are the PRODUCTION set: this config is
            # static per template, so a user's EBAY_ENVIRONMENT cannot switch
            # it — sandbox users use the EBAY_USER_REFRESH_TOKEN paste path.
            # No client_secret here: the gateway accepts only an admin-side
            # static secret, and eBay's is per-user — the hosted exchange is
            # PKCE-only, and the sidecar refreshes tokens on its own with the
            # Basic-auth secret it receives via env (client id/secret).
            "oauth": {
                "authorize_endpoint": "https://auth.ebay.com/oauth2/authorize",
                "token_endpoint": "https://api.ebay.com/identity/v1/oauth2/token",
                "client_id": "",
                "client_id_field": "EBAY_CLIENT_ID",
                "scopes": (
                    "https://api.ebay.com/oauth/api_scope "
                    "https://api.ebay.com/oauth/api_scope/sell.account "
                    "https://api.ebay.com/oauth/api_scope/sell.account.readonly "
                    "https://api.ebay.com/oauth/api_scope/sell.inventory "
                    "https://api.ebay.com/oauth/api_scope/sell.inventory.readonly "
                    "https://api.ebay.com/oauth/api_scope/sell.fulfillment "
                    "https://api.ebay.com/oauth/api_scope/sell.fulfillment.readonly "
                    "https://api.ebay.com/oauth/api_scope/sell.marketing "
                    "https://api.ebay.com/oauth/api_scope/sell.marketing.readonly "
                    "https://api.ebay.com/oauth/api_scope/sell.analytics.readonly "
                    "https://api.ebay.com/oauth/api_scope/commerce.message"
                ),
                "auth_label": "eBay",
            },
            # Read-only probe for POST /config/{id}/test: a rate-limits lookup
            # confirms credentials + API reachability without touching data.
            # (The upstream server exits at startup if client id/secret are
            # missing, so a misconfigured sidecar fails the test loudly.)
            "test_tool": {"name": "ebay_get_rate_limits", "arguments": {}},
            # Representative subset of the 299 upstream tools so the OpenAPI
            # spec has entries before admin discovery stores the full
            # authoritative tools/list (discovery takes precedence).
            "tool_names": [
                "ebay_get_rate_limits", "ebay_get_inventory_items",
                "ebay_get_inventory_item", "ebay_get_offers", "ebay_get_orders",
                "ebay_get_order", "ebay_get_campaigns",
                "ebay_get_seller_standards_profile", "ebay_get_traffic_report",
                "ebay_get_default_category_tree_id",
                "ebay_get_shipping_fulfillments", "ebay_get_oauth_url",
                "ebay_create_or_replace_inventory_item",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    portainer = MCPTemplate(
        id="portainer",
        name="Portainer",
        repo_url="https://github.com/portainer/portainer-mcp",
        description=(
            "Manage your Portainer instance across ~211 tools: environments and "
            "endpoints, Docker containers and images, Kubernetes resources, Helm "
            "releases, stacks, and GitOps workflows — plus proxy calls straight to "
            "each environment's Docker/K8s API. Runs against YOUR Portainer with "
            "your own access token (match the server's minor version to your "
            "Portainer's, e.g. 2.44); credentials stay encrypted at rest and are "
            "proxied through the Eepy unified proxy."
        ),
        config_schema={
            "category": "DevOps / Container Management",
            "type": "object",
            "properties": {
                "PORTAINER_URL": {
                    "type": "string",
                    "label": "Portainer URL",
                    "placeholder": "https://portainer.example.com",
                    "help": "Base URL of your Portainer instance (no trailing /api).",
                    "required": True,
                },
                "PORTAINER_API_KEY": {
                    "type": "password",
                    "label": "API Key (Access Token)",
                    "placeholder": "ptr_...",
                    "help": "Portainer: My Account > Access tokens. The MCP server's minor version must match your Portainer's minor (2.44.x server ↔ 2.44.x instance).",
                    "required": True,
                },
                "PORTAINER_TLS_VERIFY": {
                    "type": "string",
                    "label": "Verify TLS Certificates",
                    "placeholder": "1",
                    "help": "Optional. Set 0 if your Portainer instance uses a self-signed certificate (default: 1).",
                    "required": False,
                },
            },
            "required": ["PORTAINER_URL", "PORTAINER_API_KEY"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-portainer",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the HappyFox/eBay reference),
        # with the two Eepy bridge extensions this upstream needs because its
        # HTTP mode is per-user passthrough:
        #
        #  - generated_secrets: the server REQUIRES an HTTP gate secret
        #    (PORTAINER_MCP_AUTH_TOKEN, 32+ chars) but the token must be
        #    unique per sidecar and never stored — the bridge mints a fresh
        #    random one into the sidecar env on every spawn.
        #  - headers: every request (initialize AND tools/call) must carry
        #    the gate bearer in Authorization AND the user's own key in
        #    X-Portainer-API-Key (validated per request, cached 60s). The
        #    {{ENV}} placeholders resolve from the sidecar env, so the user's
        #    key reaches the header without ever being in runtime_config.
        #  - Host override: the server 421-rejects any Host not in
        #    PORTAINER_MCP_ALLOWED_HOSTS, but the sidecar's container IP is
        #    only known AFTER spawn. The bridge therefore dials with a fixed
        #    Host header (eepy-sidecar:17717) and the allowlist below accepts
        #    it via the `host:*` wildcard-port pattern.
        #
        # Production (docker backend): the image serves streamable-HTTP on
        # :17717 at /mcp. It is ONLY reachable on the internal eepy-sidecars
        # docker network, so the plaintext-HTTP opt-in is the deployment's
        # trusted-private-network posture (the gate token + per-user key are
        # the auth layers; the Eepy unified proxy is the front door). Under
        # HTTP the server REFUSES to boot with PORTAINER_API_KEY set (it is
        # stdio-only), so the docker env_mapping parks the user's key in
        # EEPY_PORTAINER_API_KEY for the header template.
        # Local (subprocess backend): stdio transport reads PORTAINER_URL +
        # PORTAINER_API_KEY from env — hence the subprocess_env_mapping that
        # swaps the key back to the upstream var name. Needs `uv` on PATH
        # (one-time dep sync in the submodule on first run).
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-portainer:latest",
            "command": ["uv", "run", "mcp-portainer"],
            "cwd": "integrations/portainer-mcp",
            "env": {
                # Trusted-private-network posture: the sidecar is unreachable
                # outside the eepy-sidecars docker network.
                "PORTAINER_MCP_DANGEROUSLY_ALLOW_PLAINTEXT_HTTP": "1",
                # Accepts the bridge's fixed Host header (eepy-sidecar:17717).
                "PORTAINER_MCP_ALLOWED_HOSTS": "eepy-sidecar:*",
                # The upstream in-band guidance gate answers a caller's FIRST
                # tool call (per 1800s idle window) with the guide instead of
                # the tool result. Sidecars here are idle-reaped at 300s — a
                # respawn resets the gate, so the user's first call after any
                # 5-minute pause would return a ~30KB guide instead of their
                # result. Disable the gate: get_guidance stays available on
                # demand and the server's MCP instructions still point at it.
                "PORTAINER_MCP_DISABLE_GUIDANCE_GATE": "1",
            },
            "subprocess_env": {
                "PORTAINER_MCP_TRANSPORT": "stdio",
                "PORTAINER_MCP_DISABLE_GUIDANCE_GATE": "1",
            },
            "endpoint": "/mcp",
            "port": "17717",
            # Docker backend: key parked under an upstream-ignorable name.
            "env_mapping": {
                "PORTAINER_URL": "PORTAINER_URL",
                "PORTAINER_API_KEY": "EEPY_PORTAINER_API_KEY",
                "PORTAINER_TLS_VERIFY": "PORTAINER_TLS_VERIFY",
            },
            # Subprocess (stdio) backend: the upstream var name the stdio
            # transport actually reads.
            "subprocess_env_mapping": {
                "PORTAINER_URL": "PORTAINER_URL",
                "PORTAINER_API_KEY": "PORTAINER_API_KEY",
                "PORTAINER_TLS_VERIFY": "PORTAINER_TLS_VERIFY",
            },
            "generated_secrets": ["PORTAINER_MCP_AUTH_TOKEN"],
            "headers": {
                "Host": "eepy-sidecar:17717",
                "Authorization": "Bearer {{PORTAINER_MCP_AUTH_TOKEN}}",
                "X-Portainer-API-Key": "{{EEPY_PORTAINER_API_KEY}}",
            },
            # Read-only probe for POST /config/{id}/test: the server validates
            # the user's key (per request) before any tool runs, so a bad key
            # or unreachable instance fails the test loudly.
            "test_tool": {"name": "systemVersion", "arguments": {}},
            # Representative subset of the ~211 upstream tools so the OpenAPI
            # spec has entries before admin discovery stores the full
            # authoritative tools/list (discovery takes precedence).
            "tool_names": [
                "systemVersion", "systemStatus", "systemInfo", "MOTD",
                "EndpointList", "EndpointInspect", "dockerDashboard",
                "dockerImagesList", "StackList", "StackInspect",
                "GitOpsSourcesList", "GitOpsWorkflowsList", "HelmList",
                "HelmGet", "GetKubernetesNamespaces", "GetKubernetesNodes",
                "get_guidance",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    warden = MCPTemplate(
        id="warden",
        name="Warden (Vaultwarden / Bitwarden)",
        repo_url="https://github.com/icoretech/warden-mcp",
        description=(
            "Read and manage your Vaultwarden / Bitwarden vault across ~50 tools: "
            "search items, fetch usernames, passwords, and TOTP codes (secret fields "
            "redacted unless a tool is asked to reveal), and create, update, move, or "
            "delete items, folders, organizations, collections, attachments, and "
            "Sends. Built for agents that must log in to real systems without secrets "
            "in prompts. Works with an API key pair OR email login; credentials stay "
            "encrypted at rest and are proxied through the Eepy unified proxy."
        ),
        config_schema={
            "category": "Security / Password Management",
            "type": "object",
            "properties": {
                "VAULT_HOST": {
                    "type": "string",
                    "label": "Vault Host",
                    "placeholder": "https://vaultwarden.example.com",
                    "help": "HTTPS origin of your Vaultwarden/Bitwarden server (https only, no path or credentials).",
                    "required": True,
                },
                "MASTER_PASSWORD": {
                    "type": "password",
                    "label": "Master Password",
                    "help": "Your vault's master password (unlocks the vault for every session).",
                    "required": True,
                },
                "API_CLIENT_ID": {
                    "type": "string",
                    "label": "API Key Client ID",
                    "placeholder": "user.xxxxx",
                    "help": "Option A: Bitwarden API key pair (My Account > Security > API key). Leave both blank if you log in with your email instead.",
                    "required": False,
                },
                "API_CLIENT_SECRET": {
                    "type": "password",
                    "label": "API Key Client Secret",
                    "help": "Option A (continued): the secret shown once when the API key was generated.",
                    "required": False,
                },
                "LOGIN_USERNAME": {
                    "type": "string",
                    "label": "Login Email / Username",
                    "placeholder": "you@example.com",
                    "help": "Option B: log in with your account email instead of an API key pair. Fill either Option A or Option B, not both.",
                    "required": False,
                },
            },
            "required": ["VAULT_HOST", "MASTER_PASSWORD"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-warden",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the Portainer reference) with
        # the per-request header machinery, because the upstream HTTP mode is
        # per-user passthrough: every /sse request (initialize AND tools/call)
        # must carry X-BW-Host + X-BW-Password + (X-BW-ClientId +
        # X-BW-ClientSecret) or X-BW-User. KEYCHAIN_ALLOW_ENV_FALLBACK stays
        # at its default false, so a headerless request can NEVER inherit the
        # sidecar's env identity — the headers ARE the auth layer.
        #
        # Upstream treats EMPTY header values as absent (trim → length 0),
        # which is what makes the dual login method work: the bridge always
        # sends all five headers, and the user's choice (API key pair vs email)
        # decides which ones carry values. For the placeholders to resolve,
        # every referenced env var must exist on the sidecar — so env /
        # subprocess_env carry STATIC EMPTY defaults for the three optional
        # login vars; mapped user credentials override them at spawn.
        #
        # State: bw profile state under /data/bw-profiles (KEYCHAIN_BW_HOME_ROOT)
        # is a warm cache only — sidecars are ephemeral (idle-reaped), so a
        # respawn re-authenticates from the per-request credentials (first call
        # after a reap costs a few extra seconds for bw login + unlock).
        #
        # Local (subprocess backend): stdio transport reads the BW_* env vars
        # and LOGS IN AT STARTUP (before the MCP handshake), so a misconfigured
        # sidecar fails loudly at spawn. Needs Node 22 on the host PATH
        # (upstream declares engines ~22) and a one-time `npm install &&
        # npm run build` inside integrations/warden-mcp
        # (the postinstall applies the Vaultwarden compat patch to the bundled
        # @bitwarden/cli — do not use --ignore-scripts).
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-warden:latest",
            "command": ["node", "bin/warden-mcp.js", "--stdio"],
            "cwd": "integrations/warden-mcp",
            # Docker backend (production): streamable-HTTP on :3005 at /sse.
            # Express binds all interfaces when WARDEN_MCP_HOST is unset, which
            # is exactly what the eepy-sidecars docker network dial needs.
            "env": {
                "PORT": "3005",
                "KEYCHAIN_BW_HOME_ROOT": "/data/bw-profiles",
                "BW_CLIENTID": "",
                "BW_CLIENTSECRET": "",
                "BW_USER": "",
            },
            # Subprocess backend (local dev): stdio mode; same static empty
            # defaults (readBwEnv treats empty values as absent too).
            "subprocess_env": {
                "BW_CLIENTID": "",
                "BW_CLIENTSECRET": "",
                "BW_USER": "",
            },
            "endpoint": "/sse",
            "port": "3005",
            "env_mapping": {
                "VAULT_HOST": "BW_HOST",
                "MASTER_PASSWORD": "BW_PASSWORD",
                "API_CLIENT_ID": "BW_CLIENTID",
                "API_CLIENT_SECRET": "BW_CLIENTSECRET",
                "LOGIN_USERNAME": "BW_USER",
            },
            # Per-request vault credentials (see header comment above).
            "headers": {
                "X-BW-Host": "{{BW_HOST}}",
                "X-BW-Password": "{{BW_PASSWORD}}",
                "X-BW-ClientId": "{{BW_CLIENTID}}",
                "X-BW-ClientSecret": "{{BW_CLIENTSECRET}}",
                "X-BW-User": "{{BW_USER}}",
            },
            # Read-only probe for POST /config/{id}/test: keychain_status is a
            # LAZY check (it reports "not ready" without unlocking), so the
            # test uses keychain_list_folders instead — it forces the full bw
            # login + unlock + list with the user's real credentials, so a bad
            # host / master password / login method fails the test loudly.
            # (A very large vault makes the first call do a full sync; the
            # EEPY_MCP_INSTANCE_CALL_TIMEOUT dial covers that.)
            "test_tool": {"name": "keychain_list_folders", "arguments": {}},
            # Representative subset of the upstream tool catalogue (prefix
            # keychain_) so the OpenAPI spec has entries before admin
            # discovery stores the authoritative tools/list.
            "tool_names": [
                "keychain_status", "keychain_sync", "keychain_search_items",
                "keychain_get_item", "keychain_get_username",
                "keychain_get_password", "keychain_get_totp",
                "keychain_create_login", "keychain_create_note",
                "keychain_create_card", "keychain_update_item",
                "keychain_move_item_to_organization", "keychain_delete_item",
                "keychain_restore_item", "keychain_list_folders",
                "keychain_create_folder", "keychain_list_organizations",
                "keychain_list_collections", "keychain_create_attachment",
                "keychain_get_attachment", "keychain_send_list",
                "keychain_generate", "keychain_sdk_version",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    proxmox = MCPTemplate(
        id="proxmox",
        name="Proxmox VE",
        repo_url="https://github.com/RekklesNA/ProxmoxMCP-Plus",
        description=(
            "Manage your Proxmox VE cluster across ~45 tools: full VM and LXC "
            "lifecycle (create, clone, start, stop, delete), snapshots with "
            "rollback, VZDump backups and restores, ISO download and cleanup, "
            "storage and cluster inspection, node, task, and guest firewall "
            "logs, plus persistent job tracking (poll, retry, cancel) for "
            "long-running Proxmox tasks. Runs against YOUR Proxmox with your "
            "own API token (create one with the least privileges your workflow "
            "needs); credentials stay encrypted at rest and are proxied through "
            "the Eepy unified proxy. Eepy Host does not recommend exposing "
            "Proxmox VE to the internet for MCP management; this integration "
            "has been added for local self-hosted deployments."
        ),
        config_schema={
            "category": "Infrastructure / Virtualization",
            "type": "object",
            "properties": {
                "PROXMOX_HOST": {
                    "type": "string",
                    "label": "Proxmox Host",
                    "placeholder": "192.168.1.10",
                    "help": "Hostname or IP of your Proxmox VE API server.",
                    "required": True,
                },
                "PROXMOX_USER": {
                    "type": "string",
                    "label": "API User",
                    "placeholder": "root@pam",
                    "help": "Proxmox user the API token belongs to (e.g. root@pam, mcp@pve).",
                    "required": True,
                },
                "PROXMOX_TOKEN_NAME": {
                    "type": "string",
                    "label": "API Token Name",
                    "placeholder": "eepy",
                    "help": "Datacenter > Permissions > API Tokens: the token name you created.",
                    "required": True,
                },
                "PROXMOX_TOKEN_VALUE": {
                    "type": "password",
                    "label": "API Token Value",
                    "help": "The token secret, shown once when the token is created.",
                    "required": True,
                },
                "PROXMOX_PORT": {
                    "type": "string",
                    "label": "API Port",
                    "placeholder": "8006",
                    "help": "Optional. Proxmox API port (default: 8006).",
                    "required": False,
                },
                "PROXMOX_VERIFY_SSL": {
                    "type": "string",
                    "label": "Verify TLS Certificates",
                    "placeholder": "true",
                    "help": "Optional. Set false if your Proxmox uses a self-signed certificate (default: true).",
                    "required": False,
                },
            },
            "required": ["PROXMOX_HOST", "PROXMOX_USER", "PROXMOX_TOKEN_NAME", "PROXMOX_TOKEN_VALUE"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-proxmox",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the HappyFox reference) with
        # the per-sidecar bearer gate from the bridge's generated_secrets +
        # headers machinery:
        #
        #  - The upstream HTTP mode wraps its Streamable-HTTP app in a Bearer
        #    middleware whenever MCP_API_KEY is set (constant-time compare;
        #    every request, including initialize, must carry
        #    `Authorization: Bearer <key>`). The bridge mints a FRESH random
        #    MCP_API_KEY into the sidecar env on every spawn and resolves the
        #    same value into the per-request Authorization header, so a
        #    headerless client on the sidecar network gets 401 and the key is
        #    never stored.
        #  - No Host header override is needed (unlike Portainer): with
        #    MCP_HOST=0.0.0.0 the mcp SDK (verified on 1.29) leaves its
        #    DNS-rebinding Host validation disabled, so the bridge's direct
        #    container-IP dial on the eepy-sidecars network passes as-is.
        #  - Credentials ride env vars: upstream reads PROXMOX_* from the
        #    environment whenever PROXMOX_MCP_CONFIG is unset (no config file
        #    mount needed). Upstream safety defaults are kept: TLS verification
        #    ON (opt-out per user via PROXMOX_VERIFY_SSL) and command policy
        #    deny_all, which locks the in-guest command-execution tools unless
        #    an operator opts in — the user's Proxmox API token (least
        #    privilege) is the real authorization boundary either way.
        #
        # Production (docker backend): the image serves streamable-HTTP on
        # :8000 at /mcp, reachable only on the internal eepy-sidecars docker
        # network. Local (subprocess backend): stdio transport via
        # subprocess_env; needs a one-time `pip install -e
        # integrations/proxmox-mcp` in the backend's own interpreter (the
        # bridge puts it first on PATH; the package itself imports from the
        # submodule cwd).
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-proxmox:latest",
            "command": ["python", "-m", "proxmox_mcp.server"],
            "cwd": "integrations/proxmox-mcp",
            # Docker backend env: streamable-HTTP on :8000 (upstream
            # normalizes STREAMABLE_HTTP to the SDK's STREAMABLE mode).
            "env": {
                "MCP_TRANSPORT": "STREAMABLE_HTTP",
                "MCP_HOST": "0.0.0.0",
                "MCP_PORT": "8000",
            },
            # Subprocess backend env (local dev): stdio handshake, no HTTP
            # transport vars.
            "subprocess_env": {"MCP_TRANSPORT": "stdio"},
            "endpoint": "/mcp",
            "port": "8000",
            "env_mapping": {
                "PROXMOX_HOST": "PROXMOX_HOST",
                "PROXMOX_USER": "PROXMOX_USER",
                "PROXMOX_TOKEN_NAME": "PROXMOX_TOKEN_NAME",
                "PROXMOX_TOKEN_VALUE": "PROXMOX_TOKEN_VALUE",
                "PROXMOX_PORT": "PROXMOX_PORT",
                "PROXMOX_VERIFY_SSL": "PROXMOX_VERIFY_SSL",
            },
            # Fresh per-spawn Bearer gate (see comment above).
            "generated_secrets": ["MCP_API_KEY"],
            "headers": {
                "Authorization": "Bearer {{MCP_API_KEY}}",
            },
            # Read-only probe for POST /config/{id}/test: lists cluster nodes,
            # so a bad token, unreachable host, or TLS mismatch fails the
            # test loudly without touching any resource.
            "test_tool": {"name": "get_nodes", "arguments": {}},
            # The full tool set the upstream registers without an [ssh]
            # config section (the two SSH-backed container-command tools are
            # not registered in env-var mode). Admin discovery overwrites
            # this with the authoritative tools/list.
            "tool_names": [
                "get_nodes", "get_node_status", "get_storage",
                "get_cluster_status",
                "list_jobs", "get_job", "poll_job", "cancel_job", "retry_job",
                "get_vms", "get_vm_config", "set_vm_description", "create_vm",
                "clone_vm", "execute_vm_command", "start_vm", "stop_vm",
                "shutdown_vm", "reset_vm", "delete_vm",
                "get_containers", "get_container_config",
                "set_container_description", "get_container_ip",
                "create_container", "start_container", "stop_container",
                "restart_container", "update_container_resources",
                "delete_container",
                "list_snapshots", "create_snapshot", "delete_snapshot",
                "rollback_snapshot",
                "list_isos", "list_templates", "download_iso", "delete_iso",
                "list_backups", "create_backup", "restore_backup",
                "delete_backup",
                "get_node_syslog", "get_task_log", "get_cluster_log",
                "get_node_firewall_log", "get_guest_firewall_log",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Tactical RMM (templates #6 and #7) come from the SAME upstream image
    # (trmm-mcp) — the split is a per-template static env (TRMM_MCP_MODE):
    # "trmm" pins readonly (20 read tools, execution tools never registered,
    # and the upstream HTTP client refuses any non-read request), "trmm-exec"
    # pins command (all 28 tools incl. 8 execution: run commands/scripts,
    # reboot, service control, kill process, WoL, force checks, run task).
    # The upstream's third mode, "elevate", is deliberately NOT offered: its
    # per-call approval gate is out-of-band (a human opens the approval URL
    # in a browser, password + TOTP) and a sidecar on the internal
    # eepy-sidecars network exposes no ports, so no user could ever reach it.
    #
    # The upstream HTTP mode requires a shared bearer token on EVERY request
    # when bound to non-loopback (its BearerAuthMiddleware) and 421-rejects
    # Hosts outside TRMM_MCP_ALLOWED_HOSTS (mcp SDK DNS-rebinding protection),
    # so — like Portainer — the bridge mints a fresh per-sidecar
    # TRMM_MCP_AUTH_TOKEN (generated_secrets) sent as the Authorization
    # header, and dials with a fixed Host header the allowlist accepts.
    #
    # TRMM_VERIFY_SSL defaults to "true" in the static env: an UNTOUCHED
    # wizard field is absent from the stored credentials, so the default
    # survives; the user can type "false" for a self-signed TRMM cert.
    # (Upstream reads this with a _flag() that treats an EMPTY string as
    # false, so the static default must carry the on value.)
    _trmm_read_only_tools = [
        "trmm_fleet_overview", "trmm_list_agents", "trmm_get_agent",
        "trmm_agent_services", "trmm_agent_processes", "trmm_agent_event_log",
        "trmm_agent_checks", "trmm_agent_history", "trmm_agent_software",
        "trmm_agent_windows_updates", "trmm_list_clients_sites",
        "trmm_list_alerts", "trmm_list_scripts", "trmm_get_script",
        "trmm_agent_tasks", "trmm_pending_actions", "trmm_audit_log",
        "trmm_debug_log", "trmm_server_info", "trmm_api_get",
    ]
    _trmm_execution_tools = [
        "trmm_run_command", "trmm_run_script", "trmm_reboot_agent",
        "trmm_service_action", "trmm_kill_process", "trmm_wake_on_lan",
        "trmm_run_checks", "trmm_run_task",
    ]
    _trmm_common_sidecar_env = {
        # Trusted-private-network posture: the sidecar is unreachable outside
        # the eepy-sidecars docker network, so plaintext HTTP is the
        # deployment's posture (the per-sidecar bearer token is the auth
        # layer). TLS is the upstream's self-signed-cert mode for direct LAN
        # clients — the bridge speaks plain HTTP to the container IP.
        "TRMM_MCP_TRANSPORT": "streamable-http",
        "TRMM_MCP_HTTP_HOST": "0.0.0.0",
        "TRMM_MCP_TLS": "false",
        "TRMM_MCP_STATELESS_HTTP": "true",
        # Pins the server's .env/state/audit-log base dir to a writable,
        # predictable location (the package is pip-installed, so the XDG
        # fallback would apply otherwise).
        "TRMM_MCP_BASE_DIR": "/data",
        # Accepts the bridge's fixed Host header (eepy-sidecar:8770).
        "TRMM_MCP_ALLOWED_HOSTS": "eepy-sidecar:8770",
        "TRMM_VERIFY_SSL": "true",
    }
    _trmm_env_mapping = {
        "TRMM_API_URL": "TRMM_API_URL",
        "TRMM_READONLY_API_KEY": "TRMM_READONLY_API_KEY",
        "TRMM_VERIFY_SSL": "TRMM_VERIFY_SSL",
    }
    _trmm_headers = {
        "Host": "eepy-sidecar:8770",
        "Authorization": "Bearer {{TRMM_MCP_AUTH_TOKEN}}",
    }

    trmm = MCPTemplate(
        id="trmm",
        name="Tactical RMM (Read-Only)",
        repo_url="https://github.com/shin2344234/trmm-mcp",
        description=(
            "Read everything in your Tactical RMM fleet across 20 tools: a "
            "one-call fleet overview (offline, needs-reboot, failing-check and "
            "pending-patch lists), agents, clients and sites, alerts, services, "
            "processes, event logs, configured checks, software inventory, "
            "Windows update status, scripts, automated tasks, pending actions, "
            "the TRMM audit log, and a raw-GET escape hatch for anything not "
            "covered. Strictly read-only at three layers: the execution tools "
            "are never registered, the server's HTTP client refuses any "
            "non-read request, and the read-only API key cannot execute "
            "anyway. Point it at your TRMM with a read-only-scoped API key "
            "(TRMM Settings > Global Settings > API Keys); credentials stay "
            "encrypted at rest and are proxied through the Eepy unified proxy."
        ),
        config_schema={
            "category": "IT / RMM & Device Management",
            "type": "object",
            "properties": {
                "TRMM_API_URL": {
                    "type": "string",
                    "label": "TRMM API URL",
                    "placeholder": "https://api.example.com",
                    "help": "Base URL of your Tactical RMM backend API (Settings > Global Settings > API).",
                    "required": True,
                },
                "TRMM_READONLY_API_KEY": {
                    "type": "password",
                    "label": "Read-Only API Key",
                    "placeholder": "TRMM API key",
                    "help": "An API key bound to a role WITHOUT execution permissions — reads work, execution is refused even if the server mode allowed it.",
                    "required": True,
                },
                "TRMM_VERIFY_SSL": {
                    "type": "string",
                    "label": "Verify TRMM TLS Certificate",
                    "placeholder": "true",
                    "help": "Optional. Leave blank to verify TLS (default). Set to false if your TRMM install uses a self-signed certificate.",
                    "required": False,
                },
            },
            "required": ["TRMM_API_URL", "TRMM_READONLY_API_KEY"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-trmm",
        runtime="mcp-server",
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-trmm:latest",
            # Local (subprocess backend): stdio transport; runs the pinned
            # submodule from its own venv (the upstream pins the mcp 2.0 SDK
            # line, which the backend's interpreter does not carry). One-time
            # setup: python3 -m venv integrations/trmm-mcp/venv &&
            # integrations/trmm-mcp/venv/bin/pip install -r
            # integrations/trmm-mcp/requirements.txt
            "command": ["./venv/bin/python", "-m", "trmm_mcp.server"],
            "cwd": "integrations/trmm-mcp",
            "env": {
                **_trmm_common_sidecar_env,
                "TRMM_MCP_MODE": "readonly",
            },
            "subprocess_env": {
                "TRMM_MCP_MODE": "readonly",
                "TRMM_MCP_TRANSPORT": "stdio",
                "TRMM_VERIFY_SSL": "true",
            },
            "endpoint": "/mcp",
            "port": "8770",
            "env_mapping": dict(_trmm_env_mapping),
            "generated_secrets": ["TRMM_MCP_AUTH_TOKEN"],
            "headers": dict(_trmm_headers),
            # No-argument read that hits /agents/ — validates the API key and
            # the TRMM URL before any tool runs (a bad key fails loudly).
            "test_tool": {"name": "trmm_fleet_overview", "arguments": {}},
            # The 20 read-only tools the upstream registers in readonly mode.
            # Admin discovery overwrites this with the authoritative
            # tools/list.
            "tool_names": list(_trmm_read_only_tools),
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    trmm_exec = MCPTemplate(
        id="trmm-exec",
        name="Tactical RMM (Read + Command)",
        repo_url="https://github.com/shin2344234/trmm-mcp",
        description=(
            "Everything the read-only Tactical RMM connection can read (20 "
            "tools: fleet overview, agents, clients and sites, alerts, "
            "services, processes, event logs, checks, software, patches, "
            "scripts, audit history) plus 8 execution tools: run a command or "
            "a saved script, reboot, start/stop/restart a service, kill a "
            "process, wake-on-LAN, force checks, and run an automated task. "
            "Execution acts on REAL production machines — the server refuses "
            "a fixed list of destructive patterns client-side, and you can "
            "hard-scope it to specific agents with the optional allowlist. "
            "Use a dedicated least-privilege TRMM user for the command key. "
            "Credentials stay encrypted at rest and are proxied through the "
            "Eepy unified proxy."
        ),
        config_schema={
            "category": "IT / RMM & Device Management",
            "type": "object",
            "properties": {
                "TRMM_API_URL": {
                    "type": "string",
                    "label": "TRMM API URL",
                    "placeholder": "https://api.example.com",
                    "help": "Base URL of your Tactical RMM backend API (Settings > Global Settings > API).",
                    "required": True,
                },
                "TRMM_READONLY_API_KEY": {
                    "type": "password",
                    "label": "Read-Only API Key",
                    "placeholder": "TRMM API key",
                    "help": "API key for the read tools — bind it to a role WITHOUT execution permissions.",
                    "required": True,
                },
                "TRMM_COMMAND_API_KEY": {
                    "type": "password",
                    "label": "Command API Key",
                    "placeholder": "TRMM API key",
                    "help": "API key for the execution tools — bind it to a role that can run commands on agents. Use a dedicated least-privilege user.",
                    "required": True,
                },
                "TRMM_VERIFY_SSL": {
                    "type": "string",
                    "label": "Verify TRMM TLS Certificate",
                    "placeholder": "true",
                    "help": "Optional. Leave blank to verify TLS (default). Set to false if your TRMM install uses a self-signed certificate.",
                    "required": False,
                },
                "TRMM_MCP_AGENT_ALLOWLIST": {
                    "type": "string",
                    "label": "Agent Allowlist (Optional)",
                    "placeholder": "frontdesk-pc, fileserver01",
                    "help": "Optional hard scope: comma-separated hostnames or agent_ids that execution tools may touch. Leave blank to allow every agent the key can see.",
                    "required": False,
                },
            },
            "required": [
                "TRMM_API_URL",
                "TRMM_READONLY_API_KEY",
                "TRMM_COMMAND_API_KEY",
            ],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-trmm",
        runtime="mcp-server",
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-trmm:latest",
            "command": ["./venv/bin/python", "-m", "trmm_mcp.server"],
            "cwd": "integrations/trmm-mcp",
            "env": {
                **_trmm_common_sidecar_env,
                "TRMM_MCP_MODE": "command",
            },
            "subprocess_env": {
                "TRMM_MCP_MODE": "command",
                "TRMM_MCP_TRANSPORT": "stdio",
                "TRMM_VERIFY_SSL": "true",
            },
            "endpoint": "/mcp",
            "port": "8770",
            "env_mapping": {
                **_trmm_env_mapping,
                "TRMM_COMMAND_API_KEY": "TRMM_COMMAND_API_KEY",
                "TRMM_MCP_AGENT_ALLOWLIST": "TRMM_MCP_AGENT_ALLOWLIST",
            },
            "generated_secrets": ["TRMM_MCP_AUTH_TOKEN"],
            "headers": dict(_trmm_headers),
            "test_tool": {"name": "trmm_fleet_overview", "arguments": {}},
            # All 28 tools the upstream registers in command mode (20 read +
            # 8 execution). Admin discovery overwrites this with the
            # authoritative tools/list.
            "tool_names": list(_trmm_read_only_tools + _trmm_execution_tools),
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    clarity = MCPTemplate(
        id="clarity",
        name="Microsoft Clarity",
        repo_url="https://github.com/microsoft/clarity-mcp-server",
        description=(
            "Analyze your website's behavior with Microsoft Clarity across 3 tools: "
            "query your analytics dashboard in natural language (traffic, devices, "
            "browsers, geography, engagement), list and filter session recordings "
            "(rage clicks, dead clicks, JavaScript errors, scroll depth, slow pages), "
            "and search the Clarity documentation. Strictly read-only, backed by the "
            "Clarity Data Export API; the API token stays encrypted at rest and is "
            "proxied through the Eepy unified proxy."
        ),
        config_schema={
            "category": "Analytics / Web Insights",
            "type": "object",
            "properties": {
                "CLARITY_API_TOKEN": {
                    "type": "password",
                    "label": "Data Export API Token",
                    "help": "Clarity project: Settings > Data Export > Generate new API token. The token is scoped to that project.",
                    "required": True,
                },
            },
            "required": ["CLARITY_API_TOKEN"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-clarity",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the eBay reference). The
        # upstream server is stdio-only, so the sidecar image wraps it with a
        # pinned supergateway adapter (stdio→streamable-HTTP, stateless) —
        # see integrations/Dockerfile.clarity. The credential rides the
        # sidecar env at spawn (the upstream reads CLARITY_API_TOKEN from
        # process.env, src/utils.ts); no per-request headers needed.
        # Local (subprocess backend): stdio directly; needs Node on the host
        # PATH and a one-time `npm install && npx tsc --noCheck` inside
        # integrations/clarity-mcp (the upstream source does not pass its
        # own typecheck — emit-only build, see the Dockerfile header).
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-clarity:latest",
            "command": ["node", "dist/index.js"],
            "cwd": "integrations/clarity-mcp",
            "env": {},
            "subprocess_env": {},
            "endpoint": "/mcp",
            "port": "3000",
            "env_mapping": {
                "CLARITY_API_TOKEN": "CLARITY_API_TOKEN",
            },
            # Read-only probe for POST /config/{id}/test: a documentation
            # query hits the Data Export API with the user's token, so a bad
            # token fails the call. The upstream returns a proper 401 as an
            # error result (isError true); the marker below is the belt-and-
            # suspenders sentence the test route also inspects.
            "test_tool": {
                "name": "query-documentation-resources",
                "arguments": {"query": "What is Microsoft Clarity?"},
            },
            "test_error_markers": ["did not accept the Data Export API token"],
            # The full tool set at pin e334a9b (30 tools — citation,
            # topic-insight, bot-activity and ai-crawler families plus the
            # login/logout auth tools). Admin discovery overwrites this
            # with the authoritative tools/list.
            "tool_names": [
                "create-topic-insight-report",
                "delete-topic-insight",
                "get-ai-crawler-trends",
                "get-bot-activity-distribution",
                "get-bot-activity-item-trends",
                "get-bot-activity-metric-trends",
                "get-bot-activity-overview",
                "get-citation-item-trends",
                "get-citation-metric-trends",
                "get-citation-overview",
                "get-scrape-to-referral-ratio",
                "get-topic-insight-constraints",
                "get-topic-insight-report",
                "get-topic-insight-status",
                "list-ai-crawlers",
                "list-bot-path-requests",
                "list-citation-queries",
                "list-citation-topics",
                "list-connected-cdn-providers",
                "list-projects",
                "list-session-recordings",
                "list-top-cited-pages",
                "list-topic-insights",
                "login",
                "login-status",
                "logout",
                "query-analytics-dashboard",
                "query-documentation-resources",
                "regenerate-topic-insight-report",
                "select-project",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    bookstack = MCPTemplate(
        id="bookstack",
        name="BookStack",
        repo_url="https://github.com/pnocera/bookstack-mcp-server",
        description=(
            "Manage your BookStack knowledge base across 59 tools: books, pages, "
            "chapters, and shelves (create, read, update, delete, export), search, "
            "user, role, and permission management, attachments, images, the recycle "
            "bin, the audit log, and system info — plus guarded partial page editing "
            "(outline, grep-read, find-and-replace, append) for long documents. Runs "
            "against YOUR BookStack with your own API token; credentials stay "
            "encrypted at rest and are proxied through the Eepy unified proxy."
        ),
        config_schema={
            "category": "Knowledge Management / Docs",
            "type": "object",
            "properties": {
                "BOOKSTACK_URL": {
                    "type": "string",
                    "label": "BookStack Base URL",
                    "placeholder": "https://docs.example.com/api",
                    "help": "Full URL of your BookStack API, INCLUDING the /api suffix (e.g. https://docs.example.com/api).",
                    "required": True,
                },
                "BOOKSTACK_TOKEN_ID": {
                    "type": "string",
                    "label": "Token ID",
                    "placeholder": "e.g. 12",
                    "help": "BookStack: your profile picture > API Tokens. The numeric ID shown next to the token (leave blank when editing to keep the current token).",
                    "required": True,
                },
                "BOOKSTACK_TOKEN_SECRET": {
                    "type": "password",
                    "label": "Token Secret",
                    "placeholder": "the long secret string",
                    "help": "The secret shown once when you create the token (leave blank when editing to keep the current token).",
                    "required": True,
                },
            },
            "required": ["BOOKSTACK_URL", "BOOKSTACK_TOKEN_ID", "BOOKSTACK_TOKEN_SECRET"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-bookstack",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the Proxmox reference): the
        # upstream is Bun-native TypeScript (Node.js is NOT supported — bun
        # runs the TS source directly), so both the image and the local-dev
        # subprocess path run on bun.
        #
        # Transport: stateless streamable-HTTP (JSON responses) on :3000 at
        # POST /message — the MCP endpoint is /message, NOT / (GET / and
        # GET /health are unauthenticated probes). A fresh server + transport
        # is created per POST, so the bridge's one initialize + one call per
        # proxy request is exactly the upstream's contract.
        #
        #  - generated_secrets + headers: the HTTP transport REFUSES to start
        #    without MCP_AUTH_TOKEN (fail-closed, no "no auth" mode) and every
        #    POST /message — including initialize — must carry it as
        #    `Authorization: Bearer <token>`. The bridge mints a fresh random
        #    MCP_AUTH_TOKEN into the sidecar env on every spawn and resolves
        #    the same value into the per-request Authorization header, so a
        #    headerless peer on the sidecar network gets 401 and the gate
        #    token is never stored.
        #  - Credentials ride env vars (BOOKSTACK_BASE_URL +
        #    BOOKSTACK_API_TOKEN, mapped from the user's stored credentials):
        #    the sidecar is keyed per (user, exact credentials) and
        #    idle-reaped, so its env identity IS the user's. The upstream
        #    also accepts per-request x-bookstack-url/x-bookstack-token
        #    overrides, but the env path keeps every request on the identity
        #    the user connected with.
        #  - No Host header override is needed: the TS mcp SDK (1.29) has
        #    DNS-rebinding protection OFF by default and the upstream
        #    configures no allowedHosts, so the bridge's direct container-IP
        #    dial on the eepy-sidecars network passes as-is.
        #
        # Production (docker backend): the image serves :3000 at /message,
        # reachable only on the internal eepy-sidecars docker network (the
        # per-sidecar bearer is the auth layer). Local (subprocess backend):
        # stdio transport via subprocess_env (stdio ignores MCP_AUTH_TOKEN);
        # needs bun on the host PATH and a one-time `bun install` inside
        # integrations/bookstack-mcp.
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-bookstack:latest",
            "command": ["bun", "run", "src/server.ts"],
            "cwd": "integrations/bookstack-mcp",
            # Docker backend env: HTTP transport on :3000 (the upstream
            # defaults are already these values; stated explicitly so the
            # seed is the readable contract).
            "env": {
                "MCP_TRANSPORT": "http",
                "SERVER_PORT": "3000",
            },
            # Subprocess backend env (local dev): stdio handshake, no HTTP
            # transport vars (stdio ignores MCP_AUTH_TOKEN).
            "subprocess_env": {"MCP_TRANSPORT": "stdio"},
            "endpoint": "/message",
            "port": "3000",
            "env_mapping": {
                "BOOKSTACK_URL": "BOOKSTACK_BASE_URL",
                "BOOKSTACK_TOKEN": "BOOKSTACK_API_TOKEN",
            },
            # Fresh per-spawn inbound gate (see comment above).
            "generated_secrets": ["MCP_AUTH_TOKEN"],
            "headers": {
                "Authorization": "Bearer {{MCP_AUTH_TOKEN}}",
            },
            # Read-only probe for POST /config/{id}/test: lists the first book
            # via the user's token, so a bad token, wrong base URL, or
            # unreachable instance fails the test loudly (the server throws
            # -> isError MCP result, which the test route catches).
            "test_tool": {"name": "bookstack_books_list", "arguments": {"count": 1}},
            # The full tool set (59 tools at submodule v2.1.0, verified from
            # the submodule source). Admin discovery overwrites this with the
            # authoritative tools/list.
            "tool_names": [
                "bookstack_books_list", "bookstack_books_create",
                "bookstack_books_read", "bookstack_books_update",
                "bookstack_books_delete", "bookstack_books_export",
                "bookstack_pages_list", "bookstack_pages_create",
                "bookstack_pages_read", "bookstack_pages_update",
                "bookstack_pages_delete", "bookstack_pages_export",
                "bookstack_pages_outline", "bookstack_pages_edit",
                "bookstack_pages_append",
                "bookstack_chapters_list", "bookstack_chapters_create",
                "bookstack_chapters_read", "bookstack_chapters_update",
                "bookstack_chapters_delete", "bookstack_chapters_export",
                "bookstack_shelves_list", "bookstack_shelves_create",
                "bookstack_shelves_read", "bookstack_shelves_update",
                "bookstack_shelves_delete",
                "bookstack_search",
                "bookstack_users_list", "bookstack_users_create",
                "bookstack_users_read", "bookstack_users_update",
                "bookstack_users_delete",
                "bookstack_roles_list", "bookstack_roles_create",
                "bookstack_roles_read", "bookstack_roles_update",
                "bookstack_roles_delete",
                "bookstack_permissions_read", "bookstack_permissions_update",
                "bookstack_system_info", "bookstack_audit_log_list",
                "bookstack_recyclebin_list", "bookstack_recyclebin_restore",
                "bookstack_recyclebin_delete_permanently",
                "bookstack_attachments_list", "bookstack_attachments_create",
                "bookstack_attachments_read", "bookstack_attachments_update",
                "bookstack_attachments_delete",
                "bookstack_images_list", "bookstack_images_create",
                "bookstack_images_read", "bookstack_images_update",
                "bookstack_images_delete",
                "bookstack_server_info", "bookstack_help",
                "bookstack_tool_categories", "bookstack_usage_examples",
                "bookstack_error_guides",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Ghost blog (Template #14): the modular pattern. Single-file
    # Python/FastMCP upstream (44 tools: posts, pages, tags, authors +
    # the admin-only groups newsletters/tiers/offers/members/webhooks,
    # plus 2 MCP prompts).
    ghost = MCPTemplate(
        id="ghost",
        name="Ghost Blog",
        repo_url="https://github.com/Glitch3dPenguin/ghost-blog-mcp",
        description=(
            "Manage a Ghost blog across 44 tools: posts and pages "
            "(list, read, create, update, delete, content with lexical or "
            "html, publish/schedule status), tags, authors, newsletters, "
            "membership tiers, offers, members, and webhooks, plus two MCP "
            "prompts (summarize_post, newsletter_draft). Runs "
            "against YOUR Ghost site with your own Admin API key — the "
            "module signs the Ghost 6 admin JWT itself, so the key is the "
            "only secret a user supplies (credentials stay encrypted at "
            "rest and are proxied through the Eepy unified proxy)."
        ),
        config_schema={
            "category": "Content Management / Blogging",
            "type": "object",
            "properties": {
                "GHOST_URL": {
                    "type": "string",
                    "label": "Ghost Site URL",
                    "placeholder": "https://yoursite.com",
                    "help": "The public URL of your Ghost site (e.g. https://klabsdev.com).",
                    "required": True,
                },
                "GHOST_ADMIN_KEY": {
                    "type": "password",
                    "label": "Admin API Key",
                    "placeholder": "key id:64-char hex secret",
                    "help": "Ghost: Settings > API > Admin API - copy the full key as shown (<key id>:<64-char hex secret>). The module signs the Ghost 6 admin JWT itself.",
                    "required": True,
                },
                "GHOST_CONTENT_KEY": {
                    "type": "password",
                    "label": "Content API Key (optional)",
                    "placeholder": "26-char hex key",
                    "help": "Optional. Ghost: Settings > API > Content API - the plain hex key (no key id, unlike the Admin key). Enables the read-only mode.",
                    "required": False,
                },
                "GHOST_ALLOW_DELETE": {
                    "type": "boolean",
                    "label": "Allow deleting content",
                    "help": "Optional. The module refuses its delete tools by default (destructive operations need an explicit opt-in). Check this to let the connection delete; create, update, and publish work either way.",
                    "required": False,
                },
            },
            "required": ["GHOST_URL", "GHOST_ADMIN_KEY"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-ghost",
        runtime="mcp-server",
        # Modular sidecar spec (BookStack/Proxmox/TRMM bearer-gate class):
        # transport = streamable-HTTP on :8000 at / (the module's
        # streamable_http_path="/" — the MCP endpoint IS the root path).
        # The module REFUSES to start on a non-loopback bind without
        # MCP_AUTH_TOKEN (fail-closed — it fronts a Ghost admin key), so
        # HOST=0.0.0.0 only ever boots with the bridge-minted token:
        # generated_secrets mints a fresh per-spawn MCP_AUTH_TOKEN into the
        # sidecar env and the per-request Authorization header resolves the
        # same value — a headerless peer on the sidecar network gets 401
        # and the gate token is never stored. Credentials ride env at spawn
        # (GHOST_URL + GHOST_ADMIN_KEY + optional GHOST_CONTENT_KEY + the
        # GHOST_ALLOW_DELETE boolean, the wizard's delete-allow checkbox —
        # the module's destructive gate, off unless the user checks it).
        # No
        # Host override needed: the module runs uvicorn itself (no mcp-SDK
        # DNS-rebinding Host validation in the path), so the bridge's
        # direct container-IP dial on eepy-sidecars passes as-is. The
        # upstream requirements pin mcp>=1.0.0,<2.0.0, so the image needs
        # no extra mcp pin. Local dev (subprocess): stdio transport via
        # subprocess_env; one-time `pip install -r
        # integrations/ghost-blog-mcp/requirements.txt` in the backend
        # interpreter.
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-ghost:latest",
            "command": ["python", "ghost_blog_mcp.py"],
            "cwd": "integrations/ghost-blog-mcp",
            "env": {
                "MCP_TRANSPORT": "streamable-http",
                "HOST": "0.0.0.0",
                "PORT": "8000",
            },
            "subprocess_env": {"MCP_TRANSPORT": "stdio"},
            "endpoint": "/",
            "port": "8000",
            "env_mapping": {
                "GHOST_URL": "GHOST_URL",
                "GHOST_ADMIN_KEY": "GHOST_ADMIN_KEY",
                "GHOST_CONTENT_KEY": "GHOST_CONTENT_KEY",
                "GHOST_ALLOW_DELETE": "GHOST_ALLOW_DELETE",
            },
            "generated_secrets": ["MCP_AUTH_TOKEN"],
            "headers": {
                "Authorization": "Bearer {{MCP_AUTH_TOKEN}}",
            },
            # Read-only probe for POST /config/{id}/test: reports admin
            # mode + the Ghost version, so a bad key or URL fails loudly.
            "test_tool": {"name": "check_connection", "arguments": {}},
            # The full tool set (44 tools at submodule e76dbd3, verified
            # from the submodule source). Admin discovery overwrites this
            # with the authoritative tools/list.
            "tool_names": [
                "check_connection",
                "list_posts", "get_post", "get_post_content",
                "list_pages", "get_page", "get_page_content",
                "list_tags", "list_authors",
                "list_newsletters", "get_newsletter",
                "list_tiers", "get_tier",
                "list_offers", "get_offer",
                "list_members", "get_member",
                "list_webhooks", "get_webhook",
                "create_post", "update_post", "set_post_status", "delete_post",
                "create_page", "update_page", "delete_page",
                "create_tag", "update_tag", "delete_tag",
                "create_newsletter", "update_newsletter", "delete_newsletter",
                "create_tier", "update_tier", "delete_tier",
                "create_offer", "update_offer", "delete_offer",
                "create_member", "update_member", "delete_member",
                "create_webhook", "update_webhook", "delete_webhook",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Backblaze B2 (official upstream code, pinned via the
    # integrations/b2-mcp submodule - no fork): the image is built FROM
    # THAT SUBMODULE by integrations/Dockerfile.b2 (repo-root build
    # context, CI checks submodules out recursively), so a submodule bump
    # is the only version lever. The image defaults to the HTTP transport:
    # a single /mcp endpoint on :3000, config from env only.
    # B2_HTTP_CREDENTIAL_MODE=server = the user's application key rides the
    # sidecar env at spawn (env_mapping), never the wire. The policy env
    # pins the official hardened defaults: destructive ops blocked, secret
    # sinks off (no durable-secret output), no local file access. No
    # auth-token gate needed (unlike ghost-blog-mcp): the sidecar is not
    # internet-facing (internal eepy-sidecars network). The Host/Origin
    # allowlist is NOT set here - b2-mcp's gate defaults to loopback-only
    # while the bridge dials the sidecar by container IP, so the image's
    # entrypoint shim (integrations/eepy-entrypoint.sh) self-allows the
    # container's own IP at start.
    b2 = MCPTemplate(
        id="b2",
        name="Backblaze B2",
        repo_url="https://github.com/backblaze-labs/b2-mcp",
        description=(
            "Manage Backblaze B2 storage across 40 tools: buckets, files "
            "(list, upload, download, presigned URLs, multipart), "
            "application keys, Object Lock holds/retention, S3-compatible "
            "access, and storage analytics (growth, egress, largest files, "
            "abandoned uploads). Runs against YOUR B2 account with your own "
            "application key, on the official Backblaze b2-mcp image "
            "(pinned) - destructive operations are blocked at the sidecar "
            "by default, and credentials stay encrypted at rest, proxied "
            "through the Eepy unified proxy."
        ),
        config_schema={
            "category": "Storage / Backup",
            "type": "object",
            "properties": {
                "B2_APPLICATION_KEY_ID": {
                    "type": "string",
                    "label": "Application Key ID",
                    "placeholder": "key id",
                    "help": "Backblaze B2: Settings > Keys > Application Keys > Create a New Application Key. A non-master key covers normal storage work.",
                    "required": True,
                },
                "B2_APPLICATION_KEY": {
                    "type": "password",
                    "label": "Application Key (Secret)",
                    "help": "The secret half of the same application key.",
                    "required": True,
                },
                "B2_REGION": {
                    "type": "string",
                    "label": "Region (optional)",
                    "placeholder": "us-east-005",
                    "help": "Optional. Fallback S3-compatible endpoint region (default us-west-004). Authorized B2 responses override this where available.",
                    "required": False,
                },
                "B2_MASTER_KEY_ID": {
                    "type": "string",
                    "label": "Master Key ID (optional)",
                    "help": "Optional. Master credential for the Partner/Groups tools (Partner API entitlement). The 3 Partner tools are hidden without it.",
                    "required": False,
                },
                "B2_MASTER_KEY": {
                    "type": "password",
                    "label": "Master Key (optional)",
                    "help": "Optional. Secret half of the master credential.",
                    "required": False,
                },
            },
            "required": ["B2_APPLICATION_KEY_ID", "B2_APPLICATION_KEY"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-b2",
        runtime="mcp-server",
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-b2:latest",
            # Local dev (subprocess backend): run the PINNED SUBMODULE
            # build over stdio - a submodule bump changes local dev the
            # same way it changes the image (the old npx -y
            # @backblaze-labs/b2-mcp@0.2.2 pin kept running the npm
            # registry version after a bump, silently decoupling local dev
            # from the pin). One-time local build:
            #   pnpm -C integrations/b2-mcp install --frozen-lockfile
            #   pnpm -C integrations/b2-mcp build
            "cwd": "integrations/b2-mcp",
            "command": ["node", "./dist/index.js"],
            "env": {
                "PORT": "3000",
                "B2_HTTP_CREDENTIAL_MODE": "server",
                "B2_DESTRUCTIVE_POLICY": "block",
                "B2_SECRET_SINK": "off",
                "B2_ALLOW_INLINE_SECRETS": "false",
                "B2_ALLOW_LOCAL_FILES": "false",
            },
            "subprocess_env": {"B2_MCP_TRANSPORT": "stdio"},
            "endpoint": "/mcp",
            "port": "3000",
            "env_mapping": {
                "B2_APPLICATION_KEY_ID": "B2_APPLICATION_KEY_ID",
                "B2_APPLICATION_KEY": "B2_APPLICATION_KEY",
                "B2_REGION": "B2_REGION",
                "B2_MASTER_KEY_ID": "B2_MASTER_KEY_ID",
                "B2_MASTER_KEY": "B2_MASTER_KEY",
            },
            # Read-only probe for POST /config/{id}/test: verifies the
            # application key and returns account info, so a bad key fails
            # loudly.
            "test_tool": {"name": "b2_authorize_account", "arguments": {}},
            # Best-effort tool list (40 tools at v0.2.2, from the official
            # README). Admin discovery overwrites this with the
            # authoritative tools/list; capability-aware registration
            # trims it per key (37 without a master key).
            "tool_names": [
                "b2_authorize_account",
                "b2_list_buckets", "b2_create_bucket", "b2_delete_bucket",
                "b2_update_bucket",
                "b2_get_bucket_notification_rules",
                "b2_set_bucket_notification_rules",
                "b2_list_keys", "b2_delete_key", "b2_create_key",
                "b2_update_file_legal_hold", "b2_update_file_retention",
                "b2_list_groups", "b2_eject_group_member",
                "b2_list_group_members", "b2_create_group_member",
                "b2_reserve_trial_create_account",
                "s3_put_object", "s3_get_object", "s3_delete_object",
                "s3_delete_objects", "s3_head_object", "s3_copy_object",
                "s3_list_objects_v2", "s3_list_object_versions",
                "s3_create_multipart_upload",
                "s3_get_presigned_upload_part_url",
                "s3_complete_multipart_upload", "s3_abort_multipart_upload",
                "s3_list_parts", "s3_list_multipart_uploads",
                "s3_upload_part_copy", "s3_get_presigned_url",
                "s3_head_bucket", "s3_get_bucket_location",
                "s3_put_bucket_lifecycle",
                "b2_report_usage_growth", "b2_rank_egress_leaders",
                "b2_list_largest_files", "b2_unfinished_uploads",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Cloudflare (hosted remote upstreams — no sidecar, no image, no command):
    # the bridge registers the fixed upstream URL (runtime_config 'url') and
    # dials it with the user's per-request headers. The user's own Cloudflare
    # API token is mapped into env (env_mapping) and resolved into the
    # Authorization header per request ({{CF_API_TOKEN}}) — the token never
    # touches runtime_config, the DB, or the logs. No test_tool: the tool
    # schemas are unknown without a live token, so the connection test falls
    # back to a handshake + tools/list (a bad token 401s at initialize).
    _cloudflare_schema = {
        "category": "Cloud / DNS & Networking",
        "type": "object",
        "properties": {
            "CLOUDFLARE_API_TOKEN": {
                "type": "password",
                "label": "Cloudflare API Token",
                "placeholder": "API token",
                "help": "Create one at dash.cloudflare.com (Profile > API Tokens). Account-level tokens need at least 'Account Resources: Read'. IP-filtered tokens are not supported by the hosted server.",
                "required": True,
            },
        },
        "required": ["CLOUDFLARE_API_TOKEN"],
    }

    cloudflare = MCPTemplate(
        id="cloudflare",
        name="Cloudflare (Code Mode)",
        repo_url="https://github.com/cloudflare/mcp",
        description=(
            "Query the entire Cloudflare API (2,500+ endpoints across DNS, "
            "Workers, R2, Zero Trust, and every other product) through the "
            "hosted Cloudflare MCP server in Code Mode: two tools, search() "
            "and execute(), in about 1,000 tokens, with generated code run in "
            "an isolated Dynamic Worker sandbox. No sidecar to run — the "
            "upstream is hosted at mcp.cloudflare.com; bring your own "
            "Cloudflare API token (credentials stay encrypted at rest and "
            "are sent to the upstream as a per-request bearer header)."
        ),
        config_schema=dict(_cloudflare_schema),
        runtime="mcp-server",
        runtime_config={
            "url": "https://mcp.cloudflare.com",
            "endpoint": "/mcp",
            "env_mapping": {"CLOUDFLARE_API_TOKEN": "CF_API_TOKEN"},
            "headers": {"Authorization": "Bearer {{CF_API_TOKEN}}"},
            # Two tools in Code Mode (search/execute); admin discovery
            # overwrites this with the authoritative tools/list.
            "tool_names": ["search", "execute"],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    cloudflare_full = MCPTemplate(
        id="cloudflare-full",
        name="Cloudflare (Full Endpoint Tools)",
        repo_url="https://github.com/cloudflare/mcp",
        description=(
            "WARNING: the non-Code-Mode tool list exposes ~2,594 per-endpoint "
            "tools (~244k tokens) — most agents cannot fit that in context; "
            "use Cloudflare (Code Mode) for everyday work. Same hosted "
            "upstream as the Code Mode template, with the full per-endpoint "
            "tool list (?codemode=false). No sidecar to run; bring your own "
            "Cloudflare API token."
        ),
        config_schema=dict(_cloudflare_schema),
        runtime="mcp-server",
        runtime_config={
            "url": "https://mcp.cloudflare.com",
            "endpoint": "/mcp?codemode=false",
            "env_mapping": {"CLOUDFLARE_API_TOKEN": "CF_API_TOKEN"},
            "headers": {"Authorization": "Bearer {{CF_API_TOKEN}}"},
            # No tool_names: 2,594 tools is too many to seed — run admin
            # discovery with a real token to populate discovered_tools.
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Hosted OAuth templates (Uber / Uber Eats): per-user browser login, no
    # sidecar. They stay hidden until a provider-issued client_id is deployed
    # (UBER_MCP_CLIENT_ID env, or a runtime_config PATCH by an admin) — the
    # approval flag below is env-driven, so a stale client_id rolls back on
    # the next boot.
    uber_client_id = os.getenv("UBER_MCP_CLIENT_ID", "").strip()

    def _uber_oauth(label: str, scopes: str) -> dict:
        return {
            "authorize_endpoint": "https://auth.uber.com/oauth/v2/universal/authorize",
            "token_endpoint": "https://auth.uber.com/oauth/v2/token",
            "client_id": uber_client_id,
            "scopes": scopes,
            "auth_label": label,
        }

    uber = MCPTemplate(
        id="uber",
        name="Uber Rides",
        description=(
            "Request and manage rides through Uber's hosted MCP server "
            "(mcp.uber.com). No sidecar to run and no API key to enter: "
            "users log in to their own Uber account in the browser (OAuth "
            "authorization code + PKCE); the resulting tokens are stored "
            "encrypted and refreshed automatically."
        ),
        config_schema={"category": "Mobility / Ride-hailing"},
        runtime="mcp-server",
        runtime_config={
            "url": "https://mcp.uber.com",
            "endpoint": "/claude/rides-3p/mcp",
            "env_mapping": {"access_token": "UBER_ACCESS_TOKEN"},
            "headers": {"Authorization": "Bearer {{UBER_ACCESS_TOKEN}}"},
            "oauth": _uber_oauth("Uber", "openid offline_access profile email 3p.rides.mcp"),
        },
        approved_by_admin=bool(uber_client_id),
        enabled_global=True,
    )

    ubereats = MCPTemplate(
        id="ubereats",
        name="Uber Eats",
        description=(
            "Order food through Uber Eats' hosted MCP server (mcp.ubereats.com). "
            "No sidecar to run and no API key to enter: users log in to their "
            "own Uber Eats account in the browser (OAuth authorization code + "
            "PKCE); the resulting tokens are stored encrypted and refreshed "
            "automatically."
        ),
        config_schema={"category": "Food / Delivery"},
        runtime="mcp-server",
        runtime_config={
            "url": "https://mcp.ubereats.com",
            "endpoint": "/eats-claude/mcp",
            "env_mapping": {"access_token": "UBER_ACCESS_TOKEN"},
            "headers": {"Authorization": "Bearer {{UBER_ACCESS_TOKEN}}"},
            "oauth": _uber_oauth("Uber Eats", "openid offline_access profile email eats.3p.mcp"),
        },
        approved_by_admin=bool(uber_client_id),
        enabled_global=True,
    )

    # Spotify — the marcelmarais/spotify-mcp-server sidecar: 30 tools over
    # the user's OWN Spotify account (playback control, queue, search,
    # playlists, library, recently played, top artists/tracks). Spotify has
    # no per-tenant keys: each end user registers their own (free) app in
    # the Spotify Developer Dashboard with Eepy's login callback as its
    # redirect URI, and signs in to their own account through the hosted
    # OAuth layer's authorization code + PKCE flow (the M365
    # client_id_field shape — the user's SPOTIFY_CLIENT_ID from their stored
    # config, NO admin-side client_secret: Spotify's token endpoint accepts
    # the PKCE code exchange AND the refresh grant without a secret).
    # The sidecar image's entrypoint materializes the upstream's
    # spotify-config.json from the sidecar env (see
    # integrations/Dockerfile.spotify); tokens are stored encrypted and
    # refreshed automatically. Spotify refresh tokens die after 6 months of
    # non-use, so a user reauthorizes at most every half year (the 409
    # reconnect path covers it).
    spotify = MCPTemplate(
        id="spotify",
        name="Spotify",
        repo_url="https://github.com/marcelmarais/spotify-mcp-server",
        description=(
            "Control your own Spotify account across 30 tools: play/pause/"
            "skip/seek and volume, the queue, search, playlists (create, "
            "update, add/remove/reorder tracks), your library and saved "
            "tracks and albums, recently played, and top artists/tracks. "
            "You register a free app in the Spotify Developer Dashboard and "
            "sign in to YOUR Spotify account (OAuth authorization code + "
            "PKCE); the client ID, secret, and resulting tokens stay "
            "encrypted at rest and are proxied through the Eepy unified "
            "proxy."
        ),
        config_schema={
            "category": "Music / Streaming",
            "type": "object",
            "properties": {
                "SPOTIFY_CLIENT_ID": {
                    "type": "string",
                    "label": "Client ID",
                    "placeholder": "32-character hex",
                    "help": (
                        "Spotify Developer Dashboard (developer.spotify.com/dashboard) > your app "
                        "> Settings: the Client ID. Register Eepy's login callback as the app's "
                        "Redirect URI: https://api.eepy.host/api/mcp/oauth/callback. Leave blank "
                        "when editing to keep the stored value."
                    ),
                    "required": True,
                },
                "SPOTIFY_CLIENT_SECRET": {
                    "type": "password",
                    "label": "Client Secret",
                    "placeholder": "32-character hex",
                    "help": "The Client Secret from the same Settings panel (leave blank when editing to keep the stored value). Used by the sidecar to refresh tokens locally; the browser login itself is secretless PKCE.",
                    "required": True,
                },
                "SPOTIFY_REDIRECT_URI": {
                    "type": "string",
                    "label": "Redirect URI",
                    "placeholder": "https://api.eepy.host/api/mcp/oauth/callback",
                    "help": "The Redirect URI you registered in the Spotify app Settings — Eepy's login callback (https://api.eepy.host/api/mcp/oauth/callback). It must match exactly.",
                    "required": True,
                },
            },
            "required": ["SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REDIRECT_URI"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-spotify",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the eBay/BookStack
        # references). The upstream reads a spotify-config.json FILE at the
        # repo root (next to build/), not env vars — the sidecar image's
        # entrypoint materializes that file from the sidecar env on every
        # start (integrations/Dockerfile.spotify), so this env_mapping is
        # the readable contract.
        #
        # Transport: opt-in streamable-HTTP on :3000 at /mcp
        # (MCP_TRANSPORT=http; the default transport is stdio, so the
        # subprocess backend needs none of the HTTP vars). MCP_HTTP_HOST
        # must be explicit: upstream binds 127.0.0.1 when it is unset, which
        # the bridge's container-IP dial could not reach. The upstream has
        # no server-level auth; the sidecar is only reachable on the
        # internal eepy-sidecars docker network and the Eepy unified proxy
        # is the auth layer (eBay posture). No Host override needed: the TS
        # mcp SDK has DNS-rebinding protection OFF by default and upstream
        # configures no allowedHosts — the guard is loopback-only.
        #
        # Per-user OAuth (the M365 shape): the "oauth" section below drives
        # the browser login — authorization code + PKCE with the USER's own
        # app client ID (client_id_field, resolved from their stored
        # SPOTIFY_CLIENT_ID). The exchanged tokens (access_token/
        # refresh_token/expires_at) ride the env_mapping into the sidecar
        # config file; the upstream auto-refreshes every 45 minutes and
        # persists rotated tokens with mode 0600.
        #
        # Local (subprocess backend): stdio transport; needs Node 26 on the
        # host PATH (upstream engines: >=26.8.1) and a one-time
        # `npm ci && npm run build` inside integrations/spotify-mcp.
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-spotify:latest",
            "command": ["node", "build/index.js"],
            "cwd": "integrations/spotify-mcp",
            # Docker backend env: HTTP transport on :3000 at /mcp.
            "env": {
                "MCP_TRANSPORT": "http",
                "MCP_HTTP_HOST": "0.0.0.0",
                "MCP_HTTP_PORT": "3000",
            },
            # stdio is the upstream's default transport; the subprocess
            # backend needs none of the HTTP transport vars.
            "subprocess_env": {},
            "endpoint": "/mcp",
            "port": "3000",
            "env_mapping": {
                "SPOTIFY_CLIENT_ID": "SPOTIFY_CLIENT_ID",
                "SPOTIFY_CLIENT_SECRET": "SPOTIFY_CLIENT_SECRET",
                "SPOTIFY_REDIRECT_URI": "SPOTIFY_REDIRECT_URI",
                "access_token": "SPOTIFY_ACCESS_TOKEN",
                "refresh_token": "SPOTIFY_REFRESH_TOKEN",
                "expires_at": "SPOTIFY_EXPIRES_AT",
            },
            "oauth": {
                "authorize_endpoint": "https://accounts.spotify.com/authorize",
                "token_endpoint": "https://accounts.spotify.com/api/token",
                # Public (PKCE) client — no client_secret. The client_id is
                # per-user: it comes from the user's SPOTIFY_CLIENT_ID
                # config field (client_id_field), not from runtime_config.
                # Scopes = the exact list the upstream's auth flow requests.
                "client_id": "",
                "client_id_field": "SPOTIFY_CLIENT_ID",
                "scopes": (
                    "user-read-private user-read-email user-read-playback-state "
                    "user-modify-playback-state user-read-currently-playing "
                    "user-read-playback-position playlist-read-private "
                    "playlist-read-collaborative playlist-modify-private "
                    "playlist-modify-public user-library-read user-library-modify "
                    "user-read-recently-played user-top-read"
                ),
                "auth_label": "Spotify",
            },
            # Read-only probe for POST /config/{id}/test: the current
            # playback state. A "Nothing is currently playing" answer is a
            # PASS (it proves a valid user token); a bad token or a missing
            # login fails it.
            "test_tool": {"name": "getNowPlaying", "arguments": {}},
            # All 30 upstream tools, so the OpenAPI spec has entries before
            # admin discovery stores the authoritative tools/list
            # (discovery takes precedence).
            "tool_names": [
                "getNowPlaying", "getAvailableDevices", "getQueue",
                "playMusic", "pausePlayback", "resumePlayback",
                "skipToNext", "skipToPrevious", "setVolume", "adjustVolume",
                "addToQueue", "searchSpotify", "getMyPlaylists", "getPlaylist",
                "getPlaylistTracks", "createPlaylist", "updatePlaylist",
                "addTracksToPlaylist", "removeTracksFromPlaylist",
                "reorderPlaylistItems", "unfollowPlaylist", "getAlbums",
                "getAlbumTracks", "getUsersSavedTracks",
                "saveOrRemoveAlbumForUser", "checkUsersSavedAlbums",
                "removeUsersSavedTracks", "getRecentlyPlayed", "getTopArtists",
                "getTopTracks",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Mercury Bank — Mercury's own hosted remote MCP (mcp.mercury.com,
    # streamable HTTP at /mcp): per-user sign-in to the user's OWN Mercury
    # business-banking account, no sidecar. The gateway performs a ONE-TIME
    # RFC 7591 Dynamic Client Registration at boot (POST mcp.mercury.com/
    # register, public client: token_endpoint_auth_method "none" — no
    # client_secret, PKCE proves identity at the token endpoint) and stores
    # the client_id Fernet-encrypted in mcp_client_registrations; the hosted
    # OAuth layer resolves it per request (oauth "dcr": true). The endpoints
    # are Mercury's stable documented URLs (their 401 carries no
    # resource_metadata — no discovery). v1 = read access (scope "read
    # offline_access"); payments and transfers ALWAYS require approval in
    # Mercury. No upstream repo: repo_url points at Mercury's docs page.
    mercury = MCPTemplate(
        id="mercury",
        name="Mercury (First Party)",
        repo_url="https://docs.mercury.com/docs/connecting-mercury-mcp",
        description=(
            "First-party MCP server hosted by Mercury Bank (mcp.mercury.com) "
            "- not built or operated by Eepy; the gateway only brokers the "
            "sign-in. Read-only access to your own Mercury business-banking "
            "account: balances, transactions, statements, cards, invoices, "
            "recipients, and treasury. No sidecar to run and no API key to "
            "enter: users sign in to their own Mercury account in the "
            "browser (OAuth authorization code + PKCE) using a client the "
            "Eepy gateway registered with Mercury once at boot; tokens are "
            "stored encrypted and refreshed automatically. No write "
            "operations are available through this server - payments and "
            "transfers must be initiated in Mercury."
        ),
        config_schema={"category": "Finance / Banking"},
        runtime="mcp-server",
        runtime_config={
            "url": "https://mcp.mercury.com",
            "endpoint": "/mcp",
            "env_mapping": {"access_token": "MERCURY_ACCESS_TOKEN"},
            "headers": {"Authorization": "Bearer {{MERCURY_ACCESS_TOKEN}}"},
            "oauth": {
                "authorize_endpoint": "https://mcp.mercury.com/authorize",
                "token_endpoint": "https://mcp.mercury.com/token",
                # Public (PKCE) client registered ONCE by the gateway at boot
                # (RFC 7591 DCR — client_id stored in mcp_client_registrations
                # and resolved per request; dcr: true). No client_secret.
                "client_id": "",
                "dcr": True,
                "scopes": "read offline_access",
                "auth_label": "Mercury Bank",
                "resource": "https://mcp.mercury.com/mcp",
            },
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Home Assistant - HA's own native MCP server: the `mcp_server`
    # integration (HA 2025.2+) makes the user's HA instance the MCP
    # server, so there is no upstream repo to pin (repo_url points at the
    # integration docs). The first PER-USER hosted template: the url is a
    # {{HA_URL}} placeholder resolved at registration from the user's
    # stored credentials (the bridge's per-user url support), and auth is
    # the user's long-lived access token (HA Profile > Security) as a
    # Bearer header. No OAuth: HA's cloud flow is CIDM (no RFC 7591 DCR)
    # and self-hosted HA has no issuer at all. The resolved URL must be
    # https + internet-reachable (the standard SSRF guard runs on it once
    # per registration). No test_tool: the connection test falls back to
    # handshake + tools/list (a bad token 401s at MCP initialize).
    homeassistant = MCPTemplate(
        id="home-assistant",
        name="Home Assistant",
        repo_url="https://www.home-assistant.io/integrations/mcp_server/",
        description=(
            "Control your own Home Assistant instance through its native "
            "MCP server (built into HA since 2025.2, at /api/mcp) - no "
            "sidecar to run. Enter the URL of your internet-reachable "
            "Home Assistant and a long-lived access token (created in HA "
            "under Profile > Security); the token is stored encrypted and "
            "sent as a Bearer header. Exposes your instance's MCP tool "
            "sets: device control for the entities you expose to voice "
            "assistants, and (with an admin token) the full Home Assistant "
            "set - entities, history, and actions. Eepy Host does not "
            "recommend exposing Home Assistant to the internet for MCP "
            "management; this integration has been added for local "
            "self-hosted deployments."
        ),
        config_schema={
            "category": "Home / Automation",
            "properties": {
                "HA_URL": {
                    "type": "string",
                    "label": "Home Assistant URL",
                    "placeholder": "https://ha.example.com",
                    "help": (
                        "The https base URL of your Home Assistant instance, "
                        "reachable from the internet (your Nabu Casa domain "
                        "or reverse proxy). Eepy dials it directly, so it "
                        "must use https and resolve to a public address."
                    ),
                },
                "HA_TOKEN": {
                    "type": "password",
                    "label": "Long-lived access token",
                    "placeholder": "eyJ...",
                    "help": (
                        "Home Assistant > Profile > Security > Long-lived "
                        "access tokens: create a token and paste it here. "
                        "Admin accounts expose the full Home Assistant tool "
                        "set. Stored encrypted; leave blank when editing to "
                        "keep it."
                    ),
                },
            },
            "required": ["HA_URL", "HA_TOKEN"],
        },
        runtime="mcp-server",
        runtime_config={
            "url": "{{HA_URL}}",
            "endpoint": "/api/mcp",
            "env_mapping": {"HA_URL": "HA_URL", "HA_TOKEN": "HA_TOKEN"},
            "headers": {"Authorization": "Bearer {{HA_TOKEN}}"},
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # ElevenLabs (first party) - ElevenLabs' own hosted MCP server
    # (api.elevenlabs.io, streamable HTTP at /v1/mcp): per-user sign-in to
    # the user's OWN ElevenLabs account, no sidecar. The protected resource
    # advertises its authorization server via RFC 9728 (the 401 carries
    # resource_metadata; api.us.elevenlabs.io), which declares
    # client_id_metadata_document support and exposes NO RFC 7591
    # registration endpoint, and accepts public PKCE clients
    # (token_endpoint_auth_methods includes "none"). So instead of DCR the
    # gateway SERVES a public client ID metadata document
    # (/api/mcp/oauth/cimd/elevenlabs) and that document's URL is the
    # static client_id (client ID by reference). No client_secret, no
    # per-user registration; tokens are stored encrypted and refreshed.
    # v1 = the US region endpoints (token endpoint on api.us.elevenlabs.io;
    # other regions would each need their own authorization server). No
    # upstream repo: repo_url points at ElevenLabs' docs page.
    from api.mcp_oauth import cimd_document_url

    elevenlabs = MCPTemplate(
        id="elevenlabs",
        name="ElevenLabs Agents MCP Support",
        repo_url="https://elevenlabs.io/docs/eleven-api/resources/mcp-server",
        description=(
            "Hosted MCP server for ElevenLabs' agent platform (ConvAI / "
            "ElevenAgents) at api.elevenlabs.io: build and manage AI voice "
            "agents on ElevenLabs' platform from any MCP client - agent "
            "configuration, knowledge bases, tools, procedures, "
            "conversations, deployments, branches and merges. The agents "
            "are hosted and run by ElevenLabs; this connection manages "
            "them remotely, it does not run them locally. The live "
            "surface is the agents platform (72 tools): the classic "
            "ElevenLabs voice API (text-to-speech, voice cloning, usage) "
            "is a different ElevenLabs product and is not part of this "
            "server, although the sign-in also requests those creative "
            "scopes for when the hosted server exposes them. Hosted by "
            "ElevenLabs, not built or operated by Eepy - the gateway "
            "only brokers the sign-in. No sidecar to run and no API key "
            "to enter: users sign in to their own ElevenLabs account in "
            "the browser (OAuth authorization code + PKCE) using a client "
            "the Eepy gateway describes to ElevenLabs; tokens are stored "
            "encrypted and refreshed automatically. v1 uses the US region "
            "endpoints."
        ),
        config_schema={"category": "Voice / Audio AI"},
        runtime="mcp-server",
        runtime_config={
            "url": "https://api.elevenlabs.io",
            "endpoint": "/v1/mcp",
            "env_mapping": {"access_token": "ELEVENLABS_ACCESS_TOKEN"},
            "headers": {"Authorization": "Bearer {{ELEVENLABS_ACCESS_TOKEN}}"},
            "oauth": {
                "authorize_endpoint": "https://elevenlabs.io/app/oauth/authorize",
                "token_endpoint": "https://api.us.elevenlabs.io/v1/oauth/token",
                # Public (PKCE) client by reference: the gateway serves a
                # client ID metadata document at this URL (RFC 9728 CIMD -
                # ElevenLabs advertises support and has no RFC 7591
                # registration endpoint), so the document's URL is the
                # static client_id. No client_secret, no DCR.
                "client_id": cimd_document_url("elevenlabs"),
                "dcr": False,
                "scopes": (
                    "convai_read convai_write text_to_speech "
                    "voice_generation image_video_generation flows "
                    "speech_history_read user_read"
                ),
                "auth_label": "ElevenLabs",
                "resource": "https://api.elevenlabs.io/v1/mcp",
            },
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # X (Twitter) — X's own hosted MCP server (api.x.com/mcp, streamable
    # HTTP, protocol 2025-06-18, serverInfo "xmcp"): no sidecar, no
    # upstream repo. Per-user OAuth 2.1, public PKCE (their authorization
    # server metadata, live-verified 12-01: S256 only, token_endpoint_auth
    # includes "none"). The client_id is PER USER (client_id_field): X
    # keeps ONE live OAuth grant per (app, user), so a shared admin app
    # cannot serve many users — a second connect on the same app revokes
    # the first. Each user registers their own free app in the X Developer
    # Portal with Eepy's login callback and pastes its client ID (the
    # Spotify client_id_field shape, no client_secret). The scope set
    # includes offline.access for the gateway refresh; the developer.*
    # scopes are deliberately excluded (developer-portal management is not
    # what this card is for). The ?read_only=true upstream variant and the
    # zero-auth X Docs MCP (docs.x.com/mcp) are the follow-up card ideas.
    x = MCPTemplate(
        id="x",
        name="X (Twitter)",
        repo_url="https://docs.x.com/tools/mcp",
        description=(
            "Post and manage on X (Twitter) through X's own hosted MCP "
            "server at api.x.com: read and send posts, manage media, "
            "follows, lists, blocks, bookmarks, and direct messages (the "
            "live tools/list is authoritative). No sidecar to run and "
            "nothing to install — the connection is a browser sign-in to "
            "YOUR X account (OAuth 2.1 authorization code + PKCE) against "
            "your own free X app. Because X keeps one live OAuth grant "
            "per app per account, each account uses its own app: create "
            "one in the X Developer Portal with the Eepy login callback "
            "as its redirect URI and paste the client ID. Tokens are "
            "stored encrypted at rest and refreshed automatically."
        ),
        config_schema={
            "category": "Social",
            "type": "object",
            "properties": {
                "X_CLIENT_ID": {
                    "type": "string",
                    "label": "X App Client ID",
                    "placeholder": "your app's client ID",
                    "help": (
                        "X Developer Portal (developer.x.com) > Projects & Apps > your app "
                        "> Settings > Your app: the Client ID. Add "
                        "https://api.eepy.host/api/mcp/oauth/callback to the app's Redirect "
                        "URIs. Each X account needs its own app (X logs an account out of "
                        "all other apps on a new grant), so this is your own app, not a "
                        "shared one. Leave blank when editing to keep the stored value."
                    ),
                    "required": True,
                },
            },
            "required": ["X_CLIENT_ID"],
        },
        runtime="mcp-server",
        runtime_config={
            "url": "https://api.x.com",
            "endpoint": "/mcp",
            "env_mapping": {"access_token": "X_ACCESS_TOKEN"},
            "headers": {"Authorization": "Bearer {{X_ACCESS_TOKEN}}"},
            "oauth": {
                "authorize_endpoint": "https://x.com/i/oauth2/authorize",
                "token_endpoint": "https://api.x.com/2/oauth2/token",
                # Per-user public (PKCE) client: the client_id comes from
                # the user's stored X_CLIENT_ID config field, not from
                # runtime_config (a shared admin app is structurally
                # impossible here — see the block comment).
                "client_id_field": "X_CLIENT_ID",
                "dcr": False,
                "scopes": (
                    "users.read users.email tweet.read tweet.write "
                    "media.write follows.read mute.read like.read "
                    "list.read list.write block.read block.write "
                    "bookmark.read bookmark.write dm.read dm.write "
                    "calls.read calls.write broadcast.read space.read "
                    "offline.access"
                ),
                "auth_label": "X",
                "resource": "https://api.x.com/mcp",
            },
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Zoho - Zoho's hosted MCP servers (mcp.zoho.com): the user creates
    # their OWN free server in the Zoho MCP console (unlimited servers,
    # all data centres, no extra API limits), selects the tools (Zoho
    # Mail ~60 tools user+admin, other Zoho services, third-party
    # servers can join), and the console issues a unique per-user MCP
    # URL. The URL is the FULL endpoint, so the seed endpoint is "" (no
    # path suffix - the bridge's per-user {{ZOHO_MCP_URL}} resolution).
    # Live probes 12-01 (sanctioned internal test deployment): an
    # unauth POST to the URL 401s with RFC 9728 resource_metadata whose
    # authorization_servers is the USER'S OWN HOST (a per-user
    # authorization server, not a static Zoho domain), so the
    # authorize/token/registration endpoints are DISCOVERED per user
    # from that host's RFC 8414 metadata (oauth.discovery_field = the
    # URL field) and the OAuth client comes from a per-user RFC 7591
    # registration (oauth.dcr = "per_user"; its state -
    # zoho_dcr_client_id / zoho_dcr_issuer - lives in the user's
    # credentials blob: issuer match = reuse, mismatch = re-register,
    # which self-heals a rotated URL). Public client, S256 PKCE, no
    # client secret. The Bearer access token rides the per-request
    # headers (the X shape); Zoho's consent screen presents its own
    # permission checkboxes, so no scopes are requested. No sidecar, no
    # upstream repo.
    zoho = MCPTemplate(
        id="zoho",
        name="Zoho MCP",
        repo_url="https://www.zoho.com/mail/help/mcp/getting-started.html",
        description=(
            "Connect to your own Zoho MCP server at mcp.zoho.com: Zoho "
            "Mail (send, search, list, move, delete, labels, folders, "
            "forwarding, vacation, tasks — plus admin tools for users, "
            "groups, and domains), other Zoho services, and third-party "
            "servers, whatever tools you added to the server. Free, "
            "unlimited servers, every Zoho data centre. Create a server "
            "in the Zoho MCP console, pick the tools, and paste the MCP "
            "URL from the Connect panel — it identifies your server, so "
            "treat it like a password. First connect signs you in to "
            "Zoho (their authorization screen, once); after that Eepy "
            "keeps the sign-in fresh automatically. Only this account "
            "can see it here (per-user silo). No sidecar to run: Eepy "
            "dials your URL directly."
        ),
        config_schema={
            "category": "Email / Productivity",
            "type": "object",
            "properties": {
                "ZOHO_MCP_URL": {
                    "type": "password",
                    "label": "Zoho MCP URL",
                    "placeholder": "https://mcp.zoho.com/...",
                    "help": (
                        "Zoho MCP console (mcp.zoho.com) > create your server (pick the tools) "
                        "> Connect panel: the MCP URL shown there. It identifies your server — "
                        "treat it like a password and regenerate it there to rotate. After "
                        "saving, sign in with the Zoho connect button (one-time "
                        "authorization). Leave blank when editing to keep the stored value."
                    ),
                    "required": True,
                },
            },
            "required": ["ZOHO_MCP_URL"],
        },
        runtime="mcp-server",
        runtime_config={
            # Per-user endpoint: the console-issued URL is the full
            # endpoint. Explicit "" = no path suffix (the missing-key
            # /mcp default does not apply).
            "url": "{{ZOHO_MCP_URL}}",
            "endpoint": "",
            # The URL (its host names the per-user authorization server,
            # discovered at connect time) and the OAuth access token
            # (Bearer header) both pass through env_mapping.
            "env_mapping": {
                "ZOHO_MCP_URL": "ZOHO_MCP_URL",
                "access_token": "ZOHO_ACCESS_TOKEN",
            },
            "headers": {"Authorization": "Bearer {{ZOHO_ACCESS_TOKEN}}"},
            # Per-user authorization server (live probes 12-01): the
            # authorize/token/registration endpoints are DISCOVERED from
            # the host of the user's own URL (RFC 8414 metadata), and
            # the client is a per-user RFC 7591 registration stored in
            # the user's credentials blob. No scopes: Zoho's consent
            # screen presents the server's configured permissions.
            "oauth": {
                "discovery_field": "ZOHO_MCP_URL",
                "dcr": "per_user",
                "auth_label": "Zoho",
            },
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Atlassian — Atlassian's official cloud-hosted remote MCP
    # (mcp.atlassian.com, the recommended v2 gateway at /v2/mcp): per-user
    # OAuth 2.1, no sidecar, nothing to vendor (the GitHub repo is client
    # packaging + skills, Apache-2.0 — the server is theirs). Live probes
    # 12-01: unauth POST /v2/mcp 401s with RFC 9728 resource_metadata; the
    # PRM names the per-deployment authorization server (an
    # auth.atlassian.com issuer), which declares BOTH RFC 7591 DCR and
    # client_id_metadata_document — the seed uses the CIMD path (the
    # ElevenLabs shape, zero new mechanism): the gateway serves the client
    # metadata document and its URL is the static client_id. Public PKCE
    # (S256; token_endpoint_auth_methods includes "none"). Every action
    # respects the user's existing Atlassian access controls (their
    # per-product permission groups + admin toggles are the silo;
    # delete-class tools are off by default server-side), so per-user
    # siloing needs no Eepy-side work. ?tools=all = the full gateway tool
    # list (Jira, Confluence, JSM, Bitbucket, Compass, Loom, Projects/
    # Goals/Teams, Teamwork Graph). The optional API-token auth variant
    # (email + API token) is the follow-up card idea for orgs that block
    # OAuth.
    atlassian = MCPTemplate(
        id="atlassian",
        name="Atlassian (Jira/Confluence/Bitbucket)",
        repo_url="https://github.com/atlassian/atlassian-mcp-server",
        description=(
            "Work across your Atlassian Cloud site through Atlassian's own "
            "hosted MCP server (mcp.atlassian.com): Jira, Confluence, "
            "Jira Service Management, Bitbucket, Projects/Goals/Teams, and "
            "more (the live tools/list is authoritative with the full "
            "gateway tool set). No sidecar to run: the connection is a "
            "browser sign-in to YOUR Atlassian account (OAuth 2.1 "
            "authorization code + PKCE) — no app registration on your "
            "side — and every action respects the access controls and "
            "permission groups your site admin already set, so what you "
            "can do here is exactly what you can do in the product. "
            "Tokens are stored encrypted at rest and refreshed "
            "automatically. Hosted by Atlassian, not built or operated by "
            "Eepy — the gateway only brokers the sign-in."
        ),
        config_schema={"category": "Project Management / Collaboration"},
        runtime="mcp-server",
        runtime_config={
            "url": "https://mcp.atlassian.com",
            "endpoint": "/v2/mcp?tools=all",
            "env_mapping": {"access_token": "ATLASSIAN_ACCESS_TOKEN"},
            "headers": {"Authorization": "Bearer {{ATLASSIAN_ACCESS_TOKEN}}"},
            "oauth": {
                "authorize_endpoint": "https://auth.atlassian.com/authorize",
                "token_endpoint": "https://auth.atlassian.com/oauth/token",
                # Public (PKCE) client by reference: the gateway serves a
                # client ID metadata document at this URL (RFC 9728 CIMD —
                # Atlassian's authorization server declares support and
                # also offers DCR; the document path is the proven
                # ElevenLabs shape, zero new mechanism). No
                # client_secret, no DCR registration.
                "client_id": cimd_document_url("atlassian"),
                "dcr": False,
                "scopes": (
                    "read:me read:account offline_access email "
                    "read:jira:agent-interface write:jira:agent-interface "
                    "search:jira:agent-interface "
                    "read:confluence:agent-interface "
                    "write:confluence:agent-interface "
                    "search:confluence:agent-interface "
                    "read:jsm:agent-interface write:jsm:agent-interface "
                    "read:bitbucket:agent-interface "
                    "write:bitbucket:agent-interface "
                    "read:projects:agent-interface write:projects:agent-interface"
                ),
                "auth_label": "Atlassian",
                "resource": "https://mcp.atlassian.com/v2/mcp",
            },
        },
        approved_by_admin=True,
        enabled_global=True,
    )
    # Immich (Template #23): self-hosted photo management (barryw/ImmichMCP,
    # pinned submodule at 9f5bc39 = v3.3.5). The upstream is .NET 10 and
    # serves its OWN streamable-HTTP MCP endpoint, so no stdio->HTTP
    # adapter image leg is needed (unlike the outlook / happyfox / clarity
    # class): the image runs the upstream's publish output directly
    # (integrations/Dockerfile.immich) and the bridge dials it on the
    # internal sidecar network.
    #
    # Transport: streamable-HTTP on :5000 at /mcp (plus /upload/{sessionId}
    # for the upload tools and /health, which the image HEALTHCHECK
    # probes). The endpoint has NO server-side auth (source-verified: no
    # Authorization handling outside tests) - the isolation is the user's
    # own IMMICH_API_KEY riding env, the same posture as eBay/Spotify.
    #
    #  - env_mapping: the user's stored credentials map 1:1 to the
    #    upstream's required env (IMMICH_BASE_URL + IMMICH_API_KEY); the
    #    sidecar is keyed per (user, exact credentials) and idle-reaped,
    #    so its env identity IS the user's.
    #  - Reachability: the sidecar must be able to reach the user's
    #    Immich server (IMMICH_BASE_URL). A LAN-only instance is only
    #    usable from an Eepy deployment on a network that can route to
    #    it.
    immich = MCPTemplate(
        id="immich",
        name="Immich",
        repo_url="https://github.com/barryw/ImmichMCP",
        description=(
            "Manage your self-hosted Immich photo library across 49 tools: "
            "albums (create, update, delete, add/remove assets, statistics), "
            "assets (list, get, update, bulk update, delete, EXIF, download "
            "original/thumbnail, upload), people (list, get, update, merge, "
            "assets), tags (full CRUD plus asset assignment), shared links "
            "(full CRUD), activities, and search (smart, metadata, OCR, "
            "explore). Runs against YOUR Immich server with your own API "
            "key; credentials stay encrypted at rest and are proxied through "
            "the Eepy unified proxy. The Eepy host must be able to reach "
            "your Immich server - a LAN-only instance is only usable from "
            "an Eepy deployment that can route to it."
        ),
        config_schema={
            "category": "Media / Photos",
            "type": "object",
            "properties": {
                "IMMICH_BASE_URL": {
                    "type": "string",
                    "label": "Immich Server URL",
                    "placeholder": "https://photos.example.com",
                    "help": "Base URL of your Immich server (e.g. https://photos.example.com). The Eepy host must be able to reach this URL - a LAN-only instance only works from an Eepy deployment on the same network.",
                    "required": True,
                },
                "IMMICH_API_KEY": {
                    "type": "password",
                    "label": "Immich API Key",
                    "placeholder": "the API key from your Immich settings",
                    "help": "Immich: Settings > API Keys. Create a key and paste it here (leave blank when editing to keep the current key).",
                    "required": True,
                },
            },
            "required": ["IMMICH_BASE_URL", "IMMICH_API_KEY"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-immich",
        runtime="mcp-server",
        # Modular sidecar spec (same contract as the BookStack reference).
        # The upstream is .NET 10 with a native streamable-HTTP MCP
        # endpoint on :5000 - no stdio->HTTP adapter (unlike the outlook /
        # happyfox / clarity class). The image builds the pinned submodule
        # (integrations/Dockerfile.immich, the upstream's own Dockerfile
        # re-based onto this repo's root build context) and runs
        # `dotnet ImmichMCP.dll`.
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-immich:latest",
            "command": ["dotnet", "ImmichMCP.dll"],
            "env": {
                "ASPNETCORE_URLS": "http://+:5000",
                "MCP_PORT": "5000",
            },
            "endpoint": "/mcp",
            "port": "5000",
            # Credentials ride env vars 1:1 (the upstream refuses to start
            # without both). The MCP endpoint itself has no server-side
            # auth (source-verified) - the per-user IMMICH_API_KEY is the
            # isolation layer, so no generated_secrets/headers gate.
            "env_mapping": {
                "IMMICH_BASE_URL": "IMMICH_BASE_URL",
                "IMMICH_API_KEY": "IMMICH_API_KEY",
            },
            # Read-only probe for POST /config/{id}/test: pings the
            # Immich server through the sidecar, so a bad API key, wrong
            # base URL, or unreachable instance fails the test loudly
            # (the server throws -> isError MCP result, which the test
            # route catches).
            "test_tool": {"name": "immich_ping", "arguments": {}},
            # The full tool set (49 tools at submodule 9f5bc39 = v3.3.5,
            # verified from the submodule source). Admin discovery
            # overwrites this with the authoritative tools/list.
            "tool_names": [
                "immich_ping", "immich_capabilities",
                "immich_assets_list", "immich_assets_get",
                "immich_assets_update", "immich_assets_bulk_update",
                "immich_assets_delete", "immich_assets_exif",
                "immich_assets_download_original",
                "immich_assets_download_thumbnail",
                "immich_assets_upload", "immich_assets_upload_init",
                "immich_assets_upload_authorize",
                "immich_assets_upload_from_path",
                "immich_assets_upload_status",
                "immich_assets_statistics",
                "immich_albums_list", "immich_albums_get",
                "immich_albums_create", "immich_albums_update",
                "immich_albums_delete", "immich_albums_statistics",
                "immich_albums_assets_add", "immich_albums_assets_remove",
                "immich_people_list", "immich_people_get",
                "immich_people_update", "immich_people_merge",
                "immich_people_assets",
                "immich_tags_list", "immich_tags_get",
                "immich_tags_create", "immich_tags_update",
                "immich_tags_delete", "immich_tags_assets_add",
                "immich_tags_assets_remove",
                "immich_shared_links_list", "immich_shared_links_get",
                "immich_shared_links_create", "immich_shared_links_update",
                "immich_shared_links_delete",
                "immich_activities_list", "immich_activities_create",
                "immich_activities_delete", "immich_activities_statistics",
                "immich_search_smart", "immich_search_metadata",
                "immich_search_ocr", "immich_search_explore",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Google Analytics (Template #24) - the googleanalytics/google-analytics-mcp
    # sidecar (pinned submodule integrations/google-analytics-mcp @ 5131882),
    # ONE read-only image (no --allow-write: the analytics.edit tools stay
    # off). The upstream is Python with a native streamable-HTTP MCP endpoint
    # on :8080 at /mcp in stateless mode (--transport http --stateless-http),
    # so no stdio->HTTP adapter leg (the Immich/B2 class): the image builds
    # the pinned submodule (integrations/Dockerfile.google-analytics) and the
    # bridge dials it over the sidecar network.
    #
    # Transport: the upstream HTTP mode strictly requires a Google OAuth Bearer
    # token on EVERY tool request (it never falls back to server-side
    # ADC), so the gateway resolves the per-user token and it rides the
    # Authorization header per request (the Cloudflare/Mercury shape:
    # access_token -> ANALYTICS_ACCESS_TOKEN env_mapping -> Bearer
    # header template). Per-user OAuth via the client_id_field pattern (the
    # Outlook per-user shape): each user registers a FREE public-PKCE web
    # client in their OWN Google Cloud project (no platform-level Google
    # credentials anywhere) - client_id = GOOGLE_CLIENT_ID from their stored
    # config, public client, no client secret. The oauth section is the M365
    # / X / Outlook shape: authorize/token endpoints + the readonly scope.
    #
    # NOTE: Google issues a refresh_token only when the authorize URL also
    # carries access_type=offline (+ prompt=consent so it re-issues one),
    # which the gateway's build_authorize_url does NOT support - so v1
    # tokens are hour-lived and the gateway refresh path will 409 (the user
    # reconnects) once the access token expires. Adding access_type/prompt
    # is a follow-up backend change (this is a contract-level decision, not
    # a seed-level tweak).
    google_analytics = MCPTemplate(
        id="google-analytics",
        name="Google Analytics",
        repo_url="https://github.com/googleanalytics/google-analytics-mcp",
        description=(
            "Read your Google Analytics 4 (GA4) surface through one hosted "
            "connection (the googleanalytics/google-analytics-mcp tool set - "
            "account/property summaries, property details, custom dimensions "
            "and metrics, key events, annotations, Google Ads links, run_report, "
            "realtime reports, funnel reports, and conversions reports - all "
            "read-only). Bring a free OAuth client from your own Google Cloud "
            "project (steps on the card), then sign in in the browser (OAuth "
            "authorization code + PKCE). The write tools stay disabled. "
            "Tokens stay encrypted at rest."
        ),
        config_schema={
            "category": "Analytics",
            "type": "object",
            "properties": {
                "GOOGLE_CLIENT_ID": {
                    "type": "string",
                    "label": "Google Cloud OAuth Client ID",
                    "placeholder": "your app's client ID",
                    "help": (
                        "Step-by-step (about five minutes):\n"
                        "1. In Google Cloud Console (console.cloud.google.com), "
                        "select the project that owns your Google Analytics / "
                        "GA4 data.\n"
                        "2. Enable the Google Analytics Admin API AND the Google "
                        "Analytics Data API in that project "
                        "(APIs & Services > Enable APIs).\n"
                        "3. Go to APIs & Services > Credentials > Create "
                        "Credentials > OAuth client ID, type \"Web application\".\n"
                        "4. Under Authorized redirect URIs, add exactly "
                        "https://api.eepy.host/api/mcp/oauth/callback, then Save.\n"
                        "5. Copy the Client ID (it ends in .apps.googleusercontent.com) "
                        "and paste it here. Leave the client secret empty where the "
                        "console allows it - this is a public client using PKCE.\n"
                        "If your Google Workspace restricts client creation, have "
                        "your IT admin create the client once with these settings "
                        "and hand you the client ID."
                    ),
                    "required": True,
                },
            },
            "required": ["GOOGLE_CLIENT_ID"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-google-analytics",
        runtime="mcp-server",
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-google-analytics:latest",
            "command": ["python", "-m", "analytics_mcp.server"],
            "cwd": "integrations/google-analytics-mcp",
            # Static env pins the stateless HTTP listen contract: the image
            # sets both (PORT=8080, ANALYTICS_MCP_STATELESS_HTTP=true) and
            # these are what the runtime_config static env resolves for the
            # docker backend; the subprocess backend overrides with
            # subprocess_env={} (stdio).
            "env": {
                "ANALYTICS_MCP_STATELESS_HTTP": "true",
                "PORT": "8080",
            },
            "subprocess_env": {},
            "endpoint": "/mcp",
            "port": "8080",
            # The per-user access token stays in the user's credentials
            # blob (access_token from the hosted OAuth flow). It reaches the
            # sidecar env as ANALYTICS_ACCESS_TOKEN ONLY so the Bearer header
            # template can resolve it into the per-request Authorization
            # header - the upstream reads that header, not the env var.
            "env_mapping": {
                "access_token": "ANALYTICS_ACCESS_TOKEN",
            },
            "headers": {"Authorization": "Bearer {{ANALYTICS_ACCESS_TOKEN}}"},
            "oauth": {
                "authorize_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token",
                # Public (PKCE) client, no client_secret. The client_id is
                # PER USER (client_id_field): it comes from the user's stored
                # GOOGLE_CLIENT_ID config, not from runtime_config (nothing
                # platform-side is baked in - no env, no shared app; the
                # user registers a free app in their own Google Cloud project).
                "client_id_field": "GOOGLE_CLIENT_ID",
                "dcr": False,
                "scopes": "https://www.googleapis.com/auth/analytics.readonly",
                "auth_label": "Google Analytics",
            },
            # Read-only probe for POST /config/{id}/test: get_account_summaries
            # is unauthenticated-friendly (tools/list does NOT 401 with no
            # token), so the call fails loudly on a missing/bad token instead
            # of silently "working" - exactly the check a dashboard test
            # needs. Verified by probe: no Bearer -> isError "Missing OAuth
            # access token"; fake Bearer -> upstream 401 in the tool result.
            "test_tool": {"name": "get_account_summaries", "arguments": {}},
            # The upstream's 10 read-only tools (submodule source, verified
            # from the tools/list probe). Admin discovery overwrites this
            # with the authoritative tools/list.
            "tool_names": [
                "get_account_summaries", "list_google_ads_links",
                "get_property_details", "list_property_annotations",
                "list_key_events", "get_custom_dimensions_and_metrics",
                "run_report", "run_realtime_report",
                "run_funnel_report", "run_conversions_report",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Outlook (Template #26, two cards): the cleanroom rebuild of the 12-03
    # outlook-mcp (github.com/Glitch3dPenguin/microsoft-outlook-mcp, pinned
    # submodule integrations/outlook-mcp @ d7f8cc3). Python/mcp 2.x, 36 tools
    # across Outlook email, calendar, OneDrive, and the opt-in SharePoint
    # connect; native streamable-HTTP in
    # stateless mode on :8080 at /mcp (--transport http) - no stdio->HTTP
    # adapter leg (the Google-Analytics posture). ONE image serves both cards;
    # the OUTLOOK_MCP_MODE static env selects personal vs work/school.
    #
    # Auth: device code INSIDE the sidecar (MSAL). The gateway carries NO
    # oauth section and NO Bearer header and NO generated secrets: each user
    # registers a free Azure app (public client, the device-code flow needs no
    # redirect URI) with the delegated Microsoft Graph scopes, pastes the
    # client ID (AZURE_CLIENT_ID), and approves the device code at
    # microsoft.com/devicelogin on the first connect. Tokens persist to
    # OUTLOOK_MCP_CACHE_DIR (sidecar-created 0700 dir / 0600 file) so a
    # completed login survives sidecar reaps. The per-user client id rides
    # env_mapping into the mode-specific client-id env var.
    _OUTLOOK_TOOLS = [
        "about", "authenticate", "check-auth-status",
        "connect-sharepoint-start", "connect-sharepoint-complete",
        "list-folders", "create-folder", "list-emails", "search-emails",
        "read-email", "send-email", "draft-email", "mark-as-read",
        "delete-email", "move-emails", "list-rules", "create-rule",
        "edit-rule-sequence", "list-attachments", "read-attachment",
        "download-attachment",
        "list-events", "create-event", "update-event", "delete-event",
        "cancel-event", "decline-event", "check-availability",
        "onedrive-list", "onedrive-search", "onedrive-download",
        "onedrive-upload", "onedrive-upload-large", "onedrive-share",
        "onedrive-create-folder", "onedrive-delete",
    ]

    def _outlook_spec(card_id, card_name, mode, client_env_var, account_blurb):
        return MCPTemplate(
            id=card_id,
            name=card_name,
            repo_url="https://github.com/Glitch3dPenguin/microsoft-outlook-mcp",
            description=(
                "Read, send, and organize your Microsoft 365 surface "
                "through one hosted connection ("
                f"{account_blurb}"
                "): 36 tools across Outlook email (list, search, read, "
                "send, drafts, folders, rules, attachments), calendar "
                "(events, availability, decline, cancel), and OneDrive "
                "(list, search, download, upload, share, folders). Setup: "
                "register a free app in your own Azure directory (steps "
                "on the card), paste the client ID, then approve the "
                "Microsoft device code the first time you connect. "
                "Tokens stay encrypted at rest."
            ),
            config_schema={
                "category": "Email",
                "type": "object",
                "properties": {
                    "AZURE_CLIENT_ID": {
                        "type": "string",
                        "label": "Azure app client ID",
                        "placeholder": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
                        "help": (
                            "Step-by-step (about five minutes):\n"
                            "1. Go to https://portal.azure.com and sign in with "
                            "the same account you will connect here.\n"
                            "2. Open Microsoft Entra ID > App registrations > "
                            "New registration.\n"
                            "3. Name it anything (e.g. eepy-outlook). Pick the "
                            "supported account types that match the card "
                            "(personal card: personal Microsoft accounts only; "
                            "work or school card: any organization directory "
                            "and personal accounts).\n"
                            "4. When the form asks for a Redirect URI, pick \"Mobile and "
                            "desktop applications\" (the default http://localhost "
                            "is fine) and Register.\n"
                            "5. Under API permissions, add these delegated "
                            "Microsoft Graph permissions: offline_access, "
                            "User.Read, Mail.Read, Mail.ReadWrite, Mail.Send, "
                            "Calendars.Read, Calendars.ReadWrite, Files.Read, "
                            "Files.ReadWrite.\n"
                            "6. Under Authentication > Platforms, add Mobile "
                            "and desktop applications (public client, any URI "
                            "such as http://localhost) and save - the device "
                            "code flow requires it; a Web-only app is "
                            "rejected.\n"
                            "7. Copy the Application (client) ID from the "
                            "Overview page and paste it here.\n"
                            "8. On first connect, eepy shows a Microsoft "
                            "device code - open https://microsoft.com/devicelogin, "
                            "enter the code, and sign in with the same "
                            "account to approve it."
                        ),
                        "required": True,
                    },
                },
                "required": ["AZURE_CLIENT_ID"],
            },
            image_tag="ghcr.io/kulik-labs-development/eepy-host-outlook",
            runtime="mcp-server",
            runtime_config={
                "image": "ghcr.io/kulik-labs-development/eepy-host-outlook:latest",
                "command": ["python", "-m", "microsoft_outlook_mcp.main"],
                "cwd": "integrations/outlook-mcp",
                # Static env: the card mode + the persistent MSAL token-cache
                # location (inside the non-root appuser home; the sidecar
                # creates the 0700 dir / 0600 file). Device-code tokens
                # survive sidecar reaps because of this path. The stdio
                # subprocess dev path inherits the same static env.
                "env": {
                    "OUTLOOK_MCP_MODE": mode,
                    "OUTLOOK_MCP_CACHE_DIR": "/home/appuser/.cache/microsoft-outlook-mcp",
                },
                "endpoint": "/mcp",
                "port": "8080",
                # The per-user Azure client id (AZURE_CLIENT_ID from the stored
                # config) rides env into the mode-specific client-id var the
                # sidecar reads.
                "env_mapping": {"AZURE_CLIENT_ID": client_env_var},
                # The MSAL token-cache dir on a docker NAMED VOLUME (the bridge
                # mounts it when cache_dir is set): a completed device-code
                # login must survive sidecar reaps.
                "cache_dir": "/home/appuser/.cache/microsoft-outlook-mcp",
                # authenticate blocks minutes on the user's browser approval:
                # long read timeout, and the reaper stays off while it runs.
                "long_running_tools": ["authenticate"],
                # NO headers / NO generated_secrets: there is no Bearer gate -
                # auth is the in-sidecar device-code login.
                # Read-only probe for POST /config/{id}/test: check-auth-status
                # reports the login state, so a missing or incomplete
                # device-code login fails the dashboard test loudly instead of
                # silently passing.
                "test_tool": {"name": "check-auth-status", "arguments": {}},
                # The full 34-tool surface (verified from the tools/list probe
                # at the pinned commit). Admin discovery overwrites this with
                # the authoritative tools/list.
                "tool_names": _OUTLOOK_TOOLS,
            },
            approved_by_admin=True,
            enabled_global=True,
        )

    outlook_personal = _outlook_spec(
        "outlook_personal", "Outlook (Personal)", "personal",
        "OUTLOOK_MCP_PERSONAL_CLIENT_ID",
        "for your personal Microsoft account")
    outlook_business = _outlook_spec(
        "outlook_business", "Outlook (Work or School)", "business",
        "OUTLOOK_MCP_BUSINESS_CLIENT_ID",
        "for your work or school account")

    # reMarkable (Template #25): the SamMorrowDrums/remarkable-mcp sidecar (pinned
    # submodule integrations/remarkable-mcp @ 5b8fa7f) - the official reMarkable
    # cloud API / tablet transport. The upstream is Python/mcp 2.x and serves its
    # OWN native Streamable HTTP endpoint (no stdio->HTTP adapter - the
    # Immich/Google-Analytics posture). The sidecar image builds the pinned
    # submodule (integrations/Dockerfile.remarkable) and runs it on the sidecar
    # network.
    #
    # Transport: streamable-HTTP on :8000 at /mcp. The upstream's HTTP mode has NO
    # server-side auth - the bind host is concrete (the entrypoint resolves the
    # container's own IP at start: wildcard binds are rejected by the upstream
    # CLI and loopback would be unreachable from the bridge), credentials are
    # process config only (cloud: REMARKABLE_TOKEN; SSH: REMARKABLE_SSH_*; USB:
    # REMARKABLE_USB_HOST) and never ride HTTP headers. The isolation is the
    # user's own REMARKABLE_TOKEN riding env, the same posture as eBay/Spotify.
    #
    # NOTE: the upstream's default surface is CLOUD transport (the token comes
    # from a one-time --register CODE at setup). The SSH / USB / local-dir
    # transports exist upstream but are NOT offered by this default seed (the
    # ssh host/user/port/password/key fields are documented in the upstream
    # README as the alternative) - the seed carries only REMARKABLE_TOKEN.
    # Uploads ride host-absolute file paths which the sidecar cannot resolve
    # (out-of-band upload, see the upstream docs); exports use a short-lived
    # in-process ResourceLink; OCR is a best-effort optional path (tesseract
    # is not installed in the image).
    remarkable = MCPTemplate(
        id="remarkable",
        name="Remarkable",
        repo_url="https://github.com/SamMorrowDrums/remarkable-mcp",
        description=(
            "Access your reMarkable tablet through one connection (the "
            "remarkable-mcp tool set: browse, read, search, recent, image, "
            "export, and library management - upload, mkdir, move, rename, "
            "delete). One-time setup: get a one-time code at my.remarkable.com/device/desktop/connect and paste it here - the host completes the registration on the server and stores the token encrypted at rest, so nothing runs on your own machine and the tablet is not involved (cloud transport). The Eepy host must be able to reach the "
            "reMarkable cloud API. Tokens stay encrypted at rest. SSH / USB / "
            "local-dir alternative transports are documented in the upstream "
            "README but are not part of this default surface."
        ),
        config_schema={
            "category": "Notes / Documents",
            "type": "object",
            "properties": {
                "REMARKABLE_TOKEN": {
                    "type": "password",
                    "label": "reMarkable One-Time Code",
                    "placeholder": "one-time code from my.remarkable.com/device/desktop/connect",
                    "help": (
                        "Get a one-time code at my.remarkable.com/device/desktop/connect (in a browser) and paste it here. Eepy Host completes the registration on the server: it exchanges the code for a token and stores it encrypted at rest (Fernet), so nothing runs on your own machine. If you already have a token, paste the token instead (the saved JSON or the raw token). The tablet is NOT involved (cloud transport talks to the reMarkable cloud API). SSH / USB / local-dir transports are an alternative - see the upstream README - but are NOT part of this default surface."
                    ),
                    "required": True,
                },
            },
            "required": ["REMARKABLE_TOKEN"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-remarkable",
        runtime="mcp-server",
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-remarkable:latest",
            # Subprocess path is NOT wired (best-effort placeholder, image-only):
            # the upstream pins mcp>=2.3.0,<3.0.0 (the 2.x line), which the
            # backend interpreter does NOT carry (it runs mcp 1.29.0).
            "command": ["python", "-m", "remarkable_mcp.cli"],
            "cwd": "integrations/remarkable-mcp",
            # Static env pins the listen contract (image ENV sets PORT=8000 and
            # the entrypoint reads it; the bridge overlays mapped credentials).
            "env": {
                "PORT": "8000",
            },
            "endpoint": "/mcp",
            "port": "8000",
            # Credentials ride env vars 1:1 (the upstream reads REMARKABLE_TOKEN
            # from env in cloud mode). No generated_secrets/headers gate: the
            # endpoint has no server-side auth - the isolation is the user's
            # own REMARKABLE_TOKEN, the eBay/Spotify posture.
            "env_mapping": {
                "REMARKABLE_TOKEN": "REMARKABLE_TOKEN",
            },
            # Read-only probe for POST /config/{id}/test: remarkable_status
            # is read_only (STATUS_ANNOTATIONS) and reports the effective
            # transport + connection state, so a missing/bad token fails the
            # dashboard test loudly instead of silently passing.
            "test_tool": {"name": "remarkable_status", "arguments": {}},
            # The full tool set (14 tools in cloud mode, verified from the
            # submodule source at 5b8fa7f): 7 read + 6 write (upload /
            # markdown_to_pdf / mkdir / move / rename / delete) + 1 canvas.
            # SSH-only tools (remarkable_author, remarkable_refresh) are NOT
            # part of the cloud default surface and are not listed.
            "tool_names": [
                "remarkable_read", "remarkable_browse", "remarkable_recent",
                "remarkable_search", "remarkable_status", "remarkable_image",
                "remarkable_export",
                "remarkable_upload", "remarkable_markdown_to_pdf",
                "remarkable_mkdir", "remarkable_move", "remarkable_rename",
                "remarkable_delete",
                "remarkable_canvas",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # TrueNAS (template id: truenas) - the truenas/mcp sidecar. A THIN WRAP:
    # this integration owns no tool code. The catalog, the plan/confirm safety
    # model and every handler live upstream (integrations/truenas-mcp,
    # pinned at tag v0.1.17); an upstream update is a pin bump, never a patch.
    # The only surfaces this repo owns are the config knobs mapped onto
    # upstream config keys (see integrations/eepy-truenas-entrypoint.sh) and
    # the card below.
    #
    # READ-ONLY BY DEFAULT, and not by a hand-kept name list: the sidecar sets
    # upstream's own "readOnly" config key, so mutating tools are left out of
    # tools/list AND refused if called, and the set tracks upstream's own
    # role classification as the pin moves. Verified at the pin: 69 read-only
    # tools listed by default; 133 with the write knob on (132 catalog tools +
    # new_nas), 63 of them mutating. Upstream's "tools" allowlist is the
    # narrow-widening knob instead (documented in the card help), but it is
    # NOT shipped as a default: it rejects any name that stops being a tool,
    # so a pin bump would fail the config at load.
    truenas = MCPTemplate(
        id="truenas",
        name="TrueNAS",
        repo_url="https://github.com/truenas/mcp",
        description=(
            "Manage your own TrueNAS systems over MCP through the official "
            "truenas/mcp server: pools and datasets, snapshots, shares (SMB / "
            "NFS), disks and their temperatures, scrub and resilver status, "
            "ZFS replication, alerts, apps and their configuration, VMs and "
            "containers, network config, users and permissions, plus a "
            "composite health report. EARLY ACCESS upstream: its tools change "
            "the systems they touch (pool_create erases disks, system_reboot "
            "takes a system down), so this card ships READ-ONLY - mutating "
            "tools are not offered and are refused if called - and the "
            "upstream asks you to connect it only to test or lab systems whose "
            "data you can afford to lose. Point it at a TrueNAS you control "
            "and scope the API key to what you want it able to do. Eepy Host "
            "does not recommend exposing TrueNAS to the internet for MCP "
            "management; this integration has been added for local "
            "self-hosted deployments."
        ),
        config_schema={
            "category": "Storage / Infrastructure",
            "properties": {
                "TRUENAS_SYSTEM_NAME": {
                    "type": "string",
                    "label": "System name",
                    "placeholder": "lab-nas",
                    "required": True,
                    "help": (
                        "A short nickname for this TrueNAS system. It is what "
                        "the assistant uses to address it, so keep it obvious "
                        "(lab-nas, prod-nas). Not a login and not an address."
                    ),
                },
                "TRUENAS_HOST": {
                    "type": "string",
                    "label": "Host",
                    "placeholder": "10.0.0.5 or nas-a.local:443",
                    "required": True,
                    "help": (
                        "The address of the system, as a bare host or host:port "
                        "- NO http:// or https:// and no path (the server forms "
                        "the API URL itself). Write IPv6 literals bracketed, "
                        "e.g. [2001:db8::1]. The Eepy sidecar dials it, so it "
                        "must resolve and be reachable from the server."
                    ),
                },
                "TRUENAS_USERNAME": {
                    "type": "string",
                    "label": "TrueNAS username",
                    "placeholder": "truenas_admin",
                    "required": True,
                    "help": (
                        "The user the API key below belongs to. Keys are "
                        "user-scoped, so this must match the key exactly."
                    ),
                },
                "TRUENAS_API_KEY": {
                    "type": "password",
                    "label": "TrueNAS API key",
                    "placeholder": "1-abcdef...",
                    "required": True,
                    "help": (
                        "TrueNAS web UI: System > API Keys (or the user's own "
                        "settings page): add a key and paste it here. Create it "
                        "on a LESS-privileged user for a least-privilege setup - "
                        "the key carries every permission that user has, so it "
                        "is the real boundary on what the assistant can do. "
                        "Stored encrypted at rest. It is handed to the sidecar "
                        "as an environment variable and is never written to the "
                        "sidecar's config file."
                    ),
                },
                "TRUENAS_TLS_FINGERPRINT": {
                    "type": "string",
                    "label": "TLS certificate fingerprint (optional)",
                    "placeholder": "AB:CD:EF:...",
                    "help": (
                        "Optional. The SHA-256 fingerprint of the certificate "
                        "your system presents - the way to trust TrueNAS's "
                        "default SELF-SIGNED certificate (colons optional). Get "
                        "it from your system's certificate, or with "
                        "'openssl s_client -connect HOST:443 </dev/null 2>/dev "
                        "| openssl x509 -noout -fingerprint -sha256'. The sidecar "
                        "then refuses any other certificate for this host. Leave "
                        "blank if a public or local CA vouches for your "
                        "certificate - that needs no pin. Cannot be combined "
                        "with 'Accept self-signed certificate' below."
                    ),
                },
                "TRUENAS_ALLOW_SELF_SIGNED": {
                    "type": "boolean",
                    "label": "Accept self-signed certificate",
                    "help": (
                        "Tick ONLY for a lab system on a self-signed certificate "
                        "when you do not have its fingerprint. Without a pin or a "
                        "trusted certificate the server REFUSES an unverifiable "
                        "certificate, so a stock lab TrueNAS needs one of the two "
                        "TLS fields. Prefer the fingerprint: this accepts "
                        "whatever certificate appears, for this system only - "
                        "every other connection the server makes is still "
                        "verified. Ignored when a fingerprint is set."
                    ),
                },
                "TRUENAS_MCP_ALLOW_WRITES": {
                    "type": "boolean",
                    "label": "Allow tools that CHANGE the system",
                    "help": (
                        "OFF (the default, and the safe setting) = READ-ONLY: "
                        "the 69 read-only tools are offered and every tool that "
                        "changes a system is left out and refused if called. "
                        "Tick it to expose the full 133-tool surface - which "
                        "INCLUDES destructive tools (pool_create erases disks, "
                        "system_reboot and system_update_apply take a system "
                        "down). Upstream marks truenas-mcp EARLY ACCESS and asks "
                        "for lab systems only, so scope the API key to a "
                        "less-privileged user before you tick this. For a narrow "
                        "widening that stays inside the read-only set, an admin "
                        "can set the upstream 'tools' allowlist in the sidecar's "
                        "config (e.g. [\"system_info\", "
                        "\"system_health_report\"]); it is not exposed here "
                        "because upstream rejects a name that stops being a "
                        "tool, which would break the sidecar on a pin bump."
                    ),
                },
            },
            "required": [
                "TRUENAS_SYSTEM_NAME",
                "TRUENAS_HOST",
                "TRUENAS_USERNAME",
                "TRUENAS_API_KEY",
            ],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-truenas",
        runtime="mcp-server",
        # Modular sidecar spec. The upstream server is a STDIO adapter only, so
        # the sidecar image wraps it with a pinned supergateway adapter
        # (stdio->streamable-HTTP, stateless) on :3000 at /mcp - the same shape
        # as the Clarity sidecar, the other stdio-only upstream - and the
        # entrypoint writes upstream's config file from these values at spawn
        # (integrations/Dockerfile.truenas, eepy-truenas-entrypoint.sh).
        #
        # Every user field maps to the same-named sidecar env var, which is the
        # only place a credential is ever read from: the generated config NAMES
        # the key's variable (apiKeyEnv) rather than holding it.
        #
        # Local dev (subprocess backend): the upstream is a Yarn 4 / Node >=22
        # workspace, so it needs a one-time build in its own directory
        # (cd integrations/truenas-mcp && corepack enable && yarn install
        # --immutable && yarn build) plus a config file for the server to read
        # (~/.config/truenas-mcp/config.json, or TRUENAS_MCP_CONFIG). The
        # entrypoint that generates that config only runs inside the image, so
        # write it by hand or with 'truenas-mcp init'; its system entry must
        # name the key as apiKeyEnv "TRUENAS_API_KEY" for the injected key to
        # be picked up. Production uses the docker backend (compose default).
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-truenas:latest",
            "command": ["node", "packages/server/dist/cli.js"],
            "cwd": "integrations/truenas-mcp",
            "env": {},
            "subprocess_env": {},
            "endpoint": "/mcp",
            "port": "3000",
            "env_mapping": {
                "TRUENAS_SYSTEM_NAME": "TRUENAS_SYSTEM_NAME",
                "TRUENAS_HOST": "TRUENAS_HOST",
                "TRUENAS_USERNAME": "TRUENAS_USERNAME",
                "TRUENAS_API_KEY": "TRUENAS_API_KEY",
                "TRUENAS_TLS_FINGERPRINT": "TRUENAS_TLS_FINGERPRINT",
                "TRUENAS_ALLOW_SELF_SIGNED": "TRUENAS_ALLOW_SELF_SIGNED",
                "TRUENAS_MCP_ALLOW_WRITES": "TRUENAS_MCP_ALLOW_WRITES",
            },
            # Read-only probe for POST /config/{id}/test: system_info reads the
            # system's own identity, so a wrong host, an unknown user or a bad
            # key fails the call. It is one of the tools the read-only default
            # offers, so the test works with the card's default settings.
            "test_tool": {"name": "system_info", "arguments": {}},
            # The tool set the READ-ONLY default advertises (69 at pin v0.1.17,
            # taken from the built catalog's Role.ReadOnly listing). Ticking the
            # write knob widens it to the full 133-tool set. Admin discovery
            # overwrites this with the authoritative tools/list.
            "tool_names": [
                "alert_settings", "alerts_list", "app_catalog_details", "app_config",
                "app_engine_status", "app_logs", "apps_list", "apps_update_summary",
                "audit_config", "audit_log_query", "automated_tasks_list", "boot_pool_status",
                "certificates_list", "cloud_credentials_list", "cloudsync_tasks_list",
                "container_list", "dataset_permissions", "datasets_quota_report",
                "directory_services_status", "disks_list", "disks_temperature", "fc_list",
                "fleet_compliance_report", "fleet_health_rollup", "ha_status", "iscsi_list",
                "iso_download_status", "network_config", "network_interfaces", "nfs_clients",
                "nvmeof_list", "pool_resilver_config", "pool_resilver_status",
                "pool_scrub_tasks_list", "privileges_list", "replication_status",
                "replication_topology", "reporting_app_vm_usage", "reporting_disk_io",
                "reporting_space_trends", "reporting_utilisation", "security_config",
                "services_status", "share_access", "shares_list", "smb_clients",
                "snapshot_tasks_list", "snapshots_list", "storage_list_datasets",
                "storage_pool_status", "storage_pool_topology", "storage_scrub_history",
                "system_dataset_config", "system_general_config", "system_health_report",
                "system_info", "system_ntp_status", "system_reboot_info",
                "system_update_status", "systems_connection_status", "tasks_recent_runs",
                "ups_config", "users_list", "vm_console_read", "vm_devices",
                "vm_guest_addresses", "vm_logs", "vm_memory", "vms_list",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )

    # Steam (Template #28): the dsp/mcp-server-steam sidecar (pinned submodule
    # integrations/steam-mcp @ 678c3ff = tag v2.0.0) - the Rust "Steam advisor"
    # MCP server: library and play time, taste profile, store facts, buy
    # advice, deals, recommendations, plus persistent user-preference
    # memories. A THIN WRAP: this integration owns no tool code - the catalog
    # and the engine stay upstream, so an upstream update is a pin bump.
    #
    # Transport: upstream's `http` mode (streamable-HTTP on :8080 at /mcp)
    # with token auth: the bridge mints a fresh MCP_AUTH_TOKENS per spawn
    # (64-hex generated secret; upstream requires 32+ chars) and presents it
    # as the Bearer on every request. Everyone acts as the user's STEAM_ID
    # (env mapping) - the per-user identity is the card's own fields. The
    # upstream's Host check accepts only localhost, the listen address, or
    # the --public-url host, and the bridge dials the container IP, so the
    # seed pins MCP_PUBLIC_URL to the fixed dial name eepy-sidecar:8080 and
    # the bridge sends that Host on every request (the Portainer fixed-Host
    # shape).
    #
    # Persistence: saved memories and the recommendation log live in
    # upstream's SQLite at STEAM_MCP_DATA_DIR; the seed carries cache_dir
    # /data so the bridge mounts the per-credential named volume there (the
    # Outlook token-cache shape) - memories survive sidecar reaps and the
    # volume dies with the owning connection.
    #
    # NOTE: the upstream is alpha - v2 has not been run against the live
    # Steam Web API or a hosted client (upstream README, Known limits), so
    # the first real connection is the first live test (stated in the card).
    steam = MCPTemplate(
        id="steam",
        name="Steam",
        repo_url="https://github.com/dsp/mcp-server-steam",
        description=(
            "A Steam advisor for your own account (the mcp-server-steam "
            "tool set): what you have played and for how long, your taste "
            "profile, store facts for any game, buy-now-or-wait advice, "
            "deals within your rules, what to play from your backlog, and "
            "preferences that persist (no horror, under a budget, must run "
            "on Deck). Setup: a free Steam Web API key (steamcommunity.com/"
            "dev/api) and your SteamID64 - the 17-digit number is the "
            "stable choice. Your profile's Game details must be visible for "
            "the library tools. Alpha upstream: it has not been widely run "
            "against the live Steam API, so the first calls are the first "
            "live test."
        ),
        config_schema={
            "category": "Gaming",
            "type": "object",
            "properties": {
                "STEAM_API_KEY": {
                    "type": "password",
                    "label": "Steam Web API Key",
                    "placeholder": "key from steamcommunity.com/dev/api",
                    "help": (
                        "A free Web API key from https://steamcommunity.com/"
                        "dev/api (one per domain). Needed for the library, "
                        "play history and wishlist tools; store search, "
                        "game facts, buy advice and deals work without it, "
                        "with ownership and taste reported as unknown."
                    ),
                    "required": True,
                },
                "STEAM_ID": {
                    "type": "text",
                    "label": "SteamID64",
                    "placeholder": "76561197... (17 digits)",
                    "help": (
                        "The Steam account to act as: your 17-digit "
                        "SteamID64 (the stable choice), your profile URL, "
                        "or a custom profile name (names need the API key "
                        "to resolve and can be changed and taken). Your "
                        "profile's Game details must be visible for the "
                        "library tools."
                    ),
                    "required": True,
                },
                "ITAD_API_KEY": {
                    "type": "password",
                    "label": "IsThereAnyDeal API Key (optional)",
                    "placeholder": "isthereanydeal.com key",
                    "help": (
                        "Optional: an IsThereAnyDeal key adds price history "
                        "(lowest ever, usual sale price) to buy advice and "
                        "deals."
                    ),
                    "required": False,
                },
                "STEAM_COUNTRY": {
                    "type": "select",
                    "label": "Store region (optional)",
                    "help": (
                        "Optional store region for prices - pick yours from "
                        "the Steam store regions, or leave it on auto to use "
                        "the country on your Steam profile (US when the "
                        "profile does not say). The United Kingdom is GB - "
                        "not UK."
                    ),
                    "options": [
                        {"value": "", "label": "auto - my profile country (else US)"},
                        {"value": "AR", "label": "AR - Argentina"},
                        {"value": "AU", "label": "AU - Australia"},
                        {"value": "AT", "label": "AT - Austria"},
                        {"value": "BE", "label": "BE - Belgium"},
                        {"value": "BG", "label": "BG - Bulgaria"},
                        {"value": "BR", "label": "BR - Brazil"},
                        {"value": "CA", "label": "CA - Canada"},
                        {"value": "CL", "label": "CL - Chile"},
                        {"value": "CO", "label": "CO - Colombia"},
                        {"value": "CZ", "label": "CZ - Czechia"},
                        {"value": "DE", "label": "DE - Germany"},
                        {"value": "DK", "label": "DK - Denmark"},
                        {"value": "ES", "label": "ES - Spain"},
                        {"value": "FI", "label": "FI - Finland"},
                        {"value": "FR", "label": "FR - France"},
                        {"value": "GB", "label": "GB - United Kingdom"},
                        {"value": "GR", "label": "GR - Greece"},
                        {"value": "HU", "label": "HU - Hungary"},
                        {"value": "ID", "label": "ID - Indonesia"},
                        {"value": "IE", "label": "IE - Ireland"},
                        {"value": "IL", "label": "IL - Israel"},
                        {"value": "IN", "label": "IN - India"},
                        {"value": "IT", "label": "IT - Italy"},
                        {"value": "JP", "label": "JP - Japan"},
                        {"value": "KR", "label": "KR - South Korea"},
                        {"value": "MX", "label": "MX - Mexico"},
                        {"value": "MY", "label": "MY - Malaysia"},
                        {"value": "NL", "label": "NL - Netherlands"},
                        {"value": "NO", "label": "NO - Norway"},
                        {"value": "NZ", "label": "NZ - New Zealand"},
                        {"value": "PE", "label": "PE - Peru"},
                        {"value": "PH", "label": "PH - Philippines"},
                        {"value": "PL", "label": "PL - Poland"},
                        {"value": "PT", "label": "PT - Portugal"},
                        {"value": "RO", "label": "RO - Romania"},
                        {"value": "RU", "label": "RU - Russia"},
                        {"value": "SE", "label": "SE - Sweden"},
                        {"value": "SG", "label": "SG - Singapore"},
                        {"value": "SK", "label": "SK - Slovakia"},
                        {"value": "TH", "label": "TH - Thailand"},
                        {"value": "TR", "label": "TR - Turkey"},
                        {"value": "TW", "label": "TW - Taiwan"},
                        {"value": "UA", "label": "UA - Ukraine"},
                        {"value": "US", "label": "US - United States"},
                        {"value": "VN", "label": "VN - Vietnam"},
                        {"value": "ZA", "label": "ZA - South Africa"},
                    ],
                    "required": False,
                },
                "STEAM_LANGUAGE": {
                    "type": "select",
                    "label": "Store language (optional)",
                    "help": (
                        "Optional store language the way Steam names it "
                        "(german, not de; schinese = Simplified Chinese). "
                        "Leave it on auto for English."
                    ),
                    "options": [
                        {"value": "", "label": "auto - english (default)"},
                        {"value": "english", "label": "English (default)"},
                        {"value": "bulgarian", "label": "Bulgarian"},
                        {"value": "chinese", "label": "Chinese"},
                        {"value": "czech", "label": "Czech"},
                        {"value": "danish", "label": "Danish"},
                        {"value": "dutch", "label": "Dutch"},
                        {"value": "finnish", "label": "Finnish"},
                        {"value": "french", "label": "French"},
                        {"value": "german", "label": "German"},
                        {"value": "greek", "label": "Greek"},
                        {"value": "hungarian", "label": "Hungarian"},
                        {"value": "indonesian", "label": "Indonesian"},
                        {"value": "italian", "label": "Italian"},
                        {"value": "japanese", "label": "Japanese"},
                        {"value": "koreana", "label": "Korean"},
                        {"value": "latam", "label": "Spanish - Latin America"},
                        {"value": "malay", "label": "Malay"},
                        {"value": "norwegian", "label": "Norwegian"},
                        {"value": "polish", "label": "Polish"},
                        {"value": "portuguese", "label": "Portuguese"},
                        {"value": "romanian", "label": "Romanian"},
                        {"value": "russian", "label": "Russian"},
                        {"value": "schinese", "label": "Chinese - Simplified"},
                        {"value": "spanish", "label": "Spanish"},
                        {"value": "swedish", "label": "Swedish"},
                        {"value": "tchinese", "label": "Chinese - Traditional"},
                        {"value": "thai", "label": "Thai"},
                        {"value": "turkish", "label": "Turkish"},
                        {"value": "ukrainian", "label": "Ukrainian"},
                        {"value": "vietnamese", "label": "Vietnamese"},
                    ],
                    "required": False,
                },
            },
            "required": ["STEAM_API_KEY", "STEAM_ID"],
        },
        image_tag="ghcr.io/kulik-labs-development/eepy-host-steam",
        runtime="mcp-server",
        runtime_config={
            "image": "ghcr.io/kulik-labs-development/eepy-host-steam:latest",
            # Subprocess path is NOT wired (image-only, the GA/remarkable
            # posture): the upstream is a Rust workspace (rust-version 1.88,
            # edition 2024) and the production path is the docker sidecar.
            "command": ["mcp-server-steam", "http"],
            "cwd": "integrations/steam-mcp",
            # Static env pins the listen + auth contract; the bridge
            # overlays the mapped credentials and the generated token.
            "env": {
                "MCP_AUTH": "token",
                "MCP_LISTEN": "0.0.0.0:8080",
                # The upstream's Host check accepts only localhost, the
                # listen address, or this public-url host - the bridge dials
                # the container IP, so the fixed name plus the fixed Host
                # header below is the dial contract (the Portainer shape).
                "MCP_PUBLIC_URL": "http://eepy-sidecar:8080",
            },
            "endpoint": "/mcp",
            "port": "8080",
            # Credentials ride env vars 1:1 (the upstream reads all five
            # from the environment; the optional ones stay unset when the
            # card fields are blank and the upstream defaults apply).
            "env_mapping": {
                "STEAM_API_KEY": "STEAM_API_KEY",
                "STEAM_ID": "STEAM_ID",
                "ITAD_API_KEY": "ITAD_API_KEY",
                "STEAM_COUNTRY": "STEAM_COUNTRY",
                "STEAM_LANGUAGE": "STEAM_LANGUAGE",
            },
            # Per-sidecar bearer gate: a fresh 64-hex token per spawn
            # (upstream wants 32+ chars), presented on every request.
            "generated_secrets": ["MCP_AUTH_TOKENS"],
            "headers": {
                "Authorization": "Bearer {{MCP_AUTH_TOKENS}}",
                "Host": "eepy-sidecar:8080",
            },
            # Named volume backing STEAM_MCP_DATA_DIR: the memories and the
            # recommendation log survive sidecar reaps (the Outlook
            # cache_dir shape).
            "cache_dir": "/data",
            # Read-only probe for POST /config/{id}/test: get_profile
            # answers from the live Steam API with the user's key, so a bad
            # key (or a private Game-details page) fails the dashboard test
            # loudly instead of silently passing.
            "test_tool": {"name": "get_profile", "arguments": {}},
            # The full tool set (14 tools at the pin, from the upstream
            # README): 9 read/advisory + 5 memory management.
            "tool_names": [
                "get_profile", "get_library", "get_recent_activity",
                "get_taste_profile", "search_games", "get_game",
                "get_buy_advice", "get_wishlist", "find_deals",
                "recommend_games",
                "save_memory", "list_memories", "update_memory",
                "delete_memory", "delete_all_memories",
            ],
        },
        approved_by_admin=True,
        enabled_global=True,
    )


    db = SessionLocal()
    try:
        for spec in (happyfox, ebay, portainer, warden, proxmox, trmm, trmm_exec, clarity, bookstack,
                    cloudflare, cloudflare_full, uber, ubereats,
                    spotify, mercury, ghost, b2,
                    invoiceninja,
                    homeassistant,
                    elevenlabs,
                    x, zoho, atlassian, immich, google_analytics,
                    remarkable, outlook_personal, outlook_business, truenas, steam):
            existing = db.query(MCPTemplate).filter(MCPTemplate.id == spec.id).first()
            if existing:
                existing.name = spec.name
                existing.approved_by_admin = spec.approved_by_admin
                existing.enabled_global = spec.enabled_global
                existing.description = spec.description
                existing.config_schema = spec.config_schema
                existing.image_tag = spec.image_tag
                existing.repo_url = spec.repo_url
                # Roll forward to the modular sidecar runtime on every boot so
                # the seeded templates always match this code's expectations.
                existing.runtime = spec.runtime
                existing.runtime_config = spec.runtime_config
                db.commit()
                logger.info(f"{spec.name} MCP template exists; ensured enabled (mcp-server runtime).")
            else:
                db.add(spec)
                db.commit()
                logger.info(f"Seeded {spec.name} MCP template (approved, mcp-server runtime).")
    finally:
        db.close()

def _log_boot_data_summary() -> None:
    """One boot-time line into the debug console telling the operator whether
    persistent data survived a redeploy: users=0 / mcp_configs=0 right after
    a Portainer redeploy means the postgres volume was NOT carried over (the
    stack was re-imported under a different project name, or `down -v` was
    run) — no amount of code change can recover data the DB does not have."""
    try:
        db = SessionLocal()
        try:
            from models.mcp_models import MCPUserToolKey, UserMCPConfig
            users = db.query(User).count()
            configs = db.query(UserMCPConfig).count()
            keys = db.query(MCPUserToolKey).count()
            templates = db.query(MCPTemplate).count()
        finally:
            db.close()
        logger.info(
            f"Boot data summary: users={users} mcp_configs={configs} tool_keys={keys} "
            f"templates={templates} (all zero after a redeploy = postgres volume was not carried over)"
        )
    except Exception as e:
        logger.warning(f"Boot data summary unavailable: {e.__class__.__name__}: {e}")


def _init_database_with_retry(max_attempts: int = 10, delay_s: float = 3.0) -> None:
    """Create tables, sync columns, seed templates, bootstrap the initial
    superuser — RETRYING while the database comes up.

    On a fresh deploy the db container is started (depends_on) but Postgres
    may not accept connections for a few seconds yet. The old single attempt
    at import time swallowed the failure: the app then served with NO tables
    (signup and every credential write 500) and no superuser promotion —
    until a manual container restart. Retrying makes the stack self-heal on
    boot; every attempt is logged to the debug console.
    """
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            Base.metadata.create_all(bind=engine)
            sync_database_schema()
            seed_mcp_templates()
            bootstrap_superuser()
            # One-time RFC 7591 dynamic client registration for the Mercury
            # template (public PKCE client). Idempotent (skips the network
            # call when the row exists) and failure-tolerant: the template
            # still seeds and its authorize 503s until a boot registers — a
            # DCR failure must NEVER crash boot. The base URL comes from
            # oauth_base_url() (canonical by default, overridable via
            # MCP_OAUTH_BASE_URL) - the same source the authorize URL and
            # callback exchange use, so the registered redirect_uris entry
            # is exactly the callback the sign-in flow presents.
            try:
                from api.mcp_oauth import ensure_mercury_client_registration, oauth_base_url
                ensure_mercury_client_registration(oauth_base_url())
            except Exception as e:
                logger.warning(
                    f"Mercury DCR at boot failed (non-fatal): "
                    f"{e.__class__.__name__}: {str(e).splitlines()[0] if str(e) else e}"
                )
            logger.info("Database initialized and synchronized.")
            _log_boot_data_summary()
            return
        except Exception as e:
            last_err = e
            logger.warning(
                f"Database not ready (attempt {attempt}/{max_attempts}): "
                f"{e.__class__.__name__}: {str(e).splitlines()[0] if str(e) else e}"
            )
            if attempt < max_attempts:
                time.sleep(delay_s)
    logger.error(f"Critical error initializing database after {max_attempts} attempts: {last_err}")


try:
    _init_database_with_retry()
except Exception as e:
    logger.error(f"Critical error initializing database: {e}")

# MCP endpoints (Phase 5: HappyFox template #1). Absolute import (never relative):
# Uvicorn runs this module top-level.
from api import mcp_bridge, mcp_oauth_inbound, mcp_stream  # noqa: E402  (mcp_stream: native MCP endpoint /api/mcp/mcp)
from api.mcp_endpoints import router as mcp_router  # noqa: E402

app = FastAPI(title="Eepy Host API")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Application lifecycle: sweep orphaned sidecars from the last boot,
    start the MCP sidecar idle-reaper, tear down live sidecars on shutdown."""
    import asyncio

    # Surface a missing Docker socket mount AT BOOT instead of on the user's
    # first 'Run live test' click: Portainer stacks created from an older
    # compose file have no /var/run/docker.sock bind mount on the backend,
    # in which case sidecar spawning can never succeed.
    daemon_ok, daemon_detail = await asyncio.to_thread(mcp_bridge.check_docker_daemon)
    if daemon_ok:
        logger.info(f"mcp-bridge: docker daemon {daemon_detail}")
    else:
        logger.error(
            f"mcp-bridge: Docker daemon NOT reachable - MCP sidecars will fail on every "
            f"tool call until this is fixed. {daemon_detail}"
        )

    # Boot reconciliation: every mcp_sidecars row is a leftover sidecar still
    # holding a user's decrypted credentials in their env (OOM kill, kill -9,
    # host reboot, Portainer remove). Remove it; the next request re-spawns.
    await asyncio.to_thread(mcp_bridge.sweep_orphan_sidecars)
    mcp_bridge.ensure_reaper_started()
    # The MCP streamable-HTTP session manager must be running for the duration
    # of the app (its task group handles /api/mcp/mcp requests).
    async with mcp_stream.session_manager.run():
        try:
            yield
        finally:
            # Blocking Docker/proc teardown must not stall the event loop even
            # at shutdown time.
            await asyncio.to_thread(mcp_bridge.shutdown_all_instances)


app.router.lifespan_context = _lifespan

# --- RATE LIMITING ---
# Brute-force protection for credential endpoints. In-memory limiter (single
# backend process); keyed by client IP. Behind a reverse proxy every client
# appears as the proxy's IP — which would make the 10/min login limit GLOBAL
# (one attacker DoSes every user's login) — so when the direct peer is a
# trusted proxy (TRUSTED_PROXY_IPS, comma-separated env) the key comes from
# the leftmost X-Forwarded-For entry instead. Unset = old behavior (socket IP).
_TRUSTED_PROXY_IPS = {ip.strip() for ip in os.getenv("TRUSTED_PROXY_IPS", "").split(",") if ip.strip()}


def rate_limit_key(request: Request) -> str:
    client = request.client
    if client and client.host in _TRUSTED_PROXY_IPS:
        xff = request.headers.get("x-forwarded-for", "")
        first = xff.split(",")[0].strip() if xff else ""
        if first:
            return first
    return get_remote_address(request)


limiter = Limiter(key_func=rate_limit_key)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# The inbound MCP OAuth AS surface (api/mcp_oauth_inbound.py) must be bound
# BEFORE mcp_router: that router ends with the /api/mcp/{template_id}/
# {tool_name} two-segment catch-all (mcp_proxy_alias), which would shadow
# the static /api/mcp/oauth/* and /api/mcp/.well-known/* routes with a 401.
app.include_router(mcp_oauth_inbound.router)


@app.get("/api/mcp/.well-known/oauth-protected-resource")
def mcp_oauth_prm():
    """RFC 9728 protected-resource metadata for the MCP endpoint (the
    document the endpoint's 401 WWW-Authenticate names)."""
    return mcp_oauth_inbound.protected_resource_metadata()


@app.get("/.well-known/oauth-protected-resource/api/mcp/mcp")
def mcp_oauth_prm_path_form():
    """RFC 9728 path-suffix well-known form (same document)."""
    return mcp_oauth_inbound.protected_resource_metadata()


@app.get("/.well-known/oauth-authorization-server")
def mcp_oauth_as_metadata():
    """RFC 8414 authorization-server metadata for the inbound MCP OAuth
    flow (Gemini / Claude Desktop / Cursor connecting to /api/mcp/mcp)."""
    return mcp_oauth_inbound.authorization_server_metadata()


# Mount the MCP integration router (Phase 5: HappyFox template #1) LAST
# among the /api/mcp/ routers: its two-segment catch-all alias (bound last
# inside the module) must not shadow the static routes above.
app.include_router(mcp_router)

# Native MCP endpoint (AI Platform connector): an ASGI middleware intercepts
# /api/mcp/mcp BEFORE routing (the MCP streamable-HTTP manager is not a
# FastAPI route). Added before the CORS middleware below so CORS stays
# OUTERMOST and MCP responses carry the normal CORS headers.
app.add_middleware(mcp_stream.MCPStreamAuthMiddleware, manager=mcp_stream.session_manager)

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning(f"Validation error on {request.url.path}: {exc.errors() if callable(getattr(exc, 'errors', None)) else exc.errors}")
    errors = exc.errors() if callable(getattr(exc, "errors", None)) else exc.errors
    first_error = errors[0] if errors else {"msg": "Invalid request data"}
    return JSONResponse(
        status_code=422,
        content={"detail": first_error.get("msg", "Validation failed")},
    )

# CORS: browser-based clients (notably Open WebUI, which fetches the spec AND
# calls the proxy from its own origin) send preflights from whatever domain the
# user self-hosts them on. Default to allowing ALL origins: the API is
# Bearer-token authenticated only (no cookie sessions), so a wildcard origin
# cannot leak cross-origin data — the token itself is the security boundary.
# Operators can pin an exact comma-separated origin list via CORS_ORIGINS; an
# explicit list re-enables credentials mode for those origins.
_cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if not _cors_origins:
    _cors_origins = ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- REQUEST BODY SIZE CAP ---
# Starlette buffers whole request bodies in memory, and /auth/* is
# UNAUTHENTICATED: without a cap a single giant JSON body could spike process
# memory (OOM DoS). Bodies declaring a Content-Length over the cap are
# rejected with 413 before routing. Chunked / under-declared bodies are the
# reverse proxy's job — set a body cap there too. Added LAST (Starlette:
# last-added is outermost) so an oversized body never reaches CORS or routing.
MAX_REQUEST_BODY_BYTES = int(os.getenv("EEPY_MAX_REQUEST_BODY_MB", "8")) * 1024 * 1024


class RequestBodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            content_length = headers.get(b"content-length")
            if content_length is not None:
                try:
                    if int(content_length) > MAX_REQUEST_BODY_BYTES:
                        body = b'{"detail": "Request body too large."}'
                        await send({
                            "type": "http.response.start",
                            "status": 413,
                            "headers": [[b"content-type", b"application/json"],
                                        [b"content-length", str(len(body)).encode()]],
                        })
                        await send({"type": "http.response.body", "body": body})
                        return
                except ValueError:
                    pass  # malformed header: let normal routing handle it
        await self.app(scope, receive, send)


app.add_middleware(RequestBodyLimitMiddleware)

# NOTE: sync `def` on purpose — FastAPI runs these in the threadpool, so the
# JWT decode + DB lookup never block the event loop. (Async endpoints below
# that only do sync work have the same problem and must stay sync def too.)
def get_current_user(request: Request, db: Session = Depends(get_db)):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authentication token")

    token = auth_header.split(" ")[1]
    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    username = payload.get("sub")
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user

def get_superuser(current_user: User = Depends(get_current_user)):
    if current_user.role != UserRole.SUPERUSER:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Operation restricted to superusers only")
    return current_user

# ---------------------------------------------------------------------------
# Shared account teardown — ONE implementation, two callers:
#   DELETE /superuser/users/{user_id}  (superuser removes someone else)
#   POST   /auth/delete-account        (a user removes their own account)
# Keeping the sequence in a single place means a new user-owned table can never
# be orphaned by one of the two paths.
# ---------------------------------------------------------------------------
def purge_user_data(db: Session, user: User) -> None:
    """Delete EVERY row one account owns, then the account itself.

    Order matters:
      1. Live sidecars FIRST — a running sidecar holds the user's DECRYPTED
         credentials in its process env, so it must not outlive the account
         (same standard as the per-config delete route in
         api/mcp_endpoints.py). Killed per the user's own config templates.
      2. Then the durable rows (template requests, sidecar tracking, tool
         keys, MCP configs) and finally the User row, in one commit.

    Avatar: there is nothing to unlink. POST /user/avatar stores the picture as
    a base64 data-URI in the `users.profile_picture` column — a column ON the
    user row, never a file on disk — so the avatar disappears with the row.

    Raises whatever the database raises; the callers own the rollback and the
    500 mapping so each route keeps its own message. Nothing is logged here:
    the caller that knows the actor writes the log line.
    """
    from models.mcp_models import (
        MCPOAuthRefreshToken,
        MCPPlatformConnection,
        MCPSidecar,
        MCPTemplateRequest,
        MCPUsageEvent,
        MCPUserToolKey,
        UserMCPConfig,
    )

    for cfg in db.query(UserMCPConfig).filter(UserMCPConfig.owner_id == user.id).all():
        mcp_bridge.kill_instances_for_user(user.id, cfg.template_name)
    db.query(MCPTemplateRequest).filter(MCPTemplateRequest.requester_id == user.id).delete(synchronize_session=False)
    db.query(MCPSidecar).filter(MCPSidecar.owner_id == user.id).delete(synchronize_session=False)
    db.query(MCPOAuthRefreshToken).filter(MCPOAuthRefreshToken.user_id == user.id).delete(synchronize_session=False)
    # Metering rows first: their user_id FK is ON DELETE CASCADE, but an explicit
    # delete is what actually clears them on engines that do not enforce FKs
    # (and it keeps this helper the ONE place that knows what an account owns).
    db.query(MCPUsageEvent).filter(MCPUsageEvent.user_id == user.id).delete(synchronize_session=False)
    db.query(MCPUserToolKey).filter(MCPUserToolKey.owner_id == user.id).delete(synchronize_session=False)
    db.query(UserMCPConfig).filter(UserMCPConfig.owner_id == user.id).delete(synchronize_session=False)
    db.query(MCPPlatformConnection).filter(MCPPlatformConnection.user_id == user.id).delete(synchronize_session=False)
    db.delete(user)
    db.commit()

@app.get("/")
def root():
    return {"status": "online", "message": "Welcome to Eepy Host API. Stay cozy."}

@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "healthy", "database": "connected"}
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        # Fixed error string: the DB error embeds host/port/db/user and the
        # route is unauthenticated (the detail stays in the log line above).
        return {"status": "unhealthy", "database": "disconnected"}

@app.post("/auth/signup")
@limiter.limit("5/hour")
def signup(
    request: Request,
    user_in: UserCreate,
    db: Session = Depends(get_db),
):
    try:
        logger.info(f"Signup request received for user: {user_in.username}")
        # Case-insensitive uniqueness for BOTH username and email: "User123"
        # and "user123" are the same identity (clash), and email is
        # conventionally case-insensitive as well.
        existing_user = db.query(User).filter(
            (func.lower(User.username) == user_in.username.lower())
            | (func.lower(User.email) == user_in.email.lower())
        ).first()
        if existing_user:
            # Generic message: the specific cause stays in the server log,
            # not the response (a distinct 400 body here lets an
            # unauthenticated client enumerate registered usernames/emails,
            # while /auth/login stays enumeration-resistant).
            logger.info(f"Signup rejected: username or email already registered (username={user_in.username})")
            raise HTTPException(status_code=400, detail="Could not create the account. Please try again.")

        # SECURITY: role is NOT accepted from the client. Every account starts
        # as USER; superuser status comes only from the SUPERUSER_USERNAME
        # bootstrap or an admin role change (see /superuser/* endpoints).
        new_user = User(
            username=user_in.username,
            email=user_in.email,
            hashed_password=get_password_hash(user_in.password[:72]),
            role=UserRole.USER,
        )
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        logger.info(f"New user created: {user_in.username}")
        return {"message": "Account created successfully", "user_id": new_user.id}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unexpected error during signup")
        raise HTTPException(status_code=500, detail="Internal server error") from None

@app.post("/auth/login")
@limiter.limit("10/minute")
def login(
    request: Request,
    credentials: UserLogin,
    db: Session = Depends(get_db),
):
    try:
        # The identifier may be the username OR the account's email address;
        # both are matched case-insensitively. The logged copy has control
        # characters replaced: the line lands in the Debug Log console that
        # the superuser page renders, and a multi-line identifier would
        # otherwise forge console lines (the lookup below uses the raw
        # value, unchanged).
        safe_identifier = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in credentials.username)
        logger.info(f"Login request received for identifier: {safe_identifier}")
        identifier = credentials.username
        user = db.query(User).filter(
            (func.lower(User.username) == identifier.lower())
            | (func.lower(User.email) == identifier.lower())
        ).first()
        # Always run bcrypt on a dummy hash when the user does not exist so
        # response timing does not reveal which usernames are registered.
        # The message deliberately does not say WHICH part was wrong (no user
        # enumeration) but does state that username or email is accepted.
        invalid_detail = "Invalid credentials. You can sign in with your username or email address."
        if not user:
            verify_password(credentials.password[:72], DUMMY_HASH)
            raise HTTPException(status_code=401, detail=invalid_detail)
        if not verify_password(credentials.password[:72], user.hashed_password):
            raise HTTPException(status_code=401, detail=invalid_detail)
        # Opportunity to promote the configured initial superuser if their
        # account only existed after the last boot (see bootstrap_superuser).
        # Cheap: one string comparison, write only on the rare promotion.
        if (
            os.getenv("SUPERUSER_USERNAME", "").strip().lower() == user.username.lower()
            and user.role != UserRole.SUPERUSER
        ):
            user.role = UserRole.SUPERUSER
            db.commit()
            logger.info(f"Promoted {user.username} to superuser at login (SUPERUSER_USERNAME).")
        token = create_access_token({"sub": user.username, "role": user.role})
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": {"username": user.username, "role": user.role, "email": user.email, "full_name": user.full_name}
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unexpected error during login")
        raise HTTPException(status_code=500, detail="Internal server error") from None

class AccountDeleteIn(BaseModel):
    """Body for POST /auth/delete-account: re-entered password + typed confirmation."""

    password: str
    confirm: str


@app.post("/auth/delete-account")
def delete_own_account(
    body: AccountDeleteIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete the CALLER's own account and every row it owns.

    SESSION JWT ONLY. This route deliberately uses `get_current_user` and NOT
    the `get_current_user_or_key` dependency the proxy / connection-test routes
    use: a Tool API Key (eekey_...) is a tool-surface credential that lives in
    Open WebUI and MCP client configs, and it must never be able to erase an
    account. `get_current_user` accepts nothing but a signed session JWT, so an
    eekey bearer is rejected here before the body is even looked at.

    Re-authentication: `password` is re-checked with the SAME bcrypt comparison
    the login route uses (wrong password -> 401; the account always exists here
    because the JWT resolved it, so there is nothing to enumerate), and
    `confirm` must equal the literal "DELETE" (case-sensitive, else 422) so the
    deletion is always a deliberate act.

    Superusers are refused (400): the admin delete path needs at least one
    superuser, so letting one erase their own account from here could orphan it.

    JWT invalidation: there is NO token blacklist. The JWT stays signed and
    unexpired, but every authenticated route resolves the caller by looking the
    token's `sub` up in the users table — once this row is gone that lookup
    fails and the token is rejected everywhere. That failed lookup IS the
    invalidation mechanism. Clients should still drop their stored token on
    success (the dashboard does).

    Avatar: stored as a base64 data-URI in the `users.profile_picture` column
    (see POST /user/avatar), i.e. a column ON the user row rather than a file on
    disk — so it is removed together with the row and there is nothing to
    unlink.
    """
    if body.confirm != "DELETE":
        raise HTTPException(status_code=422, detail="Confirmation text must be exactly DELETE.")
    if current_user.role == UserRole.SUPERUSER:
        raise HTTPException(status_code=400, detail="Superuser accounts cannot delete their own account.")
    if not verify_password(body.password[:72], current_user.hashed_password):
        raise HTTPException(status_code=401, detail="Incorrect password.")

    # Captured before the purge: the row (and its ORM object) is gone after it.
    user_id = current_user.id
    try:
        # Same shared teardown the superuser delete route uses.
        purge_user_data(db, current_user)
    except Exception:
        db.rollback()
        logger.exception(f"Account self-deletion failed for user {user_id}")
        raise HTTPException(status_code=500, detail="Account deletion failed during cleanup; the account was not deleted.") from None
    # ONE line, the user id and nothing else — no username, no email.
    logger.info(f"Account deleted by its owner: user_id={user_id}")
    return {"message": "Account deleted."}

@app.get("/user/profile")
def get_profile(current_user: User = Depends(get_current_user)):
    return {"full_name": current_user.full_name, "email": current_user.email, "profile_picture": current_user.profile_picture, "username": current_user.username, "is_premium": bool(current_user.is_premium)}

class ProfileUpdateIn(BaseModel):
    full_name: str | None = None


@app.patch("/user/profile")
def update_profile(body: ProfileUpdateIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        if body.full_name is not None:
            current_user.full_name = body.full_name[:255]
            db.commit()
            db.refresh(current_user)
        return {"message": "Profile updated successfully", "full_name": current_user.full_name}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating profile: {e}")
        raise HTTPException(status_code=500, detail="Failed to update profile") from e

@app.post("/user/avatar")
def upload_avatar(file: UploadFile = File(...), current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        logger.info(f"Avatar upload started for user: {current_user.username}")
        if file.content_type not in ALLOWED_AVATAR_CONTENT_TYPES:
            logger.warning(f"Invalid file type attempted by {current_user.username}: {file.content_type}")
            raise HTTPException(status_code=400, detail="Invalid file type. PNG, JPEG, WebP, or GIF only.")
        # Sync def + file.file (the SpooledTemporaryFile underneath UploadFile):
        # the bounded read runs in the threadpool, never on the event loop.
        # Bounded read: never buffer more than the cap + 1 byte, then reject
        # oversized uploads before they touch the database.
        contents = file.file.read(MAX_AVATAR_BYTES + 1)
        if len(contents) > MAX_AVATAR_BYTES:
            logger.warning(f"Oversized avatar rejected for {current_user.username}: {len(contents)} bytes > {MAX_AVATAR_BYTES}")
            raise HTTPException(status_code=413, detail=f"Avatar too large. Maximum size is {MAX_AVATAR_BYTES // (1024 * 1024)} MB.")
        base64_encoded = base64.b64encode(contents).decode('utf-8')
        logger.info(f"Encoded image for {current_user.username} to Base64 string of length {len(base64_encoded)} bytes")
        data_uri = f"data:{file.content_type};base64,{base64_encoded}"
        current_user.profile_picture = data_uri
        db.commit()
        db.refresh(current_user)
        logger.info(f"Avatar successfully persisted to database for {current_user.username}.")
        return {"message": "Avatar uploaded successfully", "profile_picture": data_uri}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Unexpected error uploading avatar for {current_user.username}")
        raise HTTPException(status_code=500, detail="Failed to upload avatar") from e

@app.get("/superuser/system-usage")
def get_system_usage(
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """System usage (superuser): eepy platform containers + every user's
    spawned MCP sidecars with CPU / RAM / network. Data source = the system
    settings row (Portainer / Arcane), falling back to the superuser's own
    Portainer connection (see api/system_usage.py)."""
    from api import system_usage

    return system_usage.fetch_usage(db, superuser)


@app.get("/user/sidecars")
def get_user_sidecars(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Per-user sidecar status (any authenticated user): the sidecars the
    user spawned, with the same stats row shape as the superuser's System
    Usage page. Scoped server-side to owner_id = the caller; platform
    containers and other users' sidecars are never included (the data
    source is the platform's - see api/system_usage.fetch_user_sidecars)."""
    from api import system_usage

    return system_usage.fetch_user_sidecars(db, current_user)


class SystemSettingsIn(BaseModel):
    backend: str | None = None  # "portainer" | "arcane"
    portainer_url: str | None = None
    portainer_api_key: str | None = None  # Fernet-encrypted on save; blank = keep
    portainer_tls_verify: bool | None = None
    arcane_url: str | None = None
    arcane_api_key: str | None = None  # Fernet-encrypted on save; blank = keep
    environment_id: str | int | None = None  # string env id (ints stored stringified); None = auto


@app.get("/superuser/system-settings")
def get_system_settings(
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """System data source config (superuser): the single system_settings row.
    API keys are never returned - only the *_api_key_set booleans."""
    from api import system_settings

    return system_settings.get_settings(db)


@app.put("/superuser/system-settings")
def put_system_settings(
    body: SystemSettingsIn,
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """Upsert the system data source config (superuser). Blank url/key =
    keep the stored value; the ACTIVE backend must end up with both."""
    from api import system_settings

    return system_settings.put_settings(db, body.model_dump())


@app.post("/superuser/system-settings/test")
def test_system_settings(
    body: SystemSettingsIn,
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """Probe the (form-provided or stored) Portainer / Arcane connection and
    return its visible environments (the dropdown options). Always 200 with
    {"ok": ...} - never a 5xx from this route."""
    from api import system_settings

    return system_settings.test_settings(db, body.model_dump())


@app.get("/superuser/users", response_model=list[dict])
def list_all_users(superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    users = db.query(User).all()
    return [{"id": u.id, "username": u.username, "email": u.email, "full_name": u.full_name, "role": u.role, "total_requests": u.total_requests, "created_at": u.created_at} for u in users]

@app.get("/superuser/logs")
def get_system_logs(superuser: User = Depends(get_superuser)):
    return list(memory_handler.buffer)

@app.patch("/superuser/users/{user_id}/role")
def update_user_role(user_id: int, role: str, superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    try:
        new_role = UserRole(role)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid role specified") from None
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.role = new_role
    db.commit()
    logger.info(f"Superuser {superuser.username} updated user {user.username} role to {role}")
    return {"message": f"User {user.username} role updated to {role}"}

# ---------------------------------------------------------------------------
# Superuser: the premium flag on an account. A LABEL, not a gate (the same
# posture as the library cards' premium ribbon, DESIGN.md section 2) - nothing
# in an access path reads it. It rides the Admin Panel's merged "User Directory
# and Usage History" section: the chip on the directory row + the toggle inside
# the usage drill-down. The body is OPTIONAL and means "set premium" (so a
# bare curl works); the drill-down toggle always sends the wanted state
# explicitly, so the route never blind-flips.
# Plain sync def: the write runs in the threadpool (Critical Nuance #5).
# ---------------------------------------------------------------------------
class PremiumFlagIn(BaseModel):
    is_premium: bool = True

@app.post("/superuser/users/{user_id}/premium")
def set_user_premium(user_id: int, body: PremiumFlagIn | None = None, superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.is_premium = True if body is None else bool(body.is_premium)
    db.commit()
    db.refresh(user)
    logger.info(
        f"Superuser {superuser.username} marked user {user.username} premium={user.is_premium}"
    )
    return {"user_id": user.id, "username": user.username, "is_premium": bool(user.is_premium)}

@app.post("/superuser/users/{user_id}/password")
def reset_user_password(user_id: int, body: PasswordResetIn, superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    # SECURITY: password arrives in the JSON body, never the URL query string
    # (query strings end up in access logs, proxy logs, and browser history).
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.hashed_password = get_password_hash(body.password[:72])
    db.commit()
    logger.info(f"Superuser {superuser.username} reset password for user {user.username}")
    return {"message": f"Password for {user.username} has been reset successfully"}

@app.delete("/superuser/users/{user_id}")
def delete_user_by_admin(user_id: int, superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    target_user = db.query(User).filter(User.id == user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    if target_user.id == superuser.id:
        raise HTTPException(status_code=400, detail="You cannot delete your own superuser account")
    username = target_user.username
    try:
        # Teardown lives in the shared purge_user_data() so the self-delete
        # route (/auth/delete-account) can never drift from this one.
        purge_user_data(db, target_user)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        logger.exception(f"User deletion failed for user {user_id}")
        raise HTTPException(status_code=500, detail="User deletion failed during integration cleanup; the account was not deleted.") from None
    return {"message": f"User {username} has been removed from the system"}

class AdminUserUpdateIn(BaseModel):
    full_name: str | None = None
    email: str | None = None
    role: str | None = None


@app.patch("/superuser/users/{user_id}/update")
def update_user_details(user_id: int, body: AdminUserUpdateIn, superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        if body.full_name is not None:
            user.full_name = body.full_name[:255]
        if body.email is not None:
            if "@" not in body.email:
                raise HTTPException(status_code=400, detail="Invalid email")
            user.email = body.email
        if body.role is not None:
            try:
                user.role = UserRole(body.role)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid role specified") from None
        db.commit()
        db.refresh(user)
        return {"message": "User updated successfully", "user": user.username}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Admin update error: {e}")
        raise HTTPException(status_code=500, detail="Failed to update user") from e


# ---------------------------------------------------------------------------
# Superuser: per-user historical usage (Admin Panel). Lifetime aggregates +
# a 90-day daily chart, read at request time off the raw mcp_usage_events
# rows (api/mcp_endpoints.admin_usage_*). Role enforcement is HERE (the
# get_superuser dependency, like every other /superuser/* route) - the
# frontend gating on the Admin Panel tab is cosmetic only.
# ---------------------------------------------------------------------------

@app.get("/superuser/usage/users")
def superuser_usage_users(superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    """Admin Panel usage table: ONE row per user with LIFETIME aggregates
    (calls, responses, errors, error_rate, last_used) off the metering rows.
    Plain sync def: the DB aggregation runs in the threadpool (Critical
    Nuance #5)."""
    from api.mcp_endpoints import admin_usage_overview

    return admin_usage_overview(db)


@app.get("/superuser/usage/users/{user_id}")
def superuser_usage_user_detail(user_id: int, superuser: User = Depends(get_superuser), db: Session = Depends(get_db)):
    """Admin Panel drill-down for ONE user: lifetime totals, per-template
    breakdown, per-tool top list and the zero-filled 90-day daily calls
    series (the end-user 30-day card window is untouched)."""
    from api.mcp_endpoints import admin_usage_user_detail

    detail = admin_usage_user_detail(db, user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="User not found")
    return detail


# ---------------------------------------------------------------------------
# Superuser: MCP template runtime management (modular sidecar integrations)
# ---------------------------------------------------------------------------
class TemplateRuntimeIn(BaseModel):
    runtime: str | None = None  # "native" | "mcp-server"
    runtime_config: dict | None = None  # sidecar spec (image/command/env_mapping/...)
    approved_by_admin: bool | None = None
    enabled_global: bool | None = None


@app.patch("/superuser/mcp/templates/{template_id}/runtime")
def update_mcp_template_runtime(
    template_id: str,
    body: TemplateRuntimeIn,
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """Register/update the sidecar spec for an integration.

    `runtime_config` never contains secrets -- only template-level static
    config (image, command, env mapping, endpoint, test_tool). User secrets
    come from each user's encrypted config and are injected per sidecar.
    """
    template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    if not template:
        raise HTTPException(status_code=404, detail=f"Template '{template_id}' not found.")
    if body.runtime is not None:
        if body.runtime not in ("native", "mcp-server"):
            raise HTTPException(status_code=400, detail="runtime must be 'native' or 'mcp-server'.")
        template.runtime = body.runtime
    if body.runtime_config is not None:
        template.runtime_config = body.runtime_config
    if body.approved_by_admin is not None:
        template.approved_by_admin = body.approved_by_admin
    if body.enabled_global is not None:
        template.enabled_global = body.enabled_global
    db.commit()
    logger.info(f"Superuser {superuser.username} updated runtime for template '{template_id}'")
    return {"status": "updated", "template_id": template_id, "runtime": template.runtime}


class TemplateDiscoveryOut(BaseModel):
    id: str
    name: str
    runtime: str
    tool_count: int
    tools_discovered_at: str | None


@app.get("/superuser/mcp/templates", response_model=list[TemplateDiscoveryOut])
def list_mcp_template_discovery(
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """Discovery state for every approved template (superuser dashboard).

    The unified OpenAPI spec is built from discovered_tools; a template with
    tool_count=0 is serving name-only UNTYPED tools, so Open WebUI presents
    them as parameter-less and argument-taking tools fail upstream with
    'Field required'. The dashboard shows this state so discovery is never
    silently skipped again.
    """
    rows = (
        db.query(MCPTemplate)
        .filter(MCPTemplate.approved_by_admin == True)  # noqa: E712
        .order_by(MCPTemplate.name)
        .all()
    )
    out: list[dict] = []
    for t in rows:
        tools = [x for x in (t.discovered_tools or []) if isinstance(x, dict) and x.get("name")]
        out.append({
            "id": t.id,
            "name": t.name,
            "runtime": t.runtime,
            "tool_count": len(tools),
            "tools_discovered_at": t.tools_discovered_at.isoformat() if t.tools_discovered_at else None,
        })
    return out


def _refresh_per_connection_captures(db: Session, template_id: str) -> int:
    """Clear every config row's PER-CONNECTION capture for a template (the
    ``?refresh_rows=true`` lever of the superuser discover route) and return
    how many rows it touched.

    F28: a plain sync helper ON PURPOSE. This is a bulk UPDATE over every row
    of the template plus the commit - sync SQLAlchemy work that scales with the
    user base - and the route that calls it is ``async def`` (it awaits the
    sidecar capture), so it MUST be reached through ``asyncio.to_thread``.
    Inline it blocks the event loop for its whole duration on the very route
    that just spent seconds spawning a sidecar (Critical Nuance #5). Guarded by
    tests/test_event_loop.py::test_superuser_discover_bulk_update_is_offloaded.
    """
    cleared = (
        db.query(mcp_models.UserMCPConfig)
        .filter(mcp_models.UserMCPConfig.template_name == template_id)
        .update(
            {
                mcp_models.UserMCPConfig.discovered_tools_json: None,
                mcp_models.UserMCPConfig.tools_captured_at: None,
                mcp_models.UserMCPConfig.discovery_failed: None,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    return cleared


@app.post("/superuser/mcp/templates/{template_id}/discover")
async def discover_mcp_tools(
    template_id: str,
    refresh_rows: bool = Query(
        False,
        description=(
            "Also clear the PER-CONNECTION captures for this template so every "
            "existing connection falls back to the new official capture (F22)."
        ),
    ),
    superuser: User = Depends(get_superuser),
    db: Session = Depends(get_db),
):
    """Run tools/list against the template's sidecar using the superuser's OWN
    stored credentials for that template, and store the result on the row.

    This is what makes a new upstream-repo integration appear in the unified
    OpenAPI spec (and dashboard) with zero backend code: the upstream repo's
    author owns the tool definitions; we just capture them. The sidecar is
    ephemeral and is torn down immediately after discovery.

    The capture itself is the SAME helper the per-user, per-instance
    POST /api/mcp/config/{template_id}/discover route calls
    (api.mcp_endpoints.capture_tools_for_config) - one implementation, two
    entry points.

    PROPAGATION (F22): what is stored here is the OFFICIAL capture - the
    FALLBACK schema for connections whose own row carries no capture. A row
    that captured its own tools/list keeps that capture, so this route alone
    does not change what those connections can call. ``?refresh_rows=true`` is
    the operator lever for that: after the new official capture is stored it
    clears every row's per-connection capture for the template, so all of them
    fall back to it (their next register / auto-capture re-freezes their own).
    The response reports how many rows that cleared.
    """
    from api.mcp_endpoints import capture_tools_for_config

    template = db.query(MCPTemplate).filter(MCPTemplate.id == template_id).first()
    if not template:
        raise HTTPException(status_code=404, detail=f"Template '{template_id}' not found.")
    if template.runtime != "mcp-server":
        raise HTTPException(status_code=400, detail="Template does not use the mcp-server runtime.")

    # The superuser's OWN config for the template: the UNKEYED (primary) row
    # first, the same preference every other resolver uses.
    #
    # DIRECTION (read this before "fixing" it): the sort key is the BOOLEAN
    # `instance_key IS NULL`, which is TRUE for the UNKEYED row and FALSE for a
    # keyed one - and `ORDER BY <bool> DESC` puts TRUE first (PostgreSQL and
    # SQLite agree). So DESC is what prefers the primary; ASC would put a keyed
    # row FIRST and publish that instance's upstream schema as everyone's
    # official default. Pinned by
    # tests/test_mcp_multi_instance.py::test_superuser_official_capture_
    # resolves_the_unkeyed_row (a backdated keyed row must still lose).
    cfg_row = (
        db.query(mcp_models.UserMCPConfig)
        .filter(mcp_models.UserMCPConfig.owner_id == superuser.id,
                mcp_models.UserMCPConfig.template_name == template_id,
                mcp_models.UserMCPConfig.is_active == True)  # noqa: E712
        .order_by(mcp_models.UserMCPConfig.instance_key.is_(None).desc(),
                  mcp_models.UserMCPConfig.created_at.asc(),
                  mcp_models.UserMCPConfig.id.asc())
        .first()
    )
    if not cfg_row:
        raise HTTPException(
            status_code=400,
            detail=f"You must first connect to '{template_id}' with your own account "
                   f"(dashboard > Connect) before discovering its tools.",
        )

    # per_row=False (F6): the superuser route keeps writing the TEMPLATE row -
    # the official capture every user's spec falls back to - not the caller's
    # own config row (the user-facing discover route writes that one).
    result = await capture_tools_for_config(db, superuser, template, cfg_row, per_row=False)

    # F22: the operator lever, AFTER the new official capture is stored (a
    # failed capture must not invalidate anything).
    cleared = 0
    if refresh_rows:
        import asyncio

        # F28: off the event loop - the bulk UPDATE + commit is sync DB work in
        # an async route (Critical Nuance #5), the same offload the capture
        # commit uses in api.mcp_endpoints.capture_tools_for_config.
        cleared = await asyncio.to_thread(
            _refresh_per_connection_captures, db, template_id)
        logger.info(
            f"Superuser {superuser.username} refreshed per-connection captures for "
            f"'{template_id}' ({cleared} row captures cleared -> official capture in force)"
        )
    return {
        "template_id": template_id,
        "tool_count": result["tool_count"],
        "tools": result["tools"],
        "rows_refreshed": cleared,
    }
