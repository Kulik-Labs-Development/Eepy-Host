'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import { useAuth } from '@/context/AuthContext';
import { Plug, PlugZap, Crown, Check, X } from 'lucide-react';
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

// The Active Connections card icons (per saved platform key; custom falls
// back to the Plug glyph in the card itself).
const PLATFORM_ICONS: Record<string, string> = {
  'open-webui': '/platform-icons/open-webui.png',
  gemini: '/platform-icons/googlegemini.png',
  opencode: '/platform-icons/opencode.png',
  'claude-desktop': '/platform-icons/anthropic.png',
  cursor: '/platform-icons/cursor.png',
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
  const [wizardOpen, setWizardOpen] = useState(false);
  // The user's connected platforms (the save-as-platform records) - the
  // Active Connections section renders one card per row.
  const [platforms, setPlatforms] = useState<PlatformConnection[]>([]);
  const [editingPlatform, setEditingPlatform] = useState<number | null>(null);
  const [editName, setEditName] = useState('');
  // The stats block's other three numbers: active API tokens (the
  // /api/mcp/api-keys fetch the rework had dropped) + the account-wide
  // 30-day call total (null = the fetch has not resolved yet).
  const [activeKeyCount, setActiveKeyCount] = useState(0);
  const [usageSummary, setUsageSummary] = useState<{
    calls: number;
    responses: number;
    errors: number;
    last_used: string | null;
  } | null>(null);

  // The Overview's focal layer: the Connect section, Active Connections,
  // the stats block, then the 3-card grid - one stagger wave on first
  // mount (play stays 1, so a re-render never replays it). The header is
  // chrome and never participates.
  const rootRef = useRef<HTMLDivElement>(null);
  useStaggerIn(rootRef, 1, 4);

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
        const list: { is_active: boolean }[] = Array.isArray(data) ? data : [];
        setActiveKeyCount(list.filter((k) => k.is_active).length);
      }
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

  const openPlatformFlow = (platform: string) => {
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

      {/* Active Connections (12-20 round 2): one card per completed setup
          wizard run - grows as platforms connect. Open = re-run that
          platform's flow (the troubleshoot path); Rename/Remove act on the
          record itself. */}
      <section data-stagger className="stagger panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.sage')]">
        <h3 className="font-pixel font-bold text-xl text-eepy-sage mb-1">Active Connections</h3>
        <p className="text-ink-faint font-body text-sm mb-5">
          The platforms you have connected Eepy Host to - open one any time to re-check its setup.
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
                    <span className="block text-[11px] text-ink-dim font-body mt-0.5">
                      connected {new Date(p.created_at).toLocaleDateString()}
                    </span>
                  </div>
                </div>
                <div className="flex items-center gap-2 mt-auto">
                  <button onClick={() => openPlatformFlow(p.platform)} className="btn btn-ghost px-3 py-1.5 text-xs">
                    Open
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
          <p className="font-pixel font-bold text-2xl text-ink">{activeKeyCount}</p>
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
          onOpenWebUI={() => { setWizardOpen(false); setFlow('openwebui'); }}
          onOpenMCP={(client) => { setWizardOpen(false); setMcpClient(client); setFlow('mcp'); }}
          onOpenGemini={() => { setWizardOpen(false); setFlow('gemini'); }}
          onOpenCustom={() => { setWizardOpen(false); setFlow('custom'); }}
        />
      )}

      {flow === 'openwebui' && (
        <OpenWebUIExportPanel
          onClose={() => {
            setFlow(null);
            loadConfigs();
            loadPlatforms();
          }}
          onSaved={() => {
            setFlow(null);
            loadPlatforms();
          }}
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
          onSaved={() => {
            setFlow(null);
            setMcpClient(null);
            loadPlatforms();
          }}
        />
      )}

      {flow === 'gemini' && (
        <GeminiOAuthPanel
          onClose={() => {
            setFlow(null);
          }}
          onSaved={() => {
            setFlow(null);
            loadPlatforms();
          }}
        />
      )}

      {flow === 'custom' && (
        <CustomPlatformPanel
          onClose={() => setFlow(null)}
          onSaved={() => {
            setFlow(null);
            loadPlatforms();
          }}
        />
      )}
    </div>
  );
}
