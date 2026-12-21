'use client';

// Gemini / OAuth-client on-ramp (12-20): the OAuth-capable MCP clients
// (Gemini first) need no Eepy-side setup - the client walks the RFC 9728 /
// 8414 / 7591 discovery chain from the bare URL, the user signs in at the
// Eepy sign-in page and approves. This panel only carries the URL and the
// two-sentence explanation (the login page itself repeats it mid-flow).

import { useState } from 'react';
import { X, Copy, Check, Plug, Loader2 } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { useModalPhase } from '@/src/components/Reveal';

interface Props {
  onClose: () => void;
  onSaved?: () => void; // set when opened from the setup wizard: the save-as-platform step renders
}

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const token = localStorage.getItem('eepy_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export default function GeminiOAuthPanel({ onClose, onSaved }: Props) {
  const [copied, setCopied] = useState(false);
  const [savingPlatform, setSavingPlatform] = useState(false);
  const [platformSaved, setPlatformSaved] = useState(false);
  const [saveError, setSaveError] = useState('');

  // Modal view enter/exit (300ms in / 240ms out, ANIMATION standard).
  const { phase, handleClose } = useModalPhase();

  const mcpUrl = `${getApiUrl()}/api/mcp/mcp`;

  const copy = () => {
    navigator.clipboard
      .writeText(mcpUrl)
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => {});
  };

  // The wizard's terminal: record the platform in the user's connected
  // platforms (the Overview's active connections). No credentials - a record.
  const savePlatform = async () => {
    setSavingPlatform(true);
    setSaveError('');
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ platform: 'gemini' }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Backend returned ${res.status}`);
      }
      setPlatformSaved(true);
      onSaved?.();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPlatform(false);
    }
  };

  return (
    <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
      <div className={`panel pixel-caps border-eepy-blush/60 p-4 sm:p-6 max-w-lg w-full relative shadow-pixel-lg [--cap:theme('colors.eepy.blush')] vt-modal-${phase}`}>
        <header className="flex items-center justify-between mb-5 pb-4 border-b-2 border-night-line gap-3">
          <div>
            <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
              <Plug className="text-eepy-blush" size={18} /> Connect an OAuth-capable MCP client
            </h2>
            <p className="text-xs text-ink-dim mt-1.5 font-body">
              Gemini, Claude Desktop, Cursor and other OAuth-capable clients - no Eepy-side setup.
            </p>
          </div>
          <button onClick={() => handleClose(onClose)} className="btn-icon shrink-0" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        <ol className="text-[13px] text-ink-soft space-y-2 list-decimal list-inside leading-relaxed font-body mb-4">
          <li>
            In the client, open its <span className="text-ink font-bold">MCP server connection</span> dialog and
            choose to add a server by URL.
          </li>
          <li>
            Paste the Eepy URL below into the <span className="text-ink font-bold">MCP Server URL</span> field.
          </li>
          <li>
            The client runs the OAuth handshake - you <span className="text-ink font-bold">sign in to this Eepy
            account</span> and approve the connection. Every Eepy tool you have connected shows up in the
            client.
          </li>
        </ol>

        <div className="flex items-center gap-2 min-w-0">
          <code className="well flex-1 min-w-0 text-[15px] px-3 py-2 text-eepy-sage break-all font-console leading-snug">
            {mcpUrl}
          </code>
          <button onClick={copy} className="btn-icon shrink-0" title="Copy MCP URL">
            {copied ? <Check size={15} className="text-eepy-sage" /> : <Copy size={15} />}
          </button>
        </div>

        <p className="text-[11px] text-ink-dim mt-3 leading-relaxed font-body">
          No API key here - the client negotiates the token with Eepy itself (the Eepy sign-in page
          is the only step that needs you).
        </p>

        {onSaved && (
          <div className="mt-4">
            {saveError && (
              <p className="text-sm text-eepy-ember mb-3 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">{saveError}</p>
            )}
            <button
              onClick={savePlatform}
              disabled={savingPlatform || platformSaved}
              className="btn btn-blush w-full py-2.5 text-xs flex items-center justify-center gap-2"
            >
              {savingPlatform ? (
                <>
                  <Loader2 size={15} className="animate-spin" /> Saving...
                </>
              ) : platformSaved ? (
                <>
                  <Check size={15} /> Saved
                </>
              ) : (
                <>
                  <Plug size={15} /> Save as connected platform
                </>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
