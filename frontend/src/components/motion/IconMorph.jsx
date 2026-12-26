/**
 * Icon morphing (interaction 7): two icons share one spot; switching `active` rotates,
 * scales and blurs the old icon out while the new one turns in, so the icon reads as one
 * shape changing rather than a swap. Pure CSS transitions, so rapid toggles retarget.
 */
export default function IconMorph({ active, from: From, to: To, size = 15, className = '' }) {
  return (
    <span className={`tp-icon-morph relative inline-flex ${className}`} style={{ width: size, height: size }} data-morph={active ? 'to' : 'from'}>
      <span className="tp-icon-morph-a absolute inset-0 inline-flex items-center justify-center" aria-hidden="true">
        <From size={size} />
      </span>
      <span className="tp-icon-morph-b absolute inset-0 inline-flex items-center justify-center" aria-hidden="true">
        <To size={size} />
      </span>
    </span>
  );
}
