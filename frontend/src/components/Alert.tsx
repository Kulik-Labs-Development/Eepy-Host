'use client';

// The house alert / notice card: a colored, icon-bearing block built from the
// Retro Cozy tokens (eepy-amber = warn, eepy-ember = danger) instead of the
// muted help-text paragraphs. ONE component, reused on every surface a notice
// has to be read on (the template info page and the connection wizard today).
//
// NOT DISMISSIBLE on purpose: the design system's existing in-flow notices
// (the wizard's ember error block) carry no close affordance, and a security
// notice the user is allowed to click away is a notice they stop reading.
// Persistent is the house pattern here, so it stays persistent.

import type { ReactNode } from 'react';
import { AlertTriangle, OctagonAlert } from 'lucide-react';

export type AlertTone = 'warning' | 'danger';

const TONES: Record<AlertTone, { frame: string; accent: string; icon: typeof AlertTriangle }> = {
  warning: { frame: 'border-eepy-amber bg-eepy-amber/10', accent: 'text-eepy-amber', icon: AlertTriangle },
  danger: { frame: 'border-eepy-ember bg-eepy-ember/10', accent: 'text-eepy-ember', icon: OctagonAlert },
};

interface Props {
  /** warning (amber) = advisory / do-not-do-this; danger (ember) = a failure. */
  tone?: AlertTone;
  children: ReactNode;
  /** Extra layout classes (margins live with the caller, like every panel here). */
  className?: string;
}

export default function Alert({ tone = 'warning', children, className = '' }: Props) {
  const { frame, accent, icon: Icon } = TONES[tone];
  return (
    <div className={`border-2 ${frame} p-3 sm:p-4 ${className}`.trim()}>
      <div className="flex items-start gap-3">
        <Icon size={18} aria-hidden="true" className={`${accent} shrink-0 mt-0.5`} />
        <div className="min-w-0 font-body text-sm leading-relaxed text-ink">{children}</div>
      </div>
    </div>
  );
}