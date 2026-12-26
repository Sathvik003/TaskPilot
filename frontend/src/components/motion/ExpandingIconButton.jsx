import { forwardRef } from 'react';

/**
 * Expanding button (interaction 8): an icon-only button whose label slides out on hover or
 * keyboard focus, so the label is there when needed and the toolbar stays compact. The
 * label is always the accessible name (aria-label), visible or not.
 */
const ExpandingIconButton = forwardRef(function ExpandingIconButton(
  { icon, label, className = '', active = false, children, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type="button"
      aria-label={label}
      data-active={active || undefined}
      className={`tp-expand-btn group inline-flex items-center h-8 rounded-xl border cursor-pointer ${className}`}
      {...rest}
    >
      <span className="w-8 h-8 inline-flex items-center justify-center flex-shrink-0">{icon}</span>
      <span className="tp-expand-label" aria-hidden="true">
        <span className="pr-3 text-[11px] font-semibold whitespace-nowrap">{label}</span>
      </span>
      {children}
    </button>
  );
});

export default ExpandingIconButton;
