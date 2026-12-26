import { useLayoutEffect, useRef, useState } from 'react';
import { motionAllowed, SPRING_EASE } from './motionPrefs';

const ACTIVE_SELECTOR = '[aria-selected="true"], [aria-pressed="true"], [aria-current="page"]';

/**
 * Sliding tab indicator (interaction 2). Place it as the first child of a `relative`
 * container whose tabs mark the active one with aria-selected / aria-pressed /
 * aria-current: the highlight slides from the previous tab to the new one. It is a CSS
 * transition on transform/size, so a new choice mid-slide retargets from where the
 * highlight is (interaction 12). Tabs need `relative z-[1]` to sit above it.
 */
export default function TabIndicator({ activeKey, className = '', vertical = false }) {
  const ref = useRef(null);
  const [box, setBox] = useState(null);
  const [animated, setAnimated] = useState(false);

  useLayoutEffect(() => {
    const container = ref.current?.parentElement;
    if (!container) return undefined;
    const measure = () => {
      const active = container.querySelector(ACTIVE_SELECTOR);
      if (!active) {
        setBox(null);
        return;
      }
      const a = active.getBoundingClientRect();
      const c = container.getBoundingClientRect();
      setBox({
        x: a.left - c.left + container.scrollLeft - container.clientLeft,
        y: a.top - c.top + container.scrollTop - container.clientTop,
        w: a.width,
        h: a.height,
      });
    };
    measure();
    // Animate only after the first placement (no slide in from the corner on mount).
    const t = window.setTimeout(() => setAnimated(true), 0);
    let ro = null;
    if (typeof ResizeObserver === 'function') {
      ro = new ResizeObserver(measure);
      ro.observe(container);
    }
    window.addEventListener('resize', measure);
    return () => {
      window.clearTimeout(t);
      ro?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [activeKey, vertical]);

  const moving = animated && motionAllowed();
  return (
    <span
      ref={ref}
      aria-hidden="true"
      data-testid="tab-indicator"
      data-active={activeKey}
      className={`tp-tab-indicator pointer-events-none absolute left-0 top-0 z-0 ${className}`}
      style={
        box
          ? {
              width: box.w,
              height: box.h,
              transform: `translate3d(${box.x}px, ${box.y}px, 0)`,
              opacity: 1,
              transition: moving
                ? `transform 420ms ${SPRING_EASE}, width 420ms ${SPRING_EASE}, height 420ms ${SPRING_EASE}, opacity 150ms`
                : 'none',
            }
          : { opacity: 0, width: 0, height: 0 }
      }
    />
  );
}
