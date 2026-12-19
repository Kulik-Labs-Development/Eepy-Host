'use client';

// "My MCP Servers" - the user's active connections, grouped per integration
// with ONE CARD PER INSTANCE.
//
// A template connected more than once (Portainer "Prod" + "Dev (Home Lab)", a
// personal and a work Spotify) renders as a SECTION: a header row (app icon +
// template name + "N instances" chip) over one card per instance. A template
// with a single connection renders as one card inside its own panel section
// (no header chip).
//
// Card contents: app icon well + instance label + meta line, chips row (status
// pill from /api/mcp/config/status, tool count, hosted marker), actions (live
// connection test, per-card tool discovery, edit, disconnect), the instance's
// proxy URL with a copy button, the last action's result, and a stats block
// that is COLLAPSED BY DEFAULT (fed by the usage route: metering rows, counts
// and series both windowed to 30 days).
//
// Everything here is instance-scoped: ?instance= on the config routes for keyed
// instances, and the /inst/{key} segment in the proxy URL it displays. The MCP
// Library tab is a different mode of MCPServersPanel and is untouched.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  FlaskConical,
  Library,
  Loader2,
  Pencil,
  PlugZap,
  Plus,
  Radar,
  Trash2,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { authHeaders, exposureNotice, templateIcon, type Template } from '@/lib/mcp';
import MCPConnectionWizard from '@/src/components/MCPConnectionWizard';
import Reveal from '@/src/components/Reveal';
import { Skel, SkelLine } from '@/src/components/Skeleton';
import { useStaggerIn } from '@/src/lib/useStaggerIn';

export interface MyConfig {
  id: number;
  template_name: string;
  name_display: string | null;
  /** null = the PRIMARY instance of the template. */
  instance_key: string | null;
  last_error: string | null;
  /** Per-connection tool-capture badge (F18): captured / stale / failed / null. */
  discovery_state?: string | null;
  /** F21: the tools THIS connection can actually serve - the row's own capture
   *  when it has one, else the template's official capture. */
  effective_tool_count?: number | null;
  /** F21: the size of the row's OWN capture, null when it has none (the
   *  template's official capture is in force, so both numbers agree). */
  captured_tool_count?: number | null;
  is_active: boolean;
  last_used_at: string | null;
  /** Row creation instant (ConfigOut has carried it all along; the age box reads it). */
  created_at?: string | null;
}

// The capture-badge presentation (F18): captured (sage) / stale (amber) /
// failed (ember). Null = nothing captured or attempted yet - the chip is
// hidden.
const DISCOVERY_STYLE: Record<string, { chip: string; label: string; title: string }> = {
  captured: {
    chip: 'chip-sage',
    label: 'tools captured',
    title: 'This connection\u2019s tool schemas were captured from its upstream server.',
  },
  stale: {
    chip: 'chip-amber',
    label: 'capture stale',
    title: 'The official tool capture moved after this one was taken — run Discover Tools to refresh it.',
  },
  failed: {
    chip: 'chip-ember',
    label: 'capture failed',
    title: 'The last tool-capture attempt for this connection failed. Run Discover Tools to retry.',
  },
};

interface UsageStats {
  calls: number | null;
  responses: number | null;
  series: number[] | null;
}

interface ActionResult {
  status: 'ok' | 'failed' | 'running';
  detail: string;
}

interface Group {
  templateId: string;
  template?: Template;
  rows: MyConfig[];
}

interface Props {
  configs: MyConfig[];
  templates: Template[];
  loading: boolean;
  /** Reload configs + templates (after a save, a disconnect, a discovery). */
  onChanged: () => void;
  /** Stagger replay key (bumped by the panel on first load / Refresh). */
  staggerPlay: number;
}

// Status pill presentation (the .led square + the chip color per state).
const STATE_STYLE: Record<string, { chip: string; led: string; label: string }> = {
  connected: { chip: 'chip-sage', led: 'bg-eepy-sage', label: 'Connected' },
  idle: { chip: 'chip-amber', led: 'bg-eepy-amber', label: 'Idle' },
  error: { chip: 'chip-ember', led: 'bg-eepy-ember', label: 'Error' },
};

function statText(value: number | null | undefined): string {
  return value === null || value === undefined ? '\u2014' : value.toLocaleString('en-US');
}

