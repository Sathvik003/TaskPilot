import { useEffect, useState } from 'react';
import { motionAllowed } from './motionPrefs';

/**
 * Elastic overscroll (interaction 18): scrolling past the top or bottom of a list stretches
 * its content a little (with growing resistance) and springs back when the input stops,
 * instead of stopping dead. Mouse wheel / trackpad and touch. The real scroll position is
 * never changed by this effect.
 *
 * Returns a callback ref for the scroll container (its first child is what stretches), so
 * lists that mount later, or remount, are picked up.
 */
export default function useElasticOverscroll({ max = 56 } = {}) {
  const [el, setEl] = useState(null);
  useEffect(() => {
    if (!el) return undefined;
    let stretch = 0;
    let release = 0;
    let touchY = null;
    const target = () => el.firstElementChild;

    const apply = (value, settle) => {
      const child = target();
      if (!child) return;
      stretch = value;
      child.style.transition = settle ? 'transform 480ms cubic-bezier(0.18, 1.25, 0.4, 1)' : 'none';
      child.style.transform = value ? `translateY(${value.toFixed(1)}px)` : '';
      el.dataset.overscroll = value > 0 ? 'top' : value < 0 ? 'bottom' : 'none';
    };
    const springBack = () => {
      window.clearTimeout(release);
      release = window.setTimeout(() => apply(0, true), 90);
    };
    const resist = (delta) => {
      // Rubber band: each pixel of input moves less the further the list is stretched.
      const next = stretch + delta * (1 - Math.min(0.92, Math.abs(stretch) / max)) * 0.35;
      return Math.max(-max, Math.min(max, next));
    };
    const atTop = () => el.scrollTop <= 0;
    const atBottom = () => Math.ceil(el.scrollTop + el.clientHeight) >= el.scrollHeight;

    const onWheel = (e) => {
      if (!motionAllowed() || el.scrollHeight <= el.clientHeight + 1) return;
      if ((e.deltaY < 0 && atTop()) || (e.deltaY > 0 && atBottom())) {
        apply(resist(-e.deltaY), false);
        springBack();
      }
    };
    const onTouchStart = (e) => {
      touchY = e.touches[0]?.clientY ?? null;
    };
    const onTouchMove = (e) => {
      if (touchY == null || !motionAllowed()) return;
      const y = e.touches[0]?.clientY ?? touchY;
      const dy = y - touchY;
      touchY = y;
      if ((dy > 0 && atTop()) || (dy < 0 && atBottom())) apply(resist(dy * 2), false);
    };
    const onTouchEnd = () => {
      touchY = null;
      if (stretch) apply(0, true);
    };

    el.addEventListener('wheel', onWheel, { passive: true });
    el.addEventListener('touchstart', onTouchStart, { passive: true });
    el.addEventListener('touchmove', onTouchMove, { passive: true });
    el.addEventListener('touchend', onTouchEnd);
    el.addEventListener('touchcancel', onTouchEnd);
    return () => {
      window.clearTimeout(release);
      el.removeEventListener('wheel', onWheel);
      el.removeEventListener('touchstart', onTouchStart);
      el.removeEventListener('touchmove', onTouchMove);
      el.removeEventListener('touchend', onTouchEnd);
      el.removeEventListener('touchcancel', onTouchEnd);
      const child = target();
      if (child) child.style.transform = '';
    };
  }, [el, max]);
  return setEl;
}
