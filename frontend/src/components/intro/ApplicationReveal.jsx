import { useCallback, useEffect, useRef } from 'react';
import DesktopLayout from '../workspace/DesktopLayout';

/**
 * Pure continuous wrapper for the real TaskPilot application shell driven by
 * `revealProgress ∈ [0, 1]` from the unified scroll timeline.
 *
 * Always stays mounted inside WorkspaceProvider so scrolling forwards and backwards
 * between the 3D scene and the dashboard never loses state or triggers reloads.
 */
export default function ApplicationReveal({
  revealProgress = 0,
  isInteractive = false,
  isReverseScrollAllowed = true,
  onReverseScrollUp,
  children,
}) {
  const containerRef = useRef(null);
  const lastInnerScrollTimeRef = useRef(0);

  // Release focus from hidden dashboard controls when scrolling back into 3D intro
  useEffect(() => {
    if (isInteractive) return;
    const container = containerRef.current;
    const active = document.activeElement;
    if (container && active instanceof HTMLElement && container.contains(active)) {
      active.blur();
    }
  }, [isInteractive]);

  const handleScrollCapture = useCallback((event) => {
    const target = event.target;
    if (target && typeof target.scrollTop === 'number' && target.scrollTop > 0) {
      lastInnerScrollTimeRef.current = performance.now();
    }
  }, []);

  const handleWheelCapture = useCallback(
    (event) => {
      if (!isInteractive || !isReverseScrollAllowed || !onReverseScrollUp) return;
      if (event.deltaY >= 0) return;

      // Walk up from wheel target to see if any inner pane still needs upward scroll
      let node = event.target;
      while (node && node !== event.currentTarget) {
        if (node instanceof HTMLElement && node.scrollHeight > node.clientHeight + 1) {
          const style = window.getComputedStyle(node);
          const canScrollY = style.overflowY === 'auto' || style.overflowY === 'scroll';
          if (canScrollY && node.scrollTop > 1) {
            lastInnerScrollTimeRef.current = performance.now();
            return;
          }
        }
        node = node.parentElement;
      }

      // Brief momentum cooldown so a flick-up inside a long list stops cleanly at the top
      // rather than immediately snapping backwards out of the workspace.
      if (performance.now() - lastInnerScrollTimeRef.current < 220) {
        return;
      }

      event.preventDefault();
      onReverseScrollUp(event.deltaY);
    },
    [isInteractive, isReverseScrollAllowed, onReverseScrollUp],
  );

  return (
    <div
      ref={containerRef}
      aria-hidden={!isInteractive}
      onScrollCapture={handleScrollCapture}
      onWheelCapture={handleWheelCapture}
      className="absolute inset-0 z-20"
      style={{
        opacity: revealProgress,
        pointerEvents: isInteractive ? 'auto' : 'none',
        visibility: revealProgress > 0.004 ? 'visible' : 'hidden',
        willChange: 'opacity',
      }}
    >
      <DesktopLayout revealProgress={revealProgress}>{children}</DesktopLayout>
    </div>
  );
}