// Relative-time helpers for the real per-connection stat boxes (21:23:
// fill the small boxes with stats that should actually be used).
function relAgo(iso?: string | null): string {
  if (!iso) return "never";
  const d = Date.now() - new Date(iso).getTime();
  if (d < 60000) return "just now";
  const m = Math.floor(d / 60000);
  if (m < 60) return m + "m ago";
  const h = Math.floor(m / 60);
  if (h < 48) return h + "h ago";
  return Math.floor(h / 24) + "d ago";
}

function ageStr(iso?: string | null): string {
  if (!iso) return "\u2014";
  const d = Date.now() - new Date(iso).getTime();
  if (d < 3600000) return "new";
  const h = Math.floor(d / 3600000);
  if (h < 48) return h + "h";
  return Math.floor(h / 24) + "d";
}

// Inline SVG chart (polyline + axis ticks) in the Retro Cozy palette. The
// series is null only when the route errors, so the frame renders a muted
// empty state instead of a fabricated line.
function UsageChart({ series }: { series: number[] | null }) {
  if (!series || series.length < 2) {
    return (
      <p className="text-ink-dim font-body text-xs text-center py-5">
        usage stats unavailable right now
      </p>
    );
  }
  const W = 600;
  const H = 120;
  const PAD = 8;
  const BASE = 14;
  const peak = Math.max(...series) * 1.15 || 1;
  const pts = series.map((v, i) => [
    PAD + (i * (W - 2 * PAD)) / (series.length - 1),
    H - BASE - (v / peak) * (H - BASE - 14),
  ]);
  const line = pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
  const ticks = [0, 4, 9, 14, 19, 24, 29].filter((d) => d < series.length);
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full h-auto block"
      role="img"
      aria-label="API calls by day, previous 30 days"
    >
      <polyline className="stroke-eepy-sage" strokeWidth={2} fill="none" points={line} />
      <line className="stroke-night-border" strokeWidth={1} x1={PAD} y1={H - BASE} x2={W - PAD} y2={H - BASE} />
      {ticks.map((d) => {
        const x = pts[d][0].toFixed(1);
        return (
          <g key={d}>
            <line className="stroke-night-border" strokeWidth={1} x1={x} y1={H - BASE} x2={x} y2={H - BASE + 4} />
            <text className="fill-ink-dim font-console" fontSize={11} x={x} y={H - 1} textAnchor="middle">
              {d + 1}
            </text>
          </g>
        );
      })}
      <text className="fill-ink-dim font-console" fontSize={11} x={PAD} y={12}>
        peak {Math.round(peak)}
      </text>
    </svg>
  );
}

