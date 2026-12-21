'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import { useAuth } from '@/context/AuthContext';
import { Plug, PlugZap, Crown } from 'lucide-react';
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

// The Connect section's scrolling row: the platforms Eepy Host can be
// pointed at (12-20, Max's list). Official marks in /platform-icons; the
// single-color glyphs (simple-icons class) inherit the badge ink, the
// multicolor logos carry their own fills.
const PLATFORMS: { name: string; icon: string }[] = [
  { name: 'Google Gemini', icon: '/platform-icons/googlegemini.svg' },
  { name: 'Open WebUI', icon: '/platform-icons/open-webui.png' },
  { name: 'Anthropic', icon: '/platform-icons/anthropic.svg' },
  { name: 'OpenAI', icon: '/platform-icons/openai.svg' },
  { name: 'Bionic (LM Studio)', icon: '/platform-icons/bionic.svg' },
  { name: 'OpenClaw', icon: '/platform-icons/openclaw.png' },
  { name: 'Hermes Agent', icon: '/platform-icons/hermes.png' },
  { name: 'Cursor', icon: '/platform-icons/cursor.svg' },
  { name: 'Opencode', icon: '/platform-icons/opencode.png' },
  { name: 'Odysseus', icon: '/platform-icons/odysseus.png' },
  { name: 'Agent Zero', icon: '/platform-icons/agent-zero.svg' },
  { name: 'Pi', icon: '/platform-icons/pi.svg' },
  { name: 'Paperclip', icon: '/platform-icons/paperclip.svg' },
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

  // The Overview's focal layer: the Connect section, then the 3-card grid -
  // one stagger wave on first mount (play stays 1, so a re-render never
  // replays it). The header is chrome and never participates. (The stats
  // block lands between them in a later 12-20 beat.)
  const rootRef = useRef<HTMLDivElement>(null);
  useStaggerIn(rootRef, 1, 2);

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
      const cfgRes = await fetch(`${getApiUrl()}/api/mcp/config/list`, {
        headers: authHeaders(),
        cache: 'no-store',
      });
      if (cfgRes.ok) {
        const data = await cfgRes.json();
        const list: MyConfig[] = Array.isArray(data) ? data : data.configs || [];
        setActiveConfigs(list);
      }
    } catch {
      // Offline backend - keep last known state.
    }
  }, []);

  useEffect(() => {
    loadConfigs();
  }, [loadConfigs]);

  return (
    <div className="vt-main space-y-10 max-w-6xl mx-auto" ref={rootRef}>
      <header className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4 mb-8">
        <div>
          <h2 className="font-pixel font-bold text-2xl sm:text-3xl text-px-sm">
            Welcome back, <span className="text-eepy-blush">{displayName || user?.fullName || user?.username}</span>
          </h2>
          <p className="text-ink-dim font-console text-[15px] mt-1 flex items-center gap-2.5 flex-wrap">
            current role: {user?.role.toUpperCase()}
            {isPremium !== null && (
              <span className={`chip ${isPremium ? 'chip-amber' : ''} whitespace-nowrap`}>
                <span className={`led ${isPremium ? 'bg-eepy-amber' : 'bg-ink-dim'}`} />
                {isPremium && <Crown size={11} className="text-eepy-amber shrink-0" aria-hidden="true" />}
                subscription status: {isPremium ? 'premium' : 'free'}
              </span>
            )}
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
            {[0, 1].map((dup) => (
              <div key={dup} className="marquee-set" aria-hidden={dup === 1}>
                {PLATFORMS.map((p) => (
                  <span key={p.name} className="marquee-badge" title={p.name}>
                    <Image src={p.icon} alt={dup === 0 ? p.name : ''} width={26} height={26} />
                  </span>
                ))}
              </div>
            ))}
          </div>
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
          }}
          onSaved={() => {
            setFlow(null);
            loadConfigs();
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
          }}
          onSaved={() => {
            setFlow(null);
            setMcpClient(null);
            loadConfigs();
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
          }}
        />
      )}

      {flow === 'custom' && (
        <CustomPlatformPanel
          onClose={() => setFlow(null)}
          onSaved={() => {
            setFlow(null);
          }}
        />
      )}
    </div>
  );
}
