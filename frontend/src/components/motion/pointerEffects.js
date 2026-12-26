import { useEffect } from 'react';
import { finePointer, motionAllowed } from './motionPrefs';

/**
 * Magnetic button (interaction 5): within `radius` px of the element a fine pointer pulls
 * it slightly toward the cursor (at most `strength` px); leaving springs it back. Touch
 * input is ignored. Uses the `translate` property so existing transforms keep working.
 */
export function useMagnetic(ref, { strength = 6, radius = 70 } = {}) {
  useEffect(() => {
    const el = ref.current;
    if (!el || !finePointer()) return undefined;
    let raf = 0;
    const reset = () => {
      cancelAnimationFrame(raf);
      el.style.translate = '';
      el.classList.remove('tp-magnet-active');
    };
    const onMove = (e) => {
      // Reduced motion switched on, or the button became disabled: let go at once.
      if (!motionAllowed() || el.disabled) {
        if (el.style.translate) reset();
        return;
      }
      const r = el.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      const dx = e.clientX - cx;
      const dy = e.clientY - cy;
      const reach = Math.max(r.width, r.height) / 2 + radius;
      const dist = Math.hypot(dx, dy);
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        if (dist > reach) {
          el.style.translate = '';
          el.classList.remove('tp-magnet-active');
          return;
        }
        const pull = 1 - dist / reach;
        el.classList.add('tp-magnet-active');
        el.style.translate = `${((dx / reach) * strength * 2 * pull).toFixed(2)}px ${((dy / reach) * strength * 2 * pull).toFixed(2)}px`;
      });
    };
    // The pointer left the window (pointerout with no new target): spring back.
    const onOut = (e) => {
      if (!e.relatedTarget) reset();
    };
    el.classList.add('tp-magnetic');
    window.addEventListener('pointermove', onMove, { passive: true });
    window.addEventListener('pointerout', onOut);
    document.addEventListener('pointerleave', reset);
    window.addEventListener('blur', reset);
    return () => {
      reset();
      el.classList.remove('tp-magnetic');
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerout', onOut);
      document.removeEventListener('pointerleave', reset);
      window.removeEventListener('blur', reset);
    };
  }, [ref, strength, radius]);
}

/**
 * Mouse-following spotlight (interaction 6): sets --spot-x / --spot-y on the element as a
 * fine pointer moves over it; the `.tp-spotlight` CSS draws a soft light at that point.
 */
export function useSpotlight(ref) {
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    el.classList.add('tp-spotlight');
    const onMove = (e) => {
      if (e.pointerType && e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
      const r = el.getBoundingClientRect();
      el.style.setProperty('--spot-x', `${e.clientX - r.left}px`);
      el.style.setProperty('--spot-y', `${e.clientY - r.top}px`);
      el.dataset.spot = 'on';
    };
    const onLeave = () => {
      el.dataset.spot = 'off';
    };
    el.addEventListener('pointermove', onMove);
    el.addEventListener('pointerleave', onLeave);
    return () => {
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerleave', onLeave);
      el.classList.remove('tp-spotlight');
    };
  }, [ref]);
}
