<p align="center">
  <img src="assets/images/eepy-chan.png" alt="Eepy-chan — the Eepy Host logo" width="640" />
</p>

<p align="center">
  <strong>The managed MCP gateway.</strong><br/>
  A unified platform that connects AI agents to external tools and services —<br/>
  without containers, without credential sprawl, without operational overhead.
</p>

<p align="center">
  <img alt="Frontend" src="https://img.shields.io/badge/Frontend-Next.js_15-38bdf8?logo=next.js&logoColor=white" />
  <img alt="Backend" src="https://img.shields.io/badge/Backend-FastAPI-009688?logo=fastapi&logoColor=white" />
  <img alt="Database" src="https://img.shields.io/badge/Database-PostgreSQL-336791?logo=postgresql&logoColor=white" />
  <img alt="Auth" src="https://img.shields.io/badge/Auth-JWT_%2B_bcrypt-4f46e5" />
  <img alt="Encryption" src="https://img.shields.io/badge/Credentials-Fernet_encrypted_0f9d58" />
  <img alt="License" src="https://img.shields.io/badge/License-Proprietary-lightgrey" />
  <img alt="CI" src="https://github.com/Kulik-Labs-Development/Eepy-Host/actions/workflows/ci.yml/badge.svg" />
</p>

---

## What is Eepy Host?

Eepy Host is a **managed integration layer between LLM agents and real-world SaaS APIs**. Instead of having users self-host a Docker container per MCP server — managing networking, credentials, and upgrades for each one — Eepy Host runs a single unified proxy. Users **connect integrations** through a guided wizard; Eepy Host stores their credentials **encrypted at rest**, and routes all agent tool calls through one gateway.

```
┌────────────────┐      ┌──────────────────────────────┐      ┌──────────────────┐
│ LLM Agent /    │      │          Eepy Host           │      │  External SaaS   │
│ Open WebUI     │ ───► │  /api/mcp/proxy/{id}/*       │ ───► │  (HappyFox, …)   │
└────────────────┘      │                              │      └──────────────────┘
                        │  · Fernet-encrypted creds    │
                        │  · per-user isolation        │
                        │  · scoped, revocable keys    │
                        └──────────────────────────────┘
```

### Why this design

| | Self-hosted MCP servers | Eepy Host |
|---|---|---|
| **User complexity** | Deploy and maintain one container per integration | Connect an integration in a browser wizard |
| **Resource cost** | N users × M integrations = N×M containers | One shared proxy process |
| **Credential security** | Keys scattered across container environments | Centralized, encrypted at rest in PostgreSQL |
| **Agent setup** | A separate tool connection per integration | **One** Open WebUI tool-server connection for everything |
| **Upgrades & plumbing** | Every user, every container | Once, on the gateway |

## Features

- **Unified authentication portal** — single `/auth` flow for sign-in and sign-up with JWT sessions (PyJWT + bcrypt), plus brute-force rate limiting on `/auth/login` and `/auth/signup`.
- **Role hierarchy** — strict `USER` / `SUPERUSER` roles enforced at the API layer (the frontend is never the source of truth). Superusers manage the organization hub: user directory, role changes, account purging.
- **Integration library** — admin-approved MCP templates with schema-driven connect wizards. Credentials are collected, encrypted server-side (Fernet), and never returned to the client.
- **Unified proxy** — every tool call for every integration flows through `/api/mcp/proxy/{template_id}/{tool}`. Credentials are decrypted in memory for the duration of the request only — never logged, never persisted in plaintext.
- **Live connection testing** — users validate stored credentials against the real upstream API from the dashboard in one click.
- **Modular integration runtime** — integration MCP servers live in their own upstream repos, pulled in as git submodules under `integrations/`. CI builds each submodule into its own sidecar image on every push, and the gateway spawns short-lived, idle-reaped per-user sidecars (subprocess locally, container in production) — updating an integration is a submodule bump, never a backend change.
- **Open WebUI as a single tool server** — one user-scoped, revocable API key + one OpenAPI spec URL covers *every* integration the user has connected, now and in the future. No per-server imports, ever.
- **Inbound MCP OAuth** — OAuth-capable MCP clients (Gemini and the like) connect Eepy from the bare URL: the gateway acts as the authorization server (RFC 9728/8414 discovery, dynamic client registration, PKCE, a backend-served sign-in + consent step, strict refresh rotation).
- **Dashboard** — Overview hub with the AI-provider Connect section (setup wizard, Active Connections, account stats) and the Open WebUI tool-server connection; account & profile management; per-server observability (last used, live tests); organization tools for superusers.

