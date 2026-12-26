import { useEffect, useState } from 'react';
import { motionAllowed } from './motionPrefs';

/**
 * Skeleton-to-content transition (interaction 16): while `loading`, placeholder rows with
 * the same height as real rows hold the space; when the content arrives it fades in over
 * the skeleton in the same box, so nothing below jumps (the container keeps the larger of
 * the two heights during the cross-fade).
 */
export function SkeletonSwap({ loading, rows = 3, rowHeight = 52, children, label = 'Loading' }) {
  const [prevLoading, setPrevLoading] = useState(loading);
  const [revealing, setRevealing] = useState(false);
  if (prevLoading !== loading) {
    setPrevLoading(loading);
    setRevealing(!loading && motionAllowed());
  }
  useEffect(() => {
    if (!revealing) return undefined;
    const t = window.setTimeout(() => setRevealing(false), 320);
    return () => window.clearTimeout(t);
  }, [revealing]);
  const phase = loading ? 'loading' : revealing ? 'reveal' : 'content';

  const skeleton = (
    <div aria-hidden="true" className={phase === 'reveal' ? 'tp-skeleton-out absolute inset-x-0 top-0' : ''}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex items-center gap-3 px-4" style={{ height: rowHeight }}>
          <span className="tp-skeleton w-8 h-8 rounded-xl" />
          <span className="flex-1 space-y-1.5">
            <span className="tp-skeleton block h-2.5 rounded" style={{ width: `${62 - i * 9}%` }} />
            <span className="tp-skeleton block h-2 rounded" style={{ width: `${38 + i * 7}%` }} />
          </span>
        </div>
      ))}
    </div>
  );
  if (phase === 'loading') {
    return (
      <div role="status" aria-label={label} data-testid="skeleton">
        {skeleton}
      </div>
    );
  }
  return (
    <div className="relative" style={phase === 'reveal' ? { minHeight: rows * rowHeight } : undefined}>
      {phase === 'reveal' && skeleton}
      <div className={phase === 'reveal' ? 'tp-content-in' : ''}>{children}</div>
    </div>
  );
}

/**
 * Animated empty-state transition (interaction 24): switches between a list and its empty
 * state with a short exit of the old view and an entrance of the new one, instead of a hard
 * cut (e.g. the last file removed, or a filter that matches nothing).
 */
export function EmptySwap({ empty, emptyState, children }) {
  const target = empty ? 'empty' : 'list';
  const [shown, setShown] = useState(target);
  const [leaving, setLeaving] = useState(false);
  if (target !== shown && !leaving) {
    if (motionAllowed()) setLeaving(true);
    else setShown(target);
  }
  useEffect(() => {
    if (!leaving) return undefined;
    const t = window.setTimeout(() => {
      setShown(target);
      setLeaving(false);
    }, 160);
    return () => window.clearTimeout(t);
  }, [leaving, target]);

  const content = shown === 'empty' ? emptyState : children;
  return (
    <div data-view={shown} className={leaving ? 'tp-swap-out' : shown === 'empty' ? 'tp-empty-in' : 'tp-swap-in'}>
      {content}
    </div>
  );
}
