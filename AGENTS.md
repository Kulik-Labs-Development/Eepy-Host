# Eepy Host — System Blueprint and Agent Instructions

> This file is the single source of truth for project state, architecture, and
> conventions. Historical planning documents (`PHASE_4_IMPLEMENTATION_PLAN.md`)
> are archived references only — where they disagree with this file or the code,
> the code wins.

## Keeping AGENTS.md Current

This file is the onboarding contract for every agent that works in this
repo, and it rots fast. Agents MUST update AGENTS.md in the same commit as
any major change to the project — a doc that misleads a future agent is
worse than no doc.

"Major change" = anything a future agent needs to know to work correctly:

- New or removed integrations, sidecars, CI images, or templates →
  `Current State` (the per-template bullets, the image list in
  `Operational Notes`, the Repository Layout tree).
- Changes to the API surface, auth, roles, or deployment → the matching
  section (`MCP API Surface`, `Security posture`, `Key Architecture
  Decisions`, `Operational Notes`).
- New conventions, gotchas, or hard-learned rules → `Critical Developer
  Nuances` / `Code Style Guidelines`.
- Changes to how integrations are added, updated, or maintained → the
  `Adding a New Integration (runbook)` section.

The test: an agent that picks up the project tomorrow and follows
AGENTS.md as written must not be misled by your change. If the doc would
mislead, the change is not done until the doc is updated with it.

## Project Overview

Eepy Host (https://github.com/Kulik-Labs-Development/Eepy-Host) is a managed
SaaS MCP gateway. Users connect integrations from an admin-approved library
(thirty templates at last count: sidecar integrations we build plus
hosted remote MCPs; more on the roadmap); Eepy handles the API
plumbing, credential management (encrypted at rest), and unified proxy routing
(`/api/mcp/proxy/{template_id}/{tool_name}`) so their agent can use external
tools without operational overhead. Agents reach Eepy through TWO connectors,
both unlocked by one per-user Tool API Key: the **OpenAPI REST proxy** (for
Open WebUI-style tool-server imports) and a **native MCP endpoint**
(`POST /api/mcp/mcp`, streamable-HTTP — for MCP clients like opencode, Claude
Desktop, Cursor; see "Native MCP endpoint" below).

**Core architecture principle:** this is NOT a container orchestration
platform for the *control plane*. One unified FastAPI backend owns auth,
credentials (encrypted at rest), and all proxy routing. Integration MCP
server code lives in **separate upstream repos**, pulled into this project as
git submodules under `integrations/` (HappyFox:
`integrations/happyfox-mcp` → github.com/Glitch3dPenguin/happyfox-mcp;
eBay: `integrations/ebay-mcp` → github.com/YosefHayim/ebay-mcp;
Portainer: `integrations/portainer-mcp` →
github.com/portainer/portainer-mcp).
CI builds each submodule's code into its own GHCR sidecar image on every
push, so the deployed gateway always runs exactly the code this repo pins —
updating an integration is "bump the submodule ref", never editing its code
here. Bumps PIN BY SHA, never by upstream tag: tags lag or lead the pin (a
newer tag can be an ANCESTOR of the pinned commit — the remarkable/trmm case),
so a tag-driven "latest" can silently downgrade. Read the commit log between
refs, not the tag list.

Ebay is HELD at v2.0.11 (gitlink 7561e56): upstream v4.x deleted the HTTP
transport entirely (stdio-only entrypoint, no bearer middleware to disable),
so the sidecar's streamable-HTTP contract cannot follow the bump as a
Dockerfile change; the supergateway-adapter route (the clarity trick) is a
separate project pending its own research + decision. Bump eBay only when
that decision lands.

The UI + integration-surface contract (card layout, stats windows, the premium
badge, discovery badges, quick filters) lives in DESIGN.md at the repo root
and as the wiki's Design Guide page; a beat that changes one updates both in
the same commit. The backend spawns those sidecars per user (subprocess locally,
docker container in production), short-lived and idle-reaped.

## Current State (Phase 5 complete: modular MCP sidecar runtime + native MCP endpoint)

- Unified auth portal + dashboard hub (account, debug console, servers, and
  the superuser-only **Admin Panel** at `/dashboard/organization` — the user
  directory plus a per-user historical usage view: LIFETIME aggregates off
  the metering rows, a per-template/per-tool breakdown, and a 90-day daily
  chart; see "Metering" and "MCP API Surface" below).
- Platform Requests (sidebar link + `/dashboard/requests`, visible to all
  tiers): a signed-in user submits a request for a platform they want
  natively supported (`POST /api/requests`, `api/requests_endpoints.py` —
  the `UserPlatformRequest` row: platform name + optional description); the
  page below the submit form is the full read-only feed (read-only
  transparency: any signed-in user sees what others have asked for).
  `GET /api/requests` lists every request newest first with the submitter's
  username (join users). Deletion is the submitter or a superuser
  (`DELETE /api/requests/{id}`, ordering: superuser check, then ownership,
  then 404 - so a third party is 403 on both known and unknown ids): the
  /dashboard/requests page carries the per-row delete on the current user's
  own rows, and the superuser's Admin Panel renders the same feed as a
  "Platform Requests" section with the per-row delete on every row.
  Each request also carries a PRIVATE comment thread between the submitter
  and the superusers (`GET/POST /api/requests/{id}/comments`, the
  `UserRequestComment` row): 2000-char bodies (blank 400, overlong 422, the
  request-description shapes), oldest first, each comment carrying the
  commenter's username; only the submitter and superusers can read or post,
  and the thread NEVER renders on the shared feed. /dashboard/requests shows
  it under the current user's own rows; the Admin Panel's Platform Requests
  section shows it under every row. Request rows are user-owned:
  `purge_user_data` deletes them (and their comments) with the account;
  tests: `backend/tests/test_requests.py`.
- The dashboard overview (app/dashboard/page.tsx) reworked 12-20: the three
  per-platform connector cards are ONE "Connect Eepy Host to your AI
  provider" section (a scrolling platform-logo marquee out of
  public/platform-icons/, official marks) whose button opens the setup
  wizard (src/components/AIPlatformWizard.tsx - a platform picker: Custom AI
  Platform leads, then Open WebUI / Gemini / Opencode / Claude Desktop /
  Cursor). Every flow is the existing panel with a terminal save-as-platform
  step (POST /api/mcp/platforms - the per-user MCPPlatformConnection record,
  no credentials) + a CustomPlatformPanel for platforms without a built-in
  flow. 12-20 round 3 (the flow separation): each flow is scoped to its own
  platform - no list of the user's other connections inside it. The two
  key-carrying flows (the Open WebUI panel + the shared MCP-client panel)
  keep key creation + the just-created key in step 1, and the MCP-client
  flow's step 3 carries only the opened client's config snippet (the
  generic no-platformKey opening keeps all three); the API-key management
  list they used to render there (view (password-gated reveal) /
  revoke / remove, one row per Tool API Key) moved to the overview's Eepy
  API keys section, and a flow re-run from an Active Connections card (the
  card's Edit button) also drops the save-as-platform step - the record
  already exists, re-saving would duplicate it. Below it, the Active
  Connections section renders one card per saved platform (Edit = re-run
  that platform's flow, Rename, Remove; the card's subheader line under the
  renamable title names the platform that was set up - the key's label,
  hidden when the title is the label itself). Below that, the Eepy API keys
  section (the account-wide key list; the "Active Eepy API tokens" stat is
  its active rows), then a stats block: connected platforms / active Eepy
  API tokens / MCP servers set up / API calls over 30 days (the account-wide
  GET /api/mcp/usage/summary window).
- HappyFox Help Desk is Template #1: seeded at startup in `main.py`
  (`seed_mcp_templates()`, idempotent) with `approved_by_admin=True`, and runs
  on the **modular sidecar runtime** (`runtime=mcp-server`) from the
  `integrations/happyfox-mcp` git submodule (its own upstream repo) — CI
  builds that submodule into the `eepy-host-happyfox` GHCR sidecar image —
  the reference implementation for every future integration.
- eBay Sell is Template #2, same modular pattern: seeded at startup and run
  from the `integrations/ebay-mcp` git submodule (github.com/YosefHayim/
  ebay-mcp, a TypeScript/Node server — 299 tools over the eBay Sell APIs)
   built by CI into the `eepy-host-ebay` GHCR sidecar image. Its HTTP
   sidecar runs with `OAUTH_ENABLED=false` (the sidecar is only reachable on
   the internal `eepy-sidecars` docker network, and the unified proxy IS the
   auth layer) and its stdio dev path needs a one-time
   `pnpm install --ignore-scripts && pnpm run build` in the submodule.
- Portainer is Template #3, same modular pattern from the
  `integrations/portainer-mcp` git submodule (github.com/portainer/
  portainer-mcp — the OFFICIAL Portainer MCP server, Python/FastMCP, ~211
  tools over the Portainer API: environments, Docker, Kubernetes, Helm,
  stacks, GitOps + Docker/K8s proxy). First integration to use the bridge's
  **per-request header** machinery, because its HTTP mode is per-user
  passthrough: every request must carry a gate bearer
  (`Authorization`) AND the user's own key (`X-Portainer-API-Key`), the
  server refuses to boot with `PORTAINER_API_KEY` set under HTTP (stdio-only),
  and it 421-rejects Hosts outside `PORTAINER_MCP_ALLOWED_HOSTS`. The bridge
  therefore (a) mints a fresh per-sidecar gate token
  (`runtime_config.generated_secrets`), (b) sends the resolved headers on
  every MCP request, and (c) dials with a fixed `Host: eepy-sidecar:17717`
  header the seed's allowlist accepts. The in-band guidance gate is disabled
  in the sidecar env (`PORTAINER_MCP_DISABLE_GUIDANCE_GATE=1`) because
  sidecars idle-reap at 300s while the gate's window is 1800s — a respawn
  would bounce the user's first call after any 5-minute pause (see the
  bridge section). Match the server's minor version to the user's Portainer
   minor (2.44.x ↔ 2.44.x); the local-dev (subprocess) path needs `uv` on
   PATH (one-time dep sync in the submodule on first run).
- Warden (Vaultwarden/Bitwarden) is Template #4, same modular pattern from the
  `integrations/warden-mcp` git submodule (github.com/icoretech/warden-mcp —
  a TypeScript/Node server, 53 tools over the Bitwarden CLI: search/read items
  with redacted secrets, fetch usernames/passwords/TOTP, create/update/move/
  delete items, folders, organizations, collections, attachments, Sends).
  Second integration on the bridge's **per-request header** machinery: its
  HTTP mode (Streamable-HTTP on :3005 at `/sse`) resolves vault credentials
  from `X-BW-Host` + `X-BW-Password` + (`X-BW-ClientId` + `X-BW-ClientSecret`)
  OR `X-BW-User` on EVERY request, and `KEYCHAIN_ALLOW_ENV_FALLBACK` stays off
  so a headerless request can never inherit the sidecar's identity. Dual
  login method (API key pair vs email) means three of the five headers are
  optional — the seed carries STATIC EMPTY defaults for those env vars (the
  bridge hard-fails on a header placeholder whose env var is absent; mapped
  user credentials override the defaults at spawn) and upstream treats empty
  header values as absent, so the user's chosen method wins. The
  connection-test probe is `keychain_list_folders` because `keychain_status`
  is a LAZY check that reports "not ready" without validating credentials.
  The sidecar image's `npm ci` MUST run lifecycle scripts: the package's
  postinstall applies the Vaultwarden compatibility patch to the bundled
  `@bitwarden/cli` (never `--ignore-scripts` here; as of 0.2.34 the bundled
  CLI is 2026.8.0 and the upstream image + `engines` moved to Node 22, so
  `Dockerfile.warden` mirrors `node:22-bookworm-slim`). Local-dev
  (subprocess) path needs Node 22 on PATH (upstream declares engines ~22)
  and a one-time `npm install && npm run build` in the submodule.
- Proxmox VE is Template #5, same modular pattern from the
  `integrations/proxmox-mcp` git submodule (github.com/RekklesNA/
  ProxmoxMCP-Plus — MIT, Python/FastMCP, ~45 tools: full VM/LXC lifecycle,
  snapshots with rollback, VZDump backup/restore, ISO download/cleanup,
  storage/cluster inspection, node/task/guest-firewall logs, and persistent
  job tracking with poll/retry/cancel). Third integration on the bridge's
  **per-request header** machinery, in its simplest form: the upstream HTTP
  mode (Streamable-HTTP on :8000 at `/mcp`) wraps the app in a Bearer
  middleware whenever `MCP_API_KEY` is set, so the bridge mints a fresh
  per-sidecar `MCP_API_KEY` (`generated_secrets`) and sends it as the
  per-request `Authorization` header — one generated secret, no user
  credentials in headers. Unlike Portainer, NO fixed Host override is
  needed: with `MCP_HOST=0.0.0.0` the mcp SDK (verified on 1.29) leaves its
  DNS-rebinding Host validation disabled, so the bridge's direct container-IP
  dial passes as-is. Credentials ride `PROXMOX_*` env vars (upstream env-var
  config mode, no config-file mount); upstream safety defaults are kept —
  TLS verification ON (user opt-out via `PROXMOX_VERIFY_SSL=false` for
  self-signed certs) and command policy `deny_all`, which locks the in-guest
  command-execution tools unless an operator opts in; the user's least-
  privilege Proxmox API token is the real authorization boundary. The
  upstream pyproject already pins `mcp>=1.8,<2`, so the image needs no extra
  mcp pin (unlike happyfox). Local-dev (subprocess) path: one-time
  `pip install -e integrations/proxmox-mcp` in the backend's interpreter.
- Tactical RMM is Templates #6 and #7, same modular pattern from the
  `integrations/trmm-mcp` git submodule (github.com/shin2344234/trmm-mcp —
  AGPL-3.0-or-later, Python, 28 tools over the Tactical RMM API: 20 read-only
  covering agents, clients/sites, alerts, services, processes, event logs,
  checks, software, patches, scripts, audit history + a raw-GET escape hatch,
  and 8 execution tools — run command/script, reboot, service control, kill
  process, WoL, force checks, run task). ONE image (`eepy-host-trmm`) serves
  BOTH templates; the split is a per-template static env
  (`TRMM_MCP_MODE=readonly` for `trmm`, `TRMM_MCP_MODE=command` for
  `trmm-exec`). The upstream's third mode, `elevate`, is deliberately NOT
  offered: its approval gate is out-of-band (a human opens the approval URL
  in a browser, password + TOTP) and sidecars expose no ports. Fourth
  integration on the bridge's **per-request header** machinery: the upstream
  HTTP mode (:8770 at /mcp) wraps the app in a bearer middleware whenever
  `TRMM_MCP_AUTH_TOKEN` is set (required for non-loopback binds), so the
  bridge mints a fresh per-sidecar `TRMM_MCP_AUTH_TOKEN` (generated_secrets)
  and sends it as `Authorization`, plus a fixed `Host: eepy-sidecar:8770`
  the seed's `TRMM_MCP_ALLOWED_HOSTS` accepts (mcp SDK DNS-rebinding
  protection). TLS is OFF in the sidecar env (internal network; the bearer
  is the auth layer). Users provide `TRMM_API_URL` + a read-only-scoped API
  key (+ a command-capable key for `trmm-exec`; in command mode ALL traffic
  — reads included — goes out under the command key) and optional
  `TRMM_VERIFY_SSL` ("false" for self-signed TRMM certs). NOTE: upstream
  pins the **mcp 2.0 SDK line** (`mcp==2.0.0`, `mcp.server.MCPServer` API) —
  unlike every other integration here, so the subprocess dev path runs the
  submodule from its OWN venv (`./venv/bin/python -m trmm_mcp.server`,
  one-time `python3 -m venv integrations/trmm-mcp/venv && venv/bin/pip
  install -r requirements.txt`), not the backend interpreter.
- Microsoft Clarity is Template #8, same modular pattern from the
  `integrations/clarity-mcp` git submodule (github.com/microsoft/
  clarity-mcp-server — MIT, TypeScript/Node, 30 tools over the Clarity Data
  Export API; the three the dashboard leans on: `query-analytics-dashboard` (natural-language analytics
  queries), `list-session-recordings` (filtered recording samples: rage
  clicks, JS errors, dead clicks, geography, devices), and
  `query-documentation-resources`). First integration whose upstream is
  **stdio-only**: the bridge's docker backend always dials streamable-HTTP,
  so the sidecar image wraps the built server with a PINNED
  `supergateway@3.4.3` adapter (stdio→streamable-HTTP, stateless — a fresh
  upstream child per POST with auto-initialize, matching the bridge's one
  initialize + one call per request) serving :3000 at /mcp (see
  `integrations/Dockerfile.clarity`). The Data Export API token rides the
  sidecar env at spawn (`CLARITY_API_TOKEN`, read from `process.env` by the
  upstream) — no per-request headers needed. NOTE: the upstream source does
  NOT pass its own `tsc` typecheck (two type-level-only errors against its
  tsconfig strictness / newer SDK typings), so both the image and the
  subprocess dev path build with `npx tsc --noCheck` (emit-only) — and the
  repo ships no lockfile, so npm resolves its semver ranges at build time
  (verified on the SDK 1.20.x AND 1.30.x lines). The upstream swallows
  HTTP failures into a fixed sentence with `isError` still false, so the
  seed declares `runtime_config.test_error_markers`
   (`["An error occurred while fetching the data."]`) — the connection-test
   route inspects those markers in addition to its generic heuristics, which
   is what makes a bad token fail the dashboard test. Local-dev (subprocess)
   path: Node 18+ on PATH + one-time `npm install && npx tsc --noCheck` in
   the submodule (e2e-tested).
