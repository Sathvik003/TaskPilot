import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

/**
 * Unified viewport-level portal popover for header overlays (Notification Bell,
 * Global Search suggestions, and future menus).
 *
 * Mounts into `document.body` using fixed coordinates anchored to `anchorRef`
 * so overlays never appear behind page content or get clipped by parent containers.
 */
export default function ViewportPopover({
  open,
  anchorRef,
  align = 'left',
  offsetY = 8,
  preferredWidth = 320,
  onClose,
  className = '',
  children,
}) {
  const popoverRef = useRef(null);
  const [coords, setCoords] = useState(null);

  const updatePosition = useCallback(() => {
    const anchorEl = anchorRef?.current;
    if (!anchorEl) return;

    const rect = anchorEl.getBoundingClientRect();
    const viewportW = window.innerWidth;
    const viewportH = window.innerHeight;
    const safeMargin = 12;

    const width =
      align === 'match-width'
        ? Math.min(rect.width, viewportW - safeMargin * 2)
        : Math.min(preferredWidth, viewportW - safeMargin * 2);

    let left = align === 'right' ? rect.right - width : rect.left;
    left = Math.max(safeMargin, Math.min(left, viewportW - width - safeMargin));

    const top = Math.min(rect.bottom + offsetY, viewportH - 120);
    const maxHeight = Math.max(160, viewportH - top - 16);

    setCoords({ top, left, width, maxHeight });
  }, [align, anchorRef, offsetY, preferredWidth]);

  useLayoutEffect(() => {
    if (!open) return undefined;
    updatePosition();

    const handleReposition = () => updatePosition();
    window.addEventListener('resize', handleReposition, { passive: true });
    window.addEventListener('scroll', handleReposition, { capture: true, passive: true });
    return () => {
      window.removeEventListener('resize', handleReposition);
      window.removeEventListener('scroll', handleReposition, { capture: true });
    };
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) return undefined;

    const handlePointerDown = (event) => {
      const target = event.target;
      if (popoverRef.current?.contains(target)) return;
      if (anchorRef?.current?.contains(target)) return;
      onClose?.();
    };

    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose?.();
      }
    };

    document.addEventListener('mousedown', handlePointerDown);
    window.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      window.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [anchorRef, onClose, open]);

  if (!open || !coords || typeof document === 'undefined') {
    return null;
  }

  return createPortal(
    <div
      ref={popoverRef}
      className={`fixed z-[70] rounded-2xl bg-white shadow-[0_22px_50px_-12px_rgba(20,20,25,0.22)] border overflow-y-auto ${className}`}
      style={{
        top: `${Math.round(coords.top)}px`,
        left: `${Math.round(coords.left)}px`,
        width: `${Math.round(coords.width)}px`,
        maxHeight: `${Math.round(coords.maxHeight)}px`,
        borderColor: 'rgba(20, 20, 25, 0.11)',
      }}
    >
      {children}
    </div>,
    document.body,
  );
}
