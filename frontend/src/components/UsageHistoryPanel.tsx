'use client';

// Admin Panel — the per-user usage DRILL-DOWN (superuser).
//
// The 12-13 23:45 beat MERGED the Admin Panel's two sections ("User
// Directory" + "Per-User Usage History") into ONE section, "User Directory and
// Usage History": the directory rows now CARRY the immediate usage stats
// (calls, responses, errors, error rate, last used), so the separate usage
// table is gone. What remains of this component is the drill-down it opened —
// unchanged in substance: lifetime totals + first/last used, the per-template
// breakdown (calls/responses/errors), the per-tool top list, and a daily calls
// chart for the last 90 days (zero-filled, oldest → newest). The 90-day window
// is the ADMIN window; the end-user My MCP Servers stats block stays at its
// fixed 30 days and is NOT touched here.
//
// The component is now CONTROLLED: the page owns the directory rows and which
// user is open (props: userId + onClose); this file only fetches
// GET /superuser/usage/users/{id} and renders it. It also owns the premium
// toggle (POST /superuser/users/{id}/premium) and the gold PREMIUM chip that
// the directory rows render beside the name (exported as PremiumChip).
//
// Role enforcement is server-side (every /superuser/* route validates the role
// via a dependency); the superuser-only visibility of the Admin Panel tab is
// cosmetic. The premium flag is a LABEL, never a gate (DESIGN.md section 2).

import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, BarChart3, Crown, Loader2, RefreshCw } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { authHeaders } from '@/lib/mcp';
import { Skel, SkelLine } from '@/src/components/Skeleton';

interface UsageTemplateRow {
  template_id: string;
  calls: number;
  responses: number;
  errors: number;
}

interface UsageToolRow {
  tool_name: string;
  calls: number;
  responses: number;
  errors: number;
}

interface UsageDetail {
  user_id: number;
  username: string;
  email: string;
  role: string;
  calls: number;
  responses: number;
  errors: number;
  error_rate: number | null;
  is_premium: boolean;
  first_used: string | null;
  last_used: string | null;
  templates: UsageTemplateRow[];
  tools: UsageToolRow[];
  window_days: number;
  series: number[];
}

// Shared formatters — the merged directory rows (app/dashboard/organization)
// render the SAME numbers the drill-down does, so they live here once.
export function fmtNum(value: number): string {
  return value.toLocaleString('en-US');
}

export function fmtRate(rate: number | null): string {
  return rate === null ? '\u2014' : `${(rate * 100).toFixed(1)}%`;
}

