import { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import AnimatedNumber from './AnimatedNumber';
import { motionAllowed } from './motionPrefs';

/**
 * Selection-aware floating toolbar (interaction 21): appears (springs up) as soon as
 * something is selected and leaves when the selection is cleared. It carries the count and
 * the actions for the selection. On its left, multi-selection stacking (interaction 23):
 * the selected items pile up as a fanned stack of cards that grows (up to three visible)
 * as more are picked, with the total on top.
 */
export default function SelectionToolbar({ count, names = [], noun = 'item', children, onClear, label = 'Selection actions' }) {
  const [rendered, setRendered] = useState(count > 0);
  const [leaving, setLeaving] = useState(false);
  if (count > 0 && (!rendered || leaving)) {
    setRendered(true);
    setLeaving(false);
  } else if (count === 0 && rendered && !leaving) {
    if (motionAllowed()) setLeaving(true);
    else setRendered(false);
  }
  useEffect(() => {
    if (!leaving) return undefined;
    const t = window.setTimeout(() => {
      setRendered(false);
      setLeaving(false);
    }, 220);
    return () => window.clearTimeout(t);
  }, [leaving]);

  if (!rendered) return null;
  const stack = names.slice(-3);
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-5 z-40 flex justify-center px-4">
      <div
        role="toolbar"
        aria-label={label}
        data-state={leaving ? 'leaving' : 'open'}
        className="tp-floating-toolbar pointer-events-auto flex items-center gap-3 pl-3 pr-2 py-2 rounded-2xl bg-[#191A1D] text-white shadow-[0_18px_40px_-12px_rgba(20,20,25,0.55)]"
      >
        <div className="relative w-11 h-9 flex-shrink-0" aria-hidden="true" data-testid="selection-stack" data-stack={stack.length}>
          {stack.map((name, i) => {
            const depth = stack.length - 1 - i;
            return (
              <span
                key={`${name}-${i}`}
                className="tp-stack-card absolute left-0 top-0 w-9 h-9 rounded-lg bg-white text-[#191A1D] border border-black/10 text-[8px] font-semibold leading-tight p-1 overflow-hidden"
                style={{
                  transform: `translate(${depth * -3}px, ${depth * -2}px) rotate(${depth * -6}deg)`,
                  zIndex: 10 - depth,
                }}
              >
                {name}
              </span>
            );
          })}
          <span className="absolute -right-1 -top-1.5 z-20 min-w-[18px] h-[18px] px-1 rounded-full bg-[#7770E8] text-[10px] font-bold flex items-center justify-center">
            <AnimatedNumber value={count} duration={350} />
          </span>
        </div>
        <span className="text-xs font-semibold whitespace-nowrap" aria-live="polite">
          {count.toLocaleString()} {noun}
          {count === 1 ? '' : 's'} selected
        </span>
        <div className="flex items-center gap-1.5">{children}</div>
        {onClear && (
          <button
            type="button"
            onClick={onClear}
            aria-label="Clear selection"
            className="w-8 h-8 rounded-xl hover:bg-white/10 flex items-center justify-center cursor-pointer"
          >
            <X size={14} />
          </button>
        )}
      </div>
    </div>
  );
}
