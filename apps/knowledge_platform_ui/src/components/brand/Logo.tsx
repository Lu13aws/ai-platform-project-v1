/** Logo from the brand guideline v1.0, the same drawing as on bridging-data.com. */

function Signet({ className = '' }: { className?: string }) {
  return (
    <svg viewBox="0 0 240 149" className={className} aria-hidden="true" fill="currentColor">
      <rect x="0" y="0" width="240" height="34" />
      <path d="M0 149A120 120 0 0 1 240 149H208A88 88 0 0 0 32 149Z" />
    </svg>
  )
}

/** Signet above the two-line wordmark. The font size sets the size of both. */
export default function Logo({ className = '' }: { className?: string }) {
  return (
    <span className={`inline-flex flex-col items-start font-display font-extrabold uppercase leading-[0.93] ${className}`}>
      <Signet className="mb-[0.26em] h-[1.22em] w-auto" />
      <span>Bridging</span>
      <span>Data</span>
    </span>
  )
}
