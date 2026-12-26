/**
 * Shared motion helpers. Every interaction checks `motionAllowed()` first: the app's
 * reduced-motion toggle (class `reduced-motion` on <html>, set by WorkspaceContext) or the
 * operating-system preference turns animation off and state changes apply instantly.
 */

export function motionAllowed() {
  // Test switch: the unit-test setup turns motion off so state changes are synchronous;
  // the motion tests turn it back on.
  if (globalThis.__TP_MOTION__ === false) return false;
  if (typeof document !== 'undefined' && document.documentElement.classList.contains('reduced-motion')) return false;
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    try {
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return false;
    } catch {
      /* matchMedia unsupported */
    }
  }
  return true;
}

/** Fine pointer (mouse / trackpad): hover-driven effects such as magnetic buttons and spotlights. */
export function finePointer() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  try {
    return window.matchMedia('(pointer: fine)').matches;
  } catch {
    return false;
  }
}

/** Element.animate when the Web Animations API exists (not in jsdom); otherwise null. */
export function animate(el, keyframes, options) {
  if (!el || typeof el.animate !== 'function' || !motionAllowed()) return null;
  return el.animate(keyframes, options);
}

/** A spring-like easing (slight overshoot, settles) usable by CSS transitions and WAAPI. */
export const SPRING_EASE =
  'linear(0, 0.009, 0.035 2.1%, 0.141 4.4%, 0.723 12.9%, 0.938 16.7%, 1.017 19.4%, 1.067, 1.099 24.3%, 1.108 26%, 1.103, 1.088 30.9%, 1.006 41.5%, 0.987 47.1%, 0.982 52.6%, 0.999 72.4%, 1)';
export const OUT_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
