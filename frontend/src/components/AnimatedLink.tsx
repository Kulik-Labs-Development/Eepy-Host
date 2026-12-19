'use client';

// next/link with the ANIMATION-standard view transition (240ms exit /
// 300ms enter, 10px slide on the named content root). The click is
// intercepted and the router.push is run inside
// document.startViewTransition, so the browser captures the destination
// page as the transition's "new" state. Modifier clicks (new tab, middle
// click, ...) keep the browser's native behavior untouched; under reduced
// motion or without API support the link simply navigates (graceful =
// instant nav).
//
// Strict-mode-safe on purpose: this is a click handler, not an effect —
// React 19's dev double-invoke cannot double-fire it.

import React from 'react';
import Link from 'next/link';
import { useViewTransition } from '@/src/lib/useViewTransition';

type LinkProps = Omit<React.ComponentPropsWithoutRef<typeof Link>, 'href'> & {
  href: string;
};

export default function AnimatedLink({ href, onClick, ...rest }: LinkProps) {
  const transition = useViewTransition();

  return (
    <Link
      {...rest}
      href={href}
      onClick={(e) => {
        onClick?.(e);
        // Let the browser do its own thing for anything that is not a plain
        // left-click on this tab.
        if (
          e.defaultPrevented ||
          e.button !== 0 ||
          e.metaKey ||
          e.ctrlKey ||
          e.shiftKey ||
          e.altKey ||
          e.currentTarget.target === '_blank'
        ) {
          return;
        }
        e.preventDefault();
        transition(href);
      }}
    />
  );
}
