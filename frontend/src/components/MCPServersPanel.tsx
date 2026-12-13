'use client';

// Shared content for the two MCP nav sections (see app/dashboard/servers/):
//   - mode "mine":    /dashboard/servers         -> your active connections, one
//                    card per INSTANCE grouped per integration. The rendering
//                    lives in MyMcpServersSections (multi-instance cards, per-card
//                    discovery, collapsible stats); this file owns the fetches.
//   - mode "library": /dashboard/servers/library -> the browsable, searchable
//                    catalog of admin-approved templates. "Connect" opens a
//                    schema-driven wizard that stores credentials (encrypted
//                    at rest). Superusers additionally get the Tool Discovery
//                    panel (captures real tools/list schemas per template).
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
  Radar,
  Info,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { useAuth } from '@/context/AuthContext';
import { Template, authHeaders, templateIcon } from '@/lib/mcp';
import MCPConnectionWizard from '@/src/components/MCPConnectionWizard';
import MyMcpServersSections, { type MyConfig } from '@/src/components/MyMcpServersSections';

interface DiscoveryRow {
  id: string;
  name: string;
  runtime: string;
  tool_count: number;
  tools_discovered_at: string | null;
}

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

  // Superuser-only Tool Discovery: captures each integration's real tool
  // schemas (tools/list) so the unified OpenAPI spec is typed. Without it a
  // template serves name-only untyped tools and Open WebUI cannot pass
  // arguments to them (upstream 'Field required').
  const { user } = useAuth();
  const isSuperuser = user?.role === 'superuser';
  const [discovery, setDiscovery] = useState<DiscoveryRow[]>([]);
  const [discoveringId, setDiscoveringId] = useState<string | null>(null);
  const [discoveryResults, setDiscoveryResults] = useState<Record<string, { status: string; detail: string }>>({});

  const loadDiscovery = useCallback(async () => {
    if (!isSuperuser) return;
    try {
      const res = await fetch(`${getApiUrl()}/superuser/mcp/templates`, { headers: authHeaders(), cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        setDiscovery(Array.isArray(data) ? data : []);
      }
    } catch {
      // Non-fatal: the section simply stays empty.
    }
  }, [isSuperuser]);

  const runDiscover = useCallback(
    async (templateId: string) => {
      setDiscoveringId(templateId);
      setDiscoveryResults((prev) => ({
        ...prev,
        [templateId]: { status: 'running', detail: 'Contacting the integration sidecar (tools/list)...' },
      }));
      try {
        const res = await fetch(`${getApiUrl()}/superuser/mcp/templates/${templateId}/discover`, {
          method: 'POST',
          headers: authHeaders(),
        });
        const data = await res.json().catch(() => ({}));
        setDiscoveryResults((prev) => ({
          ...prev,
          [templateId]: res.ok
            ? {
                status: 'ok',
                detail: `Discovered ${data.tool_count ?? 0} tools. Re-import the Open WebUI tool server to pick up the new schemas.`,
              }
            : { status: 'failed', detail: data.detail || `HTTP ${res.status}` },
        }));
        if (res.ok) await loadDiscovery();
      } catch {
        setDiscoveryResults((prev) => ({ ...prev, [templateId]: { status: 'failed', detail: 'Could not reach the backend.' } }));
      } finally {
        setDiscoveringId(null);
      }
    },
    [loadDiscovery]
  );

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

  // The discovery state (superuser) is only shown in the library section -
  // load it there on mount so the panel is current without a prior run.
  useEffect(() => {
    if (mode === 'library') loadDiscovery();
  }, [mode, loadDiscovery]);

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
                  return (
                    <div
                      key={template.id}
                      className="panel pixel-caps lift p-4 [--cap:theme('colors.eepy.blush')] hover:border-eepy-blush/60 flex flex-col"
                    >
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
                        <div className="flex items-center gap-1.5">
                          {template.config_schema?.category && (
                            <span className="chip">{template.config_schema.category}</span>
                          )}
                          <Link href={infoHref} className="btn-icon" title="Integration details">
                            <Info size={15} />
                          </Link>
                        </div>
                      </div>
                      <Link
                        href={infoHref}
                        className="font-pixel font-bold text-lg mb-4 text-eepy-sage hover:text-eepy-pink"
                      >
                        {template.name}
                      </Link>
                      {isConnected ? (
                        <div className="w-full chip chip-sage justify-center py-2">
                          <Check size={14} /> Connected
                        </div>
                      ) : (
                        <button
                          onClick={() => setWizardTemplate(template)}
                          className="btn btn-blush w-full py-2.5 text-sm"
                        >
                          Connect
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* Tool Discovery (superuser only) */}
          {isSuperuser && (
            <section className="panel pixel-caps p-4 sm:p-6 md:p-8 [--cap:theme('colors.eepy.amber')]">
              <h3 className="font-pixel font-bold text-xl mb-2 flex items-center gap-2.5 text-ink">
                <Radar size={20} className="text-eepy-amber" /> Tool Discovery
                <span className="chip chip-amber text-[11px]">superuser</span>
              </h3>
              <p className="text-ink-dim font-body text-xs mb-5 leading-relaxed">
                Captures each integration&apos;s real tool schemas from its upstream server
                (tools/list) using YOUR OWN stored connection to it. The Open WebUI spec is
                built from this data &mdash; a template at 0 tools serves UNTYPED tools, so
                Open WebUI cannot pass arguments to them. Re-run whenever the upstream
                integration changes.
              </p>
              {discovery.length === 0 ? (
                <p className="text-ink-faint font-body text-sm italic">No approved templates found.</p>
              ) : (
                <div className="space-y-3">
                  {discovery.map((t) => {
                    const result = discoveryResults[t.id];
                    const runnable = t.runtime === 'mcp-server';
                    return (
                      <div key={t.id} className="card p-4">
                        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                          <div className="min-w-0">
                            <p className="font-pixel font-bold text-ink truncate">{t.name}</p>
                            <p className="text-[13px] text-ink-dim font-console truncate">
                              {t.id}
                              {t.tool_count > 0
                                ? ` · ${t.tool_count} tools discovered` +
                                  (t.tools_discovered_at
                                    ? ` · ${new Date(t.tools_discovered_at).toLocaleString()}`
                                    : '')
                                : ' · NO schemas discovered — Open WebUI tools will be UNTYPED'}
                            </p>
                          </div>
                          <div className="flex items-center gap-2 shrink-0">
                            {t.tool_count === 0 && runnable && (
                              <span className="chip chip-ember text-[11px]">needs discovery</span>
                            )}
                            <button
                              onClick={() => runDiscover(t.id)}
                              disabled={discoveringId !== null || !runnable}
                              className="btn btn-amber px-3 py-2 text-xs flex items-center gap-1.5"
                            >
                              {discoveringId === t.id ? (
                                <Loader2 size={14} className="animate-spin" />
                              ) : (
                                <Radar size={14} />
                              )}
                              {discoveringId === t.id ? 'Discovering...' : 'Discover tools'}
                            </button>
                          </div>
                        </div>
                        {result && (
                          <p
                            className={`text-sm mt-3 p-2.5 font-body border-l-4 ${
                              result.status === 'ok'
                                ? 'text-eepy-sage border-eepy-sage bg-eepy-sage/5'
                                : 'text-eepy-ember border-eepy-ember bg-eepy-ember/5'
                            }`}
                          >
                            {result.detail}
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          )}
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
