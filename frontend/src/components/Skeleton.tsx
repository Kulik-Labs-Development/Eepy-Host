'use client';

// Skeleton primitives (ANIMATION standard, pattern: loading skeleton).
// Content-sized blocks — one row per real row — so resolving the skeleton
// never shifts layout. `.skel` carries the pinned 1.2s opacity pulse and
// the night-raise/night-line surface pair (app/globals.css); callers add
// the same sizing classes the resolved row uses (w-11 h-11, h-4, flex-1...).

import type { CSSProperties } from 'react';

export function Skel({ className = '', style }: { className?: string; style?: CSSProperties }) {
  return (
    <div className={`skel ${className}`.trim()} style={style} aria-hidden="true" />
  );
}

// A thin text line: the default bar height for title/prose placeholders.
export function SkelLine({ className = '', width = '100%' }: { className?: string; width?: string }) {
  return (
    <div
      className={`skel h-3.5 ${className}`.trim()}
      style={{ width }}
      aria-hidden="true"
    />
  );
}
