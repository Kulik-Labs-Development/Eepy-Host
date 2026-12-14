'use client';

// Admin Panel — per-user historical usage view (superuser drill-down).
//
// TWO views in one panel:
// 1. The table: one row per user with LIFETIME aggregates (calls, responses,
//    errors, error rate, last used), fed by GET /superuser/usage/users — the
//    backend aggregates the raw mcp_usage_events rows at read time (there is
//    no counter column to drift). Users without rows report zeros.
// 2. The drill-down (a user row clicked): GET /superuser/usage/users/{id} —
//    lifetime totals, the per-template breakdown (calls/responses/errors),
//    the per-tool top list, and a daily calls chart for the last 90 days
//    (zero-filled, oldest → newest). The 90-day window is the ADMIN window;
//    the end-user My MCP Servers stats block stays at its fixed 30 days and
//    is NOT touched here.
//
// Role enforcement is server-side (every /superuser/* route validates the
// role via a dependency); the superuser-only visibility of the Admin Panel
// tab is cosmetic.

import { useCallback, useEffect, useState } from 'react';
import { ArrowLeft, BarChart3, ChevronRight, History, Loader2, RefreshCw, Users } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { authHeaders } from '@/lib/mcp';

interface UsageUserRow {
  user_id: number;
  username: string;
  email: string;
  role: string;
  calls: number;
  responses: number;
  errors: number;
  error_rate: number | null;
  last_used: string | null;
}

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
  first_used: string | null;
  last_used: string | null;
  templates: UsageTemplateRow[];
  tools: UsageToolRow[];
  window_days: number;
  series: number[];
}

function fmtNum(value: number): string {
  return value.toLocaleString('en-US');
}

function fmtRate(rate: number | null): string {
  return rate === null ? '\u2014' : `${(rate * 100).toFixed(1)}%`;
}