- BookStack is Template #9, same modular pattern from the
  `integrations/bookstack-mcp` git submodule (github.com/pnocera/
  bookstack-mcp-server — MIT, TypeScript, 59 tools over the BookStack REST
  API: books, pages, chapters, shelves (CRUD + export), search, users,
  roles, permissions, attachments, images, recycle bin, audit log, system
  info, plus guarded partial page editing: outline / grep-read /
  find-and-replace / append). First **Bun-native** integration (Node.js is
  NOT supported — the package runs TypeScript source directly with bun,
  `engines: bun >= 1.1.0`), so the image is a digest-pinned `oven/bun`
  (mirroring the upstream Dockerfile; no compile step). Its HTTP transport
  is stateless streamable-HTTP (JSON responses) on :3000 at `POST /message`
  (NOT `/` — `GET /` and `GET /health` are unauthenticated probes), and
  REFUSES TO START without `MCP_AUTH_TOKEN` (fail-closed, no "no auth"
  mode), so it is a fourth integration on the bridge's **per-sidecar bearer
  gate** pattern (like Proxmox/TRMM): the seed declares
  `generated_secrets: ["MCP_AUTH_TOKEN"]` and
  `headers: {Authorization: "Bearer {{MCP_AUTH_TOKEN}}"}` — every request
  (initialize AND tools/call) carries the fresh per-spawn token. User
  credentials ride env at spawn (`BOOKSTACK_BASE_URL` — must include the
  `/api` suffix — + `BOOKSTACK_API_TOKEN` as `token_id:token_secret`); the
  upstream also accepts per-request `x-bookstack-url`/`x-bookstack-token`
  overrides, but the env path keeps every call on the identity the user
  connected with. No Host override needed: the TS mcp SDK (1.29) has
  DNS-rebinding protection OFF by default and upstream configures no
  allowedHosts, so the bridge's direct container-IP dial passes as-is. NOTE:
  the upstream surfaces tool failures (bad token, 422, validation) as MCP
  PROTOCOL errors (its tool handlers throw; the TS SDK turns that into a
  JSON-RPC error rather than an `isError` result), so the bridge raises
  `BridgeError` → REST proxy 502 with detail, dashboard connection test
  renders "failed" + detail, and the native MCP endpoint converts it to an
  `isError` result (never a transport error) — the connection test does NOT
  need `test_error_markers` for this reason. Its strict validation (zod,
  `VALIDATION_STRICT_MODE=true`) rejects unknown/loosely-typed params —
  integer params over the REST proxy's GET query string (strings) are
  rejected by upstream, so call integer-param tools via POST/JSON or the
  native MCP endpoint. Local-dev (subprocess) path: bun on PATH + one-time
  `bun install` in the submodule (e2e-tested on the docker backend).
 - Spotify is Template #12, same modular pattern from the
  `integrations/spotify-mcp` git submodule (github.com/marcelmarais/
  spotify-mcp-server — TypeScript, 30 tools over the user's OWN Spotify
  account: playback control (play/pause/skip/seek/volume), queue, search,
  playlists (create/update/add/remove/reorder), library + saved tracks and
  albums, recently played, top artists/tracks, current playback and device
  state). First **per-user OAuth** integration: Spotify has no per-tenant
  keys, so each end user registers their own (free) app in the Spotify
  Developer Dashboard (redirect URI `https://api.eepy.host/
  api/mcp/oauth/callback`) and signs in to their own Spotify account through
  the hosted OAuth layer's authorization code + PKCE flow — the M365
  `client_id_field` shape (the user's `SPOTIFY_CLIENT_ID` from their stored
  config; NO admin-side client_secret, because Spotify's token endpoint
  accepts the PKCE code exchange AND the refresh grant without a secret —
  official docs). The sidecar is streamable-HTTP on :3000 at /mcp
  (`MCP_TRANSPORT=http` + explicit `MCP_HTTP_HOST=0.0.0.0` — the upstream
  binds 127.0.0.1 otherwise; the image is node:26-alpine, upstream engines
  pin node >=26.8.1). The upstream reads a `spotify-config.json` FILE, not
  env, so the image entrypoint materializes that file from the sidecar env
  on every start (clientId/clientSecret/redirectUri + the exchanged token
  blob — `access_token`/`refresh_token`/`expires_at`, epoch seconds
  converted to milliseconds by the entrypoint); the upstream auto-refreshes
  every 45 minutes and persists rotated tokens with mode 0600. No
  server-level auth upstream: the sidecar is only reachable on the internal
  eepy-sidecars docker network and the unified proxy is the auth layer
  (eBay posture). Spotify refresh tokens die after 6 months of non-use —
  users reauthorize at most every half year (the 409 reconnect path covers
  it). Local-dev (subprocess) path: stdio is the upstream's default
  transport; Node 26 on PATH + one-time `npm ci && npm run build` in the
  submodule.
 - Mercury Bank is Template #13, the first **gateway-registered OAuth**
  integration: Mercury's own HOSTED remote MCP (mcp.mercury.com, streamable
  HTTP at /mcp) — no sidecar, no submodule, no upstream repo (the docs page
  is the `repo_url`). Per-user sign-in to the user's OWN Mercury business
  banking account: the gateway performs a ONE-TIME RFC 7591 Dynamic Client
  Registration at boot (POST mcp.mercury.com/register, public client —
  `token_endpoint_auth_method: none`, no client_secret, PKCE proves identity
  at the token endpoint; `client_name` "Eepy Host" per Mercury's naming
  rule) and stores the client_id Fernet-encrypted in the new
  `mcp_client_registrations` table; the hosted OAuth layer resolves it per
  request (`oauth.dcr: true` in runtime_config). The DCR `redirect_uris`
  entry is the layer's default callback (ONE source of truth: the same
  `default_redirect_uri` the authorize URL computes from the request base
  URL). The endpoints are Mercury's stable documented URLs — no discovery
  (their 401 carries no resource_metadata): authorize
  https://mcp.mercury.com/authorize, token https://mcp.mercury.com/token —
  and the authorize URL additionally carries
  `resource=https://mcp.mercury.com/mcp` (RFC 8707). DCR is idempotent (a
  stored row skips the network call) and failure-tolerant: a DCR failure
  logs ONE line and boot CONTINUES — the template still seeds and authorize
  503s with an operator message (check the gateway boot log) until a boot
  registers. Scope v1 = `read offline_access` (read access — payments and
  transfers always require approval in Mercury); the token blob rides the
  standard `access_token` → `MERCURY_ACCESS_TOKEN` env_mapping + Bearer
  header (the Cloudflare hosted shape) and refreshes via the existing
  offline_access path (the DCR client_id resolves from the registration
  row, like the M365 per-tenant pattern).
 - Ghost Blog is Template #14, same modular pattern from the
  `integrations/ghost-blog-mcp` git submodule (github.com/Glitch3dPenguin/
  ghost-blog-mcp — the Kulik Labs project this gateway hosts: a single-file
  Python/FastMCP server, 44 tools over the Ghost content/admin APIs: posts,
  pages, tags, authors, plus the admin-only groups newsletters, tiers,
  offers, members, webhooks (no Content API surface — content-key mode
  returns the GHOST_ADMIN_KEY config error) + 2 MCP prompts). Bearer-gate class (BookStack/Proxmox/TRMM):
  streamable-HTTP on :8000 at / (the module's `streamable_http_path="/"`),
  and the module REFUSES to start on a non-loopback bind without
  `MCP_AUTH_TOKEN` (fail-closed — it fronts a Ghost admin key), so the seed
  declares `generated_secrets: ["MCP_AUTH_TOKEN"]` + the per-request
  `Authorization` header exactly like them. User credentials ride env at
  spawn (`GHOST_URL` + `GHOST_ADMIN_KEY`, optional `GHOST_CONTENT_KEY`
  read-only mode, optional `GHOST_ALLOW_DELETE` — the wizard's "Allow
  deleting content" checkbox; rides env as the string
  `true`/`false` and lifts the module's destructive-op gate, off unless
  checked); the module signs the Ghost 6 admin JWT itself (the key
  is ID:HEXSECRET — HS256, kid/aud/exp-300s), so no per-request header
  carries the Ghost key. No Host override needed (the module runs uvicorn
  itself). The upstream requirements already pin mcp>=1.0.0,<2.0.0, so the
  image needs no extra mcp pin. Connection test = `check_connection`
  (read-only: admin mode + Ghost version). Local-dev (subprocess) path:
  one-time `pip install -r integrations/ghost-blog-mcp/requirements.txt` in
  the backend interpreter.
 - Home Assistant is Template #15, the first **per-user URL** hosted remote
  MCP: HA's own native `mcp_server` integration (HA 2025.2+) makes the
  USER's HA instance the MCP server (/api/mcp), so there is no upstream
  repo (repo_url points at the integration docs). The seed's url is the
  {{HA_URL}} placeholder: the bridge resolves {{FIELD}} url placeholders
  per user from the stored-credentials env (same resolution +
  raise-if-missing as the header templates) and runs the standard SSRF
  guard on the RESOLVED url once per registration - each user's URL must
  be https + internet-reachable. Auth = the user's long-lived access token
  (HA Profile > Security) as a Bearer header; no oauth key (HA's cloud
  flow is CIDM - no RFC 7591 DCR - and self-hosted HA has no issuer). No
  test_tool: the connection test falls back to handshake + tools/list (a
  bad token 401s at MCP initialize).
 - Invoice Ninja is Template #16, same modular pattern from the
  `integrations/invoiceninja-mcp` git submodule (github.com/Glitch3dPenguin/
  Invoice-Ninja-MCP — TypeScript/Node, 91 tools over the Invoice Ninja v6
  API: clients, invoices, quotes, payments, products, tasks, recurring
  invoices (CRUD + start/stop), projects, credits, vendors, expenses, and
  all 31 report endpoints). The upstream serves streamable-HTTP natively
  (`MCP_TRANSPORT=streamable-http` — stateless StreamableHTTPServerTransport
  at :8000 `/mcp`, `GET /` answers the bridge's spawn probe with 200 JSON;
  stdio remains the default for the npm package), so the sidecar runs the
  plain upstream build with NO adapter. No auth gate (internal
  eepy-sidecars network — b2/happyfox containment precedent); the TS SDK's
  Host validation is off by default and the upstream configures no
  allowedHosts, so the bridge's container-IP dial passes as-is. User
  credentials ride env at spawn (`INVOICE_NINJA_URL` +
  `INVOICE_NINJA_TOKEN` + optional `INVOICE_NINJA_COMPANY_ID`); connection
  test = `test_connection` (read-only GET /api/v1/companies). Local-dev
  (subprocess) path: Node 18+ on PATH + one-time
  `npm ci && npm run build` in the submodule.
 - ElevenLabs Agents MCP Support (card name per the 12-01 ruling; template id elevenlabs) is Template #17, the first **CIMD (client ID metadata
  document)** hosted OAuth integration: ElevenLabs' own hosted remote MCP
  (api.elevenlabs.io, streamable HTTP at /v1/mcp) — no sidecar, no
  submodule, no upstream repo (the docs page is the repo_url). The
  authorization server (api.us.elevenlabs.io) declares
  client_id_metadata_document_supported and offers NO RFC 7591 registration
  endpoint (live probes 11-30: unauthenticated POST /v1/mcp 401s with
  RFC 9728 resource_metadata; the PRM names the authorization server; their
  consent app serves the gateway's parameter shape), so the gateway SERVES
  a public client metadata document at GET /api/mcp/oauth/cimd/{template_id}
  (mcp_endpoints route; document body from mcp_oauth.cimd_document, built
  from the seeded template = the single source of truth for the document
  URL, redirect, and scopes) and the document's URL is the static
  oauth.client_id — complete_config_for_user passes it through as-is (no
  dcr flag, no client_id_field: zero DCR). Public PKCE client
  (token_endpoint_auth_method "none" per the provider's metadata),
  code + refresh_token grants; the authorize URL carries
  resource=https://api.elevenlabs.io/v1/mcp (RFC 8707, the layer already
  sends it). Scope v1 = convai_read convai_write
  text_to_speech voice_generation image_video_generation flows
  speech_history_read user_read (the live tools/list is the ConvAI agents
  surface, so the convai scopes are required - the 11-30 E2E 403 "required
  permissions: convai_read" proved it; ads/webhooks/dictionaries excluded,
  widenable later); the token
  blob rides the standard access_token -> ELEVENLABS_ACCESS_TOKEN
  env_mapping + Bearer header (the Mercury/Cloudflare hosted shape) and
  refreshes via the existing refresh path. No test_tool: the connection
  test falls back to handshake + tools/list (a bad token 401s at MCP
  initialize). v1 = US region endpoints (region URLs exist for isolated
  data-residency workspaces — the per-user URL variant is the later
  HA-pattern extension). E2E gate = the user's first connect runs the real
  consent round trip - E2E RAN 11-30: consent + token exchange verified
  live, admin discovery returned 72 tools (all ConvAI agents_*), the first
  tools/call 403'd on the missing convai scope (fixed same day, above).
 - Outlook Personal + Outlook Business/School (Templates #18/#19) - REMOVED 12-03: the upstream ryaker/outlook-mcp is unlicensed (ARR) and the e3ndr-agent fork was deleted; cleanroom rebuild in flight as github.com/Glitch3dPenguin/microsoft-outlook-mcp. The app icon (frontend/public/app-icons/outlook.png) is kept for the successor sidecar.
 - X (Twitter) is Template #20, the first of the shared hosted remote-MCP
  class: the bridge's url instance kind + the hosted per-user OAuth layer
  (no new mechanism, no sidecar, no submodule). X's own hosted MCP server
  (api.x.com/mcp, streamable HTTP), per-user OAuth 2.1 public PKCE (S256
  per their live-verified AS metadata). The client_id is PER USER
  (client_id_field = X_CLIENT_ID): X keeps ONE live OAuth grant per
  (app, user), so a shared admin app is structurally impossible (a second
  connect on the same app revokes the first) — each user's own free X
  Developer Portal app registers the Eepy login callback. Scopes include
  offline.access; the developer.* portal-management scopes are
  deliberately out (the ?read_only=true upstream variant and the zero-auth
  X Docs MCP at docs.x.com/mcp are follow-up card ideas).
 - Zoho MCP is Template #21, the per-user full-endpoint + per-user
  authorization-server variant of the class: the user creates their own
  free server in the Zoho MCP console (unlimited servers, all data
  centres) and pastes the console-issued MCP URL (ZOHO_MCP_URL, type
  password — it identifies the server, treat it like a password,
  regenerate there to rotate). Seed endpoint = the explicit "" (no /mcp
  suffix — the bridge's empty-endpoint handling). Live probes 12-01
  (sanctioned, run against an internal test deployment): the URL 401s with RFC 9728
  resource_metadata whose authorization_servers is the USER'S OWN HOST,
  so the oauth section uses discovery_field = ZOHO_MCP_URL (the
  authorize/token/registration endpoints come from that host's RFC 8414
  metadata, fetched per user at connect/refresh) + dcr = "per_user"
  (an RFC 7591 public client per user — distinct from Mercury's boot-time
  dcr: true; its state, zoho_dcr_client_id / zoho_dcr_issuer, lives in
  the user's credentials blob: issuer match = reuse, mismatch =
  re-register, which self-heals a rotated URL). The Bearer access token
  rides headers (the X shape; env_mapping access_token =
  ZOHO_ACCESS_TOKEN); no scopes — Zoho's consent screen presents the
  server's configured permissions.
 - Atlassian (Jira/Confluence/Bitbucket) is Template #22, the CIMD
  variant of the class: Atlassian's official cloud-hosted remote MCP
  (mcp.atlassian.com, the recommended v2 gateway at /v2/mcp?tools=all).
  Live probes 12-01: unauth POST /v2/mcp 401s with RFC 9728
  resource_metadata; the PRM names a per-deployment authorization server
  (an auth.atlassian.com issuer) declaring BOTH DCR and
  client_id_metadata_document_supported — the seed uses the CIMD path
  (the proven ElevenLabs shape: document served at
  /api/mcp/oauth/cimd/atlassian, its URL is the static client_id, public
  PKCE S256). Their per-product permission groups + admin toggles are the
  silo (delete-class tools off by default server-side), so per-user
  siloing needs no Eepy-side work. Scope v1 = identity + offline_access +
  email + read/write/search :agent-interface for jira/confluence/jsm/
  bitbucket/projects (delete/manage out, widenable later); the optional
  API-token auth variant (email + API token) is the follow-up card idea
  for orgs that block OAuth. Tests for all three:
  backend/tests/test_mcp_remote_mcp.py.
 - Google Analytics is Template #24, a per-user OAuth image sidecar: the
  googleanalytics/google-analytics-mcp server (pinned submodule
  integrations/google-analytics-mcp @ 5131882), READ-ONLY (no --allow-write:
  the analytics.edit write tools stay off). The upstream is Python with a
  native stateless streamable-HTTP MCP endpoint (--transport http --stateless-http)
  on :8080 at /mcp - no stdio->HTTP adapter leg (the Immich/B2 class);
  integrations/Dockerfile.google-analytics builds the pinned submodule
  (repo-root context, python:3.12-slim + non-root appuser uid 10001, exec-form
  CMD starting the HTTP server on $PORT, default 8080) and the bridge dials
  it over the sidecar network. NO platform-level Google credentials anywhere:
  each end user registers a FREE public-PKCE web client in their own Google
  Cloud project (GOOGLE_CLIENT_ID, client_id_field - the Outlook per-user
  shape, the one config field) and pastes it on the card; the gateway flow
  resolves the client_id per user, exchanges the code, and stores the tokens
  (access_token + expiry) encrypted in the user's config blob. The upstream
  requires a Google OAuth Bearer on EVERY tool request (it never falls back
  to server-side ADC), so the access_token reaches the sidecar env as
  ANALYTICS_ACCESS_TOKEN (access_token -> ANALYTICS_ACCESS_TOKEN env_mapping)
  ONLY so the Bearer header template can resolve it into the per-request
  Authorization header - the Cloudflare/Mercury shape (the upstream reads the
  header, not the env var). oauth: authorize https://accounts.google.com/
  o/oauth2/v2/auth + token https://oauth2.googleapis.com/token + the
  https://www.googleapis.com/auth/analytics.readonly scope (read-only v1).
  test_tool = get_account_summaries (tools/list does NOT 401 with no token -
  the tool call does, so a bad token fails the dashboard test: missing token
  -> isError "Missing OAuth access token...", fake token -> upstream 401 in
  the tool result - both are caught by the connection-test route's isError /
  401 heuristics).
  CAVEAT (follow-up backend change, noted at the seed): build_authorize_url
  has no access_type/prompt support, so Google only issues a refresh_token
  when the authorize URL also carries access_type=offline + prompt=consent -
  without those, v1 tokens are hour-lived and the gateway refresh path 409s;
  reconnect covers it (users re-auth at most every hour).
  App icon (frontend/public/app-icons/google-analytics.png, official PD
  Wikimedia Commons brand mark - 512x512 RGBA) + the APP_ICONS entry in
  frontend/lib/mcp.ts landed in this push. Tests:
  backend/tests/test_mcp_google_analytics.py.
  Local-dev (subprocess) path: not wired (image-only) - the docker backend is
  the production path (the module's stdio/ADC path is upstream-local-dev only
  and does not fit the multi-tenant contract; the seed's command is a
  best-effort placeholder).
 - Immich is Template #23 and, unlike the remote-MCP class above, a real
  image sidecar: self-hosted photo management (barryw/ImmichMCP, pinned
  submodule integrations/immich-mcp @ 9f5bc39 = v3.3.5). The upstream is
  .NET 10 and serves its OWN streamable-HTTP endpoint, so there is no
  stdio->HTTP adapter leg (unlike the outlook/happyfox/clarity supergateway
  class): integrations/Dockerfile.immich (repo-root context, the csproj
  restore is NuGet-only so a single restore stage is safe, aspnet:10.0 +
  curl, HEALTHCHECK on /health) builds it as
  ghcr.io/kulik-labs-development/eepy-host-immich and the bridge dials it
  on :5000/mcp over the sidecar network. The /mcp endpoint has NO
  server-side auth (source-verified), so the seed carries no
  generated_secrets/headers (the eBay/Spotify posture): the isolation is
  the user's own IMMICH_BASE_URL + IMMICH_API_KEY, env_mapping is 1:1, and
  the sidecar is keyed per (user, credentials) and idle-reaped.
  runtime_config port/endpoint match the upstream's listen (5000, /mcp);
  static env pins ASPNETCORE_URLS + MCP_PORT. 49 tools (assets/albums/
  people/tags/shared links/activities + smart/metadata/OCR/explore search);
  test_tool = immich_ping. Reachability caveat in the card description: the
  Eepy host must be able to reach the user's Immich server, so a LAN-only
  instance is only usable from a deployment that can route to it. App
  icons for x / zoho / atlassian / immich landed in this push
  (frontend/public/app-icons/ + APP_ICONS in frontend/lib/mcp.ts). Tests:
  backend/tests/test_mcp_immich.py.

 - reMarkable is Template #25, same modular pattern from the
  `integrations/remarkable-mcp` git submodule (github.com/SamMorrowDrums/
  remarkable-mcp - MIT, Python/mcp 2.x, 14 tools over the reMarkable cloud
  API / tablet transport: browse/read/search/recent/image/export + library
  management - upload, markdown_to_pdf, mkdir, move, rename, delete - plus
  the interactive canvas tool). No stdio->HTTP adapter: the upstream serves
  its OWN native streamable-HTTP endpoint (the Immich/Google-Analytics
  posture). integrations/Dockerfile.remarkable (repo-root context, python:3.12-slim +
  curl + non-root appuser uid 10001, exec-form entrypoint resolving the
  container's own IP at start - the upstream rejects wildcard binds and
  loopback would be unreachable from the bridge - and runs --http on $PORT,
  default 8000, HEALTHCHECK) builds it as `eepy-host-remarkable` and the bridge
  dials it on :8000/mcp over the sidecar network. NO server-side auth and NO
  gateway auth gate: the upstream endpoint has no auth (source-verified) -
  the isolation is the user's own REMARKABLE_TOKEN riding env (env_mapping
  1:1, the eBay/Spotify posture), no generated_secrets/headers. The default
  surface is CLOUD transport (a one-time --register CODE at setup, paste the
  token); SSH / USB / local-dir transports exist upstream but are NOT in
  this seed (the ssh host/user/port/password/key fields are documented in
  the upstream README as the alternative). Uploads ride host-absolute file
  paths which the sidecar cannot resolve (out-of-band upload); exports use a
  short-lived in-process remarkableexport://{format}/{id} ResourceLink; OCR
  is best-effort (tesseract not installed in the image). test_tool =
  remarkable_status (read-only). Subprocess dev path NOT wired (image-only) -
  the upstream pins mcp>=2.3.0,<3.0.0 while the backend interpreter carries
  mcp 1.29.0. Tests: backend/tests/test_mcp_remarkable.py.
 - Outlook is Template #26, TWO cards sharing ONE image: `outlook_personal` (personal Microsoft accounts), `outlook_business` (work or school, per-user BYO app registration; 12-10: the third `outlook_business_employee` card - the same per-user mechanism with org-app client-ID help text - was deleted, so the two cards keep the Microsoft verbiage). The client id is per-user config in the eepy UI only (AZURE_CLIENT_ID -> env_mapping -> OUTLOOK_MCP_BUSINESS_CLIENT_ID, the business card's mechanism): no universal/platform setting, no tenancy env, no Eepy app registration (12-08: connections are self-serve per user - no env/superuser config channel, and no cross-auth: delegated scopes + per-user device code + per-user encrypted token, so each user only ever reaches their own signed-in account), and rides the SAME business-mode sidecar unchanged (the sidecar's OUTLOOK_MCP_BUSINESS_TENANT defaults to "common", so the device code signs in through the user's own org). The cleanroom rebuild of the 12-03 outlook-mcp (github.com/Glitch3dPenguin/microsoft-outlook-mcp, pinned submodule integrations/outlook-mcp @ d7f8cc3) - Python/mcp 2.x, 36 tools across Outlook email, calendar, OneDrive, and the opt-in SharePoint connect (connect-sharepoint-start/-complete), native streamable-HTTP in stateless mode on :8080/mcp (--transport http) - no stdio->HTTP adapter leg (the Google-Analytics posture). Auth is device code INSIDE the sidecar (MSAL): NO gateway oauth section, NO Bearer header, NO generated secrets - each user registers a free Azure app (public client, device-code flow, 3 base delegated Microsoft Graph scopes: Mail.ReadWrite, Calendars.ReadWrite, Files.ReadWrite) and pastes the client ID; SharePoint access is an opt-in elevated connect inside the same server (a second device flow for Sites.Read.All + Sites.Manage.All, the 12-09 base/elevated split) so the card flow stays the general Work or School one, existing 3-scope tokens keep working, and SharePoint tool calls fail cleanly where the tenant lacks the elevated grant (AZURE_CLIENT_ID -> env_mapping -> OUTLOOK_MCP_PERSONAL_CLIENT_ID / OUTLOOK_MCP_BUSINESS_CLIENT_ID; OUTLOOK_MCP_MODE static env selects the card). The MSAL token cache persists to OUTLOOK_MCP_CACHE_DIR (sidecar-created 0700 dir / 0600 file) so a completed device-code login survives sidecar reaps. integrations/Dockerfile.outlook (repo-root context, python:3.12-slim, non-root appuser uid 10001) builds `eepy-host-outlook` (ONE image, the mode is per-template env). test_tool = check-auth-status. Tests: backend/tests/test_mcp_outlook.py. (12-08: the token cache dir is mounted as a docker NAMED VOLUME eepy-cache-<key12> via the bridge's optional runtime_config cache_dir key, so a completed login survives reaps; optional long_running_tools names tools that ride LONG_CALL_TIMEOUT_S (default 1600s) instead of CALL_TIMEOUT_S, and the reaper (Instance.in_flight) stays off while they run.)
- TrueNAS is Template #27, the modular pattern from the `integrations/truenas-mcp`
  git submodule (github.com/truenas/mcp - AGPL-3.0-only, TypeScript Yarn 4
  monorepo, Node >=22, pinned at tag v0.1.17 = d035798). A THIN WRAP by design:
  this integration owns NO tool code - the catalog, the plan/confirm safety
  model and every handler stay upstream, so an upstream update is a pin bump.
  The upstream server is a stdio adapter only (packages/server over
  packages/base), so integrations/Dockerfile.truenas (repo-root context,
  node:22-slim) builds the workspace and wraps it with the pinned supergateway
  stdio->streamable-HTTP adapter on :3000 at /mcp - the Clarity shape - and
  installs the two packages with upstream's OWN scripts/docker-context.mjs +
  `npm install --omit=dev`, so the runtime tree matches the upstream image.
  integrations/eepy-truenas-entrypoint.sh materializes the upstream config file
  (TRUENAS_MCP_CONFIG=/config/config.json, dir 0700 / file 0600) from the
  card's values on every spawn. READ-ONLY BY DEFAULT via upstream's own
  `readOnly` config key (NOT a hand-kept name list): at the pin, tools/list
  returns 69 read-only tools by default and 133 with the write knob on
  (132 catalog tools + new_nas, 63 of them mutating); a mutating call in the
  default posture is refused before any system contact. The `tools` allowlist
  is the narrow-widening knob but is deliberately NOT a default - upstream
  rejects a name that stops being a tool, so a pin bump would fail the config
  at load. The API key rides the sidecar env and the generated config NAMES its
  variable (apiKeyEnv) rather than holding it (upstream's own recommended
  posture). Card fields: system name, bare host[:port], username, API key,
  optional tlsFingerprint OR allowSelfSigned (a stock self-signed lab system is
  otherwise REFUSED - the server verifies every certificate), and the write
  knob. Upstream is EARLY ACCESS and asks for lab/test systems only: its tools
  change systems (pool_create erases disks). test_tool = system_info (read-only,
  so the connection test works on the default posture). App icon:
  frontend/public/app-icons/truenas.png. Subprocess dev path needs a one-time
  `yarn install --immutable && yarn build` in the submodule plus a hand-written
  config; production uses the docker backend.
 - Steam is Template #28, a THIN WRAP on the modular pattern from the
 `integrations/steam-mcp` git submodule (github.com/dsp/mcp-server-steam -
 MIT, Rust workspace, 14 tools: library / play time / taste profile, store
 facts, buy advice, deals, recommendations + 5 memory tools; pinned at tag
 v2.0.0 = 678c3ff). The upstream is alpha (v2 has not been run against the
 live Steam Web API or a hosted client - stated in the card description).
 Native streamable-HTTP in upstream's `http` mode on :8080 at /mcp - no
 stdio->HTTP adapter leg; integrations/Dockerfile.steam mirrors the upstream
 Dockerfile (rust builder + distroless nonroot) and runs token auth. The
 bridge mints `MCP_AUTH_TOKENS` per sidecar (generated_secrets; 64-hex, the
 upstream wants 32+ chars) and sends it as the `Authorization` header plus a
 fixed `Host: eepy-sidecar:8080` matching the seed's static-env
 MCP_PUBLIC_URL (the upstream's Host check accepts only localhost, the
 listen address, or the public-url host, and the bridge dials the container
 IP - the Portainer fixed-Host shape). Credentials ride env 1:1
 (STEAM_API_KEY, STEAM_ID, optional ITAD_API_KEY / STEAM_COUNTRY /
 STEAM_LANGUAGE; region + language are config_schema "select" fields -
 dropdowns carrying the Steam store region list and the Steam language
 names, first option "auto" = the upstream defaults (profile country /
 english) - the wizard renders type "select" as a dropdown, 12-20). The
 seed carries cache_dir /data = the named volume
 backing the upstream's SQLite (STEAM_MCP_DATA_DIR), so memories and the
 recommendation log survive sidecar reaps (the Outlook cache_dir shape) and
 the volume dies with the owning connection. test_tool = get_profile (a
 live Steam call - a bad key or hidden Game details fails the dashboard
 test loudly). Subprocess dev path NOT wired (image-only; the upstream is a
 Rust workspace - the GA/remarkable posture).
 - Inbound MCP OAuth (Eepy Host as the AUTHORIZATION SERVER): the native
   MCP endpoint is a spec-compliant MCP OAuth protected resource, so an
   OAuth-capable MCP client (Gemini, Claude Desktop, Cursor, opencode)
   connects from the bare URL alone. `api/mcp_oauth_inbound.py` serves the
   RFC 9728 protected-resource metadata (at
   `/api/mcp/.well-known/oauth-protected-resource` + the path-suffix form
   `/.well-known/oauth-protected-resource/api/mcp/mcp`), the RFC 8414 AS
   metadata (`/.well-known/oauth-authorization-server`), RFC 7591 dynamic
   client registration (`POST /api/mcp/oauth/register` - public PKCE
   clients ONLY, `token_endpoint_auth_method "none"`, `redirect_uris`
   https or http-loopback; this is the piece that makes the flow
   URL-only), and the browser legs (`GET /api/mcp/oauth/authorize` ->
   backend-SERVED login page `POST /api/mcp/oauth/login` -> consent page
   -> `POST /api/mcp/oauth/consent` -> 302 with a one-time code). The
   login page is backend-served because eepy sessions are
   localStorage-based on the FRONTEND origin and the OAuth redirect lands
   on the API origin, so the dashboard session cannot be reused: login
   sets an HttpOnly `eepy_mcp_oauth` cookie (JWT kind
   `mcp-oauth-session`, 10 min); the signed form context (kind
   `mcp-oauth-ctx`) carries the authorize params through the forms and IS
   the CSRF token. `POST /api/mcp/oauth/token` exchanges the code (PKCE
   S256 verified) for a 60-min access JWT (kind `mcp-oauth`) + a 30-day
   refresh token (`mcprt_...`, SHA-256-HASHED at rest in
   `mcp_oauth_refresh_tokens`, STRICT rotation: a use revokes the row, a
   replay is dead); registered clients live in `mcp_inbound_clients`
   (not user-owned - a client id can be shared, so account deletion
   leaves them). The access token resolves to its owning user on the SAME
   routes a Tool API Key unlocks (`_resolve_scoped_user` with
   `allow_mcp_oauth=True`, kind check in `api/mcp_endpoints.py`) and is
   rejected everywhere else (the default `decode_access_token` in
   `backend/auth.py` refuses kind="mcp-oauth"). Scope v1 = a single `mcp`
   scope; per-template scopes are a later extension. Base URL =
   `MCP_OAUTH_BASE_URL` env or `https://api.eepy.host` (call-time read via
   `mcp_oauth.oauth_base_url()`, shared with the outbound layer).
   ROUTE-ORDERING GOTCHA: the inbound router + the three well-known GETs
   are included BEFORE `mcp_router` in `main.py` on purpose - the
   mcp_router's two-segment `mcp_proxy_alias` catch-all (bound last in
   that module) would shadow them with a 401. The outbound hosted-OAuth
   layer (`api/mcp_oauth.py`, Eepy as the CLIENT of another provider) is
   untouched.
 - The unified proxy (`/api/mcp/proxy/{template_id}/{tool_name}`) routes by
  template `runtime`: `mcp-server` → generic bridge (`api/mcp_bridge.py`),
  `native` → hardcoded `TEMPLATE_REGISTRY` (HappyFox reference path, kept for
  rollback).
- Open WebUI integration: per-user **Tool API Keys** (`eekey_...`, one key
  unlocks every integration) + a single unified OpenAPI spec for import.
  The spec is generated from the DB (admin-discovered `tools/list` output for
  mcp-server templates; `TEMPLATE_REGISTRY` for native). Open WebUI calls the
  API from **its browser origin** (spec fetch AND proxy calls), so CORS is
  wildcard by default (`CORS_ORIGINS` env pins an exact list; safe because
  auth is Bearer-token only, no cookie sessions). Open WebUI also **appends
   `/openapi.json`** to the pasted URL, so users paste the base URL
   (`https://<host>/api/mcp`) and the backend serves the spec at BOTH
   `/api/mcp/openapi.json` and `/api/mcp/openapi.json/openapi.json`.
- MCP Library UX: the catalog cards are compact (app icon from
  `frontend/public/app-icons/` — template id → file map in `frontend/lib/mcp.ts`
  — name, category chip, Connect) with NO description; each card links to a
  per-template info page (`/dashboard/servers/library/{template_id}`,
  `app/dashboard/servers/library/[templateId]/page.tsx`) carrying the full
  description, the icon, a Connect button, and the upstream GitHub repo
  (`MCPTemplate.repo_url`, seeded per template) as an author credit /
  code-audit link. A superuser-curated `is_certified`
  flag (MCPTemplate; NO seed starts True) rides `GET /api/mcp/templates/list`
  and renders the "Eepy Certified" chip (the yellow hexagon,
  `frontend/public/badges/epyy-certified.png`, 14px mark + literal label,
  `src/components/TemplateBadges.tsx`) in the card's top-right corner and
  beside the info page title. The sidecar-class premium marker is the
  MATCHED PAIR: the cyan P badge chip (the frontend derivation
  `runtime === 'mcp-server' && !hosted`, `frontend/public/badges/premium.png`)
  in the same corner (stacked under the certified chip when both apply) +
  the info page title - the rotated amber corner ribbon it replaces is gone.
  The two badges are a matched pair by design: same shape, size and label
  treatment; only color + mark differ.
- Quick Filters (12-13): the library search sits LEFT-aligned, and a "Quick
  Filters" button (closed by default) opens a chip window over the categories
  with live counts — single-select, Esc / outside-click closes. An active
  filter shows one state line under the search row with a Clear filter link,
  so the filtered grid stays readable with the window closed. Component:
  `frontend/src/components/QuickFilters.tsx`.
- **Multi-instance connections (`instance_key`):** a user may connect the SAME
  template more than once (two Portainer servers, a personal + a work Spotify).
  `UserMCPConfig` carries `instance_key` (nullable, normalized lowercase
  `[a-z0-9-]` max 32 — 422 at register on anything else) + `last_error`;
  NULL/empty instance_key = the PRIMARY instance, which is what every row
  predating the feature holds, so **back-compat is total**: the 3-segment proxy
  shape `/api/mcp/proxy/{template}/{tool}` and every already-pasted URL resolve
  the primary — the UNKEYED row ONLY, oldest first; there is no fallback to a
  keyed row, so a keyed-only account gets an explicit 404 naming the keyed
  instances and the `?instance=` / `/inst/{key}` addressing instead of a silent
  repoint (and an unscoped DELETE can never touch a keyed row). Additional
  instances ride the PATH segment
  `/api/mcp/proxy/{template}/inst/{instance_key}/{tool}` (path, not query: Open
  WebUI composes spec paths onto the pasted base URL) and the native MCP tool
  name `{template}__{instance_key}__{tool}`. Upsert granularity
  is (owner, template, instance) — saving one instance never touches another,
  and uniqueness is enforced AT THE DB by two PARTIAL unique indexes
  (`uq_user_mcp_configs_primary_instance` on (owner, template) WHERE the key is
  NULL/empty + `uq_user_mcp_configs_instance_key` on (owner, template,
  instance_key) WHERE keyed; the model declares them for fresh installs,
  `sync_database_schema()` rolls them forward on existing ones, and a duplicate
  register that races the upsert maps to a 409 at the route). Register edit
  semantics MERGE over the stored credentials: every NON-BLANK received value
  overwrites, a blank/absent key keeps the stored value (any key — oauth token
  blobs and out-of-schema keys survive an edit save; the wizard's edit mode
  drops the HTML `required` attribute to match). Usage counting (`last_used_at`)
  bumps the RESOLVED row — a keyed-instance call never bumps an arbitrary row.
  Deleting one instance tears sidecars down ONLY when no active row for the
  (user, template) pair remains (the bridge key is (user, template, creds-hash),
  so instances sharing credentials share a sidecar); the deleted row's bridge
  key is marked DEAD before the delete commit (and revived on re-register of
  the same credentials) so a concurrent call can never re-spawn the sidecar
  after the kill. Tests: `backend/tests/test_mcp_multi_instance.py`.
- **Per-connection tool capture + auto-discovery:** every config row can carry
  its OWN tools/list capture (`UserMCPConfig.discovered_tools_json` +
  `tools_captured_at` + `discovery_failed`). The USER discover route
  (`POST /config/{tpl}/discover` — rate-limited on the same per-user budget as
  the proxy/test, and its DB work runs off the event loop: the Fernet decrypt,
  the previous-capture parse and the diff fingerprinting are `to_thread`-ed,
  because re-capturing a 299-tool template is 299 `json.dumps` of fingerprint)
  and the best-effort AUTO-capture that a successful register fires as a
  post-commit background task (sidecar-backed mcp-server templates only;
  connect succeeds regardless of the capture outcome) write the ROW's capture;
  the superuser route keeps writing the template row (the official capture —
  and only a FALLBACK: see the runbook's step 2 for the propagation model and
  the `?refresh_rows=true` lever that pushes a new official capture to the
  connections that already froze their own). The EFFECTIVE
  schema for the proxy tool check, the OpenAPI spec entries and the native MCP
  tools/list is the row's capture when present, else the template row — one
  user's narrower capture never 404s another user's tools. The dashboard card
  renders a captured/stale/failed badge from the row's capture state AND the
  EFFECTIVE tool count (`effective_tool_count` / `captured_tool_count` on
  `GET /config/list`): the number on the card is the number the caller can
  actually call, with the official count as a delta hint when the row's capture
  is narrower than the template's (there is deliberately NO shrink refusal — a
  legitimately shrunk upstream still sticks). Manual Discover stays the debug
  re-capture (hidden on hosted/native cards — the route 400s for them).
  Discovery spawns an EPHEMERAL probe sidecar keyed
  per CALLING user (`key_for(user.id, ...)`) and its user-facing 502s stay
  generic — the sidecar log tail stays in the backend logger. The register
  auto-capture is BOUNDED on both axes (it spawns a sidecar holding the
  caller's decrypted creds): it is charged to the SAME per-user MCP budget as
  the proxy/test/discover routes (over budget = skip + log; the connect is
  unaffected) and concurrent captures of one (user, template, credentials)
  collapse onto an in-flight set (`_AUTO_CAPTURE_INFLIGHT`, node-local like the
  sidecars themselves), so a `POST /config/register` loop cannot spawn N
  sidecars of one image. Tests: `backend/tests/test_mcp_multi_instance.py`.
- **My MCP Servers tab (frontend):** `MCPServersPanel` mode="mine" delegates to
  `src/components/MyMcpServersSections.tsx` — configs grouped per template into
  a section per integration (header + "N instances" chip when a template has 2+
  active rows), one card per instance (status pill from `GET /config/status`,
  the EFFECTIVE tool count with the official-count delta hint, hosted marker —
  shown ONLY for runtime_config.url templates,
  captured/stale/failed tool-capture badge, proxy URL + copy, live test,
  per-card Discover, edit wizard in instance mode, disconnect) and a stats
  block that is COLLAPSED BY DEFAULT, fed by `GET /config/{template}/usage`
  (real numbers off the metering rows — see "Metering"; the null-tolerant empty
  state in `UsageChart` is now only for a route that failed). Every section
  carries a "New instance"
  button (single-row sections included — that is how a second row is born):
  it opens the wizard in instance-CREATE mode (editable instance key, client-
  validated against the server's alphabet; EDIT keeps the key read-only) — and
  for an OAuth template that CREATE mode still collects the key + label even
  when the template has NO schema fields (the login button alone would have
  silently re-logged the primary), then starts a login scoped to the new key
  (`?instance=` on the authorize route). The
  Discover button is hidden on hosted/native/un-approved cards (the route
  400s/404s for them) and the edit pencil is disabled (with a title) when the
  template is no longer in templates/list — no dead modals. Per-instance
  open/closed state lives in that component so a list refresh does not reset
  it. mode="library" (catalog + superuser Tool Discovery) is untouched.
- **AI Platform connector (native MCP):** `POST /api/mcp/mcp` is a real
  Model Context Protocol endpoint (mcp SDK `StreamableHTTPSessionManager`,
  **stateless** + JSON responses — multi-replica safe, no SSE buffering
  issues) implemented in `api/mcp_stream.py`. Same one-key contract as the
  proxy: a Tool API Key (or session JWT) + URL is the whole setup for
  opencode / Claude Desktop / Cursor / any streamable-HTTP MCP client.
  `tools/list` is PER-USER (only the caller's ACTIVE connections, names
  `{template}__{tool}` for the primary instance and
  `{template}__{instance_key}__{tool}` for that template's additional
  instances); `tools/call` routes exactly like the REST proxy
  (bridge for mcp-server, registry for native) with the same per-call
  credential checks; built-in `eepy__status` tool shows what is connected
  (including the instance keys per template).
  The dashboard's "AI Platforms (MCP)" flow
  (`AIPlatformConnectorPanel`) creates keys in its first step (the
  key-management list it used to render there - view / revoke / remove -
  moved to the overview's Eepy API keys section, 12-20 round 3) and offers
  the copy-paste config for the client it is opened for (all three only in
  the generic no-platformKey opening). Eepy-side tools surface upstream errors as `isError` MCP
  results (never transport errors) so the agent can read and react to them.
  An unauthenticated (or rejected) 401 additionally carries
  `WWW-Authenticate: Bearer resource_metadata="..."` - the RFC 9728
  discovery hook that lets an OAuth-capable MCP client start the inbound
  OAuth flow from the bare URL (see the "Inbound MCP OAuth" Current State
  bullet); the access tokens that flow from it are admitted on this
  endpoint's surface only.

## Key Architecture Decisions

1. **Single backend endpoint per integration** — proxy routes; the
   integration code itself lives in an upstream MCP server repo (sidecar),
   never vendored into this backend. We own ONE generic bridge.
   (`runtime=native` + `TEMPLATE_REGISTRY` is the legacy/reference path only.)
2. **Credentials encrypted at rest** in PostgreSQL (`credentials_json`
   column) via Fernet. Decrypted ONLY temporarily inside request handlers —
   NEVER written to disk or logs.
3. **Fernet key resolution** (`backend/utils/crypto.py`): `MCP_ENCRYPTION_KEY`
   env var (valid Fernet key) takes priority; otherwise a key is derived
   deterministically from `SECRET_KEY` (SHA-256 → urlsafe b64). This fallback
   means rotating `SECRET_KEY` rotates the credential encryption key too —
   if you ever rotate it in production, stored credentials stop decrypting.
4. **Admin approval gate** — templates only appear in the library once a
   superuser sets `approved_by_admin` / `enabled_global`. This is also where
   the monetization pipeline starts (user template requests → admin review).
5. **Role hierarchy** — strict USER / SUPERUSER roles. Every `/superuser/*`
    endpoint enforces the role server-side via a dependency; frontend gating
    (`AuthContext.user.role === 'superuser'` — the UserRole StrEnum values are
    lowercase) is cosmetic only — the backend is the source of truth.
6. **User-facing connections are self-serve, per user** (decided 12-08) —
   nothing a USER needs to connect is configured via tenancy ENV or
   superuser settings: every connection is entered by that user in the
   eepy UI (per-user fields, encrypted at rest, fully independent per
   user — no universal setting for a user group, no shared
   credential, no cross-authentication path). Instance env still carries
   infrastructure config (database, keys, deployment) — never
   connection config.

## Technical Stack

- **Frontend:** Next.js (App Router) + TypeScript, Tailwind ("Retro Cozy"
  pixel-art aesthetic: warm `night` aubergine base with `eepy-blush` /
  `eepy-pink` / `eepy-sage` / `eepy-amber` accents, chunky 2px borders, hard
  shadows, dithered sky + scanline textures). Fonts via next/font: Pixelify
  Sans (`font-pixel`), VT323 (`font-console`), Nunito (`font-body`). Lucide
  React icons; brand marks = the Eepy-chan hero art
  (`assets/images/eepy-chan.png`) + the pixel zzz favicon mark
  (`src/components/ZzzLogo` over `public/favicon.png`).
- **Backend:** FastAPI, PostgreSQL via SQLAlchemy (sync), schema bootstrap at
  boot (`Base.metadata.create_all` + `sync_database_schema()` in `main.py`,
  both idempotent; `alembic/` holds env scaffolding only — no version files —
  and `backend/run_migrations.py` is a standalone CREATE TABLE script for the
  MCP tables), JWT auth (PyJWT), slowapi rate limiting on auth routes,
  `mcp` SDK + `docker` SDK for the modular sidecar bridge.
- **Deploy:** Docker Compose in `deploy/` (db + backend + frontend), GHCR
  images via CI.

## Repository Layout

```
├── backend/
│   ├── main.py               # FastAPI app, router mounting, template seeding,
│   │                         #   superuser routes, superuser bootstrap
│   ├── auth.py               # JWT encode/decode (PyJWT; migrated from
│   │                         #   python-jose — jose is unmaintained, CVE-2024-29370)
│   ├── database.py           # engine/session (DATABASE_URL from env)
│   ├── run_migrations.py     # standalone MCP-tables CREATE script (recovery
│   │                         #   path; boot itself uses create_all +
│   │                         #   sync_database_schema in main.py)
 │   ├── api/
 │   │   ├── mcp_endpoints.py  # ALL MCP routes: tool keys, template list,
 │   │   │                     #   config register/list/delete/test/mcp-url,
 │   │   │                     #   unified proxy (routes by runtime), unified
 │   │   │                     #   OpenAPI spec (from DB + registry),
 │   │   │                     #   MCP_STREAM_PATH + the eekey scope check
 │   │   ├── mcp_stream.py     # native MCP endpoint (AI Platform connector):
 │   │   │                     #   streamable-HTTP at /api/mcp/mcp (stateless),
 │   │   │                     #   ASGI auth middleware, per-user tools/list,
 │   │   │                     #   tools/call → bridge/registry routing
│   │   ├── mcp_oauth_inbound.py  # inbound MCP OAuth AS (Eepy Host as the
│   │   │                         #   authorization server for MCP clients):
│   │   │                         #   RFC 9728/8414 metadata, RFC 7591 DCR,
│   │   │                         #   authorize/login/consent pages, token
│   │   │                         #   endpoint (PKCE S256 + strict refresh
│   │   │                         #   rotation) - the URL-only connect
 │   │   ├── mcp_bridge.py     # modular sidecar bridge: spawn/reuse per-user
 │   │                         #   MCP sidecars (subprocess or docker), speak
 │   │                         #   MCP (tools/list, tools/call), idle reaper
│   │   ├── signed_files.py    # signed-URL asset wrapper: mint/verify HMAC tokens (900s TTL) + the GET /api/mcp/asset/{token} route
│   │   └── requests_endpoints.py  # /api/requests: platform-request
│   │                             #   submissions (POST), the read-all feed
│   │                             #   (GET), owner-or-superuser delete
│   │                             #   (DELETE), the private per-request
│   │                             #   comment thread (GET/POST /{id}/comments)
│   ├── models/
│   │   └── mcp_models.py     # MCPTemplate, UserMCPConfig, MCPUserToolKey,
│   │                         #   MCPSidecar (durable sidecar tracking),
│   │                         #   MCPTemplateRequest, MCPUsageEvent (metering),
│   │                         #   MCPClientRegistration, MCPInboundClient +
│   │                         #   MCPOAuthRefreshToken (inbound MCP OAuth),
│   │                         #   UserPlatformRequest (platform-request
│   │                         #   submissions), UserRequestComment
│   │                         #   (per-request comment threads)
│   ├── utils/
│   │   ├── crypto.py         # Fernet encrypt/decrypt (+ SECRET_KEY fallback)
│   │   └── logging_setup.py  # shared logger config (used across backend)
│   ├── alembic/              # migration scaffolding (env.py only — no
│   │                         #   version files; boot schema = create_all +
│   │                         #   sync_database_schema)
│   ├── requirements.txt
│   └── Dockerfile            # backend image (built by CI)
├── frontend/
│   ├── app/                  # App Router pages: /auth, /dashboard/* (the
│   │                         #   dashboard sidebar in app/dashboard/layout.tsx
│   │                         #   links /dashboard/requests — the
│   │                         #   platform-request feed, visible to all users)
│   ├── public/app-icons/     # per-integration app icons (PNG, alpha) shown on
│   │                         #   the library cards + template info pages;
│   │                         #   template id -> file map in lib/mcp.ts
│   ├── public/badges/        # template badge marks (256px PNG, transparent):
│   │                         #   eppy-certified.png - the yellow hexagon behind
│   │                         #   the "Eepy Certified" chip; premium.png - the
│   │                         #   cyan hexagon with the black P behind the
│   │                         #   "Premium" chip (TemplateBadges)
│   ├── context/AuthContext.tsx
│   ├── lib/api.ts            # getApiUrl(): *.eepy.host → https://api.eepy.host
│   ├── lib/mcp.ts            # template icon map, repo-label helper
│   ├── public/platform-icons/ # official marks for the overview's connect
│   │                          #   marquee + the setup wizard's platform cards
│   │                          #   (transparent PNGs, 256px; the paperclip
│   │                          #   wordmark 512w; open-webui + hermes keep
│   │                          #   their white rounded brand tiles)
│   ├── src/components/       # MCPConnectionWizard, OpenWebUIExportPanel,
│   │                         #   AIPlatformConnectorPanel, AIPlatformWizard
│   │                         #   (the overview's setup-wizard picker),
│   │                         #   GeminiOAuthPanel, CustomPlatformPanel,
│   │                         #   UsageHistoryPanel (the Admin Panel's
│   │                         #   per-user usage drill-down)
│   └── Dockerfile            # frontend image (built by CI)
├── deploy/
│   ├── docker-compose.yml    # db + backend + frontend (no secrets in file)
│   └── stack.env.example     # secret reference — copy to stack.env and fill in
│                             #   (named stack.env, not .env, because the stack
│                             #   is normally deployed via Portainer)
├── tools/
│   ├── eepy_mcp_shim.py    # stdio MCP bridge for local agents (opencode):
│   │                       #   spec-driven tools over the unified proxy —
│   │                       #   see "opencode MCP bridge" under Testing
│   └── .eepy_env           # git-ignored: EEPY_BASE_URL / EEPY_TOOL_KEY
├── opencode.json           # opencode dev config: eepy-local shim (disabled
│                           #   by default). The production eepy connection
│                           #   (native endpoint + key) lives in the USER-
│                           #   level opencode config — never committed
├── integrations/
│   ├── Dockerfile.happyfox   # builds the submodule into the sidecar image
│   ├── Dockerfile.ebay       #   (build context = repo root; see .github/workflows/main.yml)
│   ├── Dockerfile.portainer  #   (mirrors the upstream Dockerfile; repo-root context)
│   ├── Dockerfile.warden     #   (mirrors the upstream Dockerfile; npm ci runs
│   │                         #    the postinstall Vaultwarden patch — no
│   │                         #    --ignore-scripts)
│   ├── Dockerfile.proxmox    #   (pip-installs the submodule; upstream pyproject
│   │                         #    already pins mcp<2, no extra pin needed)
│   ├── Dockerfile.trmm       #   (pip-installs the submodule; upstream pins
│   │                         #    mcp==2.0.0 exactly — its own SDK line,
│   │                         #    so the subprocess dev path uses its own venv)
│   ├── Dockerfile.clarity    #   (tsc-builds the submodule with --noCheck —
│   │                         #    upstream has type-level errors; wraps the
│   │                         #    stdio-only server with pinned supergateway
│   │                         #    stdio→streamable-HTTP on :3000)
│   ├── Dockerfile.bookstack  #   (digest-pinned oven/bun; Bun runs the TS
│   │                         #    source directly — no compile step; HTTP
│   │                         #    mode on :3000 at /message)
│   ├── Dockerfile.spotify    #   (node:26-alpine — upstream engines pin
│   │                         #    node >=26.8.1; entrypoint materializes
│   │                         #    spotify-config.json from the sidecar env;
│   │                         #    HTTP mode on :3000 at /mcp)
│   ├── Dockerfile.ghost      #   (mirrors the upstream Dockerfile; single-file
│   │                         #    Python/FastMCP server; mcp 1.x pinned upstream)
│   ├── Dockerfile.invoiceninja # (node:20-alpine; npm ci + tsc build of the
│   │                         #    submodule; streamable-HTTP on :8000 at /mcp)

│   ├── Dockerfile.remarkable #   (python:3.12-slim; pip-installs the submodule;
│   │                         #    native streamable-HTTP on :8000; HEALTHCHECK;
│   │                         #    non-root; exec-form entrypoint resolves the
│   │                         #    container IP)
│   ├── Dockerfile.truenas   #   (node:22-slim; yarn 4 workspace build of the
│   │                         #    submodule packed with upstream's own
│   │                         #    scripts/docker-context.mjs; wraps the
│   │                         #    stdio-only server with pinned supergateway
│   │                         #    stdio->streamable-HTTP on :3000 at /mcp)
│   ├── Dockerfile.steam     #   (mirrors the upstream Dockerfile: rust
│   │                         #    builder + distroless nonroot; the sidecar
│   │                         #    runs upstream's http mode on :8080 with
│   │                         #    token auth - see the Template #28 note)
│   ├── eepy-truenas-entrypoint.sh # (materializes the upstream config.json from
│   │                         #    the sidecar env at spawn, mode 0600; sets the
│   │                         #    read-only default; owns no tool code)
│   ├── happyfox-mcp/         # GIT SUBMODULE → Glitch3dPenguin/happyfox-mcp
│   ├── ebay-mcp/             # GIT SUBMODULE → YosefHayim/ebay-mcp
│   ├── portainer-mcp/        # GIT SUBMODULE → portainer/portainer-mcp
│   ├── warden-mcp/           # GIT SUBMODULE → icoretech/warden-mcp
│   ├── proxmox-mcp/          # GIT SUBMODULE → RekklesNA/ProxmoxMCP-Plus
│   ├── trmm-mcp/             # GIT SUBMODULE → shin2344234/trmm-mcp
│   ├── clarity-mcp/          # GIT SUBMODULE → microsoft/clarity-mcp-server
│   ├── bookstack-mcp/        # GIT SUBMODULE → pnocera/bookstack-mcp-server
│   ├── spotify-mcp/          # GIT SUBMODULE → marcelmarais/spotify-mcp-server
│   ├── ghost-blog-mcp/       # GIT SUBMODULE → Glitch3dPenguin/ghost-blog-mcp
│   ├── invoiceninja-mcp/     # GIT SUBMODULE → Glitch3dPenguin/Invoice-Ninja-MCP
│   ├── remarkable-mcp/       # GIT SUBMODULE → SamMorrowDrums/remarkable-mcp
│   ├── outlook-mcp/          # GIT SUBMODULE → Glitch3dPenguin/microsoft-outlook-mcp
│   ├── truenas-mcp/          # GIT SUBMODULE → truenas/mcp (tag v0.1.17)
│   └── steam-mcp/            # GIT SUBMODULE → dsp/mcp-server-steam (tag v2.0.0 = 678c3ff)
└── assets/
```

## MCP API Surface (implemented)

All under `/api/mcp` (router prefix in `api/mcp_endpoints.py`):

| Method & Path | Purpose | Auth |
|---------------|---------|------|
| `POST /api/mcp/api-keys` | Create (ADD) a Tool API Key (`eekey_...`) — never replaces existing keys; a user may hold several active keys | USER |
| `GET /api/mcp/api-keys` | List keys (prefix only, never plaintext; `can_reveal` says whether re-view is possible) | USER |
| `DELETE /api/mcp/api-keys/{key_id}` | Revoke a key (soft — the entry stays listed). `?hard=true` physically deletes the row (the UI "remove entry" action for revoked keys) | USER (owner) |
| `POST /api/mcp/api-keys/{key_id}/reveal` | Re-view a key's plaintext after re-entering the account password (body `{"password": ...}`) — decrypts the Fernet copy stored at creation; 401 wrong password, 410 legacy key without a stored copy | USER |
| `GET /api/mcp/platforms` | The user's connected AI platforms (the Overview's Active Connections cards), newest first — one row per completed setup-wizard run, the same platform key may repeat (the Overview's "Connected platforms" stat counts these rows). The list is never seeded from anything else — the 12-20 backfill seed passes were removed after the migration finished (rows created during that window are ordinary rows now, and Remove stays removed) | USER |
| `POST /api/mcp/platforms` | Record a completed wizard run (save-as-platform): `{platform}` = a fixed key (`custom`, `open-webui`, `gemini`, `opencode`, `claude-desktop`, `cursor` — anything else 400s) + optional `display_name` (defaults to the key's label, max 60). A connection RECORD only — no credentials, no sidecar, no config row | USER |
| `PATCH /api/mcp/platforms/{platform_id}` | Rename one of the user's connected platforms (`display_name` only — the card's edit path) | USER (owner) |
| `DELETE /api/mcp/platforms/{platform_id}` | Remove one of the user's connected platforms (the card's remove path; owner-scoped, 404 for another user's row) | USER (owner) |
| `GET /api/mcp/templates/list` | Approved+enabled templates with config schemas + `repo_url` (upstream repo, author credit / code-audit link) + `is_certified` (the superuser-curated "Eepy Certified" badge marker - no seed template starts True) | USER |
| `POST /api/mcp/config/register` | Save credentials for a template (encrypted on write). Optional `instance_key` (+ `name_display`/`display_name`) — the upsert target is (owner, template, instance), so several instances of one template coexist; no key = the primary row. Edit saves MERGE over the stored creds (a BLANK received value keeps the stored one for ANY key — see "Edit-merge semantics" under Critical Developer Nuances); a duplicate register races to a 409 (partial unique indexes); a successful register fires a best-effort post-commit auto-discovery (never fails the register; budgeted + deduped) | USER |
| `GET /api/mcp/config/list` | User's active configs, one row per INSTANCE (`instance_key`, `name_display`, `last_error`, `discovery_state` capture badge, `effective_tool_count` / `captured_tool_count` — the tool count the card must render; no plaintext creds) | USER |
| `GET /api/mcp/config/status` | Per active config row → `{id, state}` where state is `connected` (a live sidecar for its (user, template, creds) key on this node, or a hosted template), `idle` (active, no live sidecar) or `error` (`last_error` set) | USER |
| `DELETE /api/mcp/config/{template_id}?instance=` | Remove ONE instance's config + stored creds. Sidecars are torn down only when no active row for the (user, template) pair remains (shared bridge key) | USER (owner) |
| `GET /api/mcp/config/{template_id}/mcp-url?instance=` | Instance-scoped proxy URL (`/inst/{key}` segment for keyed instances) | USER |
| `POST /api/mcp/config/{template_id}/test?instance=` | Test stored credentials live; the verdict is recorded on the row (`last_error`) | USER / Tool Key |
| `POST /api/mcp/config/{template_id}/discover?instance=` | Per-user tool discovery: the SAME ephemeral-sidecar tools/list capture the superuser route uses (shared `capture_tools_for_config`), storing the ROW's per-connection capture (`discovered_tools_json`) and returning the `{tool_count, added, removed, changed}` diff against the row's previous capture. Charged on the same per-user budget as the proxy/test; rate-limited 429 when over | USER |
| `GET /api/mcp/config/{template_id}/usage?instance=` | Per-instance usage stats read off the metering rows: `{template_id, instance_key, calls, responses, series}` — `calls` / `responses` are windowed to the fixed 30-day range (`USAGE_WINDOW_DAYS`; `responses` = ok only), `series` is calls per day for the last 30 days (zero-filled, oldest → newest). See "Metering" | USER |
| `GET /api/mcp/usage/summary` | The overview's account-wide stat: `{calls, responses, errors, last_used}` over the SAME fixed 30-day window (`_usage_window_start()`), summed across ALL of the caller's templates + instances. Raw rows retain >= 1 year (billing); this does not sum beyond the window | USER |
| `GET/POST/PUT /api/mcp/proxy/{template_id}/{tool_name}` | The core proxy: decrypt in memory → call upstream → stream back. ALSO bound at `/api/mcp/{template_id}/{tool_name}` (no `proxy` segment) via `mcp_proxy_alias` so pre-fix Open WebUI spec imports (which call the base-URL + path shape) keep working | USER / Tool Key |
| `POST /api/mcp/mcp` | The native MCP endpoint (AI Platform connector): streamable-HTTP JSON-RPC (`initialize`, `tools/list`, `tools/call`) served by `api/mcp_stream.py` — per-user tool list, proxy-equivalent calls, `eepy__status` built-in. NOT a FastAPI route (ASGI middleware + SDK session manager); see "Native MCP endpoint" below | USER / Tool Key |
| `GET /api/mcp/.well-known/oauth-protected-resource` + `GET /.well-known/oauth-protected-resource/api/mcp/mcp` | RFC 9728 protected-resource metadata for the native MCP endpoint - the same document under both well-known forms; the document the endpoint's 401 `WWW-Authenticate` names (served by `api/mcp_oauth_inbound.py`) | public |
| `GET /.well-known/oauth-authorization-server` | RFC 8414 authorization-server metadata: authorize / token / register endpoints, public PKCE S256 clients only, single `mcp` scope | public |
| `POST /api/mcp/oauth/register` | RFC 7591 dynamic client registration - public PKCE clients ONLY (`token_endpoint_auth_method "none"`, anything else 400s), `redirect_uris` must be https or http-loopback, mints `mcpoc_...` ids into `mcp_inbound_clients`. The piece that makes the whole flow URL-only (nobody enters a client id or secret) | public |
| `GET /api/mcp/oauth/authorize` | The browser leg: validates `response_type=code` + PKCE S256 + the registered client + registered `redirect_uri` + scope, then renders the backend-served login page (no session cookie) or the consent page (with one). The signed form context (JWT kind `mcp-oauth-ctx`, 10 min) carries the authorize params through the forms and IS the CSRF token | public (pages) |
| `POST /api/mcp/oauth/login` | The API-origin login step - eepy sessions are localStorage-based on the frontend origin, so the dashboard session cannot be reused here. Identifier (username OR email, case-insensitive) + password with timing-equalized rejection (dummy-hash check for unknown users); sets the HttpOnly `eepy_mcp_oauth` cookie (kind `mcp-oauth-session`, 10 min) and 302s back to the authorize URL rebuilt from the signed ctx. Rate-limited 10/min | public (form) |
| `POST /api/mcp/oauth/consent` | `decision=approve` -> one-time authorization code (JWT kind `mcp-oauth-code`, 5 min, carries sub / client / redirect_uri / code_challenge / scope) + 302 to the registered `redirect_uri` with `code` + `state`; `decision=deny` -> `error=access_denied`; the session cookie is deleted either way | session cookie |
| `POST /api/mcp/oauth/token` | `authorization_code` (PKCE S256 verify + code/client/redirect_uri match) or `refresh_token` (STRICT rotation: a use revokes the row, a replay 400s, an expired row is revoked + 400s) -> 60-min access JWT (kind `mcp-oauth`, admitted on the `key_allowed` routes ONLY) + 30-day `mcprt_...` refresh token (SHA-256-hashed at rest in `mcp_oauth_refresh_tokens`). Rate-limited 30/min | public (code / refresh) |
| `GET /api/mcp/asset/{token}` | Signed asset download proxy (`api/signed_files.py`): verifies an HMAC-SHA256 token (900s TTL) and streams the owner's asset upstream — the generic `{url,size,filename}` download primitive (Immich first consumer); 410 on tampered/expired token | public (token in path) |
| `GET /superuser/mcp/templates` | Discovery state for every approved template (`tool_count`, `tools_discovered_at`) — backs the official fallback capture + the refresh_rows operator lever (the Library's manual Tool Discovery panel was removed in favor of auto-discovery at connect); `tool_count=0` means the OpenAPI spec serves untyped name-only tools for it | SUPERUSER |
| `POST /superuser/mcp/templates/{template_id}/discover` | Run `tools/list` against the template's sidecar (the superuser's OWN PRIMARY connection) and store the tool schemas on the TEMPLATE row — the official capture, which is the FALLBACK for connections with no per-connection capture. `?refresh_rows=true` also clears every row's per-connection capture for the template afterwards (they fall back to it; `rows_refreshed` reports the count). See the runbook's step 2 for the propagation model | SUPERUSER |
| `PATCH /superuser/mcp/templates/{template_id}/runtime` | Register/update a template's sidecar spec (`runtime`, `runtime_config`, approval flags) | SUPERUSER |
| `GET /superuser/usage/users` | Admin Panel usage table: ONE row per user with LIFETIME aggregates (`calls`, `responses`, `errors`, `error_rate`, `last_used`) read at request time off the `mcp_usage_events` rows; every user is listed (no rows = zeros + `last_used: null`). `admin_usage_overview` in `api/mcp_endpoints.py` | SUPERUSER |
| `GET /superuser/usage/users/{user_id}` | Admin Panel drill-down for ONE user (404 unknown): lifetime totals + first/last used, per-template breakdown, per-tool top list (`ADMIN_USAGE_TOP_TOOLS`), and the zero-filled `ADMIN_USAGE_WINDOW_DAYS` (90-day) daily calls series. `admin_usage_user_detail` in `api/mcp_endpoints.py` | SUPERUSER |
| `POST /superuser/users/{user_id}/premium` | Admin Panel premium flag: SET semantics on `users.is_premium` (absent body = true), 404 unknown. The merged "User Directory and Usage History" section renders a gold PREMIUM chip per row from this column; the toggle lives in the drill-down header. Role enforced server-side via `get_superuser`. | SUPERUSER |
| `DELETE /superuser/users/{user_id}` | Admin user delete (full purge): the shared `purge_user_data` teardown (live sidecars first, then platform requests + request comments, template requests, sidecar tracking, tool keys, MCP configs, platform connections, metering rows, OAuth refresh tokens), then the account row. Self-delete 400, unknown 404. The Admin Panel user table's per-row delete (the confirm dialog names the user) is the most destructive action on the surface | SUPERUSER |
| `POST /api/requests` | Submit a platform-request (the `/dashboard/requests` page): `{platform_name}` (required — 400 if blank after strip, max 80) + optional `description` (max 2000) → 201 with the row. `api/requests_endpoints.py` | USER |
| `GET /api/requests` | The full request feed, newest first, each row carrying the submitter's username (join users) — read-only transparency, no per-user scoping | USER |
| `DELETE /api/requests/{id}` | Delete a request row (the submitter's per-row action on /dashboard/requests, or the Admin Panel "Platform Requests" cleanup); non-owner non-superuser 403 (on known AND unknown ids - the superuser-first ordering never leaks existence), 404 unknown. The row's comment thread cascades with it | SUPERUSER or SUBMITTER |
| `POST /api/requests/{id}/comments` | Add a comment to the request's private thread: `{body}` (2000-char cap, the submit endpoint's shapes: blank 400, overlong 422) → 201 with the row. Third party 403 (known AND unknown ids), unknown 404 for privileged callers | SUBMITTER or SUPERUSER |
| `GET /api/requests/{id}/comments` | The request's private comment thread, oldest first, each row carrying the commenter's username + created_at. Third party 403, unknown 404; deliberately NEVER part of the shared feed (the feed row shape is untouched) | SUBMITTER or SUPERUSER |
| `GET /api/mcp/openapi.json` | Unified OpenAPI spec of ALL connected tools (Open WebUI import). Paths are `/proxy/{template_id}/{tool_name}` and `servers[0].url` is the base URL `.../api/mcp` — because Open WebUI appends spec paths to the PASTED base URL and ignores `servers[].url`, both compositions must yield the same route. A caller's ADDITIONAL template instances are published at `/proxy/{template_id}/inst/{instance_key}/{tool_name}` with the `{template}__{key}__{tool}` operation id — path segments, never query params, and only for the CALLER (a session JWT or Tool API Key presented on the fetch); an anonymous fetch keeps the primary-only document, so the public spec never publishes another user's instance labels. Served `Cache-Control: no-store` (the body is per-caller on a public route). Also served at `/api/mcp/openapi.json/openapi.json` because Open WebUI auto-appends `/openapi.json` to the pasted URL (users paste the base URL `.../api/mcp`) | public |

**Tool API Keys** are stored as a SHA-256 hash plus a Fernet-encrypted
plaintext copy (`mcp_user_tool_keys` — the copy exists so the owner can
re-view the key later in the UI via the password-gated reveal route; legacy
rows pre-dating it have `key_encrypted = NULL` and report `can_reveal:
false`). The hash is what authenticates, and keys are accepted ONLY
on the proxy, the native MCP stream endpoint (`/api/mcp/mcp`), and the
config-test routes. On any other route an `eekey_` bearer is rejected —
session JWTs and tool keys have strictly different scopes. The scope list
lives in ONE place: the `key_allowed` check in `_resolve_scoped_user`
(`api/mcp_endpoints.py`), with `MCP_STREAM_PATH` defined there as the single
source of truth.

## Security posture (audited 2026-08-24)

- **Dependencies were audited clean** (`pip-audit` on `backend/requirements.txt`,
  `npm audit` incl. dev deps): no known CVEs in the pinned set. Re-run both
  after ANY dependency bump (`/tmp/eevenv` or `uv pip install pip-audit`).
- **SSRF guard on the legacy native path** (`_assert_public_upstream`,
  `api/mcp_endpoints.py`): the native runtime makes the BACKEND dial the
  user-supplied upstream URL and return the response, so that host is checked
  before every dial — https-only, and every resolved IP must be globally
  public (`ip.is_global`, which blocks loopback / RFC1918 / CGNAT /
  link-local incl. the cloud metadata 169.254.169.254 / ULA / multicast /
  reserved). Regression: `tests/test_security_audit.py`. The mcp-server
  runtime is NOT affected: the backend only dials its own sidecars.
- **Inbound MCP OAuth access tokens are route-scoped by construction:**
  they are HS256 JWTs marked `kind="mcp-oauth"`, and the DEFAULT
  `decode_access_token` (`backend/auth.py`) refuses any token with that
  kind. The single opt-in is `allow_mcp_oauth=True` in
  `_resolve_scoped_user` (`api/mcp_endpoints.py`), and even there only the
  `key_allowed` routes (proxy / stream / connection-test) honor them - a
  leaked MCP access token can never reach `/user/*`, `/auth/*`, superuser,
  billing, or the MCP management endpoints. Refresh tokens exist at rest
  only as SHA-256 hashes (`mcp_oauth_refresh_tokens`) and rotate strictly
  (a use revokes the row; a replay 400s; an expired row is revoked).
- **Rate limits are proxy-aware** (`rate_limit_key` in `main.py`): the
  in-memory slowapi limits (signup 5/hour, login 10/minute) key on the client
  IP — when the direct peer is listed in `TRUSTED_PROXY_IPS` (comma-separated
  env, see `stack.env.example`) the key comes from the leftmost
  X-Forwarded-For entry instead. Without it, a deployment behind a reverse
  proxy shares ONE key for all clients (a login-limit DoS vector). Untrusted
  peers ignore XFF entirely (no spoofed-IP bypass).
- **Request body cap** (`RequestBodyLimitMiddleware`, `main.py`): bodies
  declaring `Content-Length` over `EEPY_MAX_REQUEST_BODY_MB` (default 8,
  above the 5 MB avatar cap) get a 413 before routing — protects the
  unauthenticated `/auth/*` routes from a single giant-body OOM. Chunked /
  under-declared bodies are the reverse proxy's job: set a body cap there too.
- **Avatar uploads: raster only** (`ALLOWED_AVATAR_CONTENT_TYPES` in
  `main.py`: png/jpeg/webp/gif) — `image/svg+xml` can reference external
  resources and bloat at render, so it is rejected with 400.
- **`UserLogin.username` is length-bounded** (≤255): the identifier is echoed
  into a log line on every attempt; unbounded it could bloat the (superuser-
  readable) in-memory log buffer.
- **Auth core (unchanged, verified in the audit):** HS256-pinned PyJWT,
  bcrypt cost 12 with 72-byte truncation + dummy-hash timing equalization, no
  client-supplied role at signup, SHA-256-hashed tool keys with a strict
  route-scope check, Fernet-at-rest credentials decrypted only in memory,
  minimal sidecar env allowlist, secret redaction in sidecar diagnostics.
- **Initial superuser via `SUPERUSER_USERNAME` (kept by decision,
  documented 2026-11-27):** the only promotion path that does not go
  through an existing superuser's admin endpoints. The env var is set by
  the operator in `stack.env` only (clients can never supply a role:
  `UserCreate` has no role field, every account starts as USER) and names
  ONE username; a matching account (case-insensitive) is promoted at boot
  and, if it was created after the last boot, at its next login. Unset =
  the path is inert. Accepted residual risk: anyone who signs up with that
  exact username becomes superuser at login, so treat the value like a
  credential — use a non-guessable name, and if it is ever compromised,
  demote the account via `PATCH /superuser/users/{user_id}/role` and
  change the env value. (Pre-launch sweep decision item "keep or
  document" — ruled 2026-11-27: keep, documented here.)
- **Account self-delete (`POST /auth/delete-account`)** — a user can erase
  their own account and EVERY row they own. Guarded three ways: session JWT
  only (`Depends(get_current_user)`, never the `or_key` dependency — a Tool
  API Key must not be able to delete an account), the account password
  re-entered and re-verified with the SAME bcrypt check `/auth/login` uses
  (401 on a mismatch), and a `confirm` field that must equal the literal
  `DELETE` (case-sensitive, else 422). Superusers are refused with 400 so the
  admin delete path can never orphan itself. The teardown is ONE shared
  helper, `purge_user_data(db, user)` in `main.py`, called by BOTH this route
  and `DELETE /superuser/users/{user_id}` — kill the user's live sidecars per
  config template (they hold the DECRYPTED credentials in their process env),
  then delete `MCPTemplateRequest` / `UserPlatformRequest` /
  `UserRequestComment` / `MCPSidecar` / `MCPUserToolKey` / `UserMCPConfig` /
  `MCPPlatformConnection` / `MCPUsageEvent` / `MCPOAuthRefreshToken` rows
  and finally the User row
  (`MCPInboundClient` rows are NOT user-owned - a client id can be shared
  by many users - and intentionally stay put). **Add any new user-owned
  table to that helper**, or one of the two delete paths will orphan it.
  Avatar: `POST /user/avatar` stores a base64 data-URI in the
  `users.profile_picture` COLUMN, so there is no file to unlink — it dies with
  the row. Logging: one line carrying the user ID only. JWT invalidation: no
  blacklist — the token's `sub` lookup simply fails afterwards, which is what
  makes scoped routes reject it. Tests:
  `backend/tests/test_account_delete.py`.
- **Known open trade-offs** (pre-launch, see also the sidecar security note
  above): sidecar images deploy as `:latest` (digest-pin before trusting
  community repos); sidecar egress is unrestricted (egress proxy/allowlist
  before unknown code); 24 h JWTs live in `localStorage` with no revocation
  (XSS surface is minimal: no user-HTML rendering, CSP + frame-ancestors
  'none' on the frontend).

## Adding a New Integration (runbook)

Two runtimes exist. **Prefer `mcp-server`** — it is the scalable path and is
what lets a third party's repo (e.g. another person's HappyFox MCP server)
ship its own tools without us maintaining that integration's code.

### A. Modular: `runtime=mcp-server` (recommended, no per-integration code)

The integration's MCP server is published as a container image (or a local
`command`). We only register its **spec** and its **credential fields** — we
do not read, vendor, or maintain its tool code. Tool schemas are captured at
admin-discovery time from the upstream server's own `tools/list`.

**Before step 1 — bring in the upstream code (every sidecar, no exceptions;
these are the items that get skipped):**
   - `git submodule add <upstream repo> integrations/<name>-mcp`, then
     immediately check out an EXPLICIT tag or commit. The gitlink stays
     version-pinned for the life of the integration: upstream feature updates
     then land as deliberate manual update passes (see Maintenance below),
     never a silent ride on a branch tip.
   - `integrations/Dockerfile.<name>` + its GHCR build job in
     `.github/workflows/main.yml` (same shape as the other sidecars — the
     image count in Current State includes it).
   - The service's ACTUAL logo (the real brand mark, not a placeholder) in
     `frontend/public/app-icons/` + the template id → file entry in
     `frontend/lib/mcp.ts`. The library card renders that icon.

1. **Register the template** — add an `MCPTemplate` row (seed in `main.py`
   like HappyFox, or via the superuser runtime endpoint) with:
   - `runtime = "mcp-server"`
   - `config_schema` (JSON): the credential fields to collect from the user.
    - `runtime_config` (JSON), e.g.:
      ```json
      {
        "image": "ghcr.io/kulik-labs-development/eepy-host-happyfox:latest",
        "command": ["python", "server.py"],
        "cwd": "integrations/happyfox-mcp",
        "env": {"MCP_TRANSPORT": "streamable-http", "PORT": "8000"},
        "subprocess_env": {"MCP_TRANSPORT": "stdio"},
        "endpoint": "/",
        "port": "8000",
        "env_mapping": {"USER_FIELD_A": "UPSTREAM_ENV_A", "USER_FIELD_B": "UPSTREAM_ENV_B"},
        "subprocess_env_mapping": {"USER_FIELD_A": "UPSTREAM_STDIO_ENV_A"},
        "generated_secrets": ["UPSTREAM_GATE_TOKEN"],
        "headers": {
          "Authorization": "Bearer {{UPSTREAM_GATE_TOKEN}}",
          "X-User-Key": "{{UPSTREAM_ENV_A}}"
        },
        "test_tool": {"name": "some_read_only_tool", "arguments": {}},
        "test_error_markers": ["Upstream's fixed failure sentence."],
        "tool_names": ["tool_a", "tool_b"]
      }
      ```
      - `env_mapping` maps each **user credential field** (from
        `config_schema`) to the **upstream env var** the sidecar reads.
        Unmapped fields are never passed to the sidecar.
        `subprocess_env_mapping` (like `subprocess_env` for static env)
        REPLACES `env_mapping` for the subprocess backend when present — for
        upstreams that read the same credential from a different env var per
        transport (Portainer: stdio reads `PORTAINER_API_KEY`, HTTP mode
        refuses to boot with it set — the key rides a per-request header
        instead).
      - `generated_secrets`: env var names the bridge mints a FRESH random
        value for on every sidecar spawn (e.g. a per-sidecar gate token).
        Never stored in runtime_config or the DB.
      - `headers`: per-request HTTP headers for an HTTP (docker/url)
        sidecar; `{{ENV_VAR}}` placeholders resolve from the sidecar's final
        env (static + mapped credentials + generated secrets), so credentials
        can ride in headers without being stored anywhere (the Portainer
        contract: gate bearer + the user's own `X-Portainer-API-Key` on every
        request, plus a fixed `Host` its allowlist accepts). The subprocess
        backend ignores `headers` (stdio has no HTTP).
     - `image` → docker backend (production: the image is built from the
       integration's git submodule by CI on every push — needs the Docker
       socket). `command` (+ optional relative `cwd`, resolved against the
       repo root) → subprocess backend (local dev; the sidecar's deps are
       picked up from the backend's own interpreter, which the bridge puts
       first on PATH — Python submodules only; a Node/TypeScript submodule
       like ebay-mcp needs a one-time `pnpm install --ignore-scripts &&
       pnpm run build` in its dir first, and `node` on the host PATH).
       Set `EEPY_MCP_INSTANCE_BACKEND` to pick; compose defaults to
       `docker`.
     - `test_tool` is a read-only tool used by `/config/{id}/test`.
     - `test_error_markers` (optional): substrings the connection-test route
       treats as failure IN ADDITION to its generic heuristics (`isError`,
       text starting with `Error`, `401`/`403`). Needed when the upstream
       swallows HTTP failures into a fixed sentence with `isError` still
       false (Clarity: "did not accept the Data Export API token") —
       without the marker a bad credential passes the dashboard test.
     - `tool_names` is a best-effort list so the OpenAPI spec has entries
       before discovery (discovery overwrites `discovered_tools` with the real
       schemas and takes precedence).
   - `approved_by_admin=True`, `enabled_global=True`.
2. **Discover the tools (once, as superuser)** — the superuser must first
   connect the template with their own credentials (dashboard → Connect), then
   call `POST /superuser/mcp/templates/{template_id}/discover`. This spawns an
   ephemeral sidecar, runs `tools/list`, stores the result on the row, and
   tears the sidecar down. The unified OpenAPI spec and dashboard now show the
   upstream author's real tool schemas. **Re-run discovery after the upstream
   image changes** so the spec stays current.
 3. **Done.** It appears in the library; the connect wizard renders from
    `config_schema`; proxy + test route through the generic bridge; its tools
    appear in every user's Open WebUI connection AND in their native MCP
    client (opencode / Claude Desktop / Cursor via `/api/mcp/mcp`)
    automatically.

**Maintenance when the upstream repo changes:** the upstream repo is a git
submodule under `integrations/` — update its ref
(`cd integrations/happyfox-mcp && git fetch && git checkout <new-commit>`
then `git add integrations/happyfox-mcp`), push, and CI rebuilds the sidecar
image from that exact commit. Re-run discovery. Keep the gitlink on an
explicit tag or commit at all times — a floating branch ref defeats the
pinning. No Eepy backend code changes
— that is the whole point of the modular path.

### B. Legacy/reference: `runtime=native` (hardcoded, only for HappyFox today)

1. Register the template with `runtime="native"` + `config_schema`.
2. Add an entry to `TEMPLATE_REGISTRY` in `backend/api/mcp_endpoints.py`
   (tool name → upstream HTTP method + path) plus upstream base-URL/auth logic
   in the native proxy handler. NOTE: this runtime makes the BACKEND dial the
   user-supplied upstream host, so it is behind the SSRF guard
   (`_assert_public_upstream` — https-only, public IPs only; see "Security
   posture"). Never bypass it.
3. Approve it (`approved_by_admin=True`, `enabled_global=True`).

> This path requires writing and maintaining per-integration Python. Use it
> only for the original HappyFox reference; everything new should be
> `mcp-server`.

## Native MCP endpoint (AI Platform connector, `backend/api/mcp_stream.py`)

`POST /api/mcp/mcp` speaks real Model Context Protocol (streamable-HTTP,
JSON-RPC) so MCP-native clients connect without any OpenAPI import. This is
the "AI Platform connector" in the dashboard — the pair to the Open WebUI
tool-server connector, with the identical one-key contract.

- **Transport:** mcp SDK `StreamableHTTPSessionManager` with `stateless=True`
  + `json_response=True`. Every request is a self-contained exchange — no
  server-side session store (any backend replica on the host can serve any
  request, like the proxy) and plain JSON responses (no SSE) so Portainer /
  reverse-proxy SSE buffering can't wedge a call. The SDK's cookie-oriented
  DNS-rebinding Host/Origin checks are DISABLED
  (`TransportSecuritySettings(enable_dns_rebinding_protection=False)`)
  because auth is Bearer-token only and clients dial through container
  IPs/proxies.
- **Wiring (`main.py`):** `session_manager.run()` is entered in the app
  lifespan (its task group must be live for the whole process); an ASGI
  middleware (`MCPStreamAuthMiddleware`) is added BEFORE the CORS middleware
  (Starlette: last-added is outermost, so CORS stays outermost and MCP
  responses carry normal CORS headers). The middleware intercepts
  `/api/mcp/mcp` (POST/GET/DELETE) before routing.
- **Auth:** the middleware resolves the caller with the SAME
  `_resolve_scoped_user` the proxy uses (session JWT OR `eekey_` Tool API
  Key — eekey scope includes `MCP_STREAM_PATH`), answers 401 JSON otherwise,
  and hands the `User` to the handlers through a **ContextVar**
  (`_current_mcp_user`) — the SDK's low-level `Server` handlers have no
  access to the HTTP request. The eekey path COMMITs (last_used_at bump)
  which expires the SQLAlchemy instance, so the middleware `db.refresh()` +
  `db.expunge()`s the user before closing the session (detached lazy access
  would raise "not bound to a Session").
- **tools/list is PER-USER:** only templates the caller has an ACTIVE
  `UserMCPConfig` for are listed — a tool you cannot call is not offered.
  Schemas come from the ROW's per-connection capture when present, else
  `discovered_tools` (admin discovery); undiscovered mcp-server templates fall
  back to `runtime_config.tool_names`, then `TEMPLATE_REGISTRY` (native), else
  an untyped `{"type":"object"}` — arguments are forwarded verbatim upstream.
  Tool names are `{template}__{tool}` for the PRIMARY instance and
  `{template}__{instance_key}__{tool}` for the caller's additional instances of
  that template (sanitized to `[a-zA-Z0-9_-]`, max 64). A composite that would
  overflow the 64-char budget gets a BUDGET-RESERVED form: the tool part is
  truncated to the remaining budget and "-" + sha256(composite)[:10] is
  appended — unique per composite (no truncation collisions) and callable: the
  call path matches the exact ref first, then remaps a name carrying the hash
  tail by recomputing the refs for the candidate tools. `tools/call` bumps
  `last_used_at` on the RESOLVED row (exact instance resolution).
- **tools/call routes exactly like the REST proxy:** the name is split on `__`;
  parts[0] is the template and, when parts[1] is one of that template's instance
  keys for the CALLER, it selects the instance (tool = the remaining parts joined
  with `__`) — otherwise the call targets the primary instance. Tool names may
  contain single underscores, so `__` is the only separator. The template must be
  approved+enabled and the caller must have an active connection (same
  `_load_active_creds` as the proxy, instance-scoped);
  `mcp-server` → `mcp_bridge.bridge_call`, `native` → `_proxy_native`
  (wrapped with a standalone session). Unknown template / unknown tool /
  missing connection / bridge failure / upstream HTTP error all come back as
  `isError=True` MCP results with a human-readable message — never transport
  errors — so the agent can read and react. A built-in `eepy__status` tool
  (no upstream call) reports the caller's connected integrations + tool
  counts.
- **Tests:** `backend/tests/test_mcp_stream.py` speaks raw JSON-RPC over the
  test client (auth 401s, JWT + eekey accept, stateless list-without-init,
  per-user listing, bridge-routed call with decrypted creds, error
  surfacing, `eepy__status`). The test client is a CONTEXT MANAGER in
  `conftest.py` (runs the lifespan → session manager task group + reaper).

## Admin Panel merged directory (12-14)

The Admin Panel's User Directory and the per-user usage history are ONE section
("User Directory and Usage History"): title left, search right of it on the
same row, every row carrying its immediate stats inline (calls, responses,
errors, error rate, last-used), and the username is the click target that
opens the drill-down (totals, per-template, top tools, 90-day chart) inside
the same section. The premium flag is `users.is_premium` (boolean, default
false, idempotent column roll-forward) with a superuser-only toggle; the
visible form is a gold PREMIUM chip in the library-card badge language.
Every directory row's Actions cell carries the account delete
(`DELETE /superuser/users/{user_id}` - the shared `purge_user_data`
teardown, the most destructive action on the surface: the confirm dialog
names the user).

## Metering (exact per-call usage rows)

Every upstream MCP tool call is metered as ONE row in `mcp_usage_events`
(`models/mcp_models.MCPUsageEvent`). This is the billing-grade record behind the
dashboard's per-instance stats block and any future usage-based pricing.

### Table shape

| Column | Notes |
|--------|-------|
| `id` | PK |
| `user_id` | FK `users.id` **ON DELETE CASCADE** (added to `purge_user_data`) |
| `config_id` | FK `user_mcp_configs.id` **ON DELETE SET NULL** — the row OUTLIVES the connection |
| `template_id` | the template id (string ref, like `UserMCPConfig.template_name`) |
| `instance_key` | normalized; NULL/`''` = the primary instance (the F9 convention) |
| `tool_name` | the upstream tool name (`upstream_name` after the stream's name remap) |
| `ok` | upstream answered cleanly (no transport error, not `isError`) |
| `latency_ms` | wall-clock ms of the **upstream call only** (not auth, not the insert) |
| `created_at` | when the call completed |

Indexes: `(user_id, template_id, created_at)` — what the usage route aggregates
over — and `(config_id, created_at)` for per-connection telemetry. Fresh
installs get the table AND its indexes from `Base.metadata.create_all`; an
install whose table already exists without them gets them from
`sync_database_schema()` in `main.py` (`CREATE INDEX IF NOT EXISTS`, the F9
roll-forward pattern).

### The write paths — one row per call, exactly once

The writer is **`record_usage(db, user, cfg_row, template_id, instance_key,
tool_name, ok, latency_ms)`** in `api/mcp_endpoints.py`: one insert + commit.
It is called from THREE places, and each upstream call is metered by exactly one
of them:

1. `_proxy_mcp_server` — the REST proxy, `runtime=mcp-server` (bridge leg).
2. `_proxy_native` — the REST proxy, `runtime=native`.
3. the `tools/call` **bridge leg** in `api/mcp_stream.py` (`_record_stream_usage`,
   which opens its own session because the ASGI middleware path has no
   request-scoped one, and resolves the instance row for `config_id`).

**Do not add a fourth write for the stream's native leg** — `_native_call`
delegates to `_proxy_native`, which meters it (item 2); `_native_call` resolves
and passes the instance row so that row carries the exact
`(config_id, instance_key)` instead of defaulting to the primary.

`ok` is `not is_error` for the bridge (`isError` from the upstream), and
`status_code < 400` for the native runtime (the same line the MCP endpoint draws
for `isError`). A call that never reached the upstream (unknown tool, no
connection, a 400 for a missing param) is NOT metered — there is no call to
bill. A call that DID reach the upstream and failed IS metered with `ok=false`
(both a `BridgeError` → 502 and an `httpx` transport error record before the
error is raised/returned), so failures are visible rather than silently dropped.

### The synchronous-exact decision (and why it bends Critical Nuance #5)

The insert is a plain sync `def` called DIRECTLY from the async call paths,
after the upstream call and before the response is returned. This is the one
deliberate, measured exception to the event-loop rule (Critical Nuance #5), not
an oversight — do not "fix" it by converting the routes or queueing the write:

- **Billing exactness:** an in-process queue or a background/batched write can
  LOSE counts on a crash or a redeploy. A per-call commit cannot.
- **The cost is noise:** 1-2ms for the insert against a sidecar round trip
  measured in 100ms+. It does not change the shape of the request's latency.
- A metering failure is caught, rolled back and logged, and the caller's call
  still succeeds: billing rows matter, but a broken meter must never break the
  proxy. (`record_usage` never raises; there is a test for it.)

### Retention, aggregation, and what is NOT counted

- **Retention: raw rows are kept for at least 1 year per user** (product ruling). Raw rows
  are the source of truth.
- **No aggregation layer and no pruning job yet.** Nothing deletes; the
  dashboard aggregates at READ time (`GET /config/{template}/usage` counts the
  rows and buckets them by day). Add the pruning/rollup job only when the row
  count actually forces it, and keep the read path's contract stable.
- **The chart window is FIXED at 30 days** (`USAGE_WINDOW_DAYS`): `series` is 30
  zero-filled per-day counts, oldest → newest, last slot = today (UTC calendar
  days — the same wall clock every other `created_at` uses). `calls` /
  `responses` are windowed by the SAME 30-day start: the card always covers a
  30-day range and end users never see more (the raw rows retain >= 1 year for
  billing; the read-time aggregation simply does not sum past the window).
  LIFETIME totals exist only on the superuser Admin Panel (the next bullet).
- **The superuser Admin Panel gets its OWN, longer window — the two windows
  are deliberately separate constants.** `GET /superuser/usage/users` and
  `GET /superuser/usage/users/{user_id}` (role enforced server-side via
  `get_superuser`, like every `/superuser/*` route) aggregate the SAME raw
  rows at read time (`admin_usage_overview` / `admin_usage_user_detail` in
  `api/mcp_endpoints.py`): per-user LIFETIME totals (calls, responses, errors,
  error_rate, last_used — never windowed), a per-template breakdown, a
  per-tool top list (`ADMIN_USAGE_TOP_TOOLS`), and a zero-filled daily series
  over `ADMIN_USAGE_WINDOW_DAYS` (90). Widening the admin drill-down must
  never touch `USAGE_WINDOW_DAYS` (30) or the My MCP Servers stats block.
  Tests: `backend/tests/test_superuser_usage.py`.
- **Usage rows are keyed on (user, template, instance_key), not on `config_id`**,
  so deleting an instance keeps its history countable and a re-created instance
  picks it back up. `DELETE /config/{template}` nulls `config_id` on those rows
  EXPLICITLY (a bulk UPDATE) rather than relying on the declared `ON DELETE SET
  NULL`, so the behavior holds on every engine, not just FK-enforcing ones.
- **NOT counted:** sidecar spawns and teardowns, config-management routes
  (register / list / delete / test / discover), the connection test, tool
  discovery, the OpenAPI spec fetch, and `eepy__status` (it makes no upstream
  call). Only real upstream tool calls are metered.

Tests: `backend/tests/test_mcp_metering.py` (one row per call on both surfaces,
exact instance attribution, `ok=false` on failure, a broken meter never fails the
call, the 30-slot zero-filled series, deleted-instance rows surviving).

## How the MCP sidecar bridge works (`backend/api/mcp_bridge.py`)

- **Per-user, per-credential identity:** a sidecar is keyed by
  `(user_id, template_id, hash-of-exact-credentials)`. A user who changes
  their credentials gets a fresh sidecar; the old one is torn down.
- **Credential injection:** the user's Fernet-decrypted credentials are mapped
  (via `env_mapping`) into the sidecar's process environment at spawn time.
  They live **only** in the sidecar's env and the live MCP stdio/HTTP stream —
  never on disk, never in logs, never returned to the client. The sidecar env
  is minimal (a fixed allowlist of non-sensitive vars + template static env +
  mapped credentials) so the backend's own `SECRET_KEY`/`DATABASE_URL`/
  `MCP_ENCRYPTION_KEY` never leak into third-party processes (covered by a
  test).
- **Lifecycle:** sidecars are spawned lazily on first use, reused while
  active, and reaped by a background task after
  `EEPY_MCP_INSTANCE_IDLE_TIMEOUT` (default 300s). MCP sessions are
  short-lived (one `initialize` + call per proxy request) so a stuck session
  cannot wedge a long-lived sidecar.
  - **Node-local, single-host by design:** a sidecar is a local
  process/container on whichever backend replica receives the request. All
  durable state (templates, encrypted credentials, tool keys, discovered
  tools) lives in the shared PostgreSQL, so any replica on the same host can
  serve any user — it just (re)spawns a sidecar on demand. Multi-replica on
  ONE host is safe (the boot sweep is node-scoped, below); multi-HOST is NOT:
  a sidecar is dialed over THIS host's docker daemon (same-network
  container IP, or the host-gateway/loopback fallback), so a sidecar spawned
  on another host would be unreachable. Scale out by moving the whole stack,
  not by adding remote backend nodes.
 - **Instance backends:** `subprocess` (local dev; spawns `command`, with an
  optional relative `cwd` resolved against the repo root so the integration
  can be run straight from its `integrations/` submodule; the backend's
  interpreter is put first on PATH so the sidecar's deps resolve) or `docker`
  (production: runs `image` — built from the integration's git submodule by
  CI — pulls on demand, needs the Docker socket, which
  `deploy/docker-compose.yml` mounts on the backend service only).
  **Sidecar dialing:** when `EEPY_MCP_SIDECAR_NETWORK` is set (compose
  defaults it to `eepy-sidecars`, a dedicated bridge network the backend
  also joins), the sidecar is attached to that network and dialed DIRECTLY
  by container IP — no host port is published at all, so the sidecar (which
  holds the user's decrypted creds) is unreachable from the host/LAN AND
  from the db/frontend network. The short network name is resolved to the
  daemon's project-prefixed name (`deploy_eepy-sidecars`, `<stack>_...`) by
  matching the backend's own attached networks. Without the variable the
  bridge falls back to publishing on 127.0.0.1 and dialing via
  `EEPY_MCP_DOCKER_HOST` (default `127.0.0.1`; compose sets
   `host.docker.internal` + `extra_hosts: host-gateway`) — that legacy path
   is NOT reliable from a containerized backend on Linux (a port published
   on 127.0.0.1 is not reachable via the host-gateway IP) and is kept only
   for on-host dev. After the container reports "running" the bridge polls
   the sidecar port until the APP is serving (`EEPY_MCP_SIDECAR_READY_TIMEOUT`,
   default 30s) so the first MCP handshake never races the app binding:
   the network dial (production) polls a TCP connect to the container IP
   (accurate — no forwarding layer), while the legacy port-publish dial
   probes at HTTP level, because a forwarding layer (Docker Desktop's
   Mac/Windows VM) accepts the TCP connection BEFORE the app inside the
   container has bound its socket, and a bare TCP connect would declare
   readiness too early (first handshake died with a ReadError; any HTTP
   response — 200/404/405/421 — proves the app's HTTP stack is up).
   NOTE for bare-host dev on Docker Desktop for Mac/Windows: the host
   cannot route to container IPs on user-defined networks (VM isolation),
   so a non-containerized backend there can only use the legacy dial; the
   network dial requires the backend itself to be containerized on the
   network (the production/compose topology).
   The bridge speaks MCP over stdio (subprocess) or streamable-HTTP
   (docker/url).
 - **Sidecar failure diagnostics:** spawn/handshake failures are logged to
  the `eepy-backend` logger (Debug Log console + docker logs) WITH the
  sidecar's own log output (docker: redacted `container.logs()` tail
  captured BEFORE the container is removed; subprocess: stderr tail). The
  redaction strips the user's credential values out of sidecar output.
  SDK teardown explosions (anyio `BaseExceptionGroup` / cross-task
  cancel-scope `RuntimeError` from `mcp` streamable-http when the sidecar
  is unreachable) are flattened into a one-line summary and converted to a
  `BridgeError` → clean 502 with detail, never a 500.
 - **Node identity + boot sweep (Portainer-safety):** sidecars are tracked
  in `mcp_sidecars` with `node_id` = a STABLE deployment identity:
  `EEPY_NODE_ID` if set, else this process's own docker container name
  (discovered via the mounted socket; stable across restarts/redeploys of
  the same service, distinct per replica), else a random uuid (bare host).
  Stability matters: with a per-boot uuid the sweep would treat the
  previous boot's still-running sidecars as foreign and leave them (and
  their decrypted creds) alive forever after a redeploy. Every sidecar
  container is also labelled `eepy-host.sidecar=true` (plus template + key
  prefix) so it is identifiable in Portainer's container list and by
  filter. On boot the lifespan runs `sweep_orphan_sidecars()`:
  - rows recorded by THIS node (`node_id == NODE_ID`, or NULL pre-node
    tracking) are definitive leftovers holding a user's decrypted creds in
    their env with no session handle: force-remove the container, delete the
    row (the next request re-spawns).
  - rows recorded by ANOTHER node are only reconciled when their container
    is NOT running on the shared daemon (exited/dead/gone → clean up +
    delete the stale row). A foreign RUNNING sidecar is never touched — it
    may still be serving live users.
  This self-heals after OOM kills, `docker kill -9`, host reboots, daemon
  restarts, and Portainer removes that skip the graceful shutdown hook.
  Tracking is fail-soft: a DB hiccup must never break a tool call.
   - **Per-backend env:** the two backends need different upstream transports
   for the same server, so runtime_config may set `subprocess_env` (replaces
   `env` for the subprocess backend; `env` stays the docker-backend value).
   The HappyFox seed uses `env: {MCP_TRANSPORT: streamable-http, PORT: 8000}`
   + `subprocess_env: {MCP_TRANSPORT: stdio}` — without the override the
   subprocess sidecar would bind 0.0.0.0:8000 in HTTP mode and the stdio
   handshake would fail (regression-tested; the fake test server refuses
   stdio when an HTTP transport is selected, and an e2e test drives the real
   pinned happyfox-mcp submodule through the subprocess path).
   - **Docker sidecar env = image ENV + bridge additions ONLY:** for a docker
   spawn the container's baseline env is the IMAGE's own ENV — the bridge
   overlays only its additions (static template env, mapped credentials,
   generated secrets) and deliberately drops the host allowlist vars
   (`_docker_container_env`), notably **PATH**: a host PATH would override
   the image's ENV PATH and break entrypoints living in image-local
   locations (the Portainer image's uv-venv `mcp-portainer` at
   `/app/.venv/bin` died with "executable file not found in $PATH" until
   this was fixed; happyfox/ebay only survived because `python`/`node` sit
   on standard paths that happen to overlap the host PATH). The subprocess
   backend is unchanged — the host allowlist IS its whole environment.
   - **Per-request headers + generated secrets (Portainer contract):**
   `runtime_config.headers` are sent on EVERY MCP request to an HTTP
   sidecar, with `{{ENV_VAR}}` placeholders resolved from the sidecar's
   final env; `runtime_config.generated_secrets` are fresh per-spawn random
   values for vars that must never be stored. The mechanism is needed
   because some upstreams (Portainer) authenticate PER REQUEST with a
   bearer + per-user header, refuse to boot with the user key in env, and
   421-reject Hosts outside their allowlist. The bridge sends the headers
   via a pre-configured `httpx.AsyncClient` (the mcp SDK's `headers` kwarg
   is deprecated/ignored), and an explicit `Host` header overrides the dial
   URL's — that is how the fixed `Host: eepy-sidecar:17717` gets past the
   upstream's `PORTAINER_MCP_ALLOWED_HOSTS=eepy-sidecar:*` without knowing
   the container IP. The subprocess backend ignores `headers` (covered by
   e2e tests, incl. a live HTTP MCP server behind a Portainer-style
   host-guard).
   - **Config deletion tears down sidecars:** `DELETE /api/mcp/config/{id}`
  also kills the user's live sidecars for that template immediately (they
  hold the user's decrypted creds in their env) instead of waiting for the
  idle reaper. The deleted row's bridge key is marked DEAD before the delete
  commit (`mcp_bridge.mark_dead`) and the kill happens after, so a concurrent
  call can never re-spawn the sidecar from the deleted credentials in the
  spawn-after-kill window; `acquire_instance` refuses dead keys (clean
  BridgeError -> 502 "re-connect"). Re-registering the SAME credentials
  (`clear_dead`) revives the key.
   - **The dead-key marker is NODE-LOCAL (one process), like sidecar spawning
   itself:** `_DEAD_KEYS` is a module-level set in the backend process that
   took the delete. Another replica on the same host never sees it (and a
   backend restart drops it), so the teardown guarantee above holds on ONE
   process — NOT across the multi-replica-on-one-host topology described under
   "Instance backends". Worst case on another replica (or after a restart): a
   sidecar spawns once from the deleted credentials and the idle reaper takes
   it. Persisting the retirement (the `mcp_sidecars` row already keys on it) is
   a FUTURE item, not implemented — do not read the multi-replica claim as
   covering this.

**Security note (sidecars run third-party code):** the `approved_by_admin` /
`enabled_global` gate is the moderation layer. Containment in place today:
docker sidecars may run with CPU/memory limits (`EEPY_MCP_SIDECAR_MEM_LIMIT`
/ `EEPY_MCP_SIDECAR_CPU_LIMIT` - both OFF by default, because hosts whose
cgroup tree lacks the memory/cpu controllers refuse to start
limit-bearing containers; enable them in stack.env on hosts that can
enforce limits) and may drop to a
non-root uid via the optional runtime_config `user` field (e.g.
`"1000:1000"` — the image must contain that uid; enable per-template once
verified, since a wrong uid kills the container). Known trade-offs to close
before opening the library to unvetted community repos: (1) images deploy as
`:latest` (the push-to-main pipeline re-tags on every build) — for a
production lock-in, register the template with a digest-pinned reference
(`ghcr.io/.../eepy-host-happyfox@sha256:...`), which the bridge passes
through unchanged; (2) sidecars need outbound egress to reach their upstream
API and hold the user's decrypted creds in their env, so egress is
unrestricted by design — put community-repo sidecars behind an egress
allowlist/proxy (dedicated docker network + forward proxy) before trusting
unknown code.

## Setup Commands

### Prerequisites
```bash
python 3.12+ (backend) | Node.js 18+ (frontend) | PostgreSQL 15+ (or Docker)
```

### Backend development
```bash
cd backend
pip install -r requirements.txt
# DATABASE_URL, SECRET_KEY (and optionally MCP_ENCRYPTION_KEY) from env:
source ../deploy/stack.env   # after filling it in
# Optional sidecar-bridge tuning (defaults shown):
#   EEPY_MCP_INSTANCE_BACKEND=subprocess   # or docker (needs Docker socket)
#   EEPY_MCP_INSTANCE_IDLE_TIMEOUT=300
#   EEPY_MCP_SIDECAR_MEM_LIMIT=512m   # sidecar memory cap (off by default; enable on hosts that can enforce limits)
#   EEPY_MCP_SIDECAR_CPU_LIMIT=1.0    # sidecar CPU cap in cores (off by default)
python run_migrations.py
uvicorn main:app --reload --host 0.0.0.0 --port 8000
curl http://localhost:8000/health
```

### Frontend development
```bash
cd frontend
npm install                      # npm (package-lock.json) — not pnpm
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
npm run build && npm start
```

Analytics (GA4 + Clarity) is optional and RUNTIME: `GA_MEASUREMENT_ID` /
`CLARITY_PROJECT_ID` are read in `app/layout.tsx` from the frontend container's
environment at request time (the layout is force-dynamic and the container runs
`next start` — a stack-env change takes effect on container restart, no image
rebuild). Empty/unset = no tags. The CSP in
`next.config.mjs` already allows the googletagmanager/clarity origins.

### Docker deployment (compose file lives in `deploy/`)
```bash
cd deploy
cp stack.env.example stack.env   # then fill in real secrets (stack.env is git-ignored)
chmod 600 stack.env
docker compose --env-file stack.env up -d
docker compose ps
docker logs eepy-backend -f
```

**Portainer is the primary deployment path:** import `deploy/docker-compose.yml`
as a stack and paste the filled-in `stack.env` contents into the stack's
Environment section. The file is named `stack.env` (not `.env`) on purpose —
keeps stack secrets distinct from any host-level dotfiles.

**Arcane is a supported alternate deploy target** (README: "Deploying with
Arcane"): install the manager (single container + Docker socket +
`arcane-data` volume; agents pair extra hosts), optionally bootstrap
`ADMIN_STATIC_API_KEY` (value format `arc_` + 64 hex chars; Arcane
reconciles it into the built-in admin at boot), create a project from the
same `deploy/docker-compose.yml` (pasted, or a branch-based Git Sync on
`deploy/` — Arcane's sync tracks the branch head, no commit pin), and paste
the filled-in `stack.env` into the project's `.env` (same `KEY=VALUE` shape).
Two deltas from Portainer: (a) project update and deploy are SEPARATE calls
— `PUT /api/environments/{id}/projects/{pid}` saves compose/env only, then
`POST .../redeploy` (`pullPolicy: always`) repulls and recreates, draining
the NDJSON stream to `{"done": true}`; (b) the data volume is named
`<projectname>_postgres_data` with the same carry-over rule as Portainer
stacks.

### Testing
```bash
cd backend && pytest tests/ -q || echo "Tests failed"
cd frontend && npm run lint && npx tsc --noEmit
```

(CI mirrors this: ruff+pytest for the backend, eslint+tsc for the frontend —
there is no vitest in the frontend.)

### opencode MCP connection (production) + local shim

The production path is the NATIVE endpoint (`POST /api/mcp/mcp`, see "Native
MCP endpoint"): point the MCP client at the URL + a Bearer Tool API Key.
Deployed: `https://api.eepy.host/api/mcp/mcp` (frontend is `dev.eepy.host`;
`getApiUrl()` in `frontend/lib/api.ts` maps any `*.eepy.host` to the API
host). In opencode the connection lives in the USER-LEVEL config
(`~/.config/opencode/opencode.jsonc`, `mcp.eepy`: `type: "remote"`,
`oauth: false` — required so the 401 path never starts a browser OAuth flow —
plus the key in `headers.Authorization`). The key lives there on purpose:
that file is never committed, and the project config has HIGHER precedence
than the global one, so a committed `mcp.eepy` entry would shadow it.

`tools/eepy_mcp_shim.py` remains a small stdio MCP server for LOCAL dev
against a local backend (registered in the root `opencode.json` as
`eepy-local`, `enabled: false` — opt-in: it fetches the unified
`/api/mcp/openapi.json` spec, registers each tool as `{template}__{tool}`, and
proxies each `tools/call` to `POST /api/mcp/proxy/{template}/{tool}`):
- Config: env vars, or `tools/.eepy_env` (git-ignored, chmod 600, `KEY=VALUE`
  lines): `EEPY_BASE_URL` (e.g. `http://localhost:8000`), `EEPY_TOOL_KEY`
  (`eekey_...` created in the dashboard — one key unlocks every integration
  you have connected).
- `EEPY_TEMPLATES` (comma list) restricts which integrations are exposed.
  Set it when testing one integration (e.g. `EEPY_TEMPLATES=happyfox`) — a
  large catalog blows the agent's context window (opencode loads every MCP
  tool it lists).
- One-time venv (recreate if missing):
  `uv venv --python 3.12 tools/.venv && uv pip install --python
  tools/.venv/bin/python "mcp==1.29.0" "httpx==0.28.1"` (same pins as the
  backend). Debug: `tools/.venv/bin/python tools/eepy_mcp_shim.py --list`.
- Config is loaded at opencode startup: quit + restart opencode after changing
  any opencode config or `tools/.eepy_env`.

## Critical Developer Nuances (learn the hard way)

1. **Absolute import rule — CRITICAL.** Never use relative imports in
   `backend/main.py` (Uvicorn runs it as a top-level script →
   `ImportError: attempted relative import with no known parent package`).
   Always `from api.mcp_endpoints import ...`, etc.
2. **JSX syntax fragility.** When rewriting `.tsx` files with automated
   tools, escaping artifacts break the build immediately. Use quoted HEREDOCs
   for file writes and re-verify the file after every automated edit.
3. **Credential security — SECURITY CRITICAL.** All MCP credentials are
   Fernet-encrypted at rest. Decryption happens only in memory during handler
   execution. No logs, no disk, no error messages that echo decrypted values.
   Sidecars (mcp-server runtime) receive decrypted credentials ONLY via their
   process environment at spawn time; the sidecar env is a minimal allowlist
   (see `api/mcp_bridge.py:_MINIMAL_PROC_ENV`) so backend secrets never leak
   into third-party processes.
4. **Role enforcement is server-side.** Client-side role checks are UX only;
   every privileged endpoint validates the JWT role in a FastAPI dependency.
5. **Event-loop rule — keep it or the app serializes under load.** A FastAPI
   `async def` runs ON the event loop; any synchronous work in it (SQLAlchemy,
   Fernet, subprocess/docker API, `proc.wait`) blocks EVERY other in-flight
   request. So:
   - Endpoints/deps that only do sync work must be plain `def` — FastAPI runs
     them in the threadpool. (Guarded by `tests/test_event_loop.py`; do not
     "modernize" a sync `def` route back to `async def`.)
   - Endpoints that genuinely await non-blocking I/O (the MCP bridge, httpx
     upstream calls, `request.json()` streaming) stay `async def`; their sync
     DB work goes in a sync dependency (`get_proxy_context`) or is offloaded
     with `asyncio.to_thread`. "Sync DB work" includes one bulk `UPDATE` +
     `commit`: `main.discover_mcp_tools`' `?refresh_rows=true` leg is a bulk
     UPDATE over every config row of the template, so it lives in the sync
     helper `_refresh_per_connection_captures` and is reached with
     `await asyncio.to_thread(...)` (F28 — an inline version blocks the loop on
     the same route that just spent seconds spawning a sidecar). Pinned by
     `tests/test_event_loop.py::test_superuser_discover_bulk_update_is_offloaded`,
     which reads the route's source: do not inline `.update(` / `db.commit()`
     back into an `async def` route.
   - In `api/mcp_bridge.py`, blocking work (spawns, image pulls, kills,
     liveness) is ALWAYS wrapped in `asyncio.to_thread` from the async entry
     points. `_spawn_docker`/`_spawn_subprocess` are sync on purpose.
    - Sidecar spawn locks are PER-KEY (`_KEY_LOCKS`), never global: one user's
      first-call docker pull must not serialize every other user's request.
   - THE ONE DELIBERATE EXCEPTION: the metering insert
     (`api/mcp_endpoints.record_usage`) is a sync `def` called DIRECTLY from the
     async proxy paths, post-upstream and pre-response. It is exactness by
     decision, not an oversight: a queue/background write can lose billing
     counts on a crash, and 1-2ms is noise against a 100ms+ sidecar round trip.
     Do not offload it, queue it, or "modernize" the surrounding routes — see
     "Metering" above for the full rationale.
 6. **Never let a test install uvloop.** `uvicorn.Config(...)` with the
    default `loop="auto"` runs `uvloop.install()` — which replaces the
    PROCESS-WIDE asyncio event-loop policy and never restores it. uvloop's
    policy has no child watcher, so any LATER subprocess spawn on a
    plain-asyncio loop (the test suite's persistent TestClient portal, which
    predates the install) dies with a bare `NotImplementedError` deep in
    `anyio.open_process` (surfaced as "MCP handshake with sidecar failed
    (NotImplementedError)"). Pass `loop="asyncio"` to every test uvicorn
    Config (see `test_http_sidecar_headers_reach_the_upstream_server`).

7. **Supergateway's `--stdio` command must arrive as ONE argv word.** The CLI reads exactly the next token after `--stdio` (yargs), so a multi-word command must be a single argv element: exec-form `CMD ["supergateway", "--stdio", "node dist/index.js", ...]` (the Dockerfile.clarity pattern), or quoted in a shell-form entrypoint: `exec supergateway --stdio "node index.js" ...`. Unquoted in `sh -c` (a 12-02 sidecar entrypoint bug), sh word-splits and supergateway spawns a bare `node` REPL that evaluates the JSON-RPC as a syntax error on its swallowed stderr and never answers → 60s bridge handshake timeout with ZERO container-log evidence. Verified 12-02 by in-container A/B (two words = 13-byte keepalive + silence; one word = full initialize round trip).

8. **Edit-merge semantics: a blank field means "keep", for ANY key — and a
   credential field CANNOT be cleared from the edit UI.** `POST
   /api/mcp/config/register` starts the new blob from the STORED credentials
   and overwrites it with every NON-BLANK received value (`mcp_endpoints.py`,
   the edit-save merge). That applies to EVERY key in the payload, not only
   password fields or the OAuth `client_id` field, which is what makes an edit
   save safe for out-of-schema keys and OAuth token blobs. The consequence is
   deliberate and load-bearing: the wizard cannot prefill secrets, so a blank
   field is the only way to say "leave this alone" — and the same blank cannot
   mean "delete this value". So an optional credential (`B2_MASTER_KEY`, a
   region/endpoint override, a stale `tool_names`-era key) can be REPLACED but
   never CLEARED through the dashboard: to clear one, DELETE the instance and
   reconnect with the field empty (a fresh row has nothing to merge over).
   Do not "fix" this by treating blank as delete — that would wipe every
   secret the wizard could not prefill on the first save of an edit.

9. **OAuth logins are INSTANCE-SCOPED end to end — read side AND write side.**
   The callback (`GET /api/mcp/oauth/callback`) is a PUBLIC browser redirect
   with no session, so the target instance rides the signed state JWT (`ik`,
   added by `build_authorize_url(..., instance_key=...)`; the authorize route
   takes `?instance=`). ONE key resolves EVERY row this flow touches, always
   through the shared resolver (`api.mcp_endpoints._instance_row_for_owner`:
   an explicit key matches that row exactly, no key resolves the UNKEYED
   primary, and there is NO fallback to a keyed row — F3):
   - **the client resolution (F27)** — `build_authorize_url` →
     `complete_config_for_user(template, user_id, instance_key)` → `_user_creds`,
     which reads the per-tenant `client_id_field` value, the per-user discovery
     URL and the per-user DCR state from THAT row. The callback passes the same
     `ik` to `complete_config_for_user` before exchanging the code, so the
     exchange presents the client_id the authorize URL was built from.
   - **the token write** — `store_tokens` resolves the target row with the same
     resolver (a keyed login whose row does not exist yet CREATES that keyed
     row) and `ensure_fresh_token` re-reads and re-writes the same row.

   Both halves must agree on the row, and that is the whole point: the OAuth
   app is per CONNECTION (X keeps one live grant per app+user; Zoho's URL and
   its RFC 7591 client belong to one server), so issuing a keyed login against
   the primary's client while storing the tokens on the keyed row binds the
   refresh_token to the wrong client — a permanent `invalid_client` 409 that
   reconnect cannot fix. The internal per-user DCR write-back
   (`_resolve_per_user_dcr` → `store_tokens`) is keyed by the same instance for
   the same reason: unkeyed it manufactured a PHANTOM primary row holding
   nothing but the DCR fields, for every keyed login and every refresh.

   **The unscoped login** (the library's plain "Connect", which sends no
   `?instance=`) is the PRIMARY by definition and there is no keyed fallback:
   for a keyed-only account the client resolution finds no row and fails closed
   naming the missing field (a 503 with "connect with it before signing in"),
   rather than silently issuing against — or storing tokens onto — an instance
   the caller never addressed. A state signed before the `ik` field existed
   reads as the primary. Two tabs completing at once hit the partial unique
   index and render a clean 409 page (never a 500).
   Tests: `tests/test_mcp_oauth.py` §12 (the write) and §13 (the read; each
   test there was verified to fail when its fix is reverted).

## Code Style Guidelines

### Backend (Python/FastAPI)
1. Absolute imports in `main.py` (see Critical Nuances #1).
2. Pydantic models inherit `BaseModel` with type hints and validation.
3. Wrap DB operations in try/except and return standardized
   `HTTPException` responses.
4. Never log or persist decrypted credentials (see #3 above).

### Frontend (TypeScript/Next.js App Router)
1. PascalCase component naming.
2. Tailwind utilities; no arbitrary CSS values unless necessary.
3. Lucide React icons only.
4. **Follow the "Retro Cozy" design system** (see `tailwind.config.js`):
   - Surfaces: `night` (base/deep/surface/raise/border/line) — never reintroduce
     the old `void`/neon palette.
   - Accents: `eepy-blush` (primary), `eepy-pink` (highlight), `eepy-sage`
     (success/on), `eepy-amber` (secondary/warn), `eepy-lilac` (tertiary),
     `eepy-ember` (error/danger). Text: `ink` / `ink-soft` / `ink-faint` /
     `ink-dim` (no raw `text-gray-*`).
   - Reuse the component classes in `app/globals.css` instead of re-deriving:
     `.panel` (raised card), `.well` (recessed), `.card` (mid), `.btn` +
     `.btn-blush|sage|amber|ghost|danger`, `.btn-icon`, `.input-pixel`,
     `.label-pixel`, `.chip` (+ `-blush|-sage|-amber|-lilac|-ember`), `.led`
     (squared status light — not a glowing dot).
   - Fonts: `font-pixel` (headings/buttons/nav), `font-console` (logs/code/
     URLs, keep ≥13px), `font-body` (prose).
   - Pixel touches: `.pixel-caps` corner rivets (color via
     `[--cap:theme('colors.eepy.…')]`), `.tex-dither` / `.tex-bands` textures,
     `.text-px` hard text shadow, hard `shadow-pixel*` (no blurred glows).
     UI motion follows the pinned animation standard in `ANIMATION.md`
     (repo root) — the motion contract: `transform`/`opacity` only, one
     `--ease-cozy` curve, 120ms hover/press (1px `.lift` rise,
     `scale(0.98)` `.pressable`), 200ms state reveals, 240/300ms route view
     transitions on the `.vt-main` named content roots, 1.2s content-sized
     skeleton pulse, 24ms capped grid stagger, and a
     `prefers-reduced-motion` kill block that freezes everything (idle loops
     included). All motion tokens + classes live in `app/globals.css`
     (helpers: `AnimatedLink` / `useViewTransition` / `useStaggerIn` /
     `Reveal` in `frontend/src`); `steps()` survives in the idle decorations
     only (starfield twinkle, landing float-z glyphs, blink cursor, LED
     pulse).

## Operational Notes

- **Working repo is `~/Eepy-Host` (capital E).** Do not create or clone a
  second copy (a stray lowercase `~/eepy-host` clone was found and deleted
  2026-08-20; one of its never-pushed commits was saved as a patch in
  `~/attachments/` before deletion). If a fresh clone is ever needed, use
  `git clone --recurse-submodules` so `integrations/happyfox-mcp` is present
  (a plain clone leaves the submodule dir empty until
  `git submodule update --init`).
- **Two CI workflows, both on push to main:** `CI` (ruff+pytest, eslint+tsc —
  no image builds) and   `Build and Push to GHCR`, which builds **nineteen**
  images: `eepy-host-backend`, `eepy-host-frontend`, `eepy-host-happyfox`
  (sidecar, built from the submodule via `integrations/Dockerfile.happyfox`),
  `eepy-host-ebay` (sidecar, via `integrations/Dockerfile.ebay`),
  `eepy-host-portainer` (sidecar, via `integrations/Dockerfile.portainer`),
  `eepy-host-warden` (sidecar, via `integrations/Dockerfile.warden`),
  `eepy-host-proxmox` (sidecar, via `integrations/Dockerfile.proxmox`),
  `eepy-host-trmm` (sidecar, via `integrations/Dockerfile.trmm` — serves
  BOTH the trmm and trmm-exec templates; the mode is per-template env),
  `eepy-host-clarity` (sidecar, via `integrations/Dockerfile.clarity`),
  `eepy-host-bookstack` (sidecar, via `integrations/Dockerfile.bookstack` —
  digest-pinned oven/bun; the upstream is Bun-native, Node.js unsupported)
  `eepy-host-spotify` (sidecar, via `integrations/Dockerfile.spotify`
  — per-user OAuth; the upstream's spotify-config.json is materialized
  from the sidecar env at container start)
  and `eepy-host-ghost` (sidecar, via `integrations/Dockerfile.ghost` — built
  from the integrations/ghost-blog-mcp submodule)
  and `eepy-host-b2` (sidecar, via `integrations/Dockerfile.b2` — built from
  the integrations/b2-mcp submodule)
  and `eepy-host-invoiceninja` (sidecar, via
  `integrations/Dockerfile.invoiceninja` — built from the
  integrations/invoiceninja-mcp submodule)
  and `eepy-host-remarkable` (sidecar, via `integrations/Dockerfile.remarkable`
  - built from the integrations/remarkable-mcp submodule)
  and `eepy-host-outlook` (sidecar, via `integrations/Dockerfile.outlook`
  - built from the integrations/outlook-mcp submodule; ONE image serves the
  outlook_personal + outlook_business cards, the mode is per-template env)
  and `eepy-host-truenas` (sidecar, via `integrations/Dockerfile.truenas`
  - built from the integrations/truenas-mcp submodule at tag v0.1.17;
  stdio-only upstream wrapped with the pinned supergateway adapter)
  and `eepy-host-steam` (sidecar, via `integrations/Dockerfile.steam`
  - built from the integrations/steam-mcp submodule at tag v2.0.0 = 678c3ff;
  Rust workspace, the upstream's own Dockerfile shape; http + token-auth
  mode)
  — all sidecars built with the repo root as build context. So every push to
  main refreshes all deployed images.
  - **Seed roll-forward:** `seed_mcp_templates()` in `main.py` updates the
  existing seeded rows' (all thirty seeded specs - happyfox, ebay, portainer,
  warden, proxmox, trmm, trmm_exec, clarity, bookstack, cloudflare,
  cloudflare_full, uber, ubereats,
  spotify, mercury, ghost, b2, invoiceninja, homeassistant, elevenlabs, x, zoho,
  atlassian, immich, google_analytics, remarkable, outlook_personal,
  outlook_business, truenas, steam) `runtime`,
  `runtime_config`, `config_schema`, `image_tag`, and approval flags on
  **every boot** (idempotent). That is how spec changes reach the live DB —
  pushing a backend change is enough; no manual DB edit needed.
- **Portainer rollout (primary deploy path):** after a main push, pull the
  updated `eepy-host-backend:latest` / `eepy-host-frontend:latest` /
  `eepy-host-happyfox:latest` / `eepy-host-ebay:latest` /
  `eepy-host-portainer:latest` / `eepy-host-warden:latest` /
  `eepy-host-proxmox:latest` / `eepy-host-trmm:latest` /
  `eepy-host-clarity:latest` / `eepy-host-bookstack:latest` /
  `eepy-host-spotify:latest` / `eepy-host-ghost:latest` images and
  recreate the containers (sidecar
  images are pulled lazily by the bridge, so just make sure the backend has
  fresh access). `stack.env` values rarely change
  — only when a new secret is introduced.
  - **Arcane rollout (alternate deploy path):** after a main push,
    `PUT /api/environments/{id}/projects/{pid}` with the CURRENT
    `deploy/docker-compose.yml` + `stack.env` contents (this only updates
    the project files — it does not deploy), then `POST .../redeploy` with
    `{"pullPolicy":"always"}` and drain the NDJSON to `{"done": true}`.
    Same socket/`eepy-sidecars`/volume-carry requirements as the Portainer
    path above (data volume: `<projectname>_postgres_data`).
  - **The backend needs the Docker socket or sidecars can never spawn:** with
    `EEPY_MCP_INSTANCE_BACKEND=docker` (the compose default) the backend
    spawns per-user sidecar containers THROUGH the host Docker socket, which
    `deploy/docker-compose.yml` mounts ONLY on the backend service
    (`volumes: - /var/run/docker.sock:/var/run/docker.sock`). A common
    Portainer failure: the stack was created from an OLDER compose (before
    this mount / the `eepy-sidecars` network existed) and a later "redeploy"
    only pulled newer images — the SERVICE CONFIG is still the old one, so
    the socket is missing and every tool call 502s with "Cannot reach the
    Docker daemon." Fix: edit the stack in Portainer, paste the CURRENT
    `deploy/docker-compose.yml`, update & recreate `eepy-backend`. The backend
    probes the daemon AT BOOT and logs to the Debug Log console: `mcp-bridge:
    docker daemon reachable (sidecar backend ready)` (good) or a red
    `Docker daemon NOT reachable` line with the remediation (fix the stack).
    Host check: `docker exec eepy-backend ls -l /var/run/docker.sock`.
  - **Sidecars are spawned ON DEMAND, per (user, template, exact credentials),
    and reaped after `EEPY_MCP_INSTANCE_IDLE_TIMEOUT` (default 300s) idle.**
    So seeing NO extra `eepy-mcp-*` containers on the host while idle is
    NORMAL — a sidecar exists only from first use until ~5 min after the last
    call. If none EVER appears when a tool is called, spawning is failing
    (check the daemon line above / the Debug Log console).
  -    **Verify the docker sidecar path (production):** the dev machine has
     Docker, so the full compose stack CAN be exercised locally (build the
     thirteen app+sidecar images with the GHCR tags, `docker compose --env-file
    stack.env up -d`). After a deploy: hit the dashboard's connection test,
   then a real proxy tool call, and confirm in the backend logs (or the
   Debug Log console) that `mcp-bridge: started sidecar container ...
   network=... dial=...` appears and the call returns upstream data.
   Sidecars dial through the `eepy-sidecars` network (container IP) — the
   legacy `EEPY_MCP_DOCKER_HOST` loopback/host-gateway path is
   fallback-only and NOT reliable on Linux.
   - **Sidecar images are pulled by the HOST daemon on demand — GHCR
    visibility matters:** the bridge pulls `ghcr.io/.../eepy-host-happyfox`
    etc. through the host Docker socket, with whatever credentials the HOST
    daemon has. GHCR packages default to PRIVATE, so an anonymous host gets
    `error from registry: unauthorized` on the first tool call. Fix either
    by making the org's `eepy-host-*` packages Public (GitHub → org →
    Packages → Change visibility; safe — all images build from public repos
    and carry no secrets) or by `docker login ghcr.io` on the host with a
    token that has `read:packages`. The spawn error carries these steps in
    the 502 detail (see `_spawn_error_bridge`).
  - **Sidecar images must pin the mcp SDK 1.x line:** the submodules'
   `requirements.txt` declares `mcp>=1.0.0` with no upper bound, and the
   2.0.0 release removed `mcp.server.fastmcp` (FastMCP), which crashes the
   HappyFox sidecar at startup (container exits, bridge reports "cannot
   communicate"). `integrations/Dockerfile.happyfox` force-reinstalls
   `mcp[cli]>=1.0,<2` after the submodule's pip install, in OUR Dockerfile so
   the pin survives every CI rebuild without touching upstream submodule
   code. The portainer sidecar is NOT affected: its image installs from
   `uv.lock` (mcp pinned at 1.28.x by upstream). The trmm sidecar is on the
   OTHER side of this: its upstream pins `mcp==2.0.0` exactly (the 2.0
   `mcp.server.MCPServer` API line) — that is also why its subprocess dev
   path must run from the submodule's OWN venv, never the backend
   interpreter (which carries the 1.x line the bridge itself uses). If a
   future sidecar image is built from a submodule whose code imports the
   1.x API, keep such a pin in its Dockerfile.
- **Dev-sandbox test tooling (ephemeral, rebuild if missing):** venv at
  `/tmp/eevenv` (`python3 -m venv /tmp/eevenv && /tmp/eevenv/bin/pip install
  -r requirements.txt pytest ruff`), and integration script
  `/tmp/eepy_test.sh` + `/tmp/eepy_test.py` (22 end-to-end checks: role
  escalation, JWT, superuser authz, Fernet-at-rest, rate limits, eekey
  scoping). Tests use a throwaway SQLite DB via `conftest.py`.
 - **Secrets** come from `deploy/stack.env` (git-ignored): `POSTGRES_PASSWORD`,
  `DATABASE_URL`, `SECRET_KEY`, `MCP_ENCRYPTION_KEY`, plus the optional
  `EEPY_MCP_INSTANCE_BACKEND` (sidecar runtime: `docker` default in compose,
   or `subprocess`) and `CORS_ORIGINS` (comma-separated origin pin for
   browser-based clients like Open WebUI; unset = wildcard, which is safe —
   Bearer-token auth only, no cookie sessions). Security-audit additions:
   `TRUSTED_PROXY_IPS` (comma-separated; makes the auth rate limits key on
   the leftmost X-Forwarded-For entry when the API sits behind a reverse
   proxy — see "Security posture") and `EEPY_MAX_REQUEST_BODY_MB` (default 8,
   the hard request-body cap). `EEPY_MCP_DOCKER_HOST` is set
  by the compose file itself (not in stack.env) to `host.docker.internal` so
  a containerized backend can
   reach loopback-bound sidecar ports (fallback only; the primary dial is
   `EEPY_MCP_SIDECAR_NETWORK`, which the compose file sets itself). Optional
   sidecar containment dials (env-gated, OFF by default - hosts whose
   cgroup tree lacks the memory/cpu controllers refuse to start
   limit-bearing containers): `EEPY_MCP_SIDECAR_MEM_LIMIT`,
   `EEPY_MCP_SIDECAR_CPU_LIMIT`, and
   per-template `user` / digest-pinned `image` in `runtime_config` (see the
   security note above).
   `SECRET_KEY` signs JWTs (also the Fernet fallback key) — see Key
   Architecture Decision #3 before ever rotating it.
 - **Initial superuser** comes from the `SUPERUSER_USERNAME` env var (passed
   to the backend by compose; set it in `stack.env`): the account is promoted
   at boot AND on its next login (idempotent) — the login hook covers the case
   where the account is only created after the first boot. A missing
   superuser is why the Debug Log console 403s (it is superuser-only).
   Security model + keep decision: see Security posture.
 - **Redeploys and data persistence (read before touching Portainer or
   Arcane):** users, saved credentials, and tool keys live ONLY in the
   `postgres_data` volume (Portainer: `<stackname>_postgres_data`; Arcane:
   `<projectname>_postgres_data`). A redeploy of the SAME stack/project
   keeps it; deleting + re-adding the stack/project (or a name change) creates a
   NEW empty volume and all data is gone. The backend prints a
   `Boot data summary: users=N mcp_configs=M tool_keys=K ...` line to the
   Debug Log console on every boot — zeros right after a redeploy mean the
   volume was not carried over (no code fix; dump/restore with
   pg_dump/pg_restore or move the volume). Boot itself is race-safe: the db
   has a `pg_isready` healthcheck the backend waits on, and the one-shot
   init (tables/seed/bootstrap) retries up to 10x while the DB comes up.
- **Schema inspection:** `DESCRIBE mcp_templates; DESCRIBE user_mcp_configs;
  DESCRIBE mcp_sidecars;` in psql. (`mcp_sidecars` is normally empty while a
  node is healthy - rows exist only between a sidecar spawn and its teardown,
  plus any the boot sweep has not reconciled yet.)
- **Monetization telemetry:** `last_used_at` (the row's last call) plus the
  EXACT per-call rows in `mcp_usage_events` — see "Metering" above. Billing /
  usage-based decisions read the metering rows, not a counter column.

## Workflow Preferences

- Direct main-branching (no feature branches yet); rapid prototyping →
  implementation verification cycle.
- Communication style: professional/factual; minimize emoji in documentation
  unless an aesthetic requirement is validated in code review.
