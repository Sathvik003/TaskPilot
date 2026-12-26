import { useEffect, useRef, useState } from 'react';
import { motionAllowed } from './motionPrefs';

/**
 * Hold-to-confirm (interaction 20) for destructive actions. Press and hold (pointer, or
 * Space / Enter on the keyboard) for `duration` ms: a fill runs across the button and the
 * action fires only when it completes. Releasing early cancels and the fill drains back.
 * It only gates the existing `onConfirm` handler: every check that handler performs still
 * runs, and nothing happens while `disabled`. The hold time is the same with reduced motion
 * (only the fill animation is dropped).
 */
export default function HoldToConfirmButton({
  onConfirm,
  duration = 1200,
  disabled = false,
  children,
  holdingLabel = 'Keep holding...',
  className = '',
  fillClassName = 'bg-rose-500/20',
  title = 'Press and hold to confirm',
  ...rest
}) {
  const [progress, setProgress] = useState(0);
  const [holding, setHolding] = useState(false);
  const start = useRef(0);
  const frame = useRef(0);
  const timer = useRef(0);
  const done = useRef(false);

  const stop = (completed) => {
    window.cancelAnimationFrame(frame.current);
    window.clearTimeout(timer.current);
    setHolding(false);
    if (!completed) setProgress(0);
  };
  useEffect(() => () => stop(false), []);

  const begin = () => {
    if (disabled || holding) return;
    done.current = false;
    start.current = performance.now();
    setHolding(true);
    // The timer decides completion (it also runs without animation frames).
    timer.current = window.setTimeout(() => {
      done.current = true;
      stop(true);
      setProgress(1);
      onConfirm?.();
      window.setTimeout(() => setProgress(0), 400);
    }, duration);
    const tick = (now) => {
      setProgress(Math.min(1, (now - start.current) / duration));
      if (!done.current) frame.current = window.requestAnimationFrame(tick);
    };
    if (motionAllowed() && typeof window.requestAnimationFrame === 'function') frame.current = window.requestAnimationFrame(tick);
  };
  const cancel = () => {
    if (!holding || done.current) return;
    stop(false); // released early: nothing happens
  };

  return (
    <button
      type="button"
      disabled={disabled}
      title={title}
      data-holding={holding || undefined}
      onPointerDown={(e) => {
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        begin();
      }}
      onPointerUp={cancel}
      onPointerCancel={cancel}
      onPointerLeave={cancel}
      onKeyDown={(e) => {
        if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) {
          e.preventDefault();
          begin();
        }
      }}
      onKeyUp={(e) => {
        if (e.key === ' ' || e.key === 'Enter') cancel();
      }}
      onClick={(e) => e.preventDefault()}
      onContextMenu={(e) => e.preventDefault()}
      className={`relative overflow-hidden select-none ${className}`}
      {...rest}
    >
      <span
        aria-hidden="true"
        className={`absolute inset-y-0 left-0 ${fillClassName}`}
        style={{
          width: `${(motionAllowed() ? progress : holding ? 1 : 0) * 100}%`,
          transition: holding ? 'none' : 'width 260ms cubic-bezier(0.22, 1, 0.36, 1)',
        }}
      />
      <span className="relative inline-flex items-center gap-1.5">{holding ? holdingLabel : children}</span>
    </button>
  );
}
