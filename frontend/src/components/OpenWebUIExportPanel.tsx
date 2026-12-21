'use client';

// Open WebUI setup panel - ONE connection for the entire Eepy tool surface.
// Step 1 creates the user's revocable Eepy Tool API Key (auth uses a SHA-256
// hash; a Fernet-encrypted copy lets the owner re-view a key later, with
// password re-entry) and shows the just-created key. The account-wide key
// list - view / revoke / remove - lives in the overview's Eepy API keys
// section (12-20 round 3: each platform flow is scoped to its own platform,
// no list of the user's other connections inside a flow). Walks the user
// through importing the single OpenAPI spec URL into Open WebUI's external
// "Tool Server" connector. Every integration the user has connected - now
// and in the future - is exposed through this one connection; no
// per-server imports, ever.

import { useCallback, useEffect, useState } from 'react';
import { X, Copy, Check, Loader2, Plug, ShieldAlert, Plus } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { useModalPhase } from '@/src/components/Reveal';

interface Props {
  onClose: () => void;
  onSaved?: () => void; // set when opened from the setup wizard: the save-as-platform step renders
}

interface ToolKey {
  id: number;
  name: string;
  key_prefix: string;
  is_active: boolean;
  can_reveal?: boolean;
  created_at: string | null;
  last_used_at: string | null;
  key?: string; // only present on the just-created key
}

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const token = localStorage.getItem('eepy_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export default function OpenWebUIPanel({ onClose, onSaved }: Props) {
  const [keys, setKeys] = useState<ToolKey[]>([]);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState<string | null>(null);
  const [keyName, setKeyName] = useState('Open WebUI');
  const [savingPlatform, setSavingPlatform] = useState(false);
  const [platformSaved, setPlatformSaved] = useState(false);

  // Modal view enter/exit (300ms in / 240ms out, ANIMATION standard).
  const { phase, handleClose } = useModalPhase();

  // The URL the user pastes into Open WebUI - covers ALL of Eepy. This is the
  // BASE url (without /openapi.json): Open WebUI appends "/openapi.json" to
  // whatever is pasted, so the spec it fetches is <base>/openapi.json.
  // (The backend also serves the spec at <base>/openapi.json/openapi.json, so
  // a spec URL pasted from older instructions still resolves.)
  const specUrl = `${getApiUrl()}/api/mcp`;

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/api-keys`, { headers: authHeaders(), cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        setKeys(Array.isArray(data) ? data : []);
      }
    } catch {
      setError('Could not load your Eepy API keys.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const activeKeys = keys.filter((k) => k.is_active);

  // ADDS a key - never replaces or revokes existing ones, so one key can live
  // per device/client and each is revoked or removed independently.
  const generate = async () => {
    setGenerating(true);
    setError('');
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/api-keys`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ name: keyName.trim() || 'Open WebUI' }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Backend returned ${res.status}`);
      setKeys((prev) => [data, ...prev]);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGenerating(false);
    }
  };

  const copy = (value: string, tag: string) => {
    navigator.clipboard
      .writeText(value)
      .then(() => {
        setCopied(tag);
        setTimeout(() => setCopied(null), 1500);
      })
      .catch(() => {});
  };

  // The wizard's terminal: record this platform in the user's connected
  // platforms (the Overview's active connections). No credentials - a record.
  const savePlatform = async () => {
    setSavingPlatform(true);
    setError('');
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ platform: 'open-webui' }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Backend returned ${res.status}`);
      }
      setPlatformSaved(true);
      onSaved?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPlatform(false);
    }
  };

  const newestKey = keys.find((k) => k.key);

  return (
    <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
      <div className={`panel pixel-caps border-eepy-lilac/60 p-4 sm:p-6 max-w-2xl w-full relative shadow-pixel-lg max-h-[92vh] overflow-y-auto [--cap:theme('colors.eepy.lilac')] vt-modal-${phase}`}>
        <header className="flex items-center justify-between mb-5 pb-4 border-b-2 border-night-line gap-3">
          <div>
            <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
              <Plug className="text-eepy-sage" size={18} /> Connect Open WebUI to Eepy
            </h2>
            <p className="text-xs text-ink-dim mt-1.5 font-body">
              One connection. Every Eepy integration - now and in the future.
            </p>
          </div>
          <button onClick={() => handleClose(onClose)} className="btn-icon shrink-0" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        {error && (
          <p className="text-sm text-eepy-ember mb-4 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">{error}</p>
        )}

        {/* Step 1 - generate / show key */}
        <Step title="Create your Eepy API Key" step="1">
          <p className="text-xs text-ink-faint mb-3 leading-relaxed font-body">
            This key covers <span className="text-eepy-sage font-semibold">every integration you have connected</span> - and every
            one you connect later. It only works on Eepy&apos;s MCP routes (never on your account or billing).
          </p>

          <label className="label-pixel mb-1.5 block">Key label</label>
          <input
            type="text"
            value={keyName}
            onChange={(e) => setKeyName(e.target.value)}
            maxLength={60}
            placeholder="Open WebUI"
            className="input-pixel w-full mb-4"
          />

          {newestKey && (
            <div className="mb-4">
              <div className="flex flex-col sm:flex-row sm:items-center gap-2">
                <span className="text-[13px] font-console text-ink-dim shrink-0 sm:w-auto">New key:</span>
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <code className="well flex-1 min-w-0 text-[15px] px-3 py-2 text-eepy-sage break-all font-console leading-snug">
                    {newestKey.key}
                  </code>
                  <button
                    onClick={() => copy(newestKey.key!, 'newkey')}
                    className="btn-icon shrink-0"
                    title="Copy key"
                  >
                    {copied === 'newkey' ? <Check size={15} className="text-eepy-sage" /> : <Copy size={15} />}
                  </button>
                </div>
              </div>
              <p className="text-xs text-eepy-amber flex items-center gap-1.5 mt-2 font-body">
                <ShieldAlert size={13} /> Paste it into Open WebUI now - it stays listed under Eepy API keys on the
                dashboard, where you can re-view it any time (password required).
              </p>
            </div>
          )}

          <button
            onClick={() => generate()}
            disabled={generating || (loading && keys.length > 0)}
            className="btn btn-blush w-full py-2.5 text-xs flex items-center justify-center gap-2"
          >
            {generating ? (
              <>
                <Loader2 size={16} className="animate-spin" /> Adding key...
              </>
            ) : (
              <>
                <Plus size={16} /> Add Eepy API Key
              </>
            )}
          </button>
          {activeKeys.length > 0 ? (
            <p className="text-[11px] text-ink-dim mt-2 font-body">
              You already have {activeKeys.length} active Eepy API key{activeKeys.length > 1 ? 's' : ''} - adding one
              never replaces them, and each works independently. View, revoke, or remove them under Eepy API keys
              on the dashboard.
            </p>
          ) : (
            <p className="text-[11px] text-ink-dim mt-2 font-body">
              Then paste the key into Open WebUI (Settings &rarr; Tools &rarr; your Tool Server entry).
            </p>
          )}
        </Step>

        {/* Step 2 - spec URL */}
        <Step title="Copy the Eepy OpenAPI URL" step="2">
          <div className="flex flex-col sm:flex-row sm:items-center gap-2 min-w-0">
            <span className="text-[13px] font-console text-ink-dim shrink-0">OpenAPI:</span>
            <div className="flex items-center gap-2 min-w-0 flex-1">
              <code className="well flex-1 min-w-0 text-[15px] px-3 py-2 text-eepy-lilac break-all font-console leading-snug">
                {specUrl}
              </code>
              <button
                onClick={() => copy(specUrl, 'spec')}
                className="btn-icon shrink-0"
                title="Copy spec URL"
              >
                {copied === 'spec' ? <Check size={15} className="text-eepy-sage" /> : <Copy size={15} />}
              </button>
            </div>
          </div>
        </Step>

        {/* Step 3 - instructions */}
        <Step title="In Open WebUI, add the Tool Server" step="3">
          <ol className="text-[13px] text-ink-soft space-y-2 list-decimal list-inside leading-relaxed font-body">
            <li>
              Go to <span className="text-ink font-bold">Settings → Tools</span> (or the Tools page) and choose{' '}
              <span className="text-ink font-bold">Add New → Tool Server</span> (external / OpenAPI).
            </li>
            <li>
              Set the <span className="text-ink font-bold">URL</span> to the Eepy URL from step 2, exactly as copied.
              Open WebUI appends <code className="font-console text-[12px] text-eepy-lilac">/openapi.json</code> itself,
              fetches the spec, and lists every Eepy tool automatically.
            </li>
            <li>
              For <span className="text-ink font-bold">authentication</span>, select <span className="text-eepy-sage font-bold">Bearer</span>{' '}
              and paste the Eepy API Key from step 1 as the token.
            </li>
            <li>
              Save. Done - one connection for all of Eepy. When you connect new integrations in the dashboard
              (Slack, Notion, …) their tools show up here automatically. No re-import, no second connection.
            </li>
          </ol>
          <p className="text-[11px] text-ink-dim mt-3 leading-relaxed font-body">
            Security note: the key only authenticates MCP tool calls for your account - it cannot access your Eepy
            profile, billing, or other areas - and every tool call still requires that you have that integration
            connected. Revoke the key under Eepy API keys on the dashboard to cut access instantly.
          </p>
        </Step>

        {onSaved && (
          <Step title="Save Open WebUI as a connected platform" step="4">
            <p className="text-xs text-ink-faint mb-3 leading-relaxed font-body">
              Once the Tool Server is added in Open WebUI, save the platform here so it shows under your active
              connections - you can rename or remove it any time.
            </p>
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
          </Step>
        )}
      </div>

    </div>
  );
}

function Step({ title, step, children }: { title: string; step: string; children: React.ReactNode }) {
  return (
    <div className="mb-6">
      <h3 className="font-pixel font-bold text-sm mb-3 flex items-center gap-2.5 text-ink">
        <span className="well w-6 h-6 inline-flex items-center justify-center font-pixel text-[12px] text-eepy-blush shrink-0">
          {step}
        </span>
        {title}
      </h3>
      {children}
    </div>
  );
}
