"use client";

import React, { useState, useEffect } from 'react';
import { Users, Activity, ShieldAlert, RefreshCw, Loader2, Search, ChevronDown, Trash2, Lightbulb } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import Reveal from '@/src/components/Reveal';
import UserUsageDrilldown, { PremiumChip, fmtNum, fmtRate, relAgo } from '@/src/components/UsageHistoryPanel';
import RequestCommentThread from '@/src/components/RequestCommentThread';

// Admin Panel (superuser). The 12-13 23:45 beat in the UI Update thread
// MERGED the two sections that used to live here — "User Directory" and the
// separate "Per-User Usage History" table — into ONE section, "User Directory
// and Usage History":
//   - the search bar sits to the RIGHT of the section title, on the same row
//     (it wraps under the title at narrow widths);
//   - every immediate usage stat (calls, responses, errors, error rate, last
//     used) rides the directory ROW, because the numbers are small — the
//     directory IS the usage list now;
//   - clicking a user's name opens the existing usage drill-down
//     (UserUsageDrilldown: lifetime totals, per-template breakdown, top tools,
//     the 90-day daily chart) — not a rebuild;
//   - the premium marker (users.is_premium, a label and never a gate) shows as
//     the gold PREMIUM chip beside the name, with the toggle inside the
//     drill-down.

interface PlatformUser {
  id: number;
  username: string;
  email: string;
  full_name: string | null;
  role: string;
  total_requests: number;
  created_at: string;
}

// The lifetime usage aggregate for one user (GET /superuser/usage/users — the
// backend aggregates the raw metering rows at read time; there is no counter
// column to drift). `is_premium` is the account's premium marker.
interface UsageRow {
  user_id: number;
  username: string;
  email: string;
  role: string;
  calls: number;
  responses: number;
  errors: number;
  error_rate: number | null;
  last_used: string | null;
  is_premium: boolean;
}

// One merged directory row: the account + its inline usage stats. `usage` is
// null only when the usage payload has no row for the account (every user is
// listed by that route, so this is a fail-soft guard, not an expected case).
interface DirectoryRow extends PlatformUser {
  usage: UsageRow | null;
}

// One row of the platform-request feed (GET /api/requests - every row,
// newest first, with the submitter's username from the backend's users join).
interface PlatformRequest {
  id: number;
  platform_name: string;
  description: string | null;
  created_at: string;
  username: string;
}

