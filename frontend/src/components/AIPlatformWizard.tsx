'use client';

// Eepy Host setup wizard (12-20, the Overview's single Connect button): a
// platform PICKER. "Custom AI Platform" leads (the escape hatch for
// platforms Eepy has no built-in flow for - a user's own harness, a client
// not on the list), then the built-in platforms. Choosing a platform hands
// off to that platform's setup flow (the Open WebUI tool-server panel, the
// shared MCP-client panel, the Gemini / OAuth-client note, or the custom
// panel); every flow ends in the save-as-platform step. The wizard itself
// holds no state and can be run as many times as you like.

import Image from 'next/image';
import { X, Plug } from 'lucide-react';
import { useModalPhase } from '@/src/components/Reveal';

// The MCP clients the shared AIPlatformConnectorPanel can be opened for -
// one wizard card per client, all riding the same key + endpoint flow.
export type McpClientKey = 'opencode' | 'claude-desktop' | 'cursor';

interface Props {
  onClose: () => void;
  onOpenWebUI: () => void;
  onOpenMCP: (client: McpClientKey) => void;
  onOpenGemini: () => void;
  onOpenCustom: () => void;
}

interface Target {
  key: string;
  icon?: string;
  name: string;
  blurb: string;
}

const TARGETS: Target[] = [
  {
    key: 'custom',
    name: 'Custom AI Platform',
    blurb:
      'Your own harness or any platform not on the list - connect it through the Eepy endpoint with an API key or the OAuth handshake.',
  },
  {
    key: 'open-webui',
    icon: '/platform-icons/open-webui.png',
    name: 'Open WebUI',
    blurb:
      'Open WebUI\u2019s Tool Server connector imports Eepy\u2019s OpenAPI spec - one connection for every Eepy tool, now and later.',
  },
  {
    key: 'gemini',
    icon: '/platform-icons/googlegemini.svg',
    name: 'Google Gemini',
    blurb: 'Gemini connects from the bare URL - it runs the OAuth handshake, you sign in and approve.',
  },
  {
    key: 'opencode',
    icon: '/platform-icons/opencode.png',
    name: 'Opencode',
    blurb: 'opencode.json points at the Eepy MCP endpoint with an Eepy API key - every Eepy tool appears in the agent.',
  },
  {
    key: 'claude-desktop',
    icon: '/platform-icons/anthropic.svg',
    name: 'Claude Desktop',
    blurb: 'claude_desktop_config.json points at the Eepy MCP endpoint with an Eepy API key.',
  },
  {
    key: 'cursor',
    icon: '/platform-icons/cursor.svg',
    name: 'Cursor',
    blurb: '.cursor/mcp.json points at the Eepy MCP endpoint with an Eepy API key.',
  },
];

export default function AIPlatformWizard({ onClose, onOpenWebUI, onOpenMCP, onOpenGemini, onOpenCustom }: Props) {
  // Modal view enter/exit (300ms in / 240ms out, ANIMATION standard).
  const { phase, handleClose } = useModalPhase();

  const open = (key: string) => {
    if (key === 'custom') onOpenCustom();
    else if (key === 'open-webui') onOpenWebUI();
    else if (key === 'gemini') onOpenGemini();
    else onOpenMCP(key as McpClientKey);
  };

  return (
    <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
      <div className={`panel pixel-caps border-eepy-lilac/60 p-4 sm:p-6 max-w-xl w-full relative shadow-pixel-lg [--cap:theme('colors.eepy.lilac')] vt-modal-${phase} max-h-[92vh] overflow-y-auto`}>
        <header className="flex items-center justify-between mb-5 pb-4 border-b-2 border-night-line gap-3">
          <div>
            <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
              <Plug className="text-eepy-lilac" size={18} /> Connect Eepy Host to your AI provider
            </h2>
            <p className="text-xs text-ink-dim mt-1.5 font-body">
              Pick the platform you are connecting - the setup flow walks its steps and ends by saving it to your
              active connections. You can run this as many times as you like.
            </p>
          </div>
          <button onClick={() => handleClose(onClose)} className="btn-icon shrink-0" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        <div className="space-y-3">
          {TARGETS.map((t) => (
            <button
              key={t.key}
              onClick={() => open(t.key)}
              className="card w-full p-3.5 flex items-center gap-3.5 text-left hover:border-eepy-blush/70 group"
            >
              {t.icon ? (
                <span className="marquee-badge shrink-0">
                  <Image src={t.icon} alt="" width={26} height={26} />
                </span>
              ) : (
                <span className="marquee-badge shrink-0 flex items-center justify-center text-eepy-cream">
                  <Plug size={20} />
                </span>
              )}
              <span className="min-w-0 flex-1">
                <span className="block font-pixel font-bold text-sm text-ink">{t.name}</span>
                <span className="block text-xs text-ink-dim font-body mt-1 leading-relaxed">{t.blurb}</span>
              </span>
              <span className="text-ink-dim group-hover:text-eepy-blush font-console text-[11px] shrink-0">
                Set up &rarr;
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
