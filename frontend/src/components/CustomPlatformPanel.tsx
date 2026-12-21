'use client';

// Custom AI Platform panel (12-20, the wizard's first card): the escape
// hatch for platforms Eepy has no built-in setup flow for - the user's own
// harness, a client not on the list, any MCP-capable tool. It carries the
// two connection primitives (the MCP endpoint + an API key, or the OAuth URL
// for clients that can handshake) and ends in the save-as-platform step -
// only when opened from the setup wizard (onSaved set). A re-run from an
// Active Connections card shows the primitives alone (the record already
// exists; re-saving would duplicate it).

import { useState } from 'react';
import { X, Copy, Check, Plug, Loader2 } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { useModalPhase } from '@/src/components/Reveal';

interface Props {
  onClose: () => void;
  onSaved?: () => void;
}

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const token = localStorage.getItem('eepy_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export default function CustomPlatformPanel({ onClose, onSaved }: Props) {
  const [name, setName] = useState('');
  const [copied, setCopied] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');

  // Modal view enter/exit (300ms in / 240ms out, ANIMATION standard).
  const { phase, handleClose } = useModalPhase();

  const mcpUrl = `${getApiUrl()}/api/mcp/mcp`;

  const copy = (value: string, tag: string) => {
    navigator.clipboard
      .writeText(value)
      .then(() => {
        setCopied(tag);
        setTimeout(() => setCopied(null), 1500);
      })
      .catch(() => {});
  };

  const savePlatform = async () => {
    setSaving(true);
    setError('');
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ platform: 'custom', display_name: name.trim() || 'Custom AI Platform' }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Backend returned ${res.status}`);
      }
      setSaved(true);
      onSaved?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
      <div className={`panel pixel-caps border-eepy-cream/60 p-4 sm:p-6 max-w-lg w-full relative shadow-pixel-lg [--cap:theme('colors.eepy.cream')] vt-modal-${phase}`}>
        <header className="flex items-center justify-between mb-5 pb-4 border-b-2 border-night-line gap-3">
          <div>
            <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
              <Plug className="text-eepy-cream" size={18} /> Connect a custom AI platform
            </h2>
            <p className="text-xs text-ink-dim mt-1.5 font-body">
              Your own harness or any platform not on the list - Eepy connects through two primitives.
            </p>
          </div>
          <button onClick={() => handleClose(onClose)} className="btn-icon shrink-0" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        {error && (
          <p className="text-sm text-eepy-ember mb-4 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">{error}</p>
        )}

        <ol className="text-[13px] text-ink-soft space-y-2 list-decimal list-inside leading-relaxed font-body mb-4">
          <li>
            In your platform, add an MCP server (or tool connection) pointing at the Eepy endpoint below with a
            Bearer <span className="text-ink font-bold">Eepy API key</span> - create one in the MCP clients flow.
          </li>
          <li>
            If your platform can run the OAuth handshake instead, use the same endpoint URL - the client
            negotiates the token with Eepy, you sign in and approve.
          </li>
          {onSaved && (
            <li>
              Save the platform below so it appears under your active connections.
            </li>
          )}
        </ol>

        <div className="flex items-center gap-2 min-w-0 mb-4">
          <code className="well flex-1 min-w-0 text-[15px] px-3 py-2 text-eepy-sage break-all font-console leading-snug">
            {mcpUrl}
          </code>
          <button onClick={() => copy(mcpUrl, 'url')} className="btn-icon shrink-0" title="Copy MCP URL">
            {copied === 'url' ? <Check size={15} className="text-eepy-sage" /> : <Copy size={15} />}
          </button>
        </div>

        {onSaved && (
          <>
            <label className="label-pixel mb-1.5 block">Platform name</label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={60}
              placeholder="My custom agent"
              className="input-pixel w-full mb-4"
            />

            <button
              onClick={savePlatform}
              disabled={saving || saved}
              className="btn btn-blush w-full py-2.5 text-xs flex items-center justify-center gap-2"
            >
              {saving ? (
                <>
                  <Loader2 size={15} className="animate-spin" /> Saving...
                </>
              ) : saved ? (
                <>
                  <Check size={15} /> Saved
                </>
              ) : (
                <>
                  <Plug size={15} /> Save as connected platform
                </>
              )}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