## Design Language

The frontend follows a **"Retro Cozy"** design system — a 16-bit pixel-art
aesthetic: warm, muted, and nostalgic. A deep aubergine-brown night sky, soft
blush and bright-pink accents, earthy sage and amber, cream text. No neon, no
glassmorphism: chunky 2px borders, hard (unblurred) pixel shadows, squared
corners, `steps()` animations, and dithered/scanline textures.

- **Palette** — `night` surfaces (`base`/`deep`/`surface`/`raise`/`border`/`line`)
  with accents `eepy-blush` (primary), `eepy-pink` (highlight), `eepy-sage`
  (success/on), `eepy-amber` (warn/secondary), `eepy-lilac` (tertiary),
  `eepy-ember` (danger), and a warm cream `ink` text scale. Defined in
  [`frontend/tailwind.config.js`](frontend/tailwind.config.js).
- **Type** — three fonts via `next/font`: **Pixelify Sans** (`font-pixel`,
  headings/buttons/nav), **VT323** (`font-console`, logs, code, URLs — keep
  ≥13px), **Nunito** (`font-body`, prose).
- **Components** — reuse the classes in
  [`frontend/app/globals.css`](frontend/app/globals.css) instead of
  re-deriving: `.panel` / `.well` / `.card` surfaces, `.btn`
  (`.btn-blush|sage|amber|ghost|danger`), `.btn-icon`, `.input-pixel`,
  `.label-pixel`, `.chip` (tinted variants), `.led` squared status lights,
  `.pixel-caps` corner rivets, `.tex-dither` / `.tex-bands` textures,
  `.text-px` hard text shadows, `.lift` stepped hover.
- **Brand marks** — Eepy-chan (`assets/images/eepy-chan.png`) is the brand
  face: the landing-page hero and the README logo. The sleepy pixel zzz
  (`frontend/public/favicon.png`, rendered by `src/components/ZzzLogo`) is
  the favicon and the small in-UI mark; the shared `CozyBackdrop` renders
  the banded night sky with twinkling pixel stars behind every page.

Keep it consistent: when adding UI, pick from the existing tokens and
component classes. The full ruleset for agents lives in
[AGENTS.md](AGENTS.md) ("Retro Cozy" design system).

## Built-in Integrations

The library holds thirty admin-approved templates, all browsable in the
dashboard's MCP library. Two shapes:

- **Sidecar integrations** — upstream MCP servers we import as git submodules
  under `integrations/`, build into our own sidecar images in CI, and run as
  short-lived per-user sidecars (HappyFox and eBay below, plus Portainer,
  Warden, Proxmox, Tactical RMM, Outlook, Clarity, BookStack, Ghost,
  Backblaze B2, Spotify, Invoice Ninja, Remarkable, TrueNAS, Steam, and
  others).
- **Hosted remote MCPs** — the vendor runs the server; Eepy is the auth and
  routing gateway (Mercury below, plus Uber, X, Zoho, Cloudflare, Home
  Assistant, ElevenLabs, Atlassian, Immich, Google Analytics, and others).

The tool list and behavior of each upstream are maintained by the original
author — follow the link for the full, current list of tools.

