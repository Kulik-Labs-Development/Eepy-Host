'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import { useAuth } from '@/context/AuthContext';
import {
  Plug,
  PlugZap,
  Crown,
  Check,
  Copy,
  Eye,
  Loader2,
  Lock,
  MoreHorizontal,
  Trash2,
  X,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import OpenWebUIExportPanel from '@/src/components/OpenWebUIExportPanel';
import AIPlatformConnectorPanel from '@/src/components/AIPlatformConnectorPanel';
import AIPlatformWizard, { type McpClientKey } from '@/src/components/AIPlatformWizard';
import GeminiOAuthPanel from '@/src/components/GeminiOAuthPanel';
import CustomPlatformPanel from '@/src/components/CustomPlatformPanel';
import AnimatedLink from '@/src/components/AnimatedLink';
import ZzzLogo from '@/src/components/ZzzLogo';
import { useStaggerIn } from '@/src/lib/useStaggerIn';

interface MyConfig {
  id: number;
  template_name: string;
  is_active: boolean;
}

interface PlatformConnection {
  id: number;
  platform: string;
  display_name: string;
  created_at: string;
  updated_at: string | null;
}

// The Eepy API keys section's rows (12-20 round 3): the account-wide Tool
// API Key list the two key-carrying platform flows used to render inside
// themselves - the flow separation moved the management here.
interface ToolKey {
  id: number;
  name: string;
  key_prefix: string;
  is_active: boolean;
  can_reveal?: boolean;
}

// The Active Connections card icons (per saved platform key; custom falls
// back to the Plug glyph in the card itself).
const PLATFORM_ICONS: Record<string, string> = {
  'open-webui': '/platform-icons/open-webui.png',
  gemini: '/platform-icons/googlegemini.png',
  opencode: '/platform-icons/opencode.png',
  'claude-desktop': '/platform-icons/anthropic.png',
  cursor: '/platform-icons/cursor.png',
};

// The platform labels (mirror of the backend's PLATFORM_LABELS in
// api/mcp_endpoints.py - the display_name default per key): the Active
// Connections card's subheader line names the platform that was set up.
const PLATFORM_LABELS: Record<string, string> = {
  custom: 'Custom AI Platform',
  'open-webui': 'Open WebUI',
  gemini: 'Google Gemini',
  opencode: 'Opencode',
  'claude-desktop': 'Claude Desktop',
  cursor: 'Cursor',
};

// The Connect section's scrolling row: the platforms Eepy Host can be
// pointed at (12-20, Max's list). Official marks in /platform-icons as
// transparent PNGs (the single-color ones pre-rendered in the ink cream).
const PLATFORMS: { name: string; icon: string }[] = [
  { name: 'Google Gemini', icon: '/platform-icons/googlegemini.png' },
  { name: 'Open WebUI', icon: '/platform-icons/open-webui.png' },
  { name: 'Anthropic', icon: '/platform-icons/anthropic.png' },
  { name: 'OpenAI', icon: '/platform-icons/openai.png' },
  { name: 'Bionic (LM Studio)', icon: '/platform-icons/bionic.png' },
  { name: 'OpenClaw', icon: '/platform-icons/openclaw.png' },
  { name: 'Hermes Agent', icon: '/platform-icons/hermes.png' },
  { name: 'Cursor', icon: '/platform-icons/cursor.png' },
  { name: 'Opencode', icon: '/platform-icons/opencode.png' },
  { name: 'Odysseus', icon: '/platform-icons/odysseus.png' },
  { name: 'Agent Zero', icon: '/platform-icons/agent-zero.png' },
  { name: 'Pi', icon: '/platform-icons/pi.png' },
  { name: 'Paperclip', icon: '/platform-icons/paperclip.png' },
];

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const token = localStorage.getItem('eepy_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export default function OverviewPage() {
  const { user } = useAuth();
  const [displayName, setDisplayName] = useState<string | null>(null);
  // null = the profile fetch has not resolved yet - the subscription flag
  // stays off-screen rather than guessing 'free'.
  const [isPremium, setIsPremium] = useState<boolean | null>(null);

  // Active integrations (the Host Status card) + the setup-wizard panels.
  // 12-20 rework: the three per-platform connector cards collapsed into the
  // single Connect section - the panels now open from the wizard's picker.
  const [activeConfigs, setActiveConfigs] = useState<MyConfig[]>([]);
  // The setup flow open under the wizard (12-20 round 2): each platform card
  // in the picker hands off to its flow, and every flow ends in the
  // save-as-platform step. mcpClient = which MCP client the shared panel
  // was opened for (opencode / claude-desktop / cursor).
  const [flow, setFlow] = useState<'openwebui' | 'mcp' | 'gemini' | 'custom' | null>(null);
  const [mcpClient, setMcpClient] = useState<McpClientKey | null>(null);
  // 'setup' = the flow was opened from the Connect wizard (a fresh run: it
  // ends in the save-as-platform step); 'rerun' = opened from an Active
  // Connections card's Edit button (the record already exists: the flow
  // shows only its own steps, no save step - re-saving would duplicate the
  // card).
  const [flowMode, setFlowMode] = useState<'setup' | 'rerun'>('setup');
  const [wizardOpen, setWizardOpen] = useState(false);
  // The user's connected platforms (the save-as-platform records) - the
  // Active Connections section renders one card per row.
  const [platforms, setPlatforms] = useState<PlatformConnection[]>([]);
  const [editingPlatform, setEditingPlatform] = useState<number | null>(null);
  const [editName, setEditName] = useState('');
  // The Eepy API keys section (12-20 round 3): the full account-wide key
  // list. The stats block's "Active Eepy API tokens" number is this list's
  // active count. keysLoaded = the fetch has resolved (so the empty state
  // only shows for a genuinely empty list, not while loading).
  const [apiKeys, setApiKeys] = useState<ToolKey[]>([]);
  const [keysLoaded, setKeysLoaded] = useState(false);
  const [keysError, setKeysError] = useState('');
  const [keyMenuFor, setKeyMenuFor] = useState<number | null>(null);
  const [revealFor, setRevealFor] = useState<ToolKey | null>(null);
  const [revealPassword, setRevealPassword] = useState('');
  const [revealBusy, setRevealBusy] = useState(false);
  const [revealError, setRevealError] = useState('');
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [copiedRevealed, setCopiedRevealed] = useState(false);
  // The account-wide 30-day call total (null = the fetch has not resolved yet).
  const [usageSummary, setUsageSummary] = useState<{
    calls: number;
    responses: number;
    errors: number;
    last_used: string | null;
  } | null>(null);

  // The Overview's focal layer: the Connect section, Active Connections,
  // the Eepy API keys section, the stats block, then the 3-card grid - one
  // stagger wave on first mount (play stays 1, so a re-render never replays
  // it). The header is chrome and never participates.
  const rootRef = useRef<HTMLDivElement>(null);
  useStaggerIn(rootRef, 1, 5);

  useEffect(() => {
    async function fetchLatestProfile() {
      if (!user) return;
      try {
        const apiUrl = getApiUrl();
        const response = await fetch(`${apiUrl}/user/profile`, {
          headers: {
            'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
          },
        });
        if (response.ok) {
          const data = await response.json();
          setDisplayName(data.full_name || user.username);
          setIsPremium(Boolean(data.is_premium));
        }
      } catch (error) {
        console.error("Failed to fetch latest profile for dashboard:", error);
      }
    }
    fetchLatestProfile();
  }, [user]);

  const loadConfigs = useCallback(async () => {
    try {
      const [cfgRes, keysRes, usageRes] = await Promise.all([
        fetch(`${getApiUrl()}/api/mcp/config/list`, { headers: authHeaders(), cache: 'no-store' }),
        fetch(`${getApiUrl()}/api/mcp/api-keys`, { headers: authHeaders(), cache: 'no-store' }),
        fetch(`${getApiUrl()}/api/mcp/usage/summary`, { headers: authHeaders(), cache: 'no-store' }),
      ]);
      if (cfgRes.ok) {
        const data = await cfgRes.json();
        const list: MyConfig[] = Array.isArray(data) ? data : data.configs || [];
        setActiveConfigs(list);
      }
      if (keysRes.ok) {
        const data = await keysRes.json();
        setApiKeys(Array.isArray(data) ? data : []);
        setKeysError('');
      } else {
        setKeysError('Could not load your Eepy API keys.');
      }
      setKeysLoaded(true);
      if (usageRes.ok) {
        setUsageSummary(await usageRes.json());
      }
    } catch {
      // Offline backend - keep last known state.
    }
  }, []);

  const loadPlatforms = useCallback(async () => {
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms`, {
        headers: authHeaders(),
        cache: 'no-store',
      });
      if (res.ok) {
        const data = await res.json();
        setPlatforms(Array.isArray(data) ? data : []);
      }
    } catch {
      // Offline backend - keep last known state.
    }
  }, []);

  useEffect(() => {
    loadConfigs();
    loadPlatforms();
  }, [loadConfigs, loadPlatforms]);

  // The Active Connections card's Edit button: re-run ONE platform's flow
  // (the troubleshoot path) - scoped to that platform, and without its
  // save-as-platform step (the record already exists).
  const openPlatformFlow = (platform: string) => {
    setFlowMode('rerun');
    if (platform === 'custom') setFlow('custom');
    else if (platform === 'open-webui') setFlow('openwebui');
    else if (platform === 'gemini') setFlow('gemini');
    else if (platform === 'opencode' || platform === 'claude-desktop' || platform === 'cursor') {
      setMcpClient(platform);
      setFlow('mcp');
    }
  };

  const renamePlatform = async (id: number) => {
    const name = editName.trim();
    setEditingPlatform(null);
    if (!name) return;
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ display_name: name }),
      });
      if (res.ok) loadPlatforms();
    } catch {
      // Offline backend - keep last known state.
    }
  };

  const removePlatform = async (id: number) => {
    if (!window.confirm('Remove this platform from your connected list?')) return;
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/platforms/${id}`, {
        method: 'DELETE',
        headers: authHeaders(),
      });
      if (res.ok) loadPlatforms();
    } catch {
      // Offline backend - keep last known state.
    }
  };

  // Eepy API keys section actions (the key management the platform flows
  // used to carry): Revoke is soft (the row stays listed), Remove entry is
  // hard (revoked rows only), View key is password-gated (the reveal route).
  const revokeKey = async (keyId: number) => {
    setKeyMenuFor(null);
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/api-keys/${keyId}`, {
        method: 'DELETE',
        headers: authHeaders(),
      });
      if (res.ok) {
        setApiKeys((prev) => prev.map((k) => (k.id === keyId ? { ...k, is_active: false } : k)));
      } else {
        setKeysError('Failed to revoke the key.');
      }
    } catch {
      setKeysError('Could not reach the backend.');
    }
  };

  const removeKey = async (keyId: number) => {
    setKeyMenuFor(null);
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/api-keys/${keyId}?hard=true`, {
        method: 'DELETE',
        headers: authHeaders(),
      });
      if (res.ok) {
        setApiKeys((prev) => prev.filter((k) => k.id !== keyId));
      } else {
        setKeysError('Failed to remove the key.');
      }
    } catch {
      setKeysError('Could not reach the backend.');
    }
  };

  const closeReveal = () => {
    setRevealFor(null);
    setRevealPassword('');
    setRevealError('');
    setRevealedKey(null);
  };

  const submitReveal = async () => {
    if (!revealFor) return;
    setRevealBusy(true);
    setRevealError('');
    try {
      const res = await fetch(`${getApiUrl()}/api/mcp/api-keys/${revealFor.id}/reveal`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ password: revealPassword }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Backend returned ${res.status}`);
      setRevealedKey(data.key);
    } catch (err) {
      setRevealError(err instanceof Error ? err.message : String(err));
    } finally {
      setRevealBusy(false);
    }
  };

  const copyRevealed = () => {
    if (!revealedKey) return;
    navigator.clipboard
      .writeText(revealedKey)
      .then(() => {
        setCopiedRevealed(true);
        setTimeout(() => setCopiedRevealed(false), 1500);
      })
      .catch(() => {});
  };

  return (
    <div className="vt-main space-y-10 max-w-6xl mx-auto" ref={rootRef}>
      <header className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4 mb-8">
        <div>
          <h2 className="font-pixel font-bold text-2xl sm:text-3xl text-px-sm">
            Welcome back, <span className="text-eepy-blush">{displayName || user?.fullName || user?.username}</span>
          </h2>
          <p className="text-ink-dim font-console text-[15px] mt-1 flex items-center gap-2.5 flex-wrap">
            {isPremium !== null && (
              <span className={`chip ${isPremium ? 'chip-amber' : ''} whitespace-nowrap`}>
                <span className={`led ${isPremium ? 'bg-eepy-amber' : 'bg-ink-dim'}`} />
                {isPremium && <Crown size={11} className="text-eepy-amber shrink-0" aria-hidden="true" />}
                subscription status: {isPremium ? 'premium' : 'free'}
              </span>
            )}
            current role: {user?.role.toUpperCase()}
          </p>
        </div>
        <span className="chip chip-sage self-start sm:self-auto whitespace-nowrap">
          <span className="led bg-eepy-sage animate-led" />
          System Status: Cozy
        </span>
      </header>

      {/* Connect Eepy Host to your AI provider (12-20 rework): the three
          per-platform connector cards collapse into this one on-ramp - the
          button launches the setup wizard (platform picker -> that
          platform's flow), the scrolling row shows the platforms Eepy Host
          can be pointed at. */}
      <section data-stagger className="stagger panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.lilac')]">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-start gap-4">
            <div className="well p-3 shrink-0 text-eepy-lilac">
              <Plug size={22} />
            </div>
            <div>
              <h3 className="font-pixel font-bold text-xl text-ink">Connect Eepy Host to your AI provider</h3>
              <p className="text-ink-faint font-body text-sm mt-2 max-w-xl leading-relaxed">
                Connect all your Eepy Host MCP connections to your AI Agent or platform of your choice.
                Eepy Host supports local and AI platforms of all shapes and sizes. This will launch the
                Eepy Host setup wizard and can be run as many times as you like.
              </p>
            </div>
          </div>
          <button
            onClick={() => setWizardOpen(true)}
            className="btn btn-blush px-5 py-2.5 text-sm self-start sm:self-auto w-full sm:w-auto"
          >
            <PlugZap size={15} />
            Connect Eepy Host to all your AI platforms
          </button>
        </div>
        <div className="marquee mt-5" aria-label="AI platforms that can connect to Eepy Host">
          <div className="marquee-track">
            {/* Two identical halves (the loop wraps at -50% = one half); each
                half renders the icon set TWICE, so a half is always wider
                than the viewport and a wide screen can never see past the
                end of the trail. */}
            {[0, 1].map((dup) => (
              <div key={dup} className="marquee-set" aria-hidden={dup === 1}>
                {[0, 1].map((pass) =>
                  PLATFORMS.map((p) => (
                    <Image
                      key={`${pass}-${p.name}`}
                      src={p.icon}
                      alt={dup === 0 && pass === 0 ? p.name : ''}
                      width={40}
                      height={40}
                    />
                  ))
                )}
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Active Connections (12-20 round 2, round 3 card): one card per
          completed setup wizard run - grows as platforms connect. Edit =
          re-run that platform's flow (the troubleshoot path; the record
          already exists, so the re-run drops the save-as-platform step);
          Rename/Remove act on the record itself. The platform line under
          the (renamable) title names the platform that was set up - the
          key's label, hidden when the title is the label itself. */}
      <section data-stagger className="stagger panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.sage')]">
        <h3 className="font-pixel font-bold text-xl text-eepy-sage mb-1">Active Connections</h3>
        <p className="text-ink-faint font-body text-sm mb-5">
          The platforms you have connected Eepy Host to - edit one any time to re-check its setup.
        </p>
        {platforms.length === 0 ? (
          <p className="text-sm text-ink-dim font-body">
            No platforms connected yet - the setup wizard above adds the first one.
          </p>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {platforms.map((p) => (
              <div key={p.id} className="card p-4 flex flex-col gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  {PLATFORM_ICONS[p.platform] ? (
                    <span className="marquee-badge shrink-0">
                      <Image src={PLATFORM_ICONS[p.platform]} alt="" width={26} height={26} />
                    </span>
                  ) : (
                    <span className="marquee-badge shrink-0 flex items-center justify-center text-eepy-cream">
                      <Plug size={20} />
                    </span>
                  )}
                  <div className="min-w-0 flex-1">
                    {editingPlatform === p.id ? (
                      <div className="flex items-center gap-1.5">
                        <input
                          type="text"
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                          maxLength={60}
                          autoFocus
                          className="input-pixel flex-1 min-w-0 text-sm"
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') renamePlatform(p.id);
                          }}
                        />
                        <button onClick={() => renamePlatform(p.id)} className="btn-icon" title="Save name" aria-label="Save name">
                          <Check size={14} />
                        </button>
                        <button onClick={() => setEditingPlatform(null)} className="btn-icon" title="Cancel" aria-label="Cancel">
                          <X size={14} />
                        </button>
                      </div>
                    ) : (
                      <span className="block font-pixel font-bold text-sm text-ink truncate">{p.display_name}</span>
                    )}
                    {PLATFORM_LABELS[p.platform] &&
                      PLATFORM_LABELS[p.platform].toLowerCase() !== p.display_name.trim().toLowerCase() && (
                        <span className="block text-[11px] text-ink-dim font-body mt-0.5 truncate">
                          {PLATFORM_LABELS[p.platform]}
                        </span>
                      )}
                    <span className="block text-[11px] text-ink-dim font-body mt-0.5">
                      connected {new Date(p.created_at).toLocaleDateString()}
                    </span>
                  </div>
                </div>
                <div className="flex items-center gap-2 mt-auto">
                  <button onClick={() => openPlatformFlow(p.platform)} className="btn btn-ghost px-3 py-1.5 text-xs">
                    Edit
                  </button>
                  <button
                    onClick={() => {
                      setEditingPlatform(p.id);
                      setEditName(p.display_name);
                    }}
                    className="btn btn-ghost px-3 py-1.5 text-xs"
                  >
                    Rename
                  </button>
                  <button onClick={() => removePlatform(p.id)} className="btn btn-ghost px-3 py-1.5 text-xs text-eepy-ember">
                    Remove
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Eepy API keys (12-20 round 3): the account-wide Tool API Key list
          - the management surface the two key-carrying platform flows used
          to render inside themselves (their step 1 keeps key creation + the
          just-created key only, so a flow never shows the user's other
          connections). One key unlocks every Eepy MCP route; View key is
          password-gated (the reveal route), Revoke is soft (the row stays
          listed), Remove entry is hard (revoked rows only). */}
      <section data-stagger className="stagger panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.blush')]">
        <h3 className="font-pixel font-bold text-xl text-eepy-blush mb-1">Eepy API keys</h3>
        <p className="text-ink-faint font-body text-sm mb-5">
          One key unlocks every Eepy MCP route - the platform setup flows create them in their first step.
          View, revoke, or remove a key below; re-viewing a key requires your password.
        </p>
        {keysError && (
          <p className="text-sm text-eepy-ember mb-4 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">{keysError}</p>
        )}
        {!keysLoaded ? (
          <p className="text-sm text-ink-dim font-body">Loading your Eepy API keys...</p>
        ) : apiKeys.length === 0 ? (
          <p className="text-sm text-ink-dim font-body">
            No API keys yet - a platform setup flow creates one when you need it.
          </p>
        ) : (
          <div className="space-y-2 max-w-2xl">
            {apiKeys.map((k) => (
              <div key={k.id} className="card flex items-center justify-between px-3 py-2 gap-3">
                <div className="flex items-center gap-2.5 min-w-0">
                  <span
                    className={`led ${k.is_active ? 'bg-eepy-sage' : 'bg-ink-dim'}`}
                    title={k.is_active ? 'Active' : 'Revoked'}
                  />
                  <span className="text-[15px] text-ink font-body truncate">{k.name}</span>
                  <code className="text-[11px] text-ink-faint font-console shrink-0">
                    {k.key_prefix}
                    <span className="text-ink-dim">…</span>
                  </code>
                  {!k.is_active && <span className="text-[11px] font-body text-ink-dim">revoked</span>}
                </div>
                <div className="relative shrink-0">
                  <button
                    onClick={() => setKeyMenuFor(keyMenuFor === k.id ? null : k.id)}
                    className="btn-icon"
                    title="Key options"
                    aria-label={`Options for key ${k.name}`}
                  >
                    <MoreHorizontal size={15} />
                  </button>
                  {keyMenuFor === k.id && (
                    <>
                      <div className="fixed inset-0 z-40" onClick={() => setKeyMenuFor(null)} />
                      <div className="absolute right-0 top-8 z-50 w-44 card p-1 shadow-pixel">
                        {k.can_reveal && (
                          <button
                            onClick={() => {
                              setKeyMenuFor(null);
                              setRevealFor(k);
                            }}
                            className="w-full text-left text-[11px] font-body font-semibold text-ink-soft hover:bg-night-raise hover:text-ink px-2.5 py-1.5 flex items-center gap-1.5"
                          >
                            <Eye size={13} /> View key
                          </button>
                        )}
                        {k.is_active ? (
                          <button
                            onClick={() => revokeKey(k.id)}
                            className="w-full text-left text-[11px] font-body font-semibold text-eepy-ember hover:bg-eepy-ember/10 px-2.5 py-1.5 flex items-center gap-1.5"
                          >
                            <Trash2 size={13} /> Revoke
                          </button>
                        ) : (
                          <button
                            onClick={() => removeKey(k.id)}
                            className="w-full text-left text-[11px] font-body font-semibold text-eepy-ember hover:bg-eepy-ember/10 px-2.5 py-1.5 flex items-center gap-1.5"
                          >
                            <Trash2 size={13} /> Remove entry
                          </button>
                        )}
                      </div>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Stats (12-20): the four overview numbers - connected platforms
          (the Active Connections count), active Eepy API tokens, MCP
          servers set up, and API calls over the last 30 days (the metering
          rows keep 365+ days; the stat uses the same fixed 30-day window
          as the per-server cards). */}
      <section data-stagger className="stagger grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="panel pixel-caps p-4 sm:p-5 [--cap:theme('colors.eepy.blush')]">
          <p className="font-pixel font-bold text-2xl text-ink">{platforms.length}</p>
          <p className="text-[11px] text-ink-dim font-body mt-1.5">Connected platforms</p>
        </div>
        <div className="panel pixel-caps p-4 sm:p-5 [--cap:theme('colors.eepy.sage')]">
          <p className="font-pixel font-bold text-2xl text-ink">{apiKeys.filter((k) => k.is_active).length}</p>
          <p className="text-[11px] text-ink-dim font-body mt-1.5">Active Eepy API tokens</p>
        </div>
        <div className="panel pixel-caps p-4 sm:p-5 [--cap:theme('colors.eepy.lilac')]">
          <p className="font-pixel font-bold text-2xl text-ink">{activeConfigs.length}</p>
          <p className="text-[11px] text-ink-dim font-body mt-1.5">MCP servers set up</p>
          {activeConfigs.length === 0 && (
            <AnimatedLink
              href="/dashboard/servers/library"
              className="text-[11px] font-body text-eepy-lilac mt-1 inline-block hover:text-ink"
            >
              Set one up now
            </AnimatedLink>
          )}
        </div>
        <div className="panel pixel-caps p-4 sm:p-5 [--cap:theme('colors.eepy.amber')]">
          <p className="font-pixel font-bold text-2xl text-ink">{usageSummary ? usageSummary.calls : null}</p>
          <p className="text-[11px] text-ink-dim font-body mt-1.5">Eepy API calls, over 30 days</p>
        </div>
      </section>

      {/* Dashboard Grid */}
      <div data-stagger className="stagger grid grid-cols-1 md:grid-cols-3 gap-6">
        {/* Main Stat Card */}
        <div className="md:col-span-2 panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.blush')] overflow-hidden group hover:border-eepy-blush/60">
          <div className="absolute top-4 right-4 opacity-15 group-hover:opacity-25">
            <ZzzLogo size={88} />
          </div>
          <h3 className="font-pixel font-bold text-xl mb-4 text-eepy-blush">Host Status</h3>
          <p className="text-ink-soft font-body text-sm leading-relaxed max-w-md">
            {activeConfigs.some((c) => c.is_active) ? (
              <>
                You have <span className="text-eepy-sage font-bold">{activeConfigs.filter((c) => c.is_active).length}</span> active
                integration{activeConfigs.filter((c) => c.is_active).length !== 1 ? 's' : ''}. All tool calls route through the
                unified Eepy proxy - credentials stay encrypted at rest.
              </>
            ) : (
              <>
                Your MCP infrastructure is currently in <span className="text-ink font-bold underline decoration-eepy-sage decoration-2 underline-offset-4">Deep Sleep</span>.
                Connect an integration from the MCP Library to wake it up.
              </>
            )}
          </p>
          <AnimatedLink href="/dashboard/servers" className="btn btn-ghost px-5 py-2 text-sm mt-6">
            Open MCP Servers
          </AnimatedLink>
        </div>

        {/* Quick Actions Card */}
        <div className="panel pixel-caps p-4 sm:p-6 md:p-8 space-y-5 [--cap:theme('colors.eepy.amber')]">
          <h3 className="font-pixel font-bold text-xl text-eepy-amber">Quick Actions</h3>
          <div className="space-y-3">
            {[
              { label: 'Connect an Integration', href: '/dashboard/servers/library', led: 'bg-eepy-blush' },
              { label: 'Manage Account', href: '/dashboard/account', led: 'bg-eepy-sage' },
              // Debug Log streams the full backend log — superuser eyes only.
              ...(user?.role === 'superuser'
                ? [{ label: 'View Debug Log', href: '/dashboard/debug', led: 'bg-eepy-amber' }]
                : []),
            ].map((action) => (
              <AnimatedLink
                key={action.label}
                href={action.href}
                className="card w-full py-3 px-4 font-body text-sm text-ink-soft hover:border-eepy-blush/70 hover:text-ink flex justify-between items-center group"
              >
                {action.label}
                <span className={`led ${action.led}`} />
              </AnimatedLink>
            ))}
          </div>
        </div>
      </div>

      {wizardOpen && (
        <AIPlatformWizard
          onClose={() => setWizardOpen(false)}
          onOpenWebUI={() => { setWizardOpen(false); setFlowMode('setup'); setFlow('openwebui'); }}
          onOpenMCP={(client) => { setWizardOpen(false); setFlowMode('setup'); setMcpClient(client); setFlow('mcp'); }}
          onOpenGemini={() => { setWizardOpen(false); setFlowMode('setup'); setFlow('gemini'); }}
          onOpenCustom={() => { setWizardOpen(false); setFlowMode('setup'); setFlow('custom'); }}
        />
      )}

      {/* The save-as-platform step only renders for a 'setup' run (the
          Connect wizard): a card's Edit re-run already has its record, so
          re-saving would duplicate the card. onSaved also refreshes the key
          list - the flow's step 1 can have created a key. */}
      {flow === 'openwebui' && (
        <OpenWebUIExportPanel
          onClose={() => {
            setFlow(null);
            loadConfigs();
            loadPlatforms();
          }}
          onSaved={
            flowMode === 'setup'
              ? () => {
                  setFlow(null);
                  loadConfigs();
                  loadPlatforms();
                }
              : undefined
          }
        />
      )}

      {flow === 'mcp' && (
        <AIPlatformConnectorPanel
          platformKey={mcpClient ?? undefined}
          onClose={() => {
            setFlow(null);
            setMcpClient(null);
            loadConfigs();
            loadPlatforms();
          }}
          onSaved={
            flowMode === 'setup'
              ? () => {
                  setFlow(null);
                  setMcpClient(null);
                  loadConfigs();
                  loadPlatforms();
                }
              : undefined
          }
        />
      )}

      {flow === 'gemini' && (
        <GeminiOAuthPanel
          onClose={() => {
            setFlow(null);
          }}
          onSaved={
            flowMode === 'setup'
              ? () => {
                  setFlow(null);
                  loadPlatforms();
                }
              : undefined
          }
        />
      )}

      {flow === 'custom' && (
        <CustomPlatformPanel
          onClose={() => setFlow(null)}
          onSaved={
            flowMode === 'setup'
              ? () => {
                  setFlow(null);
                  loadPlatforms();
                }
              : undefined
          }
        />
      )}

      {/* The Eepy API keys section's password-gated reveal (the moved key
          management). */}
      {revealFor && (
        <div className="fixed inset-0 bg-night-deep/80 flex items-center justify-center p-4 z-[1000]">
          <div className="panel pixel-caps border-eepy-blush/60 p-4 sm:p-5 max-w-sm w-full shadow-pixel-lg [--cap:theme('colors.eepy.blush')]">
            <header className="flex items-center justify-between gap-3 mb-4 pb-3 border-b-2 border-night-line">
              <h3 className="font-pixel font-bold text-sm flex items-center gap-2 text-ink">
                <Lock className="text-eepy-blush" size={15} /> Re-enter your password
              </h3>
              <button onClick={closeReveal} className="btn-icon shrink-0" aria-label="Close">
                <X size={16} />
              </button>
            </header>
            <p className="text-xs text-ink-faint mb-3 font-body leading-relaxed">
              Required to view the <span className="text-ink-soft font-semibold">{revealFor.name}</span> key
              ({revealFor.key_prefix}…).
            </p>
            {revealedKey ? (
              <div>
                <div className="flex items-center gap-2">
                  <code className="well flex-1 min-w-0 text-[14px] px-3 py-2 text-eepy-sage break-all font-console leading-snug">
                    {revealedKey}
                  </code>
                  <button onClick={copyRevealed} className="btn-icon shrink-0" title="Copy key">
                    {copiedRevealed ? <Check size={16} className="text-eepy-sage" /> : <Copy size={16} />}
                  </button>
                </div>
                <p className="text-[11px] text-ink-dim mt-3 font-body leading-relaxed">
                  Stored encrypted on the server - you can re-view it any time with your password.
                </p>
              </div>
            ) : (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  submitReveal();
                }}
              >
                <input
                  type="password"
                  value={revealPassword}
                  onChange={(e) => setRevealPassword(e.target.value)}
                  autoFocus
                  placeholder="Account password"
                  className="input-pixel w-full"
                />
                {revealError && (
                  <p className="text-xs text-eepy-ember mt-2 font-body">{revealError}</p>
                )}
                <button
                  type="submit"
                  disabled={revealBusy || !revealPassword}
                  className="btn btn-blush w-full py-2.5 text-xs flex items-center justify-center gap-2 mt-3"
                >
                  {revealBusy ? (
                    <>
                      <Loader2 size={15} className="animate-spin" /> Revealing...
                    </>
                  ) : (
                    <>
                      <Eye size={15} /> View key
                    </>
                  )}
                </button>
              </form>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
