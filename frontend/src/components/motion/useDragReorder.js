import { useCallback, useLayoutEffect, useRef, useState } from 'react';

/**
 * Drag-and-drop reordering (interaction 11) for a vertical list whose rows carry
 * `data-flip-key`. Works with mouse, pen and touch (pointer events) and with the keyboard
 * (Alt + Arrow Up/Down on the handle). While a row is dragged it follows the pointer; as
 * its centre passes a neighbour the order changes and `useFlipList` slides the neighbours
 * aside. `onMove(from, to)` applies the new order.
 */
export default function useDragReorder({ count, onMove }) {
  const [dragKey, setDragKey] = useState(null);
  const onMoveRef = useRef(onMove);
  useLayoutEffect(() => {
    onMoveRef.current = onMove;
  }, [onMove]);

  const startDrag = useCallback((e, key, index) => {
    const row = e.currentTarget.closest('[data-flip-key]');
    const list = row?.parentElement;
    if (!row || !list) return;
    e.preventDefault();
    const rect = row.getBoundingClientRect();
    const s = { index, pointerId: e.pointerId, pointerY: e.clientY, grabOffset: e.clientY - rect.top };

    const place = () => {
      row.style.translate = '';
      const layoutTop = row.getBoundingClientRect().top;
      row.style.translate = `0 ${s.pointerY - s.grabOffset - layoutTop}px`;
    };
    const move = (ev) => {
      if (ev.pointerId !== s.pointerId) return;
      ev.preventDefault();
      s.pointerY = ev.clientY;
      const centre = ev.clientY - s.grabOffset + row.offsetHeight / 2;
      let target = 0;
      for (const r of list.querySelectorAll(':scope > [data-flip-key]')) {
        if (r === row) continue;
        const b = r.getBoundingClientRect();
        if (b.top + b.height / 2 < centre) target += 1;
      }
      if (target !== s.index) {
        onMoveRef.current(s.index, target);
        s.index = target;
        requestAnimationFrame(place);
      } else {
        place();
      }
    };
    const end = (ev) => {
      if (ev && ev.pointerId !== undefined && ev.pointerId !== s.pointerId) return;
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      const from = row.style.translate;
      row.style.translate = '';
      row.classList.remove('tp-dragging');
      if (typeof row.animate === 'function' && from) {
        row.animate([{ translate: from }, { translate: '0 0' }], { duration: 220, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' });
      }
      setDragKey(null);
    };

    row.classList.add('tp-dragging');
    setDragKey(key);
    window.addEventListener('pointermove', move, { passive: false });
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
  }, []);

  const handleProps = useCallback(
    (key, index, label) => ({
      'aria-label': `Reorder ${label}. Drag, or press Alt and the arrow keys.`,
      onPointerDown: (e) => {
        if (e.button !== undefined && e.button !== 0) return;
        startDrag(e, key, index);
      },
      onKeyDown: (e) => {
        if (!e.altKey) return;
        if (e.key === 'ArrowUp' && index > 0) {
          e.preventDefault();
          onMoveRef.current(index, index - 1);
        } else if (e.key === 'ArrowDown' && index < count - 1) {
          e.preventDefault();
          onMoveRef.current(index, index + 1);
        }
      },
      style: { touchAction: 'none' },
    }),
    [count, startDrag],
  );

  return { dragKey, handleProps };
}
