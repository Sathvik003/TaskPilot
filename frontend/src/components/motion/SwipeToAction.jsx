import { useRef, useState } from 'react';
import { motionAllowed } from './motionPrefs';

/**
 * Swipe-to-action (interaction 19): drag a row sideways (touch, pen or mouse) to reveal its
 * action; release past `threshold` of the row width to run it, or earlier to let the row
 * spring back. Vertical scrolling keeps working (the swipe starts only after a clearly
 * horizontal movement). The row's normal buttons remain the keyboard / screen-reader path.
 */
export default function SwipeToAction({ onAction, actionLabel, actionIcon, threshold = 0.38, disabled = false, children, className = '' }) {
  const rowRef = useRef(null);
  const gesture = useRef(null);
  const [dx, setDx] = useState(0);
  const [settling, setSettling] = useState(false);
  const [width, setWidth] = useState(1);

  const onPointerDown = (e) => {
    if (disabled || (e.pointerType === 'mouse' && e.button !== 0)) return;
    if (e.target.closest('button, a, input, select, textarea, [data-no-swipe]')) return;
    const w = rowRef.current?.offsetWidth || 1;
    setWidth(w);
    gesture.current = { id: e.pointerId, x: e.clientX, y: e.clientY, active: false, width: w };
  };
  const onPointerMove = (e) => {
    const g = gesture.current;
    if (!g || e.pointerId !== g.id) return;
    const mx = e.clientX - g.x;
    const my = e.clientY - g.y;
    if (!g.active) {
      if (Math.abs(mx) < 8 || Math.abs(mx) < Math.abs(my) * 1.4) {
        if (Math.abs(my) > 10) gesture.current = null; // a scroll, not a swipe
        return;
      }
      g.active = true;
      rowRef.current?.setPointerCapture?.(e.pointerId);
    }
    setSettling(false);
    setDx(Math.min(0, mx)); // left swipe only
  };
  const finish = (e) => {
    const g = gesture.current;
    gesture.current = null;
    if (!g || !g.active || (e && e.pointerId !== g.id)) return;
    const passed = Math.abs(dx) >= g.width * threshold;
    setSettling(true);
    if (passed) {
      setDx(-g.width);
      const run = () => {
        setDx(0);
        onAction?.();
      };
      if (motionAllowed()) window.setTimeout(run, 200);
      else run();
    } else {
      setDx(0);
    }
  };

  const progress = Math.min(1, Math.abs(dx) / (width * threshold));
  return (
    <div className={`relative overflow-hidden ${className}`} data-swipe={dx ? 'active' : 'idle'}>
      <div
        aria-hidden="true"
        className="absolute inset-0 flex items-center justify-end gap-1.5 pr-5 text-xs font-semibold text-white bg-rose-500"
        style={{ opacity: dx ? 0.35 + progress * 0.65 : 0 }}
      >
        <span style={{ transform: `scale(${0.8 + progress * 0.25})` }} className="inline-flex items-center gap-1.5">
          {actionIcon}
          {actionLabel}
        </span>
      </div>
      <div
        ref={rowRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={finish}
        onPointerCancel={finish}
        className="relative bg-white"
        style={{
          transform: dx ? `translateX(${dx}px)` : undefined,
          transition: settling && motionAllowed() ? 'transform 260ms cubic-bezier(0.22, 1, 0.36, 1)' : 'none',
          touchAction: 'pan-y',
        }}
      >
        {children}
      </div>
    </div>
  );
}
