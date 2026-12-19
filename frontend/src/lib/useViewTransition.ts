'use client';

// View transitions for dashboard routes (ANIMATION standard: 240ms exit /
// 300ms enter, 10px slide, cozy curve — the keyframes live in
// app/globals.css under ::view-transition-*).
//
// Mechanism: the browser's View Transitions API (document.startViewTransition)
// run around a Next router.push. The callback's returned promise is awaited
// before the "new" state is captured, so the destination page is committed
// INSIDE the transition and the named content root (.vt-main,
// view-transition-name: eepy-main) is what animates; the persistent shell
// (sidebar, starfield backdrop, scanlines) stays static in the root
// snapshots.
//
// Degradation — the standard's restraint rules 3 + 4, and the phase's
// "graceful = instant nav" bar:
//   - no document.startViewTransition (older browsers) -> plain nav;
//   - prefers-reduced-motion: reduce -> plain nav, read at CLICK time so a
//     live OS-level toggle is honoured without a state subscription;
//   - zero breakage either way: the destination is the same, only the
//     animation is skipped.
import { useCallback } from 'react';
import { useRouter } from 'next/navigation';

/** True when the user has asked the OS/browser for reduced motion (read at
 *  call time — never cached). Shared by every JS-gated motion site. */
export function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

/**
 * Run `update` inside a document view transition when the browser supports
 * it and reduced motion is not on; otherwise run it plain. Kick off the
 * state change INSIDE the callback and return its promise (router.push/
 * replace return one) — the browser waits for it before snapshotting the
 * new state.
 */
export function withViewTransition(update: () => unknown): void {
  const doc = typeof document === 'undefined' ? null : document;
  if (!doc || typeof doc.startViewTransition !== 'function' || prefersReducedMotion()) {
    update();
    return;
  }
  // finished rejects only if the update itself throws; the router's own
  // error handling covers navigation failures.
  void doc.startViewTransition(() => update());
}

/**
 * Dashboard route navigation with the standard's view enter/exit. Use this
 * (or withViewTransition directly) for every client-side navigation that
 * should animate; plain router.push stays for the flows the standard
 * leaves unanimated (logout, the signed-out guard redirect).
 */
export function useViewTransition() {
  const router = useRouter();
  return useCallback(
    (href: string) => {
      withViewTransition(() => router.push(href));
    },
    [router]
  );
}
