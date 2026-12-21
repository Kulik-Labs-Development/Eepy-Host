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
// A data change that lands MID-WAVE (typing in the search box within the
// first ~540ms of a load) cancels the wave's settle timer via the effect
// cleanup. The no-wave path therefore settles EVERY item that is not
// already .stagger-done — a mid-wave item still carries its inline
// transition-delay (up to 240ms) and the 200ms stagger transition, and left
// alone it would answer hover lifts with a delayed transition until the
// next explicit wave. (The standard's restraint rule 4: motion must never
// tax input feedback.)
//
// The wave's DOM writes are deferred to the first animation frame, and the
// play value is booked THERE. An aborted run (Strict Mode's double effect,
// a same-frame re-render) leaves the items untouched and the bump
// unbooked, so the next run still plays it — under reactStrictMode the
// wave plays on the second run, never twice, and dev matches prod.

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
    // Zero items: nothing to wave or settle, and the play value must NOT be
    // booked — a bump that lands while the scope is empty still plays when
    // the items arrive (the panels bump play in the same commit as the data,
    // but a slower second fetch can split that apart).
    if (items.length === 0) return;

    const playChanged = play !== lastPlay.current;

    const settle = (el: HTMLElement) => {
      el.style.transitionDelay = '';
      el.classList.remove('stagger-in');
      el.classList.add('stagger-done');
    };

    // No wave (play unchanged, or reduced motion): settle everything that
    // is not already settled — fresh mounts AND items caught mid-wave by a
    // data change (see the file header). Items on .stagger-done are left
    // exactly as they are.
    if (!playChanged || prefersReducedMotion()) {
      for (const el of items) {
        if (!el.classList.contains('stagger-done')) settle(el);
      }
      return;
    }

    // Wave: book the play value and reset the items (hidden, per-item
    // delays) on the FIRST frame; reveal (.stagger-in) on the second — the
    // frame gap is what makes the transition play. Then settle (clears the
    // delays). If this run is aborted before the first frame, nothing was
    // touched and the bump was not booked: the next run plays it.
    let r2 = 0;
    let timer = 0;
    const r1 = requestAnimationFrame(() => {
      lastPlay.current = play;
      items.forEach((el, i) => {
        el.classList.remove('stagger-in', 'stagger-done');
        el.style.transitionDelay = `${Math.min(i * STAGGER_MS, STAGGER_CAP_MS)}ms`;
      });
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
