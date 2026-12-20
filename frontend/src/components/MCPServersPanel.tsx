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

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import {
  PlugZap,
  Check,
  ShieldCheck,
  Search,
} from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import { Template, authHeaders, exposureNotice, templateIcon } from '@/lib/mcp';
import MCPConnectionWizard from '@/src/components/MCPConnectionWizard';
import MyMcpServersSections, { type MyConfig } from '@/src/components/MyMcpServersSections';
import QuickFilters, { type CategoryCount } from '@/src/components/QuickFilters';
import Reveal from '@/src/components/Reveal';
import { Skel } from '@/src/components/Skeleton';
import { useStaggerIn } from '@/src/lib/useStaggerIn';


interface Props {
  mode: 'mine' | 'library';
}

export default function MCPServersPanel({ mode }: Props) {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [configs, setConfigs] = useState<MyConfig[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  // Grid stagger (ANIMATION standard): the wave replays on first load and on
  // an explicit Refresh (the button passes replay=true); a data-only change
  // (search/filter, the wizard's post-connect refresh) never re-staggers -
  // the standard says data wins.
  const gridRef = useRef<HTMLDivElement>(null);
  const [staggerPlay, setStaggerPlay] = useState(0);

  const [wizardTemplate, setWizardTemplate] = useState<Template | null>(null);

  // Search box for the (potentially long) integration library.
  const [search, setSearch] = useState('');

  // Quick Filters (library only): the selected category, null = All. The
  // chips live behind the Quick Filters button - see QuickFilters.tsx.
  const [category, setCategory] = useState<string | null>(null);

  const filteredTemplates = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return templates;
    return templates.filter((t) =>
      [t.name, t.description, t.id, t.config_schema?.category || ''].join(' ').toLowerCase().includes(q)
    );
  }, [templates, search]);

  // One chip per category PRESENT in the search results, ordered by live count
  // (then label): the panel says what a click would yield before you click.
  const categoryCounts = useMemo<CategoryCount[]>(() => {
    const counts = new Map<string, number>();
    for (const t of filteredTemplates) {
      const c = t.config_schema?.category;
      if (c) counts.set(c, (counts.get(c) || 0) + 1);
    }
    return Array.from(counts, ([name, count]) => ({ category: name, count })).sort(
      (a, b) => b.count - a.count || a.category.localeCompare(b.category)
    );
  }, [filteredTemplates]);

  // A search that drops the selected category falls back to All (J1).
  useEffect(() => {
    if (category && !filteredTemplates.some((t) => t.config_schema?.category === category)) {
      setCategory(null);
    }
  }, [filteredTemplates, category]);

  const visibleTemplates = useMemo(
    () =>
      category
        ? filteredTemplates.filter((t) => t.config_schema?.category === category)
        : filteredTemplates,
    [filteredTemplates, category]
  );

  // The library grid is the focal stagger layer: 24ms/item, capped at 240ms.
  useStaggerIn(gridRef, staggerPlay, visibleTemplates.length);

  const refresh = useCallback(async (replay = false) => {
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
      // The explicit Refresh (and the first load) replays the load-in wave;
      // a post-connect refresh is a data change and appears instantly.
      if (replay) setStaggerPlay((p) => p + 1);
    } catch (err) {
      console.error('MCP load error:', err instanceof Error ? err.message : String(err));
      setError('Could not reach the MCP backend. Is the API service running?');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh(true);
  }, [refresh]);


  const title = mode === 'library' ? 'MCP Library' : 'My MCP Servers';
  const subtitle =
    mode === 'library'
      ? 'Admin-approved integrations. Credentials encrypted at rest.'
      : 'Your active connections. Credentials encrypted at rest.';

  return (
    <div className="vt-main space-y-8 max-w-6xl mx-auto">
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
          onClick={() => refresh(true)}
          className="btn btn-ghost px-4 py-2 text-sm shrink-0 self-start sm:self-auto"
        >
          <PlugZap size={16} /> Refresh
        </button>
      </header>

      {mode === 'mine' && (
        <section className="panel p-4 sm:p-5" aria-label="Connect an OAuth-capable MCP client">
          <h3 className="font-pixel font-bold text-sm text-ink text-px-sm mb-1.5">
            Connect an OAuth-capable MCP client
          </h3>
          <p className="font-body text-sm text-ink-dim mb-3">
            In Gemini (or Claude Desktop, Cursor, or another OAuth-capable client), open the MCP
            server connection dialog and paste this URL into the MCP Server URL field. The client
            runs the OAuth handshake - you sign in to this account and approve the connection.
          </p>
          <code className="well block w-full min-w-0 text-[15px] px-3 py-2 text-eepy-sage break-all font-console leading-snug">
            {`${getApiUrl()}/api/mcp/mcp`}
          </code>
        </section>
      )}

      {error && (
        <Reveal className="p-4 bg-eepy-ember/10 border-2 border-eepy-ember/50 text-eepy-ember text-sm font-body flex items-center justify-between">
          <span>{error}</span>
          <button onClick={() => refresh(true)} className="text-ink-soft hover:text-ink text-xs underline font-body">
            Retry
          </button>
        </Reveal>
      )}

      {/* mode "mine" keeps its own loading state so a Refresh never unmounts the
          section (the per-instance stats open/closed state lives there). */}
      {loading && mode !== 'mine' ? (
        /* Content-sized skeleton: six cards in the real 3-col grid shape,
           one row per real card, so resolving shifts nothing. */
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-5" aria-hidden="true">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="panel pixel-caps p-4 relative overflow-hidden [--cap:theme('colors.eepy.blush')] flex flex-col">
              <div className="flex items-center gap-3 mb-2">
                <Skel className="w-11 h-11 shrink-0" />
                <Skel className="h-6 w-[70%]" />
              </div>
              <Skel className="h-7 w-28 self-start mb-3" />
              <div className="mt-auto flex items-center gap-2 pt-1">
                <Skel className="h-10 flex-1" />
                <Skel className="h-10 flex-1" />
              </div>
            </div>
          ))}
        </div>
      ) : mode === 'library' ? (
        <>
          {/* Integration Library (browsable catalog, filtered) */}
          <section>
            {/* Search cluster, LEFT-aligned so the box is not missed, with the
                Quick Filters trigger beside it (its chip window opens on click). */}
            {templates.length > 0 && (
              <div className="flex flex-wrap items-start gap-2.5 mb-4">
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
                <QuickFilters
                  categories={categoryCounts}
                  selected={category}
                  total={filteredTemplates.length}
                  resultCount={visibleTemplates.length}
                  onSelect={setCategory}
                />
              </div>
            )}
            {category && (
              <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 mb-3 font-console text-[13px] text-ink-dim">
                <span>
                  Showing {visibleTemplates.length} of {filteredTemplates.length} in {category}
                </span>
                <button
                  type="button"
                  onClick={() => setCategory(null)}
                  className="font-pixel font-bold text-[11px] text-eepy-blush hover:text-eepy-pink underline"
                >
                  Clear filter
                </button>
              </div>
            )}
            {templates.length === 0 ? (
              <div className="panel p-8 text-center text-ink-dim font-body text-sm italic">
                No approved integrations yet. Check back soon.
              </div>
            ) : visibleTemplates.length === 0 ? (
              <div className="panel p-8 text-center text-ink-dim font-body text-sm italic">
                No integrations match &ldquo;{search}&rdquo;.
              </div>
            ) : (
              <div ref={gridRef} className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-5">
                {visibleTemplates.map((template) => {
                  const icon = templateIcon(template.id);
                  const infoHref = `/dashboard/servers/library/${template.id}`;
                  // Premium = a sidecar of ours runs for this integration (the
                  // backend's hosted flag is mcp-server WITH a url, so the
                  // complement is exactly the sidecar class).
                  const premium = template.runtime === 'mcp-server' && !template.hosted;
                  return (
                    <div
                      key={template.id}
                      data-stagger
                      className="stagger panel pixel-caps lift p-4 relative overflow-hidden [--cap:theme('colors.eepy.blush')] hover:border-eepy-blush/60 flex flex-col"
                    >
                      {premium && (
                        <div className="absolute top-0 right-0 w-28 h-28 overflow-hidden pointer-events-none" aria-hidden="true">
                          <div className="absolute top-[18px] right-[-38px] rotate-45 bg-eepy-amber text-night-deep font-pixel text-[10px] font-bold tracking-[0.14em] text-center w-[150px] py-1 shadow-pixel-sm">
                            Premium
                          </div>
                        </div>
                      )}
                      <div className="flex items-center gap-3 mb-2">
                        <Link href={infoHref} className="well relative w-11 h-11 block shrink-0" aria-label={`${template.name} details`}>
                          {icon ? (
                            <Image src={icon} alt="" fill sizes="44px" className="object-contain" />
                          ) : (
                            <span className="absolute inset-0 flex items-center justify-center text-ink-faint">
                              <PlugZap size={20} />
                            </span>
                          )}
                        </Link>
                        <Link
                          href={infoHref}
                          className="font-pixel font-bold text-lg text-eepy-sage hover:text-eepy-pink truncate"
                        >
                          {template.name}
                        </Link>
                      </div>
                      {template.config_schema?.category && (
                        <span className="chip mb-3 self-start">{template.config_schema.category}</span>
                      )}
                      <div className="mt-auto flex items-center gap-2 pt-1">
                        <button
                          onClick={() => setWizardTemplate(template)}
                          className="btn btn-blush py-2.5 text-sm flex-1"
                        >
                          Connect
                        </button>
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
          staggerPlay={staggerPlay}
          onChanged={refresh}
        />
      )}

      {wizardTemplate && (
        <MCPConnectionWizard
          templateId={wizardTemplate.id}
          templateName={wizardTemplate.name}
          schema={wizardTemplate.config_schema}
          authMode={wizardTemplate.auth_mode}
          notice={exposureNotice(wizardTemplate.description)}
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
