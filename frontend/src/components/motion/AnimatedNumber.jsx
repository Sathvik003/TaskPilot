import { useEffect, useRef, useState } from 'react';
import { motionAllowed } from './motionPrefs';

const DEFAULT_FORMAT = (n) => Math.round(n).toLocaleString();

/**
 * Animated number counter (interaction 3): when `value` changes, the number counts from
 * what is currently shown to the new value. Changing the value mid-count retargets from
 * the displayed number (interruptible, interaction 12). The first render shows the real
 * value at once; with reduced motion the real value is always shown.
 */
export default function AnimatedNumber({ value, format = DEFAULT_FORMAT, duration = 650, className }) {
  const target = Number.isFinite(Number(value)) ? Number(value) : 0;
  const [frame, setFrame] = useState({ value: target, running: false });
  const shownRef = useRef(target);
  const rafRef = useRef(0);

  useEffect(() => {
    window.cancelAnimationFrame(rafRef.current);
    const from = shownRef.current;
    if (from === target || !motionAllowed() || typeof window.requestAnimationFrame !== 'function') {
      shownRef.current = target;
      // Keep the stored frame in step (asynchronously) so a later animation starts here.
      if (typeof window.requestAnimationFrame === 'function') {
        rafRef.current = window.requestAnimationFrame(() => setFrame({ value: target, running: false }));
      }
      return () => window.cancelAnimationFrame(rafRef.current);
    }
    const start = performance.now();
    const step = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - (1 - t) ** 3;
      shownRef.current = t >= 1 ? target : from + (target - from) * eased;
      setFrame({ value: shownRef.current, running: t < 1 });
      if (t < 1) rafRef.current = window.requestAnimationFrame(step);
    };
    rafRef.current = window.requestAnimationFrame(step);
    return () => window.cancelAnimationFrame(rafRef.current);
  }, [target, duration]);

  // While counting (and until the first frame of a new count) show the in-between number;
  // with reduced motion always the real value.
  const showing = motionAllowed() ? frame.value : target;
  return (
    <span className={`tabular-nums ${className || ''}`} data-target={target}>
      {format(showing)}
    </span>
  );
}
