import { useLayoutEffect, useRef, useState } from 'react';
import { motionAllowed, OUT_EASE } from './motionPrefs';

/**
 * Expanding card body (interaction 4): the card grows from its current size to fit its
 * content and shrinks back when closed. Content is mounted only while open or closing, so
 * collapsed content is not in the accessibility tree. Toggling mid-animation continues from
 * the current height (interruptible, interaction 12).
 */
export default function ExpandableRegion({ open, children, className = '', duration = 320, id }) {
  const ref = useRef(null);
  const [mounted, setMounted] = useState(open);
  const timerRef = useRef(0);

  if (open && !mounted) setMounted(true);
  if (!open && mounted && !motionAllowed()) setMounted(false);

  useLayoutEffect(() => {
    const el = ref.current;
    window.clearTimeout(timerRef.current);
    if (!el) return undefined;
    const animateIt = motionAllowed();
    if (open) {
      if (!animateIt) {
        el.style.height = 'auto';
        el.style.transition = 'none';
        return undefined;
      }
      const from = el.getBoundingClientRect().height;
      el.style.transition = 'none';
      el.style.height = `${from}px`;
      const to = el.scrollHeight;
      void el.offsetHeight; // commit the start height
      el.style.transition = `height ${duration}ms ${OUT_EASE}, opacity ${duration}ms ${OUT_EASE}`;
      el.style.height = `${to}px`;
      el.style.opacity = '1';
      timerRef.current = window.setTimeout(() => {
        el.style.height = 'auto';
      }, duration);
      return undefined;
    }
    if (!animateIt) return undefined;
    const from = el.getBoundingClientRect().height;
    el.style.transition = 'none';
    el.style.height = `${from}px`;
    void el.offsetHeight;
    el.style.transition = `height ${duration}ms ${OUT_EASE}, opacity ${Math.round(duration * 0.7)}ms ${OUT_EASE}`;
    el.style.height = '0px';
    el.style.opacity = '0';
    timerRef.current = window.setTimeout(() => setMounted(false), duration);
    return () => window.clearTimeout(timerRef.current);
  }, [open, duration, mounted]);

  if (!mounted) return null;
  return (
    <div
      ref={ref}
      id={id}
      className={`overflow-hidden ${className}`}
      style={{ height: open && !motionAllowed() ? 'auto' : 0, opacity: open ? 1 : 0 }}
      data-state={open ? 'open' : 'closing'}
    >
      {children}
    </div>
  );
}