| Integration | What it does | Upstream project |
|-------------|--------------|------------------|
| **HappyFox Help Desk** | Read and act on support tickets (triage, reply, update status) via your HappyFox account. | [Glitch3dPenguin/happyfox-mcp](https://github.com/Glitch3dPenguin/happyfox-mcp) |
| **eBay Sell** | 299 tools over eBay's Sell APIs: inventory, orders & fulfillment, promoted listings, seller analytics, messaging — sandbox or production. | [YosefHayim/ebay-mcp](https://github.com/YosefHayim/ebay-mcp) |
| **Mercury Bank** | Read your own Mercury business-banking account (balances, transactions, account activity) through Mercury's hosted remote MCP. | [Mercury MCP docs](https://docs.mercury.com/docs/connecting-mercury-mcp) |

**Connecting to HappyFox** requires three values from your HappyFox account:
**domain**, **API key**, and **auth code** (found in *Settings → API* on your
HappyFox site). Write actions require your confirmation per the upstream spec.

**Connecting to eBay** requires your **Client ID** and **Client Secret** (App
ID / Cert ID from the [eBay Developer
Portal](https://developer.ebay.com/my/keys)) plus an **environment** choice
(`sandbox` or `production`). Optionally, the RuName redirect URI and a user
refresh token unlock the higher rate limits (10k–50k req/day). Unofficial
third-party project — you remain responsible for eBay's API terms.

**Connecting to Mercury Bank** needs no API key or client registration:
users sign in to **their own** Mercury account in the browser (OAuth
authorization code + PKCE). The Eepy gateway registers its OAuth client
with Mercury exactly once — a one-time dynamic client registration at
gateway boot (RFC 7591) — and the exchanged tokens stay encrypted at rest
and refresh automatically (v1 = `read` scope + `offline_access`). Payments
and transfers always require approval in Mercury.

### More on the way

New integrations are added as admin-approved templates imported from their own
upstream repos. Because the Open WebUI export is a single unified spec, new
integrations appear in existing agent connections automatically — no re-import,
no second connection.

## Open WebUI Integration

Eepy Host is designed to be **one** external tool server for your agent, not one per integration:

1. **Create a key** — In the Eepy dashboard, open the **Open WebUI** section on the **Overview** page (it shows your live connection status at a glance) and generate a Tool API Key (`eekey_…`). The plaintext is shown once; only a SHA-256 hash is stored. The key is user-scoped: it unlocks every integration *you* have connected.
2. **Copy the URL** — `https://<your-host>/api/mcp` is what you paste into Open WebUI (leave it exactly as copied — Open WebUI appends `/openapi.json` itself). The spec it fetches is a public, secret-free OpenAPI 3.0 document describing the entire Eepy tool surface (tools namespaced as `/{template}/{tool}`).
3. **Import in Open WebUI** — Settings → Tools → add an external Tool Server → paste the URL from step 2 → Bearer auth with your key. Done.

> **CORS note:** Open WebUI calls the API from *its* browser origin, so the
> backend answers preflights from **any origin by default** (the API is
> Bearer-token authenticated only — no cookie sessions — so a wildcard origin
> cannot leak cross-origin data). Set `CORS_ORIGINS` (comma-separated list) in
> the backend environment to pin exact origins instead.

Security properties of the key:

- Accepted **only** on the MCP proxy and connection-test routes — it cannot touch account, billing, or admin endpoints.
- Every call additionally requires that the key's owner has an *active connection* to the requested integration (otherwise `404`), so a leaked key can never reach an integration its owner hasn't connected.
- Revocable from the dashboard at any time; the next call with a revoked key fails with `401`.

## Getting Started

### Prerequisites

- Docker and Docker Compose (production)
- For local development: Python 3.12+, Node.js 18+, a PostgreSQL 15 instance (or let Compose provide it)

### Option 1 — Docker Compose

```bash
git clone --recurse-submodules https://github.com/Kulik-Labs-Development/Eepy-Host.git
cd Eepy-Host/deploy
cp stack.env.example stack.env
# edit stack.env: set a strong SECRET_KEY and generate a Fernet key:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
docker compose --env-file stack.env up -d
```

> **Portainer:** import `deploy/docker-compose.yml` as a stack from the
> repository (or paste its contents) and paste the contents of your filled-in
> `stack.env` into the **Environment** section of the stack editor. The file is
> intentionally named `stack.env` — not `.env` — to keep it obvious which
> secrets belong to the stack.
>
> **Note on MCP sidecar containers:** when users' integrations run as
> containerized MCP servers, the backend spawns short-lived, loopback-only
> sidecar containers on demand (named `eepy-mcp-*`, labelled
> `eepy-host.sidecar=true`). They are idle-reaped (default 5 min) and are
> **auto-cleaned on every backend restart** — if you ever see an `eepy-mcp-*`
> container in Portainer's container list, it is an on-demand sidecar, not
> part of the stack; a fresh backend boot sweeps any stale ones away.

#### Deploying with Arcane

[Arcane](https://getarcane.app) is a supported **alternate** deploy target
for the same stack — `deploy/docker-compose.yml` runs in it unmodified.
Portainer remains the primary path (production `api.eepy.host` runs there).

1. **Install Arcane on the target host.** Single container:
   [`ghcr.io/getarcaneapp/manager:latest`](https://getarcane.app/docs/get-started/installation)
   with the UI on port 3552, the Docker socket (`/var/run/docker.sock`), and
   its own `arcane-data` volume; generate an `ENCRYPTION_KEY` (32 bytes, e.g.
   `openssl rand -hex 32`). For multiple hosts, keep the manager on one node
   and pair the others as agents
   ([remote environments](https://getarcane.app/docs/remote/environments)),
   then pick the environment per project.
2. **API key (optional, for unattended use).** Set `ADMIN_STATIC_API_KEY` on
   the manager container (value format: `arc_` + 64 hex chars, e.g.
   `printf 'arc_%s' "$(openssl rand -hex 32)"`); Arcane reconciles it into
   the built-in admin account at every boot
   ([API reference](https://getarcane.app/docs/reference/api)). Ad-hoc UI
   keys work too (**Settings → API Keys**). Every API call sends the key as
   the `X-Api-Key` header; the interactive spec lives at `/api/docs`.
3. **Create the project.** Paste `deploy/docker-compose.yml` as the compose
   content (**Projects → Create Project**), or wire a **Git Sync (Pull)** to
   this repo with the compose path `deploy/docker-compose.yml`. Arcane's Git
   sync is branch-based — it tracks the branch head, not a pinned commit.
4. **Environment.** Paste the filled-in `stack.env` (the same `KEY=VALUE`
   lines) into the project's **Environment (.env)** editor. No compose edits
   are needed.

> **Volume carry-over (same rule as the Portainer note above):** all durable
> state lives in the named `postgres_data` volume, which Arcane creates as
> `<projectname>_postgres_data` (the project name is the Arcane project, e.g.
> `eepy-host_postgres_data`). A redeploy of the SAME project keeps it. If
> you delete + re-create the project (or rename it), a NEW empty volume is
> created and all data is gone — carry the volume over (Arcane's volume
> rename copies its data, or `pg_dump`/`pg_restore` before recreating),
> never recreate it. The backend prints `Boot data summary: users=N ...` on
> every boot — zeros right after a redeploy mean the volume was not carried
> over.
>
> **Redeploy semantics differ from Portainer:** updating the project (new
> compose/env via the editor or `PUT /api/environments/{id}/projects/{pid}`)
> only saves the files — it does NOT deploy. Deploying is a second call
> (`POST .../redeploy` with `{"pullPolicy":"always"}` repulls the images),
> and long operations stream NDJSON; treat `{"done": true}` as completion.
> The backend's Docker-socket + `eepy-sidecars` network requirements are
> unchanged — the compose file carries both, and a healthy boot logs
> `mcp-bridge: docker daemon reachable`.

| Service | URL |
|---------|-----|
| Frontend (Next.js) | http://localhost:8067 |
| Backend API (FastAPI) | http://localhost:8068 |
| Swagger docs | http://localhost:8068/docs |
| Unified OpenAPI spec (Open WebUI) | http://localhost:8068/api/mcp/openapi.json |

### Option 2 — Local development

```bash
# 1. Database
docker compose -f deploy/docker-compose.yml --env-file deploy/stack.env up -d db

# 2. Backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# Load DATABASE_URL, SECRET_KEY, MCP_ENCRYPTION_KEY from the stack file:
set -a; source ../deploy/stack.env; set +a
uvicorn main:app --reload --port 8000

# 3. Frontend
cd ../frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

The backend creates missing tables on startup and seeds the approved template registry automatically.

### Environment variables

| Variable | Description |
|----------|-------------|
| `DATABASE_URL` | PostgreSQL connection string |
| `SECRET_KEY` | Long random string; signs JWTs |
| `MCP_ENCRYPTION_KEY` | Fernet key for credential encryption at rest. Generate with `Fernet.generate_key()`. |
| `MCP_OAUTH_BASE_URL` | Public base URL the inbound OAuth server (the Gemini-class client path) advertises in its well-known metadata. |
| `EEPY_MCP_INSTANCE_BACKEND` | How `mcp-server` runtime templates run: `docker` (compose default, pulls the integration image per user) or `subprocess` (local process). |
| `EEPY_MCP_DOCKER_HOST` | Address used to reach sidecar containers' loopback ports. Compose sets this to `host.docker.internal` automatically. |
| `EEPY_MCP_INSTANCE_IDLE_TIMEOUT` | Seconds before an idle MCP sidecar is reaped (default `300`). |
| `EEPY_MCP_SIDECAR_MEM_LIMIT` | Memory cap for sidecar containers (docker `mem_limit` syntax, e.g. `512m`). Off by default: hosts whose cgroup tree lacks the memory controller refuse to start limit-bearing containers - enable it on hosts that can enforce limits. |
| `EEPY_MCP_SIDECAR_CPU_LIMIT` | CPU cap for sidecar containers, in cores (e.g. `1.0`). Off by default, same host caveat as `EEPY_MCP_SIDECAR_MEM_LIMIT`. |
| `NEXT_PUBLIC_API_URL` | Backend base URL used by the frontend |
| `GA_MEASUREMENT_ID` | GA4 measurement id (`G-...`), read by the frontend at runtime from the container environment. Empty = no Google Analytics tag. |
| `CLARITY_PROJECT_ID` | Microsoft Clarity project id, read by the frontend at runtime from the container environment. Empty = no Clarity tag. Both are public identifiers — they end up in the page source. |

See [deploy/stack.env.example](deploy/stack.env.example) for the full reference.

### Platform monitoring (GA4 + Clarity) — native, optional

The frontend ships native support for **Google Analytics 4** and
**Microsoft Clarity** behind two runtime identifiers
(`GA_MEASUREMENT_ID` / `CLARITY_PROJECT_ID` — read from the frontend
container's environment at request time; the CSP already allows the
googletagmanager + Clarity origins):

- **Deploys:** set the `GA_MEASUREMENT_ID` / `CLARITY_PROJECT_ID` values in
  the stack environment ([`deploy/docker-compose.yml`](deploy/docker-compose.yml)
  passes them to the frontend container). Changing a value needs no image
  rebuild — restart the frontend container and the new tags are served.
- **Unset/empty = zero tags** — nothing loads, nothing is sent.

### Testing & CI

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs on every push/PR to `main`:

- **Backend:** `ruff check` (lint) + `pytest` (auth/JWT, credential encryption, and end-to-end tests for the MCP sidecar bridge against a fake stdio MCP server — no live database or Docker required).
- **Frontend:** ESLint (`next/core-web-vitals`) + `tsc --noEmit`.
- **Sidecar images:** a second workflow builds every `integrations/` submodule into its GHCR sidecar image (self-hosted runner), so the deployed gateway always runs exactly the pinned upstream code.

Run locally:

```bash
# Backend (no DB needed for the unit test suite)
cd backend
pip install -r requirements.txt pytest ruff
ruff check .
pytest tests/ -q

# Frontend
cd frontend
npm install
npm run lint
npx tsc --noEmit
```

## API Overview

All endpoints live under a single FastAPI app. Interactive docs at `/docs` when running.

| Method & Path | Purpose | Auth |
|---------------|---------|------|
| `POST /auth/signup` / `POST /auth/login` | Account creation / JWT session | public |
| `GET /user/profile` | Current profile (name, role, premium flag) | JWT |
| `GET /api/mcp/templates/list` | Admin-approved integration library | JWT |
| `POST /api/mcp/config/register` | Store (encrypted) credentials for an integration | JWT |
| `GET /api/mcp/config/list` | List the user's connections (no credentials) | JWT |
| `POST /api/mcp/config/{template}/test` | Live validation against the upstream API | JWT or tool key |
| `DELETE /api/mcp/config/{template}` | Disconnect an integration | JWT |
| `POST/GET/PUT /api/mcp/proxy/{template}/{tool}` | Execute a tool call through the gateway | JWT or tool key |
| `POST /superuser/mcp/templates/{id}/discover` | Capture the template's upstream `tools/list` schemas | SUPERUSER |
| `PATCH /superuser/mcp/templates/{id}/runtime` | Set a template's sidecar spec + approval flags | SUPERUSER |
| `GET /api/mcp/openapi.json` | Unified OpenAPI spec for Open WebUI (also served at `/api/mcp/openapi.json/openapi.json` for Open WebUI's URL auto-append) | public |
| `POST /api/mcp/api-keys` | Add a user-scoped, revocable tool key (existing keys are never replaced) | JWT |
| `GET /api/mcp/api-keys` | List keys (hash-only; prefixes only) | JWT |
| `DELETE /api/mcp/api-keys/{id}` | Revoke a key; `?hard=true` deletes the entry entirely | JWT |
| `POST /api/mcp/api-keys/{id}/reveal` | Re-view a key's plaintext after re-entering the account password | JWT |
| `GET /.well-known/oauth-protected-resource` + `oauth-authorization-server` | Inbound MCP OAuth discovery (RFC 9728 / RFC 8414) — how a Gemini-class client finds the authorization server | public |
| `POST /api/mcp/oauth/register` | Dynamic client registration (RFC 7591, public PKCE clients only) | public |
| `GET /api/mcp/oauth/authorize` + `POST /api/mcp/oauth/token` | Sign-in/consent (backend-served page) + PKCE code exchange and refresh (strict rotation) | public (session on authorize) |
| `GET /api/mcp/platforms` | The user's connected AI platforms (the Overview's Active Connections; a one-time seed from existing tool keys while the list is empty) | JWT |
| `POST /api/mcp/platforms` + `PATCH/DELETE .../platforms/{id}` | Save-as-platform records (the setup wizard's terminal step); rename/remove, owner-scoped | JWT (owner) |
| `GET /api/mcp/usage/summary` | The account's Eepy API call totals over the same 30-day window the per-server cards use | JWT |

## Security Model

- **Encryption at rest.** Integration credentials are encrypted with Fernet (single master key from `MCP_ENCRYPTION_KEY`) before being written to PostgreSQL. Only ciphertext is ever persisted.
- **Memory-only decryption.** Credentials are decrypted inside the request handler and dropped at the end of the request. Plaintext never reaches logs, disk, or API responses.
- **Backend-enforced RBAC.** Every privileged route checks the JWT role server-side; client-side role checks are presentation only.
- **Scoped, revocable tool keys.** External integrations (Open WebUI) authenticate with narrow `eekey_` keys that work on proxy routes only, resolve to a single user, and can be killed instantly. Keys are stored as a hash plus a Fernet-encrypted copy, so the owner can re-view one in the dashboard only after re-entering their account password.
- **Admin-gated integrations.** No template is usable until a superuser approves it — the library is curated, not open.

Security vulnerabilities should be reported privately — see [SECURITY.md](SECURITY.md).

## Project Structure

```
├── frontend/                 # Next.js (App Router) + Tailwind ("Retro Cozy" pixel UI)
│   ├── app/
│   │   ├── auth/             # Unified sign-in / sign-up portal
│   │   └── dashboard/
│   │       ├── page.tsx      # Overview: Connect section + setup wizard,
│   │       ├── servers/      # Active integrations + browsable library
│   │       ├── account/      # Profile & identity management
│   │       ├── organization/ # Superuser org hub
│   │       ├── debug/        # Live console log
│   │       └── settings/
│   ├── context/AuthContext.tsx
│   ├── lib/api.ts
│   └── src/components/       # MCPConnectionWizard, OpenWebUIExportPanel,
│                             #   AIPlatformWizard, AIPlatformConnectorPanel,
│                             #   GeminiOAuthPanel, CustomPlatformPanel,
│                             #   ZzzLogo, CozyBackdrop
├── backend/
│   ├── main.py               # FastAPI app, router mounting, template seeding,
│   │                         #   superuser routes, superuser bootstrap
│   ├── auth.py               # JWT encode/decode (PyJWT)
│   ├── database.py           # engine/session (DATABASE_URL from env)
│   ├── run_migrations.py     # idempotent schema bootstrap
│   ├── api/
│   │   ├── mcp_endpoints.py  # ALL MCP routes: proxy (routes by runtime),
│   │   │                     #   config lifecycle, tool keys, platform
│   │   │                     #   connections, usage, OpenAPI spec
│   │   ├── mcp_oauth.py      # outbound hosted-OAuth layer (per-user client
│   │   │                     #   registration + token refresh)
│   │   ├── mcp_oauth_inbound.py # inbound MCP OAuth AS (RFC 9728/8414/7591,
│   │   │                     #   PKCE + backend-served login/consent)
│   │   ├── mcp_stream.py     # native MCP streamable-HTTP endpoint
│   │   └── mcp_bridge.py     # modular sidecar bridge: spawn/reuse per-user
│   │                         #   MCP sidecars (subprocess or docker), idle reaper
│   ├── models/
│   │   └── mcp_models.py     # Templates, user configs, tool keys, platform
│   │                         #   connections, inbound OAuth clients +
│   │                         #   refresh tokens, usage events, mcp_sidecars
│   │                         #   (durable sidecar tracking)
│   ├── utils/
│   │   ├── crypto.py         # Fernet credential encryption
│   │   └── logging_setup.py  # shared logger config
│   ├── alembic/              # Migration structure
│   └── requirements.txt
├── integrations/             # 18 upstream MCP server repos, as git
│   │                         #   submodules; one Dockerfile.<name> each —
│   │                         #   CI builds each submodule into its sidecar
│   │                         #   image (eepy-entrypoint.sh shared entrypoint)
│   ├── happyfox-mcp/         #   → Glitch3dPenguin/happyfox-mcp (submodule)
│   ├── ebay-mcp/             #   → YosefHayim/ebay-mcp (submodule)
│   ├── steam-mcp/            #   → dsp/mcp-server-steam (submodule, pin v2.0.0)
│   └── ...                   #   portainer, warden, proxmox, trmm, clarity,
│                             #   bookstack, ghost, b2, spotify, invoiceninja,
│                             #   outlook, immich, remarkable, truenas, google-
│                             #   analytics
└── deploy/
    ├── docker-compose.yml    # db + backend + frontend (no secrets in the file)
    └── stack.env.example     # secret reference — copy to stack.env and fill in
```

## Adding a New Integration

Adding an integration is maintainer work, not end-user work. The full
step-by-step runbook — upstream submodule pinned to an explicit tag or
commit, the sidecar Dockerfile and its CI build job, the real service
logo, template registration, admin discovery — lives in
[AGENTS.md](AGENTS.md) under "Adding a New Integration (runbook)". End
users never add integrations: they connect the ones the admin has
approved through the dashboard wizard, and the deploy docs above are all
an end user needs.

Because the OpenAPI export is unified, new integrations appear in every
existing Open WebUI connection automatically — no re-import, no second
connection.

## Development Notes

Development conventions for this codebase — absolute imports, never log
credential values, backend as the source of truth, JSX compile checks,
the Retro Cozy design language — are codified in [AGENTS.md](AGENTS.md)
under "Critical Developer Nuances" and "Code Style Guidelines". Agents
working in this repo read AGENTS.md first; it is the source of truth for
how changes are made.

## Roadmap

- [x] Auth portal, JWT RBAC, organization hub
- [x] HappyFox integration (9 tools) + encrypted credential lifecycle
- [x] Unified MCP proxy + live connection testing
- [x] Single-connection Open WebUI tool server (user-scoped keys, unified spec)
- [x] Modular MCP sidecar runtime (`mcp-server` templates, idle-reaped per-user sidecars)
- [ ] Additional integrations (calendar, workspace chat, notes/databases)
- [x] Usage observability (per-instance 30-day call volume, per-tool breakdown, 90-day admin charts)
- [ ] Template pricing tiers and billing

## Licensing

Eepy Host is proprietary software owned by **Kulik Labs Development**.

- **Personal / non-commercial use:** free. You may run, copy, modify, and share the code for private, educational, or evaluation purposes.
- **Commercial use: not permitted** under this license. You may not sell the software, build a business or paid service on top of it, or offer it to third parties for a fee (SaaS, white-label, consulting deliverables, etc.).
- **Commercial licenses** are available from Kulik Labs Development — see the repository for contact info.

See [LICENSE](LICENSE) for the full terms. Use of this repository constitutes acceptance of those terms.

## Contributing

This project currently follows a rapid-iteration workflow on `main`:

1. Prototype the UI, then wire the backend route.
2. Verify end-to-end (build + a live call through the proxy) before pushing.
3. Keep credential handling on the approved path: Fernet at rest, in-memory only.

Issues and PRs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for the
full guide (setup, testing, conventions) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
for community expectations. For security concerns, follow
[SECURITY.md](SECURITY.md) and report privately — never in a public issue or
pull request.

## License

Proprietary — all rights reserved. © Kulik Labs Development.

---

<p align="center"><em>Stay cozy, keep connecting.</em></p>
