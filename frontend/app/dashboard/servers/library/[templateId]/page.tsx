'use client';

// MCP Library template info page: app icon, title, full description, the
// upstream GitHub repo (author credit — anyone can audit the exact MCP
// server code Eepy runs), and the Connect action. Reached from each
// library card (icon, name, or the info button).

import { use, useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import AnimatedLink from '@/src/components/AnimatedLink';
import {
  ArrowLeft,
  Check,
  ExternalLink,
  PlugZap,
  ShieldCheck,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import {
  Template,
  authHeaders,
  descriptionWithoutNotice,
  exposureNotice,
  repoLabel,
  templateIcon,
} from '@/lib/mcp';
import Alert from '@/src/components/Alert';
import MCPConnectionWizard from '@/src/components/MCPConnectionWizard';
import TemplateBadges from '@/src/components/TemplateBadges';
import { Skel, SkelLine } from '@/src/components/Skeleton';
import { useStaggerIn } from '@/src/lib/useStaggerIn';

interface Props {
  params: Promise<{ templateId: string }>;
}

export default function MCPTemplateInfoPage({ params }: Props) {
  const { templateId } = use(params);

  const [template, setTemplate] = useState<Template | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [connected, setConnected] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);

  // The detail panel is the focal stagger layer: the wave plays once the
  // template resolves (staggerPlay bumps there) and never again - a data
  // change wins, per the standard.
  const rootRef = useRef<HTMLDivElement>(null);
  const [staggerPlay, setStaggerPlay] = useState(0);
  useStaggerIn(rootRef, staggerPlay, template ? 1 : 0);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [tplRes, cfgRes] = await Promise.all([
          fetch(`${getApiUrl()}/api/mcp/templates/list`, { headers: authHeaders(), cache: 'no-store' }),
          fetch(`${getApiUrl()}/api/mcp/config/list`, { headers: authHeaders(), cache: 'no-store' }),
        ]);
        if (cancelled) return;
        if (tplRes.status === 401) {
          setError('Session expired. Please sign in again.');
          return;
        }
        if (!tplRes.ok) throw new Error(`Library backend returned ${tplRes.status}`);
        const tplData = await tplRes.json();
        const list: Template[] = Array.isArray(tplData) ? tplData : tplData.templates || [];
        const found = list.find((t) => t.id === templateId);
        if (!found) {
          setError('This integration is not in the library (it may have been disabled or removed).');
          return;
        }
        setTemplate(found);
        setStaggerPlay((p) => p + 1);
        if (cfgRes.ok) {
          const cfgData = await cfgRes.json();
          const configs: { template_name: string; is_active: boolean }[] = Array.isArray(cfgData)
            ? cfgData
            : cfgData.configs || [];
          setConnected(configs.some((c) => c.template_name === templateId && c.is_active));
        }
      } catch {
        if (!cancelled) setError('Could not reach the MCP backend. Is the API service running?');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [templateId]);

  const icon = template ? templateIcon(template.id) : null;
  const repoUrl = template?.repo_url || null;
  const repo = repoLabel(repoUrl);
  // The seeded internet-exposure notice rides INSIDE the description; lift it
  // out so it renders as an alert card instead of muted help text, and never
  // twice (the prose slot keeps the rest of the description).
  const notice = exposureNotice(template?.description);
  const prose = descriptionWithoutNotice(template?.description);

  return (
    <div className="vt-main space-y-6 max-w-3xl mx-auto" ref={rootRef}>
      <AnimatedLink href="/dashboard/servers/library" className="btn btn-ghost px-4 py-2 text-sm">
        <ArrowLeft size={16} /> Back to MCP Library
      </AnimatedLink>

      {loading ? (
        /* Content-sized detail skeleton: the real panel's shape (80px icon
           well, title, chip row, prose lines, action row), so the resolve
           shifts nothing. */
        <div className="panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.blush')]" aria-hidden="true">
          <div className="flex flex-col sm:flex-row gap-5 sm:items-start mb-6">
            <Skel className="w-20 h-20 shrink-0" />
            <div className="flex-1 space-y-3 min-w-0">
              <Skel className="h-7 w-1/2" />
              <Skel className="h-7 w-32" />
              <SkelLine width="80%" />
            </div>
          </div>
          <SkelLine width="100%" className="mb-2" />
          <SkelLine width="55%" className="mb-6" />
          <div className="flex flex-col sm:flex-row sm:items-center items-stretch gap-3">
            <Skel className="h-10 w-36 shrink-0" />
            <SkelLine width="50%" />
          </div>
        </div>
      ) : error ? (
        <div className="panel p-6 text-ink-dim font-body text-sm">{error}</div>
      ) : (
        template && (
          <section data-stagger className="stagger panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.blush')]">
            <div className="flex flex-col sm:flex-row gap-5 sm:items-start mb-6">
              <div className="well relative w-20 h-20 shrink-0 p-1.5">
                {icon ? (
                  <Image src={icon} alt={template.name} fill sizes="80px" className="object-contain" />
                ) : (
                  <span className="absolute inset-0 flex items-center justify-center text-ink-faint">
                    <PlugZap size={32} />
                  </span>
                )}
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-3 flex-wrap">
                  <h2 className="font-pixel font-bold text-2xl text-ink text-px-sm">{template.name}</h2>
                  <TemplateBadges
                    isCertified={!!template.is_certified}
                    premium={template.runtime === 'mcp-server' && !template.hosted}
                  />
                </div>
                {template.config_schema?.category && (
                  <div className="mt-2">
                    <span className="chip">{template.config_schema.category}</span>
                  </div>
                )}
                {repo && repoUrl && (
                  <p className="mt-3 text-sm font-body text-ink-dim leading-relaxed">
                    MCP server by{' '}
                    <a
                      href={repoUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-eepy-sage underline hover:text-eepy-pink"
                    >
                      {repo}
                    </a>{' '}
                    <ExternalLink size={12} className="inline text-ink-faint" />
                    <span className="text-ink-faint">
                      {' '}
                      &mdash; open source; audit the exact code Eepy runs.
                    </span>
                  </p>
                )}
              </div>
            </div>

            {notice && (
              <Alert tone="warning" className={prose ? 'mb-4' : 'mb-6'}>
                {notice}
              </Alert>
            )}
            {prose && (
              <p className="text-ink-soft font-body text-sm sm:text-base leading-relaxed mb-6">{prose}</p>
            )}

            <div className="flex flex-col sm:flex-row sm:items-center items-stretch gap-3">
              {connected ? (
                <>
                  <span className="chip chip-sage justify-center py-2">
                    <Check size={14} /> Connected
                  </span>
                  <AnimatedLink href="/dashboard/servers" className="btn btn-ghost px-4 py-2 text-sm">
                    Manage in My MCP Servers
                  </AnimatedLink>
                </>
              ) : (
                <button onClick={() => setWizardOpen(true)} className="btn btn-blush px-6 py-2.5 text-sm">
                  <PlugZap size={16} /> Connect
                </button>
              )}
              <p className="text-xs font-body text-ink-dim flex items-center gap-1.5">
                <ShieldCheck size={13} className="text-eepy-sage shrink-0" />
                Credentials are encrypted at rest and only ever sent to the service itself.
              </p>
            </div>
          </section>
        )
      )}

      {template && wizardOpen && (
        <MCPConnectionWizard
          templateId={template.id}
          templateName={template.name}
          schema={template.config_schema}
          notice={notice}
          onSuccess={() => {
            setWizardOpen(false);
            setConnected(true);
          }}
          onClose={() => setWizardOpen(false)}
        />
      )}
    </div>
  );
}
