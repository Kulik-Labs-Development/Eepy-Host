# Eepy Host Design Guide

How the UI and the integration surface are supposed to look and behave. Written
for the people who maintain it: when a beat touches cards, stats, the premium
premium badge or the discovery badges, this is the contract it must not silently break.
Style tokens live in `frontend/tailwind.config.js` + `app/globals.css` (the
Retro Cozy system: pixel face for headings and labels, console face for numbers,
`panel` / `well` / `chip` / `btn` component classes) - this guide is about
structure and contract, not color values.

## 1. The two integration classes

Every template row is one of two classes, and the class decides most of the UI:

- **Submodule sidecar** (`runtime: "mcp-server"` with an `image`): this repo
  pins an upstream MCP server as a git submodule under `integrations/`, CI
  builds it into our own GHCR image, and the backend spawns that image per
  user as a short-lived, idle-reaped container. Eighteen of these exist (Tactical RMM and Outlook each ship two template flavors from one upstream submodule). These
  are the ones that carry the **Premium badge** (see 2).
- **Hosted MCP** (upstream runs their own endpoint): we are only the auth and
  routing gateway - per-user OAuth, device code or API key, encrypted at rest,
  per-instance credentials. Hosted cards never carry the Premium badge and
  never show a sidecar status pill; their liveness is green/red from the
  connection test alone.

The frontend predicate is `runtime === 'mcp-server' && !hosted` - keep it in
step with the seed census when a template changes class.

## 2. The Premium badge

Decided 12-14: the premium flag doubles as the payment-bypass marker -
superusers and premium users bypass payment checks when the billing leg is
wired. No separate bypass column, role or checkbox exists; the billing leg
calls the is_premium-or-superuser decision and nothing else.

The badge is a **label, not a gate**. It marks sidecar integrations (the ones
we build and run images for); hosted remote MCPs never get it. No tier-based
access gating ships with it - tiers are a future decision, and when one lands
the badge stays as the marker while the gating rides elsewhere. Do not
re-purpose the badge as a paywall signal without a product decision behind it.

Form (12-21): the rotated amber corner ribbon is retired. The marker is now
the **Premium badge chip** - the cyan hexagon with the black P
(`frontend/public/badges/premium.png`) + the literal "Premium" label, the same
chip design as the "Eepy Certified" chip (`TemplateBadges`, the matched pair:
only color + mark differ), in the card's top-right corner (stacked under the
certified chip when a template carries both) and beside the info page title.
No rotation; the chip is `pointer-events-none` (a label, never a control), and
the card's name row carries right padding while a chip is present so the two
never collide.

## 3. Library card contract (catalog, unconfigured)

- Icon well top-left; the title sits **right of the icon**, the category tag
  **below the title, left-aligned**.
- **Connect and Info side by side at the card bottom** (`mt-auto` row).
- **Connect is always shown** - there is no "Connected" state on library
  cards, because multi-instance is live: a type can be connected zero, one or
  many times, and the card is the door to adding another instance, not a
  status readout. Status lives on the configured side (section 5).
- Search box is left-aligned in the toolbar; Quick Filters (section 7) beside
  it.

## 4. Configured server cards (My MCP Servers / the merged surface)

- One section per connected type: icon well + type name + instance-count chip.
- Under it, **stacked self-contained instance cards** - each instance owns its
  row: status pill, label, proxy URL (per-instance slug segment
  `/api/mcp/proxy/{template}/inst/{key}/{tool}`), actions, stats.
- Status pills: sidecar = Idle orange / Connected green / Error red; hosted =
  green/red only.
- **Edit** opens the wizard **prefilled** (edit, not delete-and-reconfigure);
  secrets are blank-keeps-stored.
- **Discover** (the debug re-capture with its added/removed/changed diff) sits
  beside Run Live Test on configured cards. The catalog-wide discovery section
  is dead by design - discovery is automatic on first connect (section 8).

## 5. Stats block contract

The Admin Panel's directory and usage are ONE merged section (12-14): title
left, search right of it, immediate stats inline per row, username click opens
the drill-down in-section; the premium flag is `users.is_premium` rendered as
a gold PREMIUM chip with a superuser-only toggle in the drill-down header.

- The user-facing card stats are a **30-day window**, collapsed by default,
  with a toggle that survives re-render. Two boxes - Eepy API Calls and MCP
  Responses - click-expand an API-calls-by-day chart inside the same block.
  The window comes from one helper (`_usage_window_start()`) so counts and
  chart can never disagree.