// Relative-time helper (same pattern as the per-connection stat boxes).
function relAgo(iso?: string | null): string {
  if (!iso) return 'never';
  const d = Date.now() - new Date(iso).getTime();
  if (d < 60000) return 'just now';
  const m = Math.floor(d / 60000);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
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

export default function UsageHistoryPanel() {
  const [rows, setRows] = useState<UsageUserRow[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  // Drill-down state: the selected user's full history.
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<UsageDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setIsLoading(true);
    setListError(null);
    try {
      const res = await fetch(`${getApiUrl()}/superuser/usage/users`, {
        headers: authHeaders(),
        cache: 'no-store',
      });
      if (!res.ok) throw new Error(`Failed to load usage history: ${res.status}`);
      const data = await res.json();
      setRows(Array.isArray(data) ? data : []);
    } catch (err: any) {
      setListError(err?.message ?? 'Failed to load usage history');
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList]);

  const openUser = useCallback(async (userId: number) => {
    setSelectedId(userId);
    setDetail(null);
    setDetailError(null);
    setDetailLoading(true);
    try {
      const res = await fetch(`${getApiUrl()}/superuser/usage/users/${userId}`, {
        headers: authHeaders(),
        cache: 'no-store',
      });
      if (!res.ok) throw new Error(`Failed to load user history: ${res.status}`);
      setDetail(await res.json());
    } catch (err: any) {
      setDetailError(err?.message ?? 'Failed to load user history');
    } finally {
      setDetailLoading(false);
    }
  }, []);

  const closeUser = useCallback(() => {
    setSelectedId(null);
    setDetail(null);
    setDetailError(null);
  }, []);

  // ---------------------------------------------------------------------
  // Drill-down view: ONE user's full history.
  // ---------------------------------------------------------------------
  if (selectedId !== null) {
    return (
      <div className="panel p-4 sm:p-6 space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <button onClick={closeUser} className="btn btn-ghost px-3 py-1.5 text-xs shrink-0" title="Back to the user list">
              <ArrowLeft size={14} /> Back
            </button>
            <div className="min-w-0">
              <h3 className="font-pixel font-bold text-lg text-ink truncate">
                {detail?.username ?? 'User history'}
              </h3>
              <p className="text-ink-dim font-body text-xs truncate">
                {detail ? detail.email : ''}
              </p>
            </div>
          </div>
          {detail && (
            <span className={`chip shrink-0 ${detail.role === 'superuser' ? 'chip-lilac' : 'chip-sage'}`}>
              {detail.role}
            </span>
          )}
        </div>

        {detailError ? (
          <div className="well p-6 text-center space-y-3">
            <p className="text-eepy-ember font-body text-sm">{detailError}</p>
            <button onClick={() => openUser(selectedId)} className="btn btn-ghost px-4 py-2 text-xs">Try Again</button>
          </div>
        ) : detailLoading && !detail ? (
          <div className="p-10 text-center flex flex-col items-center gap-4">
            <Loader2 size={28} className="text-eepy-blush animate-spin" />
            <p className="text-ink-faint font-body text-sm italic">Pulling the user&apos;s history from the metering rows...</p>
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

  // ---------------------------------------------------------------------
  // Table view: one row per user, LIFETIME aggregates. Click = drill down.
  // ---------------------------------------------------------------------
  return (
    <div className="panel overflow-hidden">
      <div className="p-4 sm:p-6 border-b-2 border-night-line flex flex-col sm:flex-row sm:justify-between sm:items-center gap-3 bg-night-deep/40">
        <h3 className="font-pixel font-bold text-lg flex items-center gap-2 text-ink shrink-0">
          <History size={20} className="text-eepy-blush" /> Per-User Usage History
        </h3>
        <div className="flex items-center gap-3">
          <span className="chip chip-sage">
            <Users size={13} className="shrink-0" />
            Lifetime totals
          </span>
          <button onClick={loadList} disabled={isLoading} className="btn-icon" title="Refresh usage history">
            {isLoading ? <Loader2 size={18} className="animate-spin" /> : <RefreshCw size={18} />}
          </button>
        </div>
      </div>

      {listError ? (
        <div className="p-12 text-center space-y-4">
          <p className="text-eepy-ember font-body text-sm">{listError}</p>
          <button onClick={loadList} className="btn btn-ghost px-4 py-2 text-xs">Try Again</button>
        </div>
      ) : isLoading && rows === null ? (
        <div className="p-12 text-center flex flex-col items-center gap-4">
          <Loader2 size={32} className="text-eepy-blush animate-spin" />
          <p className="text-ink-faint font-body text-sm italic">Aggregating the metering rows...</p>
        </div>
      ) : (
        <>
          {/* Desktop table */}
          <div className="hidden md:block overflow-x-auto">
            <table className="w-full text-left font-body text-sm">
              <thead className="bg-night-deep/40 text-ink-dim uppercase text-[11px] font-pixel tracking-widest">
                <tr>
                  <th className="px-6 py-4 font-bold">User</th>
                  <th className="px-6 py-4 font-bold text-right">Calls</th>
                  <th className="px-6 py-4 font-bold text-right">Responses</th>
                  <th className="px-6 py-4 font-bold text-right">Errors</th>
                  <th className="px-6 py-4 font-bold text-right">Error Rate</th>
                  <th className="px-6 py-4 font-bold text-right">Last Used</th>
                  <th className="px-2 py-4 w-8"></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-night-line">
                {(rows ?? []).map((row) => (
                  <tr
                    key={row.user_id}
                    onClick={() => openUser(row.user_id)}
                    className="hover:bg-eepy-blush/5 transition-colors cursor-pointer"
                    title={`View ${row.username}'s full usage history`}
                  >
                    <td className="px-6 py-4">
                      <div className="flex flex-col">
                        <span className="font-bold text-ink font-pixel text-[13px] tracking-wide">{row.username}</span>
                        <span className="text-xs text-ink-dim italic truncate max-w-xs">{row.email}</span>
                      </div>
                    </td>
                    <td className="px-6 py-4 text-right font-console text-[16px] text-eepy-sage">{fmtNum(row.calls)}</td>
                    <td className="px-6 py-4 text-right font-console text-[15px] text-ink-faint">{fmtNum(row.responses)}</td>
                    <td className={`px-6 py-4 text-right font-console text-[15px] ${row.errors > 0 ? 'text-eepy-ember' : 'text-ink-dim'}`}>{fmtNum(row.errors)}</td>
                    <td className="px-6 py-4 text-right font-console text-[15px] text-eepy-amber">{fmtRate(row.error_rate)}</td>
                    <td className="px-6 py-4 text-right font-console text-[13px] text-ink-dim whitespace-nowrap">{relAgo(row.last_used)}</td>
                    <td className="px-2 py-4 text-ink-dim"><ChevronRight size={16} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Mobile card list */}
          <div className="md:hidden divide-y divide-night-line">
            {(rows ?? []).length === 0 ? (
              <div className="p-8 text-center text-ink-dim font-body text-sm italic">No users found.</div>
            ) : (
              (rows ?? []).map((row) => (
                <button
                  key={row.user_id}
                  onClick={() => openUser(row.user_id)}
                  className="w-full text-left p-4 space-y-2 hover:bg-eepy-blush/5 transition-colors cursor-pointer"
                >
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <span className="font-bold text-ink block truncate font-pixel text-[13px] tracking-wide">{row.username}</span>
                      <span className="text-xs text-ink-dim italic block truncate">{row.email}</span>
                    </div>
                    <ChevronRight size={16} className="text-ink-dim shrink-0" />
                  </div>
                  <div className="flex items-center justify-between gap-3 font-console text-[13px]">
                    <span className="text-eepy-sage">{fmtNum(row.calls)} calls</span>
                    <span className="text-eepy-ember">{fmtNum(row.errors)} err</span>
                    <span className="text-eepy-amber">{fmtRate(row.error_rate)}</span>
                    <span className="text-ink-dim whitespace-nowrap">{relAgo(row.last_used)}</span>
                  </div>
                </button>
              ))
            )}
          </div>
        </>
      )}
    </div>
  );
}