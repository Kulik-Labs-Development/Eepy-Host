'use client';

// Grid stagger (ANIMATION standard): 24ms/item fade + 8px rise, capped at
// 240ms total delay — a React-effect-shaped port of the mock's staggerIn().
//
// Items carry `data-stagger` + the .stagger class. The wave plays when
// `play` CHANGES (first load, explicit Refresh) and resets every item in
// scope first; a data-only re-render (search/filter change, poll) never
// bumps `play` and therefore never re-staggers — already-shown items keep
// their .stagger-done class (React leaves a stable className string
// untouched between renders) and any fresh mount settles instantly.
// Reduced motion settles everything instantly. The per-item inline
// transition-delay is cleared after cap + 300ms so later hover transitions
// are unaffected (the mock's behavior).
//
// Dev note: under Strict Mode the effect's first (aborted) run is cleaned
// up, so the wave plays on the second run — never twice.

import { useEffect, useRef, type RefObject } from 'react';
import { prefersReducedMotion } from '@/src/lib/useViewTransition';

const STAGGER_MS = 24;
const STAGGER_CAP_MS = 240;
// The mock clears the inline delays 300ms after the cap; the item is
// already fully settled (200ms transition) by then.
const CLEAR_AFTER_MS = STAGGER_CAP_MS + 300;

export function useStaggerIn(
  scope: RefObject<HTMLElement | null>,
  play: number,
  itemCount: number
): void {
  const lastPlay = useRef(-1);

  useEffect(() => {
    const root = scope.current;
    if (!root) return;
    const items = Array.from(root.querySelectorAll<HTMLElement>('[data-stagger]'));
    const playChanged = play !== lastPlay.current;
    lastPlay.current = play;
    if (items.length === 0) return;

    const isSettled = (el: HTMLElement) =>
      el.classList.contains('stagger-in') || el.classList.contains('stagger-done');

    const settle = (el: HTMLElement) => {
      el.style.transitionDelay = '';
      el.classList.remove('stagger-in');
      el.classList.add('stagger-done');
    };

    // No wave (play unchanged, or reduced motion): settle fresh items
    // instantly; leave anything already on screen alone.
    if (!playChanged || prefersReducedMotion()) {
      for (const el of items) {
        if (!isSettled(el)) settle(el);
      }
      return;
    }

    // Wave: reset while hidden, arm the per-item delays, play on the
    // double rAF, then settle (clears the delays).
    items.forEach((el, i) => {
      el.classList.remove('stagger-in', 'stagger-done');
      el.style.transitionDelay = `${Math.min(i * STAGGER_MS, STAGGER_CAP_MS)}ms`;
    });
    let r2 = 0;
    let timer = 0;
    const r1 = requestAnimationFrame(() => {
      r2 = requestAnimationFrame(() => {
        items.forEach((el) => el.classList.add('stagger-in'));
        timer = window.setTimeout(() => {
          items.forEach(settle);
        }, CLEAR_AFTER_MS);
      });
    });
    return () => {
      cancelAnimationFrame(r1);
      if (r2) cancelAnimationFrame(r2);
      if (timer) window.clearTimeout(timer);
    };
  }, [scope, play, itemCount]);
}
