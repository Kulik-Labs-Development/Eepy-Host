// Shared helpers for the MCP Library UI (library panel + template info page).
import type { TemplateSchema } from '@/src/components/MCPConnectionWizard';

export interface Template {
  id: string;
  name: string;
  description: string;
  config_schema?: TemplateSchema & { category?: string };
  image_tag?: string | null;
  repo_url?: string | null;
  auth_mode?: string | null; // "oauth" = per-user OAuth login wizard (hosted remote MCP)
  tool_count?: number; // tools captured by discovery (0 until then) - the card's "N tools" chip
  runtime?: string; // "mcp-server" (sidecar/bridge) or "native" (legacy in-backend path)
  hosted?: boolean; // hosted remote MCP (runtime_config.url): no sidecar of ours runs for it.
  // NOTE: the native runtime is NOT "hosted" - it is the legacy in-backend path.
  is_certified?: boolean; // superuser-curated "Eepy Certified" badge (card corner + info page title)
}

export function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const token = localStorage.getItem('eepy_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

// App icons for the known integrations (served from frontend/public).
// Unknown templates fall back to the generic plug icon in the UI.
export const APP_ICONS: Record<string, string> = {
  happyfox: '/app-icons/happyfox-logo.png',
  ebay: '/app-icons/ebay.png',
  portainer: '/app-icons/portainer-pink.png',
  warden: '/app-icons/vaultwarden.png',
  proxmox: '/app-icons/proxmox.png',
  trmm: '/app-icons/trmm.png',
  'trmm-exec': '/app-icons/trmm.png',
  clarity: '/app-icons/clarity.png',
  bookstack: '/app-icons/bookstack.png',
  cloudflare: '/app-icons/cloudflare.png',
  'cloudflare-full': '/app-icons/cloudflare.png',
  uber: '/app-icons/uber.png',
  ubereats: '/app-icons/ubereats.png',
  spotify: '/app-icons/spotify.png',
  mercury: '/app-icons/mercury.png',
  ghost: '/app-icons/ghost.png',
  'home-assistant': '/app-icons/homeassistant.png',
  b2: '/app-icons/b2.png',
  invoiceninja: '/app-icons/invoiceninja.png',
  elevenlabs: '/app-icons/elevenlabs.png',
  x: '/app-icons/x.png',
  zoho: '/app-icons/zoho.png',
  atlassian: '/app-icons/atlassian.png',
  immich: '/app-icons/immich.png',
  'google-analytics': '/app-icons/google-analytics.png',
  remarkable: '/app-icons/remarkable.png',
  outlook_personal: '/app-icons/outlook.png',
  outlook_business: '/app-icons/outlook.png',
  truenas: '/app-icons/truenas.png',
  steam: '/app-icons/steam.png',
};

export function templateIcon(templateId: string): string | null {
  return APP_ICONS[templateId] ?? null;
}

// The internet-exposure notice the seeded cards carry INSIDE their description
// (backend seed): a trailing sentence of the shape
//   "Eepy Host does not recommend exposing <thing> to the internet for MCP
//    management; this integration has been added for local self-hosted
//    deployments."
// The UI LIFTS it out of the prose so it can render as an alert card instead of
// muted help text. Matching is by CONTENT, not by template id and not by a
// hand-copied string: the wording stays the seed's own (one source of truth),
// and any card carrying the notice - today Proxmox VE, Home Assistant and
// TrueNAS - gets the alert with no frontend change when another one is added.
// Lazy body + end anchor: the notice is the description's TRAILING sentence,
// so the match can never eat prose that precedes it. [\s\S] (not ".") keeps a
// seed that reflows the sentence across a newline matching too.
const EXPOSURE_NOTICE_RE =
  /\bEepy Host does not recommend exposing [\s\S]*?self-hosted deployments\.\s*$/;

/** The trailing exposure-notice sentence of a template description, verbatim.
 *  null when the description carries no notice (the common case). */
export function exposureNotice(description: string | null | undefined): string | null {
  if (!description) return null;
  const m = description.match(EXPOSURE_NOTICE_RE);
  return m ? m[0].trim() : null;
}

/** A template description with the exposure notice lifted out, for the prose
 *  slot next to the alert (so the sentence is never rendered twice). */
export function descriptionWithoutNotice(description: string | null | undefined): string {
  if (!description) return '';
  return description.replace(EXPOSURE_NOTICE_RE, '').replace(/\s+$/, '');
}

// "https://github.com/owner/repo" -> "owner/repo" (author credit + audit link).
// Non-GitHub URLs are returned trimmed (no trailing slash) as-is.
export function repoLabel(url: string | null | undefined): string | null {
  if (!url) return null;
  const m = url.match(/^https?:\/\/(?:www\.)?github\.com\/([^/\s]+)\/([^/\s#?]+)/i);
  if (m) return `${m[1]}/${m[2]}`;
  return url.replace(/\/+$/, '');
}
