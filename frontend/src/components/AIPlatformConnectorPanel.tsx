'use client';

// AI Platform connector panel - Eepy's native MCP endpoint.
// Eepy serves a real Model Context Protocol (streamable-HTTP) server at
// /api/mcp/mcp: any MCP client (opencode, Claude Desktop, Cursor, ...) connects
// with the URL + a Tool API Key and gets every integration the user has
// connected - the same one-key-unlocks-everything contract as the Open WebUI
// tool server, but speaking MCP directly (no OpenAPI translation on the
// client side).
//
// 12-20 round 3 (the flow separation): the flow is scoped to its own
// platform - step 1 keeps key creation + the just-created key only (the
// account-wide key list it used to render moved to the overview's Eepy API
// keys section), and a re-run from an Active Connections card (onSaved
// unset) drops the save-as-platform step because the record already exists.

import { useCallback, useEffect, useState } from 'react';
import {
  X,
  Copy,
  Check,
  Loader2,
  Bot,
  ShieldAlert,
  Plus,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { useModalPhase } from '@/src/components/Reveal';
import type { McpClientKey } from '@/src/components/AIPlatformWizard';

interface Props {
  onClose: () => void;
  // Set when opened from the setup wizard for a specific MCP client: the
  // header names the client and the save-as-platform step records it.
  platformKey?: McpClientKey;
  onSaved?: () => void;
}

const CLIENT_NAMES: Record<McpClientKey, string> = {
  opencode: 'Opencode',
  'claude-desktop': 'Claude Desktop',
  cursor: 'Cursor',
};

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

export default function AIPlatformConnectorPanel({ onClose, platformKey, onSaved }: Props) {
  const [keys, setKeys] = useState<ToolKey[]>([]);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState<string | null>(null);
  const [keyName, setKeyName] = useState('AI Platform');
  const [savingPlatform, setSavingPlatform] = useState(false);
  const [platformSaved, setPlatformSaved] = useState(false);

  // Modal view enter/exit (300ms in / 240ms out, ANIMATION standard).
  const { phase, handleClose } = useModalPhase();

  const mcpUrl = `${getApiUrl()}/api/mcp/mcp`;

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
        body: JSON.stringify({ name: keyName.trim() || 'AI Platform' }),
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

  // The wizard's terminal: record the client in the user's connected
  // platforms (the Overview's active connections). No credentials - a record.
  const savePlatform = async () => {
    if (!platformKey) return;
    setSavingPlatform(true);
    setError('');
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ platform: platformKey }),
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

  // The just-created key (plaintext, shown once) is embedded straight into the
  // snippets below; otherwise they carry a placeholder to replace.
  const newestKey = keys.find((k) => k.key);
  const keyInSnippets = newestKey?.key ?? 'eekey_REPLACE_WITH_YOUR_TOOL_KEY';

  const opencodeConfig = JSON.stringify(
    {
      $schema: 'https://opencode.ai/config.json',
      mcp: {
        eepy: {
          type: 'remote',
          url: mcpUrl,
          headers: { Authorization: `Bearer ${keyInSnippets}` },
        },
      },
    },
    null,
    2,
  );

  const claudeDesktopConfig = JSON.stringify(
    {
      mcpServers: {
        eepy: {
          url: mcpUrl,
          headers: { Authorization: `Bearer ${keyInSnippets}` },
        },
      },
    },
    null,
    2,
  );

  const cursorConfig = JSON.stringify(
    {
      mcpServers: {
        eepy: {
          url: mcpUrl,
          headers: { Authorization: `Bearer ${keyInSnippets}` },
        },
      },
    },
    null,
    2,
  );

  const snippets = [
    { id: 'opencode', key: 'opencode' as McpClientKey, client: 'opencode', file: 'opencode.json (project root or ~/.config/opencode/)', code: opencodeConfig },
    { id: 'claude', key: 'claude-desktop' as McpClientKey, client: 'Claude Desktop', file: 'claude_desktop_config.json', code: claudeDesktopConfig },
    { id: 'cursor', key: 'cursor' as McpClientKey, client: 'Cursor', file: '.cursor/mcp.json (project) or ~/.cursor/mcp.json', code: cursorConfig },
  ];
  // 12-20 round 3 (snippet trim): step 3 carries only the config the flow
  // was opened for - the other clients' snippets are not this platform's
  // step. The generic opening (no platformKey) keeps all three.
  const shownSnippets = platformKey ? snippets.filter((s) => s.key === platformKey) : snippets;
  const multipleSnippets = shownSnippets.length > 1;

  return (
    <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
      <div className={`panel pixel-caps border-eepy-sage/60 p-4 sm:p-6 max-w-2xl w-full relative shadow-pixel-lg max-h-[92vh] overflow-y-auto [--cap:theme('colors.eepy.sage')] vt-modal-${phase}`}>
        <header className="flex items-center justify-between mb-5 pb-4 border-b-2 border-night-line gap-3">
          <div>
            <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
              <Bot className="text-eepy-sage" size={18} /> {platformKey ? `Connect ${CLIENT_NAMES[platformKey]} to Eepy` : 'Connect an AI Platform (MCP)'}
            </h2>
            <p className="text-xs text-ink-dim mt-1.5 font-body">
              Native Model Context Protocol - opencode, Claude Desktop, Cursor and more.
            </p>
          </div>
          <button onClick={() => handleClose(onClose)} className="btn-icon shrink-0" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        {error && (
          <p className="text-sm text-eepy-ember mb-4 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">{error}</p>
        )}

        {/* Step 1 - key */}
        <Step title="Use your Eepy API Key" step="1">
          <p className="text-xs text-ink-faint mb-3 leading-relaxed font-body">
            The same key you use for Open WebUI works here - it covers{' '}
            <span className="text-eepy-sage font-semibold">every integration you have connected</span>, only on Eepy&apos;s
            MCP routes.
          </p>

          <label className="label-pixel mb-1.5 block">Key label</label>
          <input
            type="text"
            value={keyName}
            onChange={(e) => setKeyName(e.target.value)}
            maxLength={60}
            placeholder="AI Platform"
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
                <ShieldAlert size={13} /> Pasted into the {multipleSnippets ? 'configs' : 'config'} below - copy{' '}
                {multipleSnippets ? 'them' : 'it'} before closing this window.
              </p>
            </div>
          )}

          <button
            onClick={() => generate()}
            disabled={generating || (loading && keys.length > 0)}
            className="btn btn-sage w-full py-2.5 text-xs flex items-center justify-center gap-2"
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
              Your key is embedded in the config snippets below automatically.
            </p>
          )}
        </Step>

        {/* Step 2 - MCP endpoint */}
        <Step title="Copy the Eepy MCP endpoint" step="2">
          <div className="flex flex-col sm:flex-row sm:items-center gap-2 min-w-0">
            <span className="text-[13px] font-console text-ink-dim shrink-0">MCP:</span>
            <div className="flex items-center gap-2 min-w-0 flex-1">
              <code className="well flex-1 min-w-0 text-[15px] px-3 py-2 text-eepy-lilac break-all font-console leading-snug">
                {mcpUrl}
              </code>
              <button onClick={() => copy(mcpUrl, 'url')} className="btn-icon shrink-0" title="Copy MCP URL">
                {copied === 'url' ? <Check size={15} className="text-eepy-sage" /> : <Copy size={15} />}
              </button>
            </div>
          </div>
        </Step>

        {/* Step 3 - the client config: only the opened client's snippet when
            the flow is scoped to one (12-20 round 3) - the other clients'
            configs are not this platform's step. */}
        <Step
          title={platformKey ? `Paste the config into ${CLIENT_NAMES[platformKey]}` : 'Paste the config into your AI platform'}
          step="3"
        >
          <ol className="text-[13px] text-ink-soft space-y-2 list-decimal list-inside leading-relaxed font-body mb-4">
            <li>Create a key above (step 1) - it is embedded in the {multipleSnippets ? 'configs' : 'config'} below.</li>
            {platformKey ? (
              <li>
                Save this snippet to the file shown. {CLIENT_NAMES[platformKey]} picks it up on
                <span className="text-ink font-bold"> restart / reconnect</span>
                {platformKey === 'opencode' ? ' (quit + relaunch)' : ''}.
              </li>
            ) : (
              <li>
                Save the matching snippet to the file shown. Your client picks it up on
                <span className="text-ink font-bold"> restart / reconnect</span> (opencode: quit + relaunch).
              </li>
            )}
            <li>Done - every Eepy tool appears in your agent. New integrations you connect later show up automatically.</li>
          </ol>

          <div className="space-y-3">
            {shownSnippets.map((s) => (
              <div key={s.id} className="card p-3">
                <div className="flex items-center justify-between gap-3 mb-2">
                  <div className="min-w-0">
                    <span className="font-pixel font-bold text-xs text-ink">{s.client}</span>
                    <span className="text-[11px] text-ink-dim font-body ml-2 truncate">{s.file}</span>
                  </div>
                  <button
                    onClick={() => copy(s.code, s.id)}
                    className="btn-icon shrink-0"
                    title={`Copy ${s.client} config`}
                  >
                    {copied === s.id ? <Check size={15} className="text-eepy-sage" /> : <Copy size={15} />}
                  </button>
                </div>
                <pre className="well p-3 overflow-x-auto text-[13px] leading-relaxed font-console text-ink-soft whitespace-pre">
                  {s.code}
                </pre>
              </div>
            ))}
          </div>
        </Step>

        <p className="text-[11px] text-ink-dim leading-relaxed font-body">
          Security note: the key only authenticates MCP tool calls for your account - it cannot touch your Eepy
          profile, billing, or other areas - and every tool call still requires that you have that integration
          connected. Revoke it under Eepy API keys on the dashboard to cut access instantly. Other MCP clients
          that accept a URL + headers work the same way: point them at the endpoint and send{' '}
          <code className="font-console text-eepy-lilac">Authorization: Bearer eekey_…</code>.
        </p>

        {/* The save-as-platform terminal renders only for a fresh setup run
            (the Connect wizard, onSaved set). A card's Edit re-run skips it -
            the record already exists and re-saving would duplicate it. */}
        {platformKey && onSaved && (
          <Step title={`Save ${CLIENT_NAMES[platformKey]} as a connected platform`} step="4">
            <p className="text-xs text-ink-faint mb-3 leading-relaxed font-body">
              Once the config is saved in your client, save the platform here so it shows under your active
              connections - you can rename or remove it any time.
            </p>
            <button
              onClick={savePlatform}
              disabled={savingPlatform || platformSaved}
              className="btn btn-sage w-full py-2.5 text-xs flex items-center justify-center gap-2"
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
                  <Bot size={15} /> Save as connected platform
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
        <span className="well w-6 h-6 inline-flex items-center justify-center font-pixel text-[12px] text-eepy-sage shrink-0">
          {step}
        </span>
        {title}
      </h3>
      {children}
    </div>
  );
}
