export function LeafMark({ size = 28, onBar = false }: { size?: number; onBar?: boolean }) {
  const vein = onBar ? "var(--bar)" : "var(--surface)";
  const ring = onBar ? "var(--bar)" : "var(--ink)";
  return (
    <svg width={size} height={size} viewBox="0 0 200 200" aria-hidden="true">
      <path d="M100 196 C12 148 2 60 100 4 C198 60 188 148 100 196Z" fill="var(--l-field)" />
      <path d="M100 190 L100 44" stroke={vein} strokeWidth="10" strokeLinecap="round" />
      <path d="M100 140 L55 106 M100 110 L145 76 M100 80 L66 56" stroke={vein} strokeWidth="8" strokeLinecap="round" />
      <circle cx="55" cy="106" r="12" fill={vein} stroke={ring} strokeWidth="6" />
      <circle cx="145" cy="76" r="12" fill={vein} stroke={ring} strokeWidth="6" />
      <circle cx="66" cy="56" r="12" fill={vein} stroke={ring} strokeWidth="6" />
    </svg>
  );
}