- Metering rows are keyed `(user, template, instance_key, tool)`; failures are
  metered too; a deleted instance's history survives on the key.
- The Admin Panel (superuser) uses a **separate 90-day window**
  (`ADMIN_USAGE_WINDOW_DAYS`) with lifetime totals alongside - do not reuse the
  30-day helper there.
- Open question logged, not decided: account deletion currently erases the
  metering history with the user (FK cascade). A billing-retention carve-out
  is a product call and stays open until one is made.

## 6. Proxy URL shape

Primary instances keep the legacy 3-segment path
`/api/mcp/proxy/{template}/{tool}`; additional instances take the 4-segment
`/api/mcp/proxy/{template}/inst/{key}/{tool}` with stream names
`{template}__{key}__{tool}`. Anything configured against the 3-segment shape
keeps working unchanged - that back-compat is load-bearing, do not "clean it
up".

## 7. Quick Filters

The category facet lives behind a button (closed by default) and opens as a
**full-width in-flow band** in the toolbar row - never a floating popover over
the cards (the 22:37 beat: the narrow popover broke up the grid and read as
noise on mobile). Single-select; chips carry live counts recomputed from the
typed search; Esc and outside-click close; the grid keeps filtering while the
band is open.

## 8. Discovery contract

- **Automatic, best-effort, on first connect**: registration fires a capture;
  connect succeeds regardless of its outcome.
- Badge states: captured / stale / failed. **Stale** = the template's official
  capture moved after this row's capture; **failed** = the last attempt errored
  (text is user-safe, never credential values).
- Per-connection capture (`discovered_tools_json`) is the **effective** tool
  schema for that instance (proxy checks, OpenAPI entries, native tools/list);
  the template's `discovered_tools` is the official capture the superuser
  route writes. When the two diverge, the row's badge says stale - that is a
  signal to re-capture, not a bug to silence.
- The manual re-capture on configured cards shows the **diff** against the
  previous capture, not just a count.

## 9. Seed rules that the UI depends on

- `tool_names` in a seed drives stream remap candidates: a stale list starves
  new upstream tools. Bumps that change the upstream toolset roll the seed
  forward in the same commit (the clarity 3-to-30 roll-forward is the
  reference).
- `test_error_markers` must track the upstream's failure contract - when
  upstream changes how auth failure surfaces (swallowed sentence vs proper
  error result), the marker and the e2e pin move together.
- Submodule bumps pin by **sha**, never by upstream tag (ancestor tags exist).
- The internet-exposure notice on a card rides INSIDE its seeded `description`
  as a trailing sentence ("Eepy Host does not recommend exposing ... for local
  self-hosted deployments."). The UI LIFTS it out of the prose and renders it
  as an `Alert` - amber (warn tone), icon, 2px frame, NON-dismissible - on every
  surface where the user touches that integration: the template info page and
  the connection wizard (library Connect, per-instance edit, New instance).
  The match is by CONTENT, not by template id, so the seed stays the single
  source of the wording; do not hand-copy the sentence into the frontend.
  Component: `frontend/src/components/Alert.tsx` (the design system had no
  alert before this - it is the one reusable notice card, tokens-only).

## 10. Decisions logged 12-13 23:24 (#eepy-host) + what is still open

- Premium badge: every MCP server where WE run a sidecar (the rotated corner
  ribbon is retired; see 2). Label, not a gate;
  the product-development change rides when it spins up.
- Billing unit (my pick, flagged to the product owner): per-call request count keyed
  (user, template, instance). MCP Responses = telemetry, not billable;
  errored calls never billed.
- The active-filter state line on configured cards: KEEP.
- Account deletion: NO retention carve-out - everything goes with the
  account. The delete modal carries the disclaimer (no future billing,
  history wiped for security); an export is a future build and is not
  promised in user-facing copy.

Still open:

- Quick-filter badge: selected-count vs matching-card count semantics
  (my call pending a one-word veto: matching-card count, because a badge
  that disagrees with the visible grid reads as a bug).
- eBay: HELD at v2.0.11 (see the hold note above). Option B researched in
  full: per-user auth is FEASIBLE on a pure env path, but the adapter route
  regresses the working surface (per-request cold start + token exchange),
  so the recommendation is DO B LATER against a gate list (scope audit,
  EBAY_MCP_TOOLS trim decision, loud-fail replacement, measured cold-start
  number). Detail: workspace_temp/eepy-ebay-b-research/RESEARCH.md.