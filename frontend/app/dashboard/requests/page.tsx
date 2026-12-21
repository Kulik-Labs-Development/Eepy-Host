"use client";

import React, { useState, useEffect } from 'react';
import { Lightbulb, Loader2, Trash2 } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { useAuth } from '@/context/AuthContext';
import RequestCommentThread from '@/src/components/RequestCommentThread';

// One row of the request feed (GET /api/requests - every row, newest first,
// with the submitter's username from the backend's users join).
interface PlatformRequest {
  id: number;
  platform_name: string;
  description: string | null;
  created_at: string;
  username: string;
}

// The API answers errors as {"detail": ...} (a string, or the Pydantic list
// for 422s): surface the first human line, fall back to the status text.
async function apiError(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string') return body.detail;
    if (Array.isArray(body?.detail) && typeof body.detail[0]?.msg === 'string') {
      return body.detail[0].msg;
    }
  } catch {
    // Non-JSON body: fall through to the generic message.
  }
  return `Request failed (${res.status})`;
}

export default function RequestsPage() {
  const { user } = useAuth();
  const [requests, setRequests] = useState<PlatformRequest[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  // The row the current user's delete action is working on (null = nothing in
  // flight) - the same in-flight state the Admin Panel's per-row delete uses.
  const [deletingRequestId, setDeletingRequestId] = useState<number | null>(null);

  const [platformName, setPlatformName] = useState('');
  const [description, setDescription] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  async function fetchRequests() {
    setIsLoading(true);
    setLoadError(null);
    try {
      const res = await fetch(`${getApiUrl()}/api/requests`, {
        headers: { Authorization: `Bearer ${localStorage.getItem('eepy_token')}` },
        cache: 'no-store',
      });
      if (!res.ok) throw new Error(`Failed to load requests: ${res.statusText}`);
      setRequests(await res.json());
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Failed to load requests');
    } finally {
      setIsLoading(false);
    }
  }

  useEffect(() => {
    fetchRequests();
  }, []);

  // The per-row delete on the submitter's OWN rows (DELETE
  // /api/requests/{id} - owner or superuser): confirm first, the same
  // destructive-action style as the Admin Panel's per-row request delete.
  async function deleteRequest(req: PlatformRequest) {
    if (!confirm(`Delete your request for ${req.platform_name}? This action cannot be undone.`)) return;

    setDeletingRequestId(req.id);
    try {
      const res = await fetch(`${getApiUrl()}/api/requests/${req.id}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${localStorage.getItem('eepy_token')}` },
      });
      if (!res.ok) throw new Error(await apiError(res));
      setRequests(prev => prev.filter(r => r.id !== req.id));
    } catch (err) {
      alert(`Error deleting request: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setDeletingRequestId(null);
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (isSubmitting || !platformName.trim()) return;
    setIsSubmitting(true);
    setSubmitError(null);
    try {
      const res = await fetch(`${getApiUrl()}/api/requests`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${localStorage.getItem('eepy_token')}`,
        },
        body: JSON.stringify({
          platform_name: platformName,
          description: description.trim() ? description : null,
        }),
      });
      if (!res.ok) throw new Error(await apiError(res));
      // The feed refetch is the success state: the new row lands at the top
      // (with its submitter name) and the form resets below it.
      setPlatformName('');
      setDescription('');
      await fetchRequests();
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : 'Failed to submit request');
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div className="vt-main space-y-8 max-w-3xl mx-auto">
      <header>
        <h2 className="font-pixel font-bold text-2xl sm:text-3xl text-ink text-px-sm flex items-center gap-3">
          <Lightbulb size={28} className="text-eepy-amber" /> Requests
        </h2>
        <p className="text-ink-dim font-body text-sm mt-2">
          Want a platform supported natively? Submit a request - everyone on
          Eepy Host can see what has been asked for.
        </p>
      </header>

      {/* Submit form */}
      <section aria-label="Request a platform" className="panel pixel-caps [--cap:theme('colors.eepy.amber')] p-4 sm:p-6">
        <h3 className="font-pixel font-bold text-lg text-ink mb-4">Request a platform</h3>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="request-platform" className="label-pixel">Platform name</label>
            <input
              id="request-platform"
              type="text"
              className="input-pixel"
              value={platformName}
              onChange={(e) => setPlatformName(e.target.value)}
              placeholder="e.g. Nextcloud, Proxmox VE"
              maxLength={80}
              required
              disabled={isSubmitting}
            />
          </div>
          <div>
            <label htmlFor="request-description" className="label-pixel">What it is for (optional)</label>
            <textarea
              id="request-description"
              className="input-pixel resize-y"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="A sentence or two about what you would use it for."
              rows={3}
              maxLength={2000}
              disabled={isSubmitting}
            />
          </div>
          <div className="flex items-center gap-3 flex-wrap">
            <button
              type="submit"
              className="btn btn-blush"
              disabled={isSubmitting || !platformName.trim()}
            >
              {isSubmitting && <Loader2 size={16} className="animate-spin" />}
              Submit request
            </button>
            {submitError && (
              <p className="text-eepy-ember font-body text-sm">{submitError}</p>
            )}
          </div>
        </form>
      </section>

      {/* The full read-only feed, newest first */}
      <section aria-label="All requests" className="space-y-4">
        <div className="flex items-center gap-3">
          <h3 className="font-pixel font-bold text-lg text-ink">All requests</h3>
          {requests.length > 0 && <span className="chip chip-amber">{requests.length}</span>}
        </div>
        {loadError ? (
          <div className="well p-12 text-center space-y-4">
            <p className="text-eepy-ember font-body text-sm">{loadError}</p>
            <button onClick={fetchRequests} className="btn btn-ghost px-4 py-2 text-xs">Try Again</button>
          </div>
        ) : isLoading ? (
          <div className="well p-12 text-center flex flex-col items-center gap-4">
            <Loader2 size={32} className="text-eepy-amber animate-spin" />
            <p className="text-ink-faint font-body text-sm italic">Loading requests...</p>
          </div>
        ) : requests.length === 0 ? (
          <div className="well p-8 text-center text-ink-dim font-body text-sm italic">
            No platform requests yet. If there is a platform you want supported,
            ask for it above.
          </div>
        ) : (
          <div className="space-y-4">
            {requests.map((req) => (
              <div key={req.id} className="card p-4 sm:px-5">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex items-baseline justify-between gap-3 flex-wrap">
                      <span className="font-pixel font-bold text-sm text-ink break-words">{req.platform_name}</span>
                      <span className="text-[11px] text-ink-faint font-body whitespace-nowrap">
                        {req.username} &middot; {new Date(req.created_at).toLocaleDateString()}
                      </span>
                    </div>
                    {req.description && (
                      <p className="text-sm text-ink-soft font-body mt-2 whitespace-pre-line line-clamp-3">
                        {req.description}
                      </p>
                    )}
                  </div>
                  {req.username === user?.username && (
                    <button
                      onClick={() => deleteRequest(req)}
                      disabled={deletingRequestId === req.id}
                      className="btn-icon shrink-0 text-ink-dim hover:text-eepy-ember disabled:opacity-50"
                      title="Delete Request"
                    >
                      {deletingRequestId === req.id ? <Loader2 size={16} className="animate-spin" /> : <Trash2 size={16} />}
                    </button>
                  )}
                </div>
                {req.username === user?.username && (
                  <RequestCommentThread requestId={req.id} canPost />
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
