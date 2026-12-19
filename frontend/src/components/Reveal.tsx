'use client';

// State reveals + modal enter/exit (ANIMATION standard).
//
// Reveal — the 200ms state reveal: the container resize is instant (the
// parent mounts/unmounts it), the content fades + slides 6px on the cozy
// curve. The double requestAnimationFrame arms the transition, exactly the
// mock's revealOpen(); close is an unmount, which is instant (the mock's
// behavior). Under prefers-reduced-motion the content simply appears.
//
// useModalPhase — the modal's view enter/exit (300ms enter / 240ms exit):
// the component stays mounted by its parent while the exit plays, then the
// parent unmounts it. Returns the phase string for the CSS classes
// (vt-modal-* on the panel, modal-veil-* on the overlay) and handleClose,
// which either unmounts straight away (reduced motion) or plays the 240ms
// exit first.

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { prefersReducedMotion } from '@/src/lib/useViewTransition';

// The exit duration, in step with --dur-view-out (240ms) in globals.css:
// the parent unmounts the modal the moment the exit animation completes.
const MODAL_EXIT_MS = 240;

export default function Reveal({ className = '', children }: { className?: string; children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (prefersReducedMotion()) {
      el.classList.add('reveal-in');
      return;
    }
    let r2 = 0;
    const r1 = requestAnimationFrame(() => {
      r2 = requestAnimationFrame(() => el.classList.add('reveal-in'));
    });
    return () => {
      cancelAnimationFrame(r1);
      if (r2) cancelAnimationFrame(r2);
    };
  }, []);

  return (
    <div ref={ref} className={`reveal ${className}`.trim()}>
      {children}
    </div>
  );
}

export type ModalPhase = 'pre' | 'in' | 'out';

export function useModalPhase(): { phase: ModalPhase; handleClose: (onClose: () => void) => void } {
  const [shown, setShown] = useState(false);
  const [closing, setClosing] = useState(false);
  const closingRef = useRef(false);

  // Enter: hidden on mount (vt-modal-pre), 300ms into place on the double
  // rAF; instant under reduced motion.
  useEffect(() => {
    if (prefersReducedMotion()) {
      setShown(true);
      return;
    }
    let r2 = 0;
    const r1 = requestAnimationFrame(() => {
      r2 = requestAnimationFrame(() => setShown(true));
    });
    return () => {
      cancelAnimationFrame(r1);
      if (r2) cancelAnimationFrame(r2);
    };
  }, []);

  const handleClose = useCallback((onClose: () => void) => {
    if (closingRef.current) return; // the exit is already playing
    if (prefersReducedMotion()) {
      onClose();
      return;
    }
    closingRef.current = true;
    setClosing(true);
    window.setTimeout(onClose, MODAL_EXIT_MS);
  }, []);

  return { phase: closing ? 'out' : shown ? 'in' : 'pre', handleClose };
}
