import { lazy } from 'react';

/**
 * React.lazy with a shared, memoized loader: `View.preload()` starts the download early and
 * the first render reuses the same promise (no second request, no extra wait).
 */
export function lazyView(factory) {
  let pending = null;
  const load = () => {
    if (!pending) {
      pending = factory().catch((err) => {
        pending = null; // a failed download (e.g. offline) can be retried on the next visit
        throw err;
      });
    }
    return pending;
  };
  const View = lazy(load);
  View.preload = load;
  return View;
}

/** Preloads views when the browser is idle; returns a cleanup that cancels a pending start. */
export function preloadWhenIdle(views) {
  const run = () => {
    for (const v of views) v.preload?.().catch(() => {});
  };
  if (typeof window.requestIdleCallback === 'function') {
    const id = window.requestIdleCallback(run, { timeout: 3000 });
    return () => window.cancelIdleCallback?.(id);
  }
  const id = window.setTimeout(run, 1500);
  return () => window.clearTimeout(id);
}
