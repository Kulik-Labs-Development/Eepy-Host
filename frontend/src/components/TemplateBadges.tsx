// Template badges for the library surface: the superuser-curated
// "Eepy Certified" mark (the is_certified flag) - the yellow hexagon
// (frontend/public/badges/epyy-certified.png) + the literal label. Rendered
// in the library card's top-right corner and beside the template info page
// title. A label, never a control (pointer-events-none, no animation).

import Image from 'next/image';

interface TemplateBadgesProps {
  isCertified: boolean;
}

export default function TemplateBadges({ isCertified }: TemplateBadgesProps) {
  if (!isCertified) return null;
  return (
    <div className="flex flex-col items-end gap-1">
      {/* The chip background is the mark's own yellow (sampled from the badge
          asset) so chip and hexagon read as one pair. */}
      <span className="inline-flex items-center gap-1 rounded-md bg-[#f8f800]/90 px-1.5 py-0.5 font-pixel text-[10px] font-bold text-night-deep">
        <Image src="/badges/epyy-certified.png" alt="" width={14} height={14} aria-hidden />
        Eepy Certified
      </span>
    </div>
  );
}