export default function MyMcpServersSections({ configs, templates, loading, staggerPlay, onChanged }: Props) {
  // Per-instance UI state. It lives here (not in the parent's fetch cycle) so a
  // list refresh does not reset the open/closed stats blocks or the results.
  const [statuses, setStatuses] = useState<Record<number, string>>({});
  const [usage, setUsage] = useState<Record<number, UsageStats>>({});
  const [statsOpen, setStatsOpen] = useState<Record<number, boolean>>({});
  // The two stat boxes are the handle for the by-day chart: clicking either
  // expands or collapses it (21:04 - the boxes stay the summary, the chart
  // is the detail behind them).
  const [chartOpen, setChartOpen] = useState<Record<number, boolean>>({});
  const [results, setResults] = useState<Record<number, ActionResult>>({});
  const [testingId, setTestingId] = useState<number | null>(null);
  const [discoveringId, setDiscoveringId] = useState<number | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [editTarget, setEditTarget] = useState<MyConfig | null>(null);
  const [editPrefill, setEditPrefill] = useState<Record<string, string>>({});
  // F1: the section whose "New instance" button opened the create wizard. A
  // single-row section gets the button too - that is how a second row is born.
  const [createTarget, setCreateTarget] = useState<Group | null>(null);

  const loadStatuses = useCallback(async () => {
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/config/status`, {
        headers: authHeaders(),
        cache: 'no-store',
      });
      if (!res.ok) return;
      const data = await res.json();
      const next: Record<number, string> = {};
      const rows: { id: number; state: string }[] = Array.isArray(data) ? data : [];
      rows.forEach((row) => {
        next[row.id] = row.state;
      });
      setStatuses(next);
    } catch {
      // Non-fatal: the pills fall back to the stored last_error state.
    }
  }, []);

  // Statuses follow the config list (a new array arrives on every parent refresh).
  useEffect(() => {
    loadStatuses();
  }, [loadStatuses, configs]);

  const groups = useMemo<Group[]>(() => {
    const out: Group[] = [];
    configs.forEach((cfg) => {
      let group = out.find((g) => g.templateId === cfg.template_name);
      if (!group) {
        group = {
          templateId: cfg.template_name,
          template: templates.find((t) => t.id === cfg.template_name),
          rows: [],
        };
        out.push(group);
      }
      group.rows.push(cfg);
    });
    // Primary instance first, then the keyed ones alphabetically; sections in
    // template-name order so a long list stays scannable.
    out.forEach((g) =>
      g.rows.sort(
        (a, b) =>
          (a.instance_key ? 1 : 0) - (b.instance_key ? 1 : 0) ||
          (a.instance_key || '').localeCompare(b.instance_key || '')
      )
    );
    out.sort((a, b) =>
      (a.template?.name || a.templateId).localeCompare(b.template?.name || b.templateId)
    );
    return out;
  }, [configs, templates]);

  // Grid stagger (ANIMATION standard): sections + cards are one wave
  // (24ms/item, capped at 240ms). It plays when staggerPlay changes (first
  // load / explicit Refresh) - never on a data-only change, and the
  // per-instance state that survives refresh is untouched by it.
  const sectionRootRef = useRef<HTMLDivElement>(null);
  useStaggerIn(sectionRootRef, staggerPlay, groups.length + configs.length);

  const queryFor = (cfg: MyConfig) =>
    cfg.instance_key ? `?instance=${encodeURIComponent(cfg.instance_key)}` : '';

  const proxyPath = (cfg: MyConfig) =>
    cfg.instance_key
      ? `/api/mcp/proxy/${cfg.template_name}/inst/${cfg.instance_key}`
      : `/api/mcp/proxy/${cfg.template_name}`;

  // F8: the API host, not the frontend host — in the two-host deploy the
  // page origin (dev.eepy.host) and the API (api.eepy.host) differ, so a
  // URL built from window.location.origin pointed at the wrong host.
  // getApiUrl() is the same helper every fetch in this file uses.
  const fullProxyUrl = (cfg: MyConfig) =>
    typeof window !== 'undefined' ? `${getApiUrl()}${proxyPath(cfg)}` : proxyPath(cfg);

  const labelOf = (cfg: MyConfig) =>
    cfg.name_display || templates.find((t) => t.id === cfg.template_name)?.name || cfg.template_name;

  const runTest = useCallback(
    async (cfg: MyConfig) => {
      setTestingId(cfg.id);
      setResults((prev) => ({
        ...prev,
        [cfg.id]: { status: 'running', detail: `Contacting ${labelOf(cfg)}...` },
      }));
      try {
        const res = await fetch(
          `${getApiUrl()}/api/mcp/config/${cfg.template_name}/test${queryFor(cfg)}`,
          { method: 'POST', headers: authHeaders() }
        );
        const data = await res.json().catch(() => ({}));
        setResults((prev) => ({
          ...prev,
          [cfg.id]: {
            status: res.ok && data.status !== 'failed' ? 'ok' : 'failed',
            detail: data.detail || `HTTP ${res.status}`,
          },
        }));
        await loadStatuses();
      } catch {
        setResults((prev) => ({
          ...prev,
          [cfg.id]: { status: 'failed', detail: 'Could not reach the backend.' },
        }));
      } finally {
        setTestingId(null);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [loadStatuses, templates]
  );

  const runDiscover = useCallback(
    async (cfg: MyConfig) => {
      setDiscoveringId(cfg.id);
      setResults((prev) => ({
        ...prev,
        [cfg.id]: { status: 'running', detail: 'Capturing the upstream tool list (tools/list)...' },
      }));
      try {
        const res = await fetch(
          `${getApiUrl()}/api/mcp/config/${cfg.template_name}/discover${queryFor(cfg)}`,
          { method: 'POST', headers: authHeaders() }
        );
        const data = await res.json().catch(() => ({}));
        setResults((prev) => ({
          ...prev,
          [cfg.id]: res.ok
            ? {
                status: 'ok',
                detail:
                  `Discovered ${data.tool_count ?? 0} tools ` +
                  `(+${data.added ?? 0}/-${data.removed ?? 0}/\u00b1${data.changed ?? 0})`,
              }
            : { status: 'failed', detail: data.detail || `HTTP ${res.status}` },
        }));
        await loadStatuses();
        onChanged();
      } catch {
        setResults((prev) => ({
          ...prev,
          [cfg.id]: { status: 'failed', detail: 'Could not reach the backend.' },
        }));
      } finally {
        setDiscoveringId(null);
      }
    },
    [loadStatuses, onChanged]
  );

  const disconnect = useCallback(
    async (cfg: MyConfig) => {
      const label = labelOf(cfg);
      if (
        typeof window !== 'undefined' &&
        !window.confirm(`Disconnect ${label}? The stored credential for this instance is deleted.`)
      ) {
        return;
      }
      const res = await fetch(`${getApiUrl()}/api/mcp/config/${cfg.template_name}${queryFor(cfg)}`, {
        method: 'DELETE',
        headers: authHeaders(),
      });
      if (res.ok) {
        setResults((prev) => {
          const next = { ...prev };
          delete next[cfg.id];
          return next;
        });
        onChanged();
      } else {
        setResults((prev) => ({
          ...prev,
          [cfg.id]: { status: 'failed', detail: 'Failed to disconnect.' },
        }));
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [onChanged, templates]
  );

  const openEdit = useCallback(async (cfg: MyConfig) => {
    try {
      const res = await fetch(
        `${getApiUrl()}/api/mcp/config/${cfg.template_name}/credentials/prefill${queryFor(cfg)}`,
        { headers: authHeaders(), cache: 'no-store' }
      );
      const data = await res.json().catch(() => ({}));
      setEditPrefill(res.ok && data.prefill ? data.prefill : {});
    } catch {
      setEditPrefill({});
    }
    setEditTarget(cfg);
  }, []);

  const loadUsage = useCallback(async (cfg: MyConfig) => {
    setUsage((prev) => (prev[cfg.id] ? prev : { ...prev, [cfg.id]: { calls: null, responses: null, series: null } }));
    try {
      const res = await fetch(
        `${getApiUrl()}/api/mcp/config/${cfg.template_name}/usage${queryFor(cfg)}`,
        { headers: authHeaders(), cache: 'no-store' }
      );
      if (!res.ok) return;
      const data = await res.json();
      setUsage((prev) => ({
        ...prev,
        [cfg.id]: {
          calls: typeof data.calls === 'number' ? data.calls : null,
          responses: typeof data.responses === 'number' ? data.responses : null,
          series: Array.isArray(data.series) ? data.series : null,
        },
      }));
    } catch {
      // Left as the null stub: the block renders its empty state.
    }
  }, []);

  const toggleStats = useCallback(
    (cfg: MyConfig) => {
      const opening = !statsOpen[cfg.id];
      setStatsOpen((prev) => ({ ...prev, [cfg.id]: opening }));
      if (opening) loadUsage(cfg);
    },
    [statsOpen, loadUsage]
  );

  const copyUrl = (cfg: MyConfig) => {
    navigator.clipboard
      .writeText(fullProxyUrl(cfg))
      .then(() => {
        setCopiedId(cfg.id);
        setTimeout(() => setCopiedId(null), 1500);
      })
      .catch(() => {});
  };

  if (loading && configs.length === 0) {
    // Content-sized: two section skeletons with card rows matching the
    // resolved section/card shape, so swapping in the real data shifts
    // nothing.
    return (
      <div className="space-y-5" aria-hidden="true">
        {[0, 1].map((s) => (
          <div key={s} className="panel pixel-caps p-4 sm:p-6 [--cap:theme('colors.eepy.sage')]">
            <div className="space-y-4">
              <div className="card p-4 sm:p-5">
                <div className="flex items-start gap-3 mb-3">
                  <Skel className="w-11 h-11 shrink-0" />
                  <div className="flex-1 space-y-2">
                    <Skel className="h-5 w-1/3" />
                    <SkelLine width="50%" />
                  </div>
                </div>
                <div className="flex items-center gap-1.5 mb-3">
                  <Skel className="h-7 w-28" />
                  <Skel className="h-7 w-20" />
                  <Skel className="h-7 w-16" />
                </div>
                <div className="flex items-center gap-2">
                  <Skel className="h-9 flex-1" />
                  <Skel className="w-9 h-9 shrink-0" />
                </div>
              </div>
            </div>
          </div>
        ))}
      </div>
    );
  }

  if (configs.length === 0) {
    return (
      <section className="panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.sage')]">
        <div className="flex flex-col items-center justify-center py-12 text-center space-y-2 border-2 border-dashed border-night-border">
          <p className="text-ink-faint font-body text-sm italic">No servers connected yet.</p>
          <Link
            href="/dashboard/servers/library"
            className="btn btn-ghost px-4 py-2 text-xs mt-1 flex items-center gap-1.5"
          >
            <Library size={14} /> Browse the MCP Library
          </Link>
        </div>
      </section>
    );
  }

  const renderCard = (group: Group, cfg: MyConfig) => {
    const template = group.template;
    const icon = templateIcon(cfg.template_name);
    const label = labelOf(cfg);
    const state = statuses[cfg.id] || (cfg.last_error ? 'error' : 'idle');
    const style = STATE_STYLE[state] || STATE_STYLE.idle;
    const result = results[cfg.id];
    // F21: the number on the card is the number the caller can ACTUALLY call -
    // the row's own capture when it has one, else the template's official
    // capture. When the row's capture is narrower than the official one the
    // chip carries the official count as a delta hint: the tools missing from
    // this connection's capture 404 at the proxy.
    const officialCount = template?.tool_count ?? 0;
    const toolCount = cfg.effective_tool_count ?? officialCount;
    const capturedCount = cfg.captured_tool_count ?? null;
    const narrower = capturedCount !== null && capturedCount < officialCount;
    const stats = usage[cfg.id];
    const open = !!statsOpen[cfg.id];
    // F12: the edit pencil is disabled (with an explanatory title) when the
    // template is no longer in templates/list (un-approved/disabled) - the
    // wizard would render against a stale schema, so no dead modal.
    const templateAvailable = !!template;
    // F13: tool discovery is a sidecar-capture action - hidden for hosted
    // remote MCPs (runtime_config.url), the native runtime and templates that
    // are no longer approved (the route 400s/404s for them).
    const canDiscover = !!template && template.runtime === 'mcp-server' && !template.hosted;
    const discovery = cfg.discovery_state ? DISCOVERY_STYLE[cfg.discovery_state] : undefined;

    return (
      <div key={cfg.id} data-stagger className="stagger card lift p-4 sm:p-5">
        <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-3 mb-3">
          <div className="flex items-start gap-3 min-w-0">
            <span className="well w-11 h-11 shrink-0 flex items-center justify-center">
              {icon ? (
                <Image src={icon} alt="" width={26} height={26} className="object-contain" />
              ) : (
                <PlugZap size={20} className="text-ink-faint" />
              )}
            </span>
            <div className="min-w-0">
              <p className="font-pixel font-bold text-ink truncate">{label}</p>
              <p className="text-[13px] text-ink-dim font-console truncate">
                {template?.name || cfg.template_name}
                {cfg.last_used_at
                  ? ` \u00b7 last used ${new Date(cfg.last_used_at).toLocaleDateString()}`
                  : ' \u00b7 never used'}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2 flex-wrap shrink-0 lg:self-start">
            <button
              onClick={() => runTest(cfg)}
              disabled={testingId === cfg.id}
              className="btn btn-ghost px-3 py-2 text-xs flex items-center gap-1.5"
            >
              <FlaskConical size={14} /> {testingId === cfg.id ? 'Testing...' : 'Run Live Test'}
            </button>
            {canDiscover && (
              <button
                onClick={() => runDiscover(cfg)}
                disabled={discoveringId === cfg.id}
                title="Re-capture the tool schemas from the upstream server"
                className="btn btn-ghost px-3 py-2 text-xs flex items-center gap-1.5"
              >
                {discoveringId === cfg.id ? (
                  <Loader2 size={14} className="animate-spin" />
                ) : (
                  <Radar size={14} />
                )}
                {discoveringId === cfg.id ? 'Discovering...' : 'Discover Tools'}
              </button>
            )}
            <button
              onClick={() => openEdit(cfg)}
              disabled={!templateAvailable}
              title={
                templateAvailable
                  ? 'Edit MCP Server'
                  : 'This integration is no longer available (un-approved or disabled) — editing is disabled.'
              }
              className={`btn-icon ${templateAvailable ? '' : 'opacity-40 cursor-not-allowed'}`}
            >
              <Pencil size={15} />
            </button>
            <button onClick={() => disconnect(cfg)} className="btn-icon" title="Disconnect">
              <Trash2 size={16} />
            </button>
          </div>
        </div>

        {/* Status + tools chips sit at card level so they left-align with the
            URL row and the stats block instead of indenting under the icon column. */}
        <div className="mb-3 flex items-center gap-1.5 flex-wrap">
          {template?.config_schema?.category && (
            <span className="chip">{template.config_schema.category}</span>
          )}
          <span className={`chip ${style.chip}`}>
            <span className={`led ${style.led}`} />
            {style.label}
          </span>
          <span
            className="chip chip-lilac"
            title={
              narrower
                ? `This connection captured ${capturedCount} tools; the ${officialCount} tools the template advertises are its official capture. Calls to tools missing from your capture return 404 — run Discover Tools to refresh.`
                : 'The tools this connection can call (its captured schema, or the template’s official capture).'
            }
          >
            {toolCount} tools{narrower ? ` (${officialCount} official)` : ''}
          </span>
          {template?.hosted && <span className="chip">{'hosted · no sidecar'}</span>}
          {discovery && (
            <span className={`chip ${discovery.chip}`} title={discovery.title}>
              {discovery.label}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2 min-w-0">
          <span className="text-ink-dim flex items-center gap-1 shrink-0">
            <ExternalLink size={13} />
          </span>
          <code className="well flex-1 text-[13px] px-3 py-2 text-eepy-sage break-all font-console leading-snug">
            {fullProxyUrl(cfg)}
          </code>
          <button onClick={() => copyUrl(cfg)} className="btn-icon" title="Copy proxy URL">
            {copiedId === cfg.id ? <Check size={16} className="text-eepy-sage" /> : <Copy size={16} />}
          </button>
        </div>

        {result && (
          <Reveal>
            <p
              className={`text-sm mt-3 p-2.5 font-body border-l-4 ${
                result.status === 'ok'
                  ? 'text-eepy-sage border-eepy-sage bg-eepy-sage/5'
                  : result.status === 'running'
                    ? 'text-ink-soft border-night-border bg-night-raise/40'
                    : 'text-eepy-ember border-eepy-ember bg-eepy-ember/5'
              }`}
            >
              {result.detail}
            </p>
          </Reveal>
        )}

        <div className="mt-4">
          <button
            onClick={() => toggleStats(cfg)}
            className="btn btn-ghost px-2.5 py-1.5 text-[11px] flex items-center gap-1.5"
          >
            {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />} Previous 30 day stats
          </button>
          {open && (
            <Reveal className="mt-3">
              <div className="flex gap-3 flex-wrap mb-3">
                <div className="well pixel-caps p-3 min-w-32 [--cap:theme('colors.eepy.sage')]">
                  <span className="label-pixel">Connection age</span>
                  <span className="block font-pixel font-bold text-xl text-eepy-cream leading-tight">{ageStr(cfg.created_at)}</span>
                </div>
                <div className="well pixel-caps p-3 min-w-32 [--cap:theme('colors.eepy.sage')]">
                  <span className="label-pixel">Last used</span>
                  <span className="block font-pixel font-bold text-xl text-eepy-cream leading-tight">{relAgo(cfg.last_used_at)}</span>
                </div>
                <div className="well pixel-caps p-3 min-w-32 [--cap:theme('colors.eepy.sage')]">
                  <span className="label-pixel">Callable tools</span>
                  <span className="block font-pixel font-bold text-xl text-eepy-cream leading-tight">{statText(cfg.effective_tool_count)}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setChartOpen((prev) => ({ ...prev, [cfg.id]: !prev[cfg.id] }))}
                  title="Show calls by day"
                  className="well pixel-caps pressable p-3 min-w-40 [--cap:theme('colors.eepy.blush')] cursor-pointer text-left"
                >
                  <span className="label-pixel">{chartOpen[cfg.id] ? "▾ " : "▸ "}Eepy API Calls</span>
                  <span className="block font-pixel font-bold text-2xl text-eepy-cream leading-tight">
                    {statText(stats?.calls)}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => setChartOpen((prev) => ({ ...prev, [cfg.id]: !prev[cfg.id] }))}
                  title="Show responses by day"
                  className="well pixel-caps pressable p-3 min-w-40 [--cap:theme('colors.eepy.blush')] cursor-pointer text-left"
                >
                  <span className="label-pixel">{chartOpen[cfg.id] ? "▾ " : "▸ "}MCP Responses</span>
                  <span className="block font-pixel font-bold text-2xl text-eepy-cream leading-tight">
                    {statText(stats?.responses)}
                  </span>
                </button>
              </div>
              {chartOpen[cfg.id] && (
                <Reveal>
                  <span className="label-pixel">API calls (by day)</span>
                  <div className="well pixel-caps p-3 [--cap:theme('colors.eepy.lilac')]">
                    <UsageChart series={stats?.series ?? null} />
                  </div>
                </Reveal>
              )}
            </Reveal>
          )}
        </div>
      </div>
    );
  };

  const editTemplate = editTarget
    ? templates.find((t) => t.id === editTarget.template_name)
    : undefined;

  return (
    <div className="space-y-5" ref={sectionRootRef}>
      {groups.map((group) => {
        const icon = templateIcon(group.templateId);
        const multi = group.rows.length > 1;
        // F1: the create affordance. EVERY section gets the "New instance"
        // button - single-row sections included, that is how a second row is
        // born. It is hidden when the template is no longer approved (the
        // register route would 404).
        const canCreate = !!group.template;
        const newInstanceButton = canCreate ? (
          <button
            onClick={() => setCreateTarget(group)}
            title={`Connect another instance of ${group.template?.name || group.templateId}`}
            className="btn btn-ghost px-3 py-1.5 text-[11px] flex items-center gap-1.5 shrink-0"
          >
            <Plus size={13} /> New instance
          </button>
        ) : null;
        return (
          <section
            key={group.templateId}
            data-stagger
            className="stagger panel pixel-caps p-4 sm:p-6 [--cap:theme('colors.eepy.sage')]"
          >
            {multi ? (
              <div className="flex items-center gap-3 flex-wrap mb-4">
                <span className="well w-11 h-11 shrink-0 flex items-center justify-center">
                  {icon ? (
                    <Image src={icon} alt="" width={26} height={26} className="object-contain" />
                  ) : (
                    <PlugZap size={20} className="text-ink-faint" />
                  )}
                </span>
                <span className="font-pixel font-bold text-lg text-ink">
                  {group.template?.name || group.templateId}
                </span>
                <span className="chip">{group.rows.length} instances</span>
              </div>
            ) : null}
            <div className="space-y-4">{group.rows.map((cfg) => renderCard(group, cfg))}</div>
            {newInstanceButton && (
              <div className="flex justify-end mt-4">{newInstanceButton}</div>
            )}
          </section>
        );
      })}

      {editTarget && editTemplate && (
        // F7: keyed by the edited instance's id — a target change remounts
        // the wizard, so the form state (initialized once at mount from
        // initialValues/instanceLabel) can never show one instance's
        // prefill under another instance's header.
        <MCPConnectionWizard
          key={editTarget.id}
          templateId={editTemplate.id}
          templateName={editTemplate.name}
          schema={editTemplate.config_schema}
          authMode={editTemplate.auth_mode}
          notice={exposureNotice(editTemplate.description)}
          isEdit
          initialValues={editPrefill}
          instanceKey={editTarget.instance_key}
          instanceLabel={editTarget.name_display || ''}
          onSuccess={() => {
            setEditTarget(null);
            setEditPrefill({});
            onChanged();
          }}
          onClose={() => {
            setEditTarget(null);
            setEditPrefill({});
          }}
        />
      )}

      {createTarget && createTarget.template && (
        <MCPConnectionWizard
          templateId={createTarget.template.id}
          templateName={createTarget.template.name}
          schema={createTarget.template.config_schema}
          authMode={createTarget.template.auth_mode}
          notice={exposureNotice(createTarget.template.description)}
          createMode
          onSuccess={() => {
            setCreateTarget(null);
            onChanged();
          }}
          onClose={() => setCreateTarget(null)}
        />
      )}
    </div>
  );
}