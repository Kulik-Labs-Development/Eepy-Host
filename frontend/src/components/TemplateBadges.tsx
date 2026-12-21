// Template badges for the library surface, a MATCHED PAIR (same shape, size
// and label treatment; only the color + mark differ):
//   - "Eepy Certified": superuser-curated (the is_certified flag), the yellow
//     hexagon (frontend/public/badges/epyy-certified.png).
//   - "Premium": the sidecar-class marker (frontend derivation
//     runtime === 'mcp-server' && !hosted), the cyan hexagon with the black P
//     (frontend/public/badges/premium.png) - the rotated amber corner ribbon
//     it replaces is gone.
// Rendered in the library card's top-right corner (certified on top, premium
// stacked under it) and beside the template info page title. A label, never a
// control (pointer-events-none, no animation).

import Image from 'next/image';

interface TemplateBadgesProps {
  isCertified: boolean;
  premium?: boolean;
}

export default function TemplateBadges({ isCertified, premium = false }: TemplateBadgesProps) {
  if (!isCertified && !premium) return null;
  return (
    <div className="flex flex-col items-end gap-1">
      {isCertified && (
        // The chip background is the mark's own yellow (sampled from the badge
        // asset) so chip and hexagon read as one pair.
        <span className="inline-flex items-center gap-1 rounded-md bg-[#f8f800]/90 px-1.5 py-0.5 font-pixel text-[10px] font-bold text-night-deep">
          <Image src="/badges/epyy-certified.png" alt="" width={14} height={14} aria-hidden />
          Eepy Certified
        </span>
      )}
      {premium && (
        // The cyan is the badge asset's sampled hexagon color.
        <span className="inline-flex items-center gap-1 rounded-md bg-[#00ffff]/90 px-1.5 py-0.5 font-pixel text-[10px] font-bold text-night-deep">
          <Image src="/badges/premium.png" alt="" width={14} height={14} aria-hidden />
          Premium
        </span>
      )}
    </div>
  );
}
