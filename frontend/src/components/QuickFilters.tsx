'use client';

// Quick Filters - the library's category facet (design J1, behind a button).
// The trigger sits with the search cluster and is CLOSED by default so the
// catalog stays uncluttered: clicking opens the chip window as a FULL-WIDTH
// band in the toolbar's own flow ("All" + one chip per category present in
// the current search results, each chip carrying its LIVE count, so the panel
// says what a click would yield before you click). The band fills the content
// width and wraps its chips, so it reads as part of the page on desktop and
// stacks cleanly on mobile (22:37 note: the old narrow floating popover
// did not fit the space). Single-select - clicking the active chip goes back
// to All. Esc and outside-click close it; the grid keeps filtering while the
// band is open, and the counts recompute from the typed search text.

import { useEffect, useRef, useState } from 'react';
import { Filter } from 'lucide-react';
import Reveal from '@/src/components/Reveal';

export interface CategoryCount {
  category: string; // the full config_schema.category string
  count: number; // live count under the typed search text
}

interface Props {
  categories: CategoryCount[]; // ordered by live count, then label
  selected: string | null; // full category string; null = All
  total: number; // search results before the category filter (the "All" count)
  resultCount: number; // cards actually on the grid under search + selected
  onSelect: (category: string | null) => void;
}

// "Support / Ticketing" -> "Support": the pre-slash segment is the short
// label, the FULL string rides the chip's title attribute (J1's convention).
function shortLabel(category: string): string {
  return category.split('/')[0].trim() || category;
}

// Chip look: the design system's .chip, switched to the pixel face and given
// the boxed console-font count (J1). Utilities sit over .chip's component
// layer, so nothing is re-derived.
function chipClasses(active: boolean): string {
  return [
    'chip cursor-pointer font-pixel font-bold normal-case tracking-normal',
    'text-[11.5px] px-2.5 py-1.5 gap-1.5',
    active
      ? 'bg-eepy-blush border-eepy-pink text-night-deep'
      : 'hover:border-eepy-blush hover:text-ink',
  ].join(' ');
}

function countClasses(active: boolean): string {
  return [
    'font-console normal-case text-[12px] leading-none px-1.5 py-0.5 bg-night-deep border-night-line',
    active ? 'text-eepy-blush' : 'text-ink-faint',
  ].join(' ');
}

export default function QuickFilters({ categories, selected, total, resultCount, onSelect }: Props) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  // Esc closes the window. Outside-click is handled by the document listener
  // below (NOT a full-screen catcher: the search box stays reachable while the
  // panel is open, which is the whole point of the live counts).
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onPointerDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onPointerDown);
    };
  }, [open]);

  if (categories.length === 0) return null;

  // Single-select: at most one filter is ever active (the badge reads 1).
  const activeCount = selected ? 1 : 0;

  const pick = (category: string) => onSelect(selected === category ? null : category);

  return (
    // display:contents lifts the button AND the open band into the toolbar
    // row's flex flow: the button stays beside the search, the band (w-full)
    // wraps onto its own full-width line - in-flow, so it never floats over
    // the cards.
    <div ref={rootRef} className="contents">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-haspopup="true"
        title="Filter the library by category"
        className={`btn btn-ghost shrink-0 px-3 py-2.5 text-[13px] ${
          open || activeCount ? 'border-eepy-blush text-ink' : ''
        }`}
      >
        <Filter size={14} />
        Quick Filters
        {/* 12-13 23:30: the badge reads the MATCHING-CARD count (what the
            grid shows), not the filter-state count - a number next to a grid
            you can count should equal what you count. Hidden while no filter
            is selected. */}
        {activeCount > 0 && (
          <span
            className="inline-flex items-center justify-center min-w-[18px] h-[18px] px-1 bg-eepy-blush border-2 border-eepy-pink text-night-deep font-pixel font-bold text-[10px] leading-none"
            title={`${resultCount} matching cards`}
          >
            {resultCount}
          </span>
        )}
      </button>

      {/* The chip band is a state reveal: the container resize is instant
          (in-flow, as always), the content fades + slides 6px, 200ms. */}
      {open && (
        <Reveal className="w-full">
          <div className="panel pixel-caps p-3 [--cap:theme('colors.eepy.blush')]">
          <div className="flex items-center gap-2 mb-2.5">
            <span className="font-pixel font-bold text-[12.5px] text-ink">Quick Filters</span>
            {activeCount > 0 && (
              <button
                type="button"
                onClick={() => onSelect(null)}
                className="ml-auto font-pixel font-bold text-[11px] text-eepy-blush hover:text-eepy-pink underline"
              >
                Clear
              </button>
            )}
          </div>
          <div className="well p-2 flex flex-wrap gap-1.5 max-h-[60vh] overflow-y-auto">
            <button type="button" onClick={() => onSelect(null)} aria-pressed={!selected} title="Every category" className={chipClasses(!selected)}>
              All
              <span className={countClasses(!selected)}>{total}</span>
            </button>
            {categories.map(({ category, count }) => (
              <button
                key={category}
                type="button"
                onClick={() => pick(category)}
                aria-pressed={selected === category}
                title={category}
                className={chipClasses(selected === category)}
              >
                {shortLabel(category)}
                <span className={countClasses(selected === category)}>{count}</span>
              </button>
            ))}
          </div>
          </div>
        </Reveal>
      )}
    </div>
  );
}