import { Check } from 'lucide-react';

/**
 * Connected progress indicator (interaction 15): the steps of a workflow joined by a line
 * that fills toward the current step; finished steps turn into checks, the current one
 * pulses. `current` is the index of the active step (steps.length = everything done).
 * `fraction` (0-1) optionally fills the connector after the current step (live progress).
 */
export default function ConnectedSteps({ steps, current, fraction = 0, label = 'Progress', failed = false }) {
  return (
    <ol className="flex items-center w-full" aria-label={label}>
      {steps.map((step, i) => {
        const done = i < current;
        const active = i === current;
        const fill = done ? 1 : active ? Math.max(0, Math.min(1, fraction)) : 0;
        return (
          <li key={step} className={`flex items-center ${i < steps.length - 1 ? 'flex-1' : ''}`} aria-current={active ? 'step' : undefined}>
            <div className="flex items-center gap-2 flex-shrink-0">
              <span
                data-state={done ? 'done' : active ? (failed ? 'failed' : 'active') : 'todo'}
                className={`tp-step-dot w-6 h-6 rounded-full flex items-center justify-center text-[10px] font-bold border transition-colors duration-300 ${
                  done
                    ? 'bg-[#7770E8] border-[#7770E8] text-white'
                    : active
                      ? failed
                        ? 'bg-rose-50 border-rose-400 text-rose-700'
                        : 'bg-white border-[#7770E8] text-[#5E56D6] tp-step-active'
                      : 'bg-white border-[#191A1D]/[0.15] text-[#85858D]'
                }`}
              >
                {done ? <Check size={12} strokeWidth={3} className="tp-step-check" /> : i + 1}
              </span>
              <span className={`text-[11px] font-semibold whitespace-nowrap ${done || active ? 'text-[#191A1D]' : 'text-[#85858D]'}`}>{step}</span>
            </div>
            {i < steps.length - 1 && (
              <span className="relative mx-3 h-[3px] flex-1 rounded-full bg-[#191A1D]/[0.08] overflow-hidden" aria-hidden="true">
                <span
                  className="tp-step-line absolute inset-y-0 left-0 rounded-full bg-[#7770E8]"
                  style={{ width: `${fill * 100}%` }}
                />
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