// Relative-time helper (same pattern as the per-connection stat boxes).
export function relAgo(iso?: string | null): string {
  if (!iso) return 'never';
  const d = Date.now() - new Date(iso).getTime();
  if (d < 60000) return 'just now';
  const m = Math.floor(d / 60000);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

// ---------------------------------------------------------------------------
// The gold PREMIUM chip — the directory row's premium marker.
//
// Visual language borrowed straight from the library cards' premium ribbon
// (MCPServersPanel): a SOLID amber fill with night-deep text, pixel font,
// wide tracking, hard pixel shadow. It stays a ribbon-colored LABEL (not the
// outlined `.chip-amber` badge family) so it reads as the same "premium" mark
// at a glance, but sized down to sit inline beside a username without stealing
// the row's line height (10px text, 2px border, shadow-pixel-sm).
// ---------------------------------------------------------------------------
export function PremiumChip({ className = '' }: { className?: string }) {
  return (
    <span
      title="Premium user"
      className={`inline-flex items-center gap-1 border-2 border-night-border bg-eepy-amber text-night-deep font-pixel text-[9px] font-bold uppercase tracking-[0.14em] leading-none px-1.5 py-[3px] shadow-pixel-sm ${className}`}
    >
      <Crown size={10} className="shrink-0" aria-hidden="true" />
      Premium
    </span>
  );
}

// Inline SVG chart (polyline + axis ticks) in the Retro Cozy palette — the
// My MCP Servers UsageChart pattern, sized for the ADMIN window (the series
// length drives the x axis, so 90 zero-filled slots render without touching
// the 30-day card component). Slot labels are calendar dates (M/D), oldest →
// newest, last slot = today.
function DailyUsageChart({ series }: { series: number[] }) {
  if (series.length < 2) {
    return (
      <p className="text-ink-dim font-body text-xs text-center py-5">
        usage history unavailable right now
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
  const tickIdx = Array.from(
    new Set([0, 0.25, 0.5, 0.75, 1].map((f) => Math.round(f * (series.length - 1))))
  );
  const now = new Date();
  const dateLabel = (i: number) => {
    const d = new Date(now);
    d.setDate(d.getDate() - (series.length - 1 - i));
    return `${d.getMonth() + 1}/${d.getDate()}`;
  };
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full h-auto block"
      role="img"
      aria-label={`API calls per day, last ${series.length} days`}
    >
      <polyline className="stroke-eepy-blush" strokeWidth={2} fill="none" points={line} />
      <line className="stroke-night-border" strokeWidth={1} x1={PAD} y1={H - BASE} x2={W - PAD} y2={H - BASE} />
      {tickIdx.map((i) => {
        const x = pts[i][0].toFixed(1);
        return (
          <g key={i}>
            <line className="stroke-night-border" strokeWidth={1} x1={x} y1={H - BASE} x2={x} y2={H - BASE + 4} />
            <text className="fill-ink-dim font-console" fontSize={11} x={x} y={H - 1} textAnchor="middle">
              {dateLabel(i)}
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

// One lifetime stat box (the Admin Panel's numbers, never windowed).
function StatBox({ label, value, tint, cap }: {
  label: string;
  value: string;
  tint: string;
  cap: string;
}) {
  return (
    <div className={`card p-3 min-w-0 ${cap}`}>
      <p className="font-pixel text-[10px] uppercase tracking-widest text-ink-dim mb-1 truncate">{label}</p>
      <h4 className={`font-pixel font-bold text-lg ${tint} break-all`}>{value}</h4>
    </div>
  );
}

interface UserUsageDrilldownProps {
  userId: number;
  onClose: () => void;
  // The page owns the directory rows, so a premium toggle here reports back to
  // keep the row's chip in step with the drill-down.
  onPremiumChange?: (userId: number, isPremium: boolean) => void;
}

export default function UserUsageDrilldown({ userId, onClose, onPremiumChange }: UserUsageDrilldownProps) {
  const [detail, setDetail] = useState<UsageDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [premiumBusy, setPremiumBusy] = useState(false);
  const [premiumError, setPremiumError] = useState<string | null>(null);

  // F6: a monotonically increasing load token — only the newest load may
  // publish its result, so an in-flight response belonging to a superseded
  // user (or an earlier aborted refresh) can never land in the current
  // user's detail.
  const loadSeq = useRef(0);

  const loadDetail = useCallback(async () => {
    const seq = ++loadSeq.current;
    setDetailLoading(true);
    setDetailError(null);
    try {
      const res = await fetch(`${getApiUrl()}/superuser/usage/users/${userId}`, {
        headers: authHeaders(),
        cache: 'no-store',
      });
      if (seq !== loadSeq.current) return; // superseded: a newer load is in flight
      if (!res.ok) throw new Error(`Failed to load user history: ${res.status}`);
      const data = await res.json();
      if (seq !== loadSeq.current) return; // superseded while parsing
      setDetail(data);
    } catch (err: any) {
      if (seq !== loadSeq.current) return; // superseded: the newer load owns the state
      setDetailError(err?.message ?? 'Failed to load user history');
    } finally {
      if (seq === loadSeq.current) setDetailLoading(false);
    }
  }, [userId]);

  // F6: the selection changed underneath this instance — drop the previous
  // user's detail so the spinner shows instead of the superseded user's
  // name/email/stats. (The render site also keys this component by userId,
  // which remounts it on selection change; this keeps the component correct
  // even if it is ever rendered unkeyed.)
  useEffect(() => {
    setDetail(null);
    setDetailError(null);
  }, [userId]);

  useEffect(() => {
    loadDetail();
  }, [loadDetail]);

  // Premium marker toggle — sends the WANTED state (never a blind flip), so a
  // double-click cannot invert the flag twice and land back where it started.
  const togglePremium = useCallback(async () => {
    if (!detail || premiumBusy) return;
    const next = !detail.is_premium;
    setPremiumBusy(true);
    setPremiumError(null);
    try {
      const res = await fetch(`${getApiUrl()}/superuser/users/${userId}/premium`, {
        method: 'POST',
        headers: { ...authHeaders(), 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({ is_premium: next }),
      });
      if (!res.ok) throw new Error(`Failed to update the premium flag: ${res.status}`);
      setDetail((current) => (current ? { ...current, is_premium: next } : current));
      onPremiumChange?.(userId, next);
    } catch (err: any) {
      setPremiumError(err?.message ?? 'Failed to update the premium flag');
    } finally {
      setPremiumBusy(false);
    }
  }, [detail, premiumBusy, onPremiumChange, userId]);

  return (
    <div className="panel p-4 sm:p-6 space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <button onClick={onClose} className="btn btn-ghost px-3 py-1.5 text-xs shrink-0" title="Back to the user directory">
            <ArrowLeft size={14} /> Back
          </button>
          <div className="min-w-0">
            <div className="flex items-center gap-2 min-w-0">
              <h3 className="font-pixel font-bold text-lg text-ink truncate">
                {detail?.username ?? 'User history'}
              </h3>
              {detail?.is_premium && <PremiumChip className="shrink-0" />}
            </div>
            <p className="text-ink-dim font-body text-xs truncate">
              {detail ? detail.email : ''}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {detail && (
            <button
              onClick={togglePremium}
              disabled={premiumBusy}
              className={`btn px-3 py-1.5 text-xs ${detail.is_premium ? 'btn-amber' : 'btn-ghost'}`}
              title={detail.is_premium
                ? 'Remove the premium marker (a label, it gates nothing)'
                : 'Mark this user premium (a label, it gates nothing)'}
            >
              {premiumBusy ? <Loader2 size={14} className="animate-spin" /> : <Crown size={14} />}
              {detail.is_premium ? 'Unmark premium' : 'Mark premium'}
            </button>
          )}
          <button onClick={loadDetail} disabled={detailLoading} className="btn-icon" title="Refresh user history">
            {detailLoading ? <Loader2 size={18} className="animate-spin" /> : <RefreshCw size={18} />}
          </button>
          {detail && (
            <span className={`chip shrink-0 ${detail.role === 'superuser' ? 'chip-lilac' : 'chip-sage'}`}>
              {detail.role}
            </span>
          )}
        </div>
      </div>

      {premiumError && (
        <div className="well p-3 text-center">
          <p className="text-eepy-ember font-body text-xs">{premiumError}</p>
        </div>
      )}

      {detailError ? (
        <div className="well p-6 text-center space-y-3">
          <p className="text-eepy-ember font-body text-sm">{detailError}</p>
          <button onClick={loadDetail} className="btn btn-ghost px-4 py-2 text-xs">Try Again</button>
        </div>
      ) : detailLoading && !detail ? (
        /* Content-sized: the real six-StatBox row + the daily-calls well,
           so resolving the history shifts nothing. */
        <div aria-hidden="true">
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 mb-6">
            {Array.from({ length: 6 }).map((_, i) => (
              <div key={i} className="card p-3 min-w-0">
                <SkelLine width="70%" className="mb-1.5" />
                <Skel className="h-7 w-2/3" />
              </div>
            ))}
          </div>
          <div className="well p-4">
            <div className="flex items-center justify-between gap-3 mb-2">
              <Skel className="h-5 w-[120px]" />
              <Skel className="h-7 w-24" />
            </div>
            <Skel className="h-28 w-full" />
            <SkelLine width="80%" className="mt-2" />
          </div>
        </div>
      ) : detail ? (
        <>
          {/* Lifetime totals — NOT windowed (the raw rows are the source of truth). */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <StatBox label="Calls" value={fmtNum(detail.calls)} tint="text-eepy-sage" cap="[--cap:theme('colors.eepy.sage')]" />
            <StatBox label="Responses" value={fmtNum(detail.responses)} tint="text-eepy-sage" cap="[--cap:theme('colors.eepy.sage')]" />
            <StatBox label="Errors" value={fmtNum(detail.errors)} tint="text-eepy-ember" cap="[--cap:theme('colors.eepy.ember')]" />
            <StatBox label="Error rate" value={fmtRate(detail.error_rate)} tint="text-eepy-amber" cap="[--cap:theme('colors.eepy.amber')]" />
            <StatBox label="First used" value={relAgo(detail.first_used)} tint="text-ink" cap="" />
            <StatBox label="Last used" value={relAgo(detail.last_used)} tint="text-ink" cap="" />
          </div>

          {/* Daily calls chart — the ADMIN window (90 days, zero-filled). */}
          <div className="well p-4">
            <div className="flex items-center justify-between gap-3 mb-2">
              <h4 className="font-pixel font-bold text-sm text-ink flex items-center gap-2">
                <BarChart3 size={15} className="text-eepy-blush" /> Daily calls
              </h4>
              <span className="chip chip-blush">last {detail.window_days} days</span>
            </div>
            {detail.calls === 0 ? (
              <p className="text-ink-dim font-body text-xs text-center py-5">
                no metered calls yet — the chart appears after the first tool call
              </p>
            ) : (
              <DailyUsageChart series={detail.series} />
            )}
            <p className="text-ink-faint font-body text-[11px] mt-2">
              Calls per day over the last {detail.window_days} days, zero-filled, oldest → newest.
              The 30-day stats block on My MCP Servers is a separate window.
            </p>
          </div>

          {/* Per-template + per-tool breakdowns. */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="card overflow-hidden">
              <div className="px-4 py-3 border-b-2 border-night-line bg-night-deep/40">
                <h4 className="font-pixel font-bold text-sm text-ink">By template</h4>
              </div>
              {detail.templates.length === 0 ? (
                <p className="text-ink-dim font-body text-xs p-4 italic">no usage yet</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left font-body text-sm">
                    <thead className="bg-night-deep/40 text-ink-dim uppercase text-[10px] font-pixel tracking-widest">
                      <tr>
                        <th className="px-4 py-2 font-bold">Template</th>
                        <th className="px-4 py-2 font-bold text-right">Calls</th>
                        <th className="px-4 py-2 font-bold text-right">Responses</th>
                        <th className="px-4 py-2 font-bold text-right">Errors</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-night-line">
                      {detail.templates.map((t) => (
                        <tr key={t.template_id}>
                          <td className="px-4 py-2 font-console text-[13px] text-ink break-all">{t.template_id}</td>
                          <td className="px-4 py-2 text-right font-console text-[14px] text-eepy-sage">{fmtNum(t.calls)}</td>
                          <td className="px-4 py-2 text-right font-console text-[14px] text-ink-faint">{fmtNum(t.responses)}</td>
                          <td className={`px-4 py-2 text-right font-console text-[14px] ${t.errors > 0 ? 'text-eepy-ember' : 'text-ink-dim'}`}>{fmtNum(t.errors)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="card overflow-hidden">
              <div className="px-4 py-3 border-b-2 border-night-line bg-night-deep/40">
                <h4 className="font-pixel font-bold text-sm text-ink">Top tools</h4>
              </div>
              {detail.tools.length === 0 ? (
                <p className="text-ink-dim font-body text-xs p-4 italic">no usage yet</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left font-body text-sm">
                    <thead className="bg-night-deep/40 text-ink-dim uppercase text-[10px] font-pixel tracking-widest">
                      <tr>
                        <th className="px-4 py-2 font-bold">Tool</th>
                        <th className="px-4 py-2 font-bold text-right">Calls</th>
                        <th className="px-4 py-2 font-bold text-right">Responses</th>
                        <th className="px-4 py-2 font-bold text-right">Errors</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-night-line">
                      {detail.tools.map((t) => (
                        <tr key={t.tool_name}>
                          <td className="px-4 py-2 font-console text-[13px] text-ink break-all">{t.tool_name}</td>
                          <td className="px-4 py-2 text-right font-console text-[14px] text-eepy-sage">{fmtNum(t.calls)}</td>
                          <td className="px-4 py-2 text-right font-console text-[14px] text-ink-faint">{fmtNum(t.responses)}</td>
                          <td className={`px-4 py-2 text-right font-console text-[14px] ${t.errors > 0 ? 'text-eepy-ember' : 'text-ink-dim'}`}>{fmtNum(t.errors)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}