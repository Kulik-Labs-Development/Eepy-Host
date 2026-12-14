'use client';

// Shared content for the two MCP nav sections (see app/dashboard/servers/):
//   - mode "mine":    /dashboard/servers         -> your active connections, one
//                    card per INSTANCE grouped per integration. The rendering
//                    lives in MyMcpServersSections (multi-instance cards, per-card
//                    discovery, collapsible stats); this file owns the fetches.
//   - mode "library": /dashboard/servers/library -> the browsable, searchable
//                    catalog of admin-approved templates. "Connect" opens a
//                    schema-driven wizard that stores credentials (encrypted
//                    at rest). The manual Tool Discovery panel is gone: capture
//                    happens at connect (auto-discovery, per connection) and the
//                    operator lever is the superuser discover route's refresh flag.
//
// NOTE: the Open WebUI tool-server setup lives on the Overview page
// (/dashboard) - these sections are purely integrations in/out.

import { useCallback, useEffect, useMemo, useState } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import {
  Loader2,
  PlugZap,
  Check,
  ShieldCheck,
  Search,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { Template, authHeaders, templateIcon } from '@/lib/mcp';
import MCPConnectionWizard from '@/src/components/MCPConnectionWizard';
import MyMcpServersSections, { type MyConfig } from '@/src/components/MyMcpServersSections';


interface Props {
  mode: 'mine' | 'library';
}

export default function MCPServersPanel({ mode }: Props) {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [configs, setConfigs] = useState<MyConfig[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [wizardTemplate, setWizardTemplate] = useState<Template | null>(null);

  // Search box for the (potentially long) integration library.
  const [search, setSearch] = useState('');


  const filteredTemplates = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return templates;
    return templates.filter((t) =>
      [t.name, t.description, t.id, t.config_schema?.category || ''].join(' ').toLowerCase().includes(q)
    );
  }, [templates, search]);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [tplRes, cfgRes] = await Promise.all([
        fetch(`${getApiUrl()}/api/mcp/templates/list`, { headers: authHeaders(), cache: 'no-store' }),
        fetch(`${getApiUrl()}/api/mcp/config/list`, { headers: authHeaders(), cache: 'no-store' }),
      ]);
      if (tplRes.status === 401 || cfgRes.status === 401) {
        setError('Session expired. Please sign in again.');
        setLoading(false);
        return;
      }
      if (!tplRes.ok) throw new Error(`Library backend returned ${tplRes.status}`);
      const tplData = await tplRes.json();
      setTemplates(Array.isArray(tplData) ? tplData : tplData.templates || []);

      // Configs are optional (200 or 404-ish is fine).
      if (cfgRes.ok) {
        const cfgData = await cfgRes.json();
        setConfigs(Array.isArray(cfgData) ? cfgData : cfgData.configs || []);
      }
    } catch (err) {
      console.error('MCP load error:', err instanceof Error ? err.message : String(err));
      setError('Could not reach the MCP backend. Is the API service running?');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);


  const title = mode === 'library' ? 'MCP Library' : 'My MCP Servers';
  const subtitle =
    mode === 'library'
      ? 'Admin-approved integrations. Credentials encrypted at rest.'
      : 'Your active connections. Credentials encrypted at rest.';

  return (
    <div className="space-y-8 max-w-6xl mx-auto">
      <header className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4 mb-2">
        <div>
          <h2 className="font-pixel font-bold text-2xl sm:text-3xl text-ink text-px-sm">
            {title}
            {mode === 'library' && !loading && (
              <span className="text-base font-normal text-ink-dim"> ({templates.length})</span>
            )}
          </h2>
          <p className="text-ink-dim font-body text-sm mt-1 flex items-center gap-1.5">
            <ShieldCheck size={14} className="text-eepy-sage shrink-0" />
            {subtitle}
          </p>
        </div>
        <button
          onClick={refresh}
          className="btn btn-ghost px-4 py-2 text-sm shrink-0 self-start sm:self-auto"
        >
          <PlugZap size={16} /> Refresh
        </button>
      </header>

      {error && (
        <div className="p-4 bg-eepy-ember/10 border-2 border-eepy-ember/50 text-eepy-ember text-sm font-body flex items-center justify-between">
          <span>{error}</span>
          <button onClick={refresh} className="text-ink-soft hover:text-ink text-xs underline font-body">
            Retry
          </button>
        </div>
      )}

      {/* mode "mine" keeps its own loading state so a Refresh never unmounts the
          section (the per-instance stats open/closed state lives there). */}
      {loading && mode !== 'mine' ? (
        <div className="flex items-center justify-center py-24 text-ink-faint">
          <Loader2 className="animate-spin mr-3" size={20} />
          <span className="font-pixel font-bold">Loading integrations...</span>
        </div>
      ) : mode === 'library' ? (
        <>
          {/* Integration Library (browsable catalog, filtered) */}
          <section>
            {templates.length > 0 && (
              <div className="flex justify-end mb-4">
                <div className="relative w-full sm:w-72">
                  <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                  <input
                    type="text"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder={`Search ${templates.length} integrations...`}
                    className="input-pixel pl-9 py-2.5 text-sm"
                  />
                </div>
              </div>
            )}
            {templates.length === 0 ? (
              <div className="panel p-8 text-center text-ink-dim font-body text-sm italic">
                No approved integrations yet. Check back soon.
              </div>
            ) : filteredTemplates.length === 0 ? (
              <div className="panel p-8 text-center text-ink-dim font-body text-sm italic">
                No integrations match &ldquo;{search}&rdquo;.
              </div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-5">
                {filteredTemplates.map((template) => {
                  const isConnected = configs.some((c) => c.template_name === template.id);
                  const icon = templateIcon(template.id);
                  const infoHref = `/dashboard/servers/library/${template.id}`;
                  // Premium = a sidecar of ours runs for this integration (the
                  // backend's hosted flag is mcp-server WITH a url, so the
                  // complement is exactly the sidecar class).
                  const premium = template.runtime === 'mcp-server' && !template.hosted;
                  return (
                    <div
                      key={template.id}
                      className="panel pixel-caps lift p-4 relative overflow-hidden [--cap:theme('colors.eepy.blush')] hover:border-eepy-blush/60 flex flex-col"
                    >
                      {premium && (
                        <div className="absolute top-0 right-0 w-28 h-28 overflow-hidden pointer-events-none" aria-hidden="true">
                          <div className="absolute top-[18px] right-[-38px] rotate-45 bg-eepy-amber text-night-deep font-pixel text-[10px] font-bold tracking-[0.14em] text-center w-[150px] py-1 shadow-pixel-sm">
                            Premium
                          </div>
                        </div>
                      )}
                      <div className="flex justify-between items-center mb-3">
                        <Link href={infoHref} className="well relative w-11 h-11 block" aria-label={`${template.name} details`}>
                          {icon ? (
                            <Image src={icon} alt="" fill sizes="44px" className="object-contain" />
                          ) : (
                            <span className="absolute inset-0 flex items-center justify-center text-ink-faint">
                              <PlugZap size={20} />
                            </span>
                          )}
                        </Link>
                        {template.config_schema?.category && (
                          <span className="chip">{template.config_schema.category}</span>
                        )}
                      </div>
                      <Link
                        href={infoHref}
                        className="font-pixel font-bold text-lg mb-4 text-eepy-sage hover:text-eepy-pink"
                      >
                        {template.name}
                      </Link>
                      <div className="mt-auto flex items-center gap-2 pt-1">
                        {isConnected ? (
                          <span className="chip chip-sage justify-center py-2 flex-1">
                            <Check size={14} /> Connected
                          </span>
                        ) : (
                          <button
                            onClick={() => setWizardTemplate(template)}
                            className="btn btn-blush py-2.5 text-sm flex-1"
                          >
                            Connect
                          </button>
                        )}
                        <Link href={infoHref} className="btn btn-ghost py-2.5 text-sm flex-1 justify-center">
                          Info
                        </Link>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

        </>
      ) : (
        /* My MCP Servers (active connections, one card per instance) */
        <MyMcpServersSections
          configs={configs}
          templates={templates}
          loading={loading}
          onChanged={refresh}
        />
      )}

      {wizardTemplate && (
        <MCPConnectionWizard
          templateId={wizardTemplate.id}
          templateName={wizardTemplate.name}
          schema={wizardTemplate.config_schema}
          authMode={wizardTemplate.auth_mode}
          onSuccess={() => {
            setWizardTemplate(null);
            refresh();
          }}
          onClose={() => setWizardTemplate(null)}
        />
      )}

    </div>
  );
}
