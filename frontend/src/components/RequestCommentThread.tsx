"use client";

// The private comment thread of ONE platform request (GET/POST
// /api/requests/{id}/comments). The backend admits only the request's
// submitter and superusers, and the thread is deliberately NOT part of the
// shared feed - it renders on /dashboard/requests under the current user's
// own rows, and on every row of the Admin Panel's "Platform Requests"
// section (superuser posting).

import React, { useState, useEffect, useCallback } from 'react';
import { Loader2 } from 'lucide-react';
import { getApiUrl } from '@/lib/api';

// One comment row (GET /api/requests/{id}/comments, oldest first).
interface RequestComment {
  id: number;
  body: string;
  username: string;
  created_at: string;
}

interface RequestCommentThreadProps {
  requestId: number;
  // Whether the post input shows. The route re-checks server-side
  // (submitter or superuser), so this is a surface hint, not a gate:
  // /dashboard/requests passes it for the current user's own rows only, the
  // Admin Panel for every row.
  canPost: boolean;
}

export default function RequestCommentThread({ requestId, canPost }: RequestCommentThreadProps) {
  const [comments, setComments] = useState<RequestComment[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [isPosting, setIsPosting] = useState(false);
  const [postError, setPostError] = useState<string | null>(null);

  const fetchComments = useCallback(async () => {
    setIsLoading(true);
    setLoadError(null);
    try {
      const res = await fetch(`${getApiUrl()}/api/requests/${requestId}/comments`, {
        headers: { Authorization: `Bearer ${localStorage.getItem('eepy_token')}` },
        cache: 'no-store',
      });
      if (!res.ok) throw new Error(`Failed to load comments: ${res.statusText}`);
      setComments(await res.json());
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Failed to load comments');
    } finally {
      setIsLoading(false);
    }
  }, [requestId]);

  useEffect(() => {
    fetchComments();
  }, [fetchComments]);

  async function handlePost(e: React.FormEvent) {
    e.preventDefault();
    if (isPosting || !draft.trim()) return;
    setIsPosting(true);
    setPostError(null);
    try {
      const res = await fetch(`${getApiUrl()}/api/requests/${requestId}/comments`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${localStorage.getItem('eepy_token')}`,
        },
        body: JSON.stringify({ body: draft.trim() }),
      });
      if (!res.ok) {
        // The API answers errors as {"detail": ...} (a string, or the
        // Pydantic list for 422s): surface the first human line.
        let detail = `Failed to post comment: ${res.status}`;
        try {
          const data = await res.json();
          if (typeof data?.detail === 'string') detail = data.detail;
        } catch {
          // Non-JSON body: keep the generic message.
        }
        throw new Error(detail);
      }
      setDraft('');
      await fetchComments();
    } catch (err) {
      setPostError(err instanceof Error ? err.message : 'Failed to post comment');
    } finally {
      setIsPosting(false);
    }
  }

  return (
    <div className="mt-3 space-y-2">
      {loadError ? (
        <div className="well p-4 space-y-2">
          <p className="text-eepy-ember font-body text-sm">{loadError}</p>
          <button onClick={fetchComments} className="btn btn-ghost px-3 py-1.5 text-xs">
            Retry
          </button>
        </div>
      ) : isLoading ? (
        <div className="well p-4 flex items-center gap-2">
          <Loader2 size={14} className="text-eepy-amber animate-spin" />
          <p className="text-ink-faint font-body text-xs italic">Loading comments...</p>
        </div>
      ) : (
        <div className="well p-3">
          {comments.length === 0 ? (
            <p className="text-ink-faint font-body text-xs italic">No comments yet.</p>
          ) : (
            <div className="space-y-3">
              {comments.map((c) => (
                <div key={c.id} className="space-y-0.5">
                  <span className="text-[11px] text-ink-faint font-body whitespace-nowrap">
                    {c.username} &middot; {new Date(c.created_at).toLocaleDateString()}
                  </span>
                  <p className="text-sm text-ink-soft font-body whitespace-pre-line break-words">{c.body}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      {canPost && (
        <form onSubmit={handlePost} className="space-y-2">
          <textarea
            aria-label="Add a comment"
            className="input-pixel resize-y"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="Add a comment"
            rows={2}
            maxLength={2000}
            disabled={isPosting}
          />
          <div className="flex items-center gap-3 flex-wrap">
            <button
              type="submit"
              className="btn btn-ghost px-3 py-1.5 text-xs"
              disabled={isPosting || !draft.trim()}
            >
              {isPosting && <Loader2 size={14} className="animate-spin" />}
              Post comment
            </button>
            {postError && (
              <p className="text-eepy-ember font-body text-sm">{postError}</p>
            )}
          </div>
        </form>
      )}
    </div>
  );
}
