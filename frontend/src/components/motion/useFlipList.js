import { useLayoutEffect, useRef } from 'react';
import { motionAllowed, OUT_EASE } from './motionPrefs';

/**
 * FLIP list animation. Children of `containerRef` carry `data-flip-key`; whenever `deps`
 * change (new order, item added or returned), every item that moved glides from where it
 * was to where it is now:
 * - animated sorting (interaction 10): rows visibly travel to their new place;
 * - drag-and-drop (11): the other rows shift aside as the dragged row passes them;
 * - interruptible (12): if a row is still moving, the new animation starts from its current
 *   on-screen position, not from where the previous animation was heading;
 * - animated undo (13): a row that comes back (`data-flip-enter="side"`) slides in from the
 *   side while its neighbours make room.
 * Rows listed in `skipKeys` (the row being dragged) are left alone.
 */
export default function useFlipList(containerRef, deps, { duration = 360, skipKeys } = {}) {
  const layoutRects = useRef(new Map());
  const running = useRef(new Map());

  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const allowed = motionAllowed();
    if (!allowed) {
      // Reduced motion: nothing to animate, so skip measuring every row on each change.
      layoutRects.current = new Map();
      return;
    }
    const items = Array.from(container.querySelectorAll('[data-flip-key]'));
    const next = new Map();
    for (const el of items) {
      const key = el.getAttribute('data-flip-key');
      const visual = el.getBoundingClientRect();
      const anim = running.current.get(key);
      if (anim) anim.cancel();
      running.current.delete(key);
      const layout = anim ? el.getBoundingClientRect() : visual;
      next.set(key, layout);
      if (!allowed || typeof el.animate !== 'function' || skipKeys?.has?.(key)) continue;
      const prev = layoutRects.current.get(key);
      if (!prev) {
        if (layoutRects.current.size === 0) continue; // first render: no entrance
        const fromSide = el.getAttribute('data-flip-enter') === 'side';
        const enter = el.animate(
          fromSide
            ? [{ transform: 'translateX(48px)', opacity: 0 }, { transform: 'none', opacity: 1 }]
            : [{ transform: 'scale(0.97)', opacity: 0 }, { transform: 'none', opacity: 1 }],
          { duration, easing: OUT_EASE },
        );
        running.current.set(key, enter);
        enter.onfinish = () => running.current.delete(key);
        continue;
      }
      // Where the row appeared to be before this change (its old layout plus any transform
      // it still had from an unfinished animation) relative to where it is laid out now.
      const dx = prev.left - layout.left + (visual.left - layout.left);
      const dy = prev.top - layout.top + (visual.top - layout.top);
      if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) continue;
      const move = el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }], {
        duration,
        easing: OUT_EASE,
      });
      running.current.set(key, move);
      move.onfinish = () => running.current.delete(key);
    }
    layoutRects.current = next;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}

/** Slides a row out to the side before it is removed (the "leave" half of animated undo). */
export function animateLeave(el, duration = 220) {
  if (!el || typeof el.animate !== 'function' || !motionAllowed()) return Promise.resolve();
  const a = el.animate(
    [
      { transform: 'none', opacity: 1 },
      { transform: 'translateX(56px)', opacity: 0 },
    ],
    { duration, easing: 'cubic-bezier(0.4, 0, 1, 1)', fill: 'forwards' },
  );
  return a.finished.then(
    () => undefined,
    () => undefined,
  );
}