export default function AdminPanelPage() {
  const [users, setUsers] = useState<DirectoryRow[]>([]);
  const [filteredUsers, setFilteredUsers] = useState<DirectoryRow[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [updatingUserId, setUpdatingUserId] = useState<number | null>(null);
  const [deletingUserId, setDeletingUserId] = useState<number | null>(null);
  // The usage drill-down's open user (null = the directory list is showing).
  const [selectedUserId, setSelectedUserId] = useState<number | null>(null);
  // The platform-request feed (GET /api/requests, newest first) + the row its
  // delete action is working on (null = nothing in flight).
  const [platformRequests, setPlatformRequests] = useState<PlatformRequest[]>([]);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [deletingRequestId, setDeletingRequestId] = useState<number | null>(null);

  async function fetchUsers() {
    setIsLoading(true);
    setError(null);
    try {
      const apiUrl = getApiUrl();
      const headers = {
        'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
      };

      // ONE merged read for the section: the account rows (directory) plus the
      // lifetime usage aggregates the rows now render inline. Both routes are
      // superuser-gated server-side; a failure on either is a real failure, so
      // the section shows its error state rather than half a list.
      const [usersRes, usageRes] = await Promise.all([
        fetch(`${apiUrl}/superuser/users`, { headers }),
        fetch(`${apiUrl}/superuser/usage/users`, { headers, cache: 'no-store' }),
      ]);

      if (!usersRes.ok) {
        throw new Error(`Failed to fetch users: ${usersRes.statusText}`);
      }
      if (!usageRes.ok) {
        throw new Error(`Failed to fetch usage history: ${usageRes.statusText}`);
      }

      const [userData, usageData] = await Promise.all([usersRes.json(), usageRes.json()]);
      const usageById = new Map<number, UsageRow>(
        (Array.isArray(usageData) ? (usageData as UsageRow[]) : []).map((row) => [row.user_id, row])
      );
      const merged: DirectoryRow[] = (userData as PlatformUser[]).map((user) => ({
        ...user,
        usage: usageById.get(user.id) ?? null,
      }));
      setUsers(merged);
      setFilteredUsers(merged);
    } catch (err: any) {
      setError(err.message);
      console.error("Admin Panel Error:", err);
    } finally {
      setIsLoading(false);
    }
  }

  async function fetchPlatformRequests() {
    setRequestError(null);
    try {
      const apiUrl = getApiUrl();
      const res = await fetch(`${apiUrl}/api/requests`, {
        headers: {
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
        cache: 'no-store',
      });
      if (!res.ok) throw new Error(`Failed to load platform requests: ${res.statusText}`);
      setPlatformRequests((await res.json()) as PlatformRequest[]);
    } catch (err: any) {
      setRequestError(err.message);
    }
  }

  async function deletePlatformRequest(req: PlatformRequest) {
    if (!confirm(`Delete the request for ${req.platform_name}? This action cannot be undone.`)) return;

    setDeletingRequestId(req.id);
    try {
      const apiUrl = getApiUrl();
      const res = await fetch(`${apiUrl}/api/requests/${req.id}`, {
        method: 'DELETE',
        headers: {
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
      });
      if (!res.ok) throw new Error(`Failed to delete request: ${res.statusText}`);
      setPlatformRequests(prev => prev.filter(r => r.id !== req.id));
    } catch (err: any) {
      alert(`Error deleting request: ${err.message}`);
    } finally {
      setDeletingRequestId(null);
    }
  }

  useEffect(() => {
    fetchUsers();
    fetchPlatformRequests();
  }, []);

  useEffect(() => {
    const filtered = users.filter(u =>
      u.username.toLowerCase().includes(searchQuery.toLowerCase()) ||
      u.email.toLowerCase().includes(searchQuery.toLowerCase()) ||
      (u.full_name && u.full_name.toLowerCase().includes(searchQuery.toLowerCase()))
    );
    setFilteredUsers(filtered);
  }, [searchQuery, users]);

  // Keep both lists in step after a mutation (the directory and the filtered
  // view are separate state, as they have always been here).
  function patchUser(userId: number, patch: (user: DirectoryRow) => DirectoryRow) {
    setUsers(prev => prev.map(u => u.id === userId ? patch(u) : u));
    setFilteredUsers(prev => prev.map(u => u.id === userId ? patch(u) : u));
  }

  // The drill-down's premium toggle reports back so the row's chip stays in
  // step with the flag the superuser just set.
  function applyPremium(userId: number, isPremium: boolean) {
    patchUser(userId, (user) => user.usage
      ? { ...user, usage: { ...user.usage, is_premium: isPremium } }
      : user);
  }

  async function updateRole(userId: number, newRole: string) {
    setUpdatingUserId(userId);
    try {
      const apiUrl = getApiUrl();
      const response = await fetch(`${apiUrl}/superuser/users/${userId}/role?role=${newRole}`, {
        method: 'PATCH',
        headers: {
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
      });

      if (!response.ok) throw new Error("Failed to update role");

      patchUser(userId, (user) => ({ ...user, role: newRole }));
    } catch (err: any) {
      alert(`Error updating role: ${err.message}`);
    } finally {
      setUpdatingUserId(null);
    }
  }

  async function deleteUser(userId: number, username: string) {
    if (!confirm(`Are you absolutely sure you want to purge user ${username} from the void? This action cannot be undone.`)) return;

    setDeletingUserId(userId);
    try {
      const apiUrl = getApiUrl();
      const response = await fetch(`${apiUrl}/superuser/users/${userId}`, {
        method: 'DELETE',
        headers: {
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
      });

      if (!response.ok) throw new Error("Failed to delete user");

      setUsers(prev => prev.filter(u => u.id !== userId));
      setFilteredUsers(prev => prev.filter(u => u.id !== userId));
      if (selectedUserId === userId) setSelectedUserId(null);
    } catch (err: any) {
      alert(`Error deleting user: ${err.message}`);
    } finally {
      setDeletingUserId(null);
    }
  }

  const totalPlatformRequests = users.reduce((acc, user) => acc + user.total_requests, 0);

  const roleSelect = (user: DirectoryRow) => (
    <div className="relative group/select">
      <select
        value={user.role}
        onChange={(e) => updateRole(user.id, e.target.value)}
        disabled={updatingUserId === user.id}
        className={`appearance-none pl-3 pr-7 py-1.5 text-[11px] uppercase font-pixel font-bold cursor-pointer outline-none border-2 bg-night-deep ${
          user.role === 'superuser'
            ? 'text-eepy-lilac border-eepy-lilac/60 bg-eepy-lilac/10'
            : 'text-ink-faint border-night-border'
        } hover:border-eepy-blush disabled:opacity-50 [&>option]:bg-night-deep [&>option]:text-ink`}
      >
        <option value="user">USER</option>
        <option value="superuser">SUPERUSER</option>
      </select>
      <ChevronDown size={12} className="absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none opacity-60" />
    </div>
  );

  const deleteButton = (user: DirectoryRow, className: string) => (
    <button
      onClick={() => deleteUser(user.id, user.username)}
      disabled={deletingUserId === user.id}
      className={`p-2 text-ink-dim hover:text-eepy-ember disabled:opacity-50 ${className}`}
      title="Delete User"
    >
      {deletingUserId === user.id ? <Loader2 size={16} className="animate-spin" /> : <Trash2 size={16} />}
    </button>
  );

  // The username cell: the click target that opens the usage drill-down, with
  // the premium chip beside the name when the account is flagged.
  const nameCell = (user: DirectoryRow) => (
    <div className="flex flex-col gap-1 min-w-0">
      <div className="flex items-center gap-2 min-w-0">
        <button
          onClick={() => setSelectedUserId(user.id)}
          className="font-bold text-ink font-pixel text-[13px] tracking-wide truncate hover:text-eepy-pink underline decoration-dotted underline-offset-4 cursor-pointer text-left"
          title={`View ${user.username}'s full usage history`}
        >
          {user.username}
        </button>
        {user.usage?.is_premium && <PremiumChip className="shrink-0" />}
      </div>
      {user.full_name && (
        <span className="text-xs text-ink-dim italic truncate max-w-xs">{user.full_name}</span>
      )}
      <span className="text-[11px] text-ink-faint font-body truncate max-w-xs">{user.email}</span>
    </div>
  );

  // The inline stats: the same numbers the (now removed) usage table showed.
  const statCell = (value: string, tint: string) => (
    <td className="px-4 py-4 text-right">
      <span className={`font-body text-[15px] ${tint}`}>{value}</span>
    </td>
  );

  return (
    <div className="vt-main space-y-8 max-w-6xl mx-auto">
      <header className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4 mb-8">
        <div>
          <h2 className="font-pixel font-bold text-2xl sm:text-3xl text-ink text-px-sm">Admin Panel</h2>
          <p className="text-ink-dim font-body text-sm mt-1">Superuser command center & per-user usage history.</p>
        </div>
        <div className="flex items-center gap-3 shrink-0 self-start sm:self-auto">
          <button
            onClick={() => { fetchUsers(); fetchPlatformRequests(); }}
            disabled={isLoading}
            className="btn-icon"
            title="Refresh User List"
          >
            {isLoading ? <Loader2 size={18} className="animate-spin" /> : <RefreshCw size={18} />}
          </button>
          <span className="chip chip-lilac">
            <Activity size={14} className="animate-led shrink-0" />
            Live System Pulse
          </span>
        </div>
      </header>

      {/* Global Stats Grid */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 sm:gap-6 mb-12">
        {[
          { label: 'Total Active Users', value: users.length, icon: <Users size={22} />, tint: 'text-eepy-lilac', cap: "[--cap:theme('colors.eepy.lilac')]" },
          { label: 'Global Request Volume', value: totalPlatformRequests.toLocaleString(), icon: <Activity size={22} />, tint: 'text-eepy-sage', cap: "[--cap:theme('colors.eepy.sage')]" },
          { label: 'System Health', value: 'Optimal', icon: <ShieldAlert size={22} />, tint: 'text-eepy-amber', cap: "[--cap:theme('colors.eepy.amber')]" },
        ].map((stat, i) => (
          <div key={i} className={`panel pixel-caps p-4 sm:p-6 ${stat.cap} hover:border-eepy-blush/50 min-w-0`}>
            <div className={`${stat.tint} mb-3`}>{stat.icon}</div>
            <p className="font-pixel text-[11px] uppercase tracking-widest text-ink-dim mb-1">{stat.label}</p>
            <h3 className="font-pixel font-bold text-xl sm:text-2xl text-ink break-all">{stat.value}</h3>
          </div>
        ))}
      </div>

      {/* ONE merged section: the user directory, with the per-user usage stats
          inline on every row, and the usage drill-down beneath it. */}
      <section aria-label="User Directory and Usage History" className="space-y-4">
        <div className="panel overflow-hidden">
          {/* Title left, search RIGHT of it on the same row (wraps under the
              title at narrow widths). */}
          <div className="p-4 sm:p-6 border-b-2 border-night-line flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 bg-night-deep/40">
            <h3 className="font-pixel font-bold text-lg flex items-center gap-2 text-ink shrink-0">
              <Users size={20} className="text-eepy-lilac" /> User Directory and Usage History
            </h3>
            <div className="relative w-full sm:max-w-xs min-w-0">
              <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
              <input
                type="text"
                placeholder="Search usernames, emails..."
                className="input-pixel pl-9 py-2.5 text-sm w-full"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </div>
          </div>
          {error ? (
            <div className="p-12 text-center space-y-4">
              <p className="text-eepy-ember font-body text-sm">{error}</p>
              <button onClick={fetchUsers} className="btn btn-ghost px-4 py-2 text-xs">Try Again</button>
            </div>
          ) : isLoading && users.length === 0 ? (
            <div className="p-12 text-center flex flex-col items-center gap-4">
              <Loader2 size={32} className="text-eepy-lilac animate-spin" />
              <p className="text-ink-faint font-body text-sm italic">Scanning the night for users...</p>
            </div>
          ) : (
            <>
              {/* Desktop table — the directory IS the usage list. */}
              <div className="hidden md:block overflow-x-auto">
                <table className="w-full text-left font-body text-sm">
                  <thead className="bg-night-deep/40 text-ink-dim uppercase text-[11px] font-pixel tracking-widest">
                    <tr>
                      <th className="px-6 py-4 font-bold">User</th>
                      <th className="px-4 py-4 font-bold">Role</th>
                      <th className="px-4 py-4 font-bold text-right">Calls</th>
                      <th className="px-4 py-4 font-bold text-right">Responses</th>
                      <th className="px-4 py-4 font-bold text-right">Errors</th>
                      <th className="px-4 py-4 font-bold text-right">Error Rate</th>
                      <th className="px-4 py-4 font-bold text-right">Last Used</th>
                      <th className="px-4 py-4 font-bold text-center w-20">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-night-line">
                    {filteredUsers.length === 0 ? (
                      <tr>
                        <td colSpan={8} className="px-6 py-10 text-center text-ink-dim font-body text-sm italic">
                          No users match &ldquo;{searchQuery}&rdquo;.
                        </td>
                      </tr>
                    ) : filteredUsers.map((user) => (
                      <tr
                        key={user.id}
                        className={`hover:bg-eepy-blush/5 group ${
                          selectedUserId === user.id ? 'bg-eepy-blush/5' : ''
                        }`}
                      >
                        <td className="px-6 py-4">{nameCell(user)}</td>
                        <td className="px-4 py-4">{roleSelect(user)}</td>
                        {statCell(fmtNum(user.usage?.calls ?? 0), 'text-eepy-sage')}
                        {statCell(fmtNum(user.usage?.responses ?? 0), 'text-ink-faint')}
                        {statCell(fmtNum(user.usage?.errors ?? 0), (user.usage?.errors ?? 0) > 0 ? 'text-eepy-ember' : 'text-ink-dim')}
                        {statCell(fmtRate(user.usage?.error_rate ?? null), 'text-eepy-amber')}
                        <td className="px-4 py-4 text-right whitespace-nowrap">
                          <span className="font-body text-[13px] text-ink-dim">{relAgo(user.usage?.last_used ?? null)}</span>
                        </td>
                        <td className="px-4 py-4 text-center">{deleteButton(user, 'inline-block')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Mobile card list */}
              <div className="md:hidden divide-y divide-night-line">
                {filteredUsers.length === 0 ? (
                  <div className="p-8 text-center text-ink-dim font-body text-sm italic">No users match &ldquo;{searchQuery}&rdquo;.</div>
                ) : (
                  filteredUsers.map((user) => (
                    <div key={user.id} className="p-4 space-y-3">
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 min-w-0">
                            <button
                              onClick={() => setSelectedUserId(user.id)}
                              className="font-bold text-ink font-pixel text-[13px] tracking-wide truncate hover:text-eepy-pink underline decoration-dotted underline-offset-4 cursor-pointer"
                              title={`View ${user.username}'s full usage history`}
                            >
                              {user.username}
                            </button>
                            {user.usage?.is_premium && <PremiumChip className="shrink-0" />}
                          </div>
                          <span className="text-xs text-ink-dim italic block truncate">{user.full_name || 'No full name set'}</span>
                        </div>
                        {deleteButton(user, 'shrink-0')}
                      </div>
                      <div className="text-xs text-ink-faint break-all min-w-0">{user.email}</div>
                      <div className="grid grid-cols-2 gap-x-3 gap-y-1 font-body text-[13px]">
                        <span className="text-eepy-sage">{fmtNum(user.usage?.calls ?? 0)} calls</span>
                        <span className="text-ink-faint">{fmtNum(user.usage?.responses ?? 0)} resp</span>
                        <span className={(user.usage?.errors ?? 0) > 0 ? 'text-eepy-ember' : 'text-ink-dim'}>
                          {fmtNum(user.usage?.errors ?? 0)} err
                        </span>
                        <span className="text-eepy-amber">{fmtRate(user.usage?.error_rate ?? null)}</span>
                        <span className="text-ink-dim col-span-2 whitespace-nowrap">
                          last used {relAgo(user.usage?.last_used ?? null)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-3">
                        {roleSelect(user)}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </>
          )}
        </div>

        {/* The usage drill-down (existing component, unchanged in substance):
            lifetime totals + per-template/per-tool breakdowns + the 90-day
            daily chart, with the premium toggle. Sits under the directory so
            the list stays in context. */}
        {/* In-page reveal (not a route swap): the drill-down swaps in over
            the directory at 200ms; closing it unmounts instantly. */}
        {selectedUserId !== null && (
          <Reveal>
            <UserUsageDrilldown
              key={selectedUserId}
              userId={selectedUserId}
              onClose={() => setSelectedUserId(null)}
              onPremiumChange={applyPremium}
            />
          </Reveal>
        )}
      </section>

      {/* Platform Requests: the same feed every user sees at /dashboard/requests,
          with the per-row delete (the superuser-only route) for cleanup. */}
      <section aria-label="Platform Requests" className="space-y-4">
        <div className="panel overflow-hidden">
          <div className="p-4 sm:p-6 border-b-2 border-night-line bg-night-deep/40">
            <h3 className="font-pixel font-bold text-lg flex items-center gap-2 text-ink">
              <Lightbulb size={20} className="text-eepy-amber" /> Platform Requests
            </h3>
            <p className="text-ink-dim font-body text-xs mt-1">
              Platforms users have asked for, newest first.
            </p>
          </div>
          {requestError ? (
            <div className="p-12 text-center space-y-4">
              <p className="text-eepy-ember font-body text-sm">{requestError}</p>
              <button onClick={fetchPlatformRequests} className="btn btn-ghost px-4 py-2 text-xs">Try Again</button>
            </div>
          ) : platformRequests.length === 0 ? (
            <div className="p-8 text-center text-ink-dim font-body text-sm italic">No platform requests yet.</div>
          ) : (
            <div className="divide-y divide-night-line">
              {platformRequests.map((req) => (
                <div
                  key={req.id}
                  className="p-4 sm:px-6 group hover:bg-eepy-blush/5"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-baseline gap-2 flex-wrap">
                        <span className="font-pixel font-bold text-[13px] tracking-wide text-ink break-words">{req.platform_name}</span>
                        <span className="text-[11px] text-ink-faint font-body whitespace-nowrap">
                          {req.username} &middot; {new Date(req.created_at).toLocaleDateString()}
                        </span>
                      </div>
                      {req.description && (
                        <p className="text-xs text-ink-soft font-body mt-1 line-clamp-2">{req.description}</p>
                      )}
                    </div>
                    <button
                      onClick={() => deletePlatformRequest(req)}
                      disabled={deletingRequestId === req.id}
                      className="btn-icon shrink-0 text-ink-dim hover:text-eepy-ember disabled:opacity-50"
                      title="Delete Request"
                    >
                      {deletingRequestId === req.id ? <Loader2 size={16} className="animate-spin" /> : <Trash2 size={16} />}
                    </button>
                  </div>
                  <RequestCommentThread requestId={req.id} canPost />
                </div>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}