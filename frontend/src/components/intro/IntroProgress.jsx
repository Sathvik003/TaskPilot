import { ArrowDown, ArrowUp, SkipForward } from 'lucide-react';
import { INTRO_STAGES } from './CameraController';

/**
 * Unobtrusive HUD rendered during the 3D intro sequence.
 * Fades out smoothly during Stage 11 so it never overlaps TopBar controls,
 * and returns automatically whenever the user scrolls back up into the 3D scene.
 */
export default function IntroProgress({
  progress = 0,
  appRevealProgress = 0,
  activeStageIndex = 0,
  currentStage,
  onJumpToStage,
  onSkip,
  reducedMotion = false,
}) {
  const hudOpacity = Math.max(0, Math.min(1, 1 - appRevealProgress * 2.4));
  if (hudOpacity <= 0.01) return null;

  const pct = Math.round(Math.min(100, Math.max(0, progress * 100)));
  const totalStages = INTRO_STAGES.length;
  const stageNum = currentStage ? currentStage.id : activeStageIndex + 1;
  const stageLabel = currentStage ? currentStage.label : 'Workspace Intro';

  const canPrev = activeStageIndex > 0;
  const canNext = activeStageIndex < totalStages - 1;
  const interactive = appRevealProgress < 0.35;

  return (
    <div
      style={{
        opacity: hudOpacity,
        pointerEvents: interactive ? 'auto' : 'none',
      }}
      className="transition-opacity duration-150"
    >
      {/* Top-right Skip Intro + Subtle Brand Badge */}
      <div className="fixed top-5 left-5 right-7 z-30 flex items-center justify-between pointer-events-none">
        <div
          className={`inline-flex items-center gap-2.5 px-3.5 py-2 rounded-full bg-white/80 backdrop-blur-md border border-black/10 shadow-sm ${
            interactive ? 'pointer-events-auto' : 'pointer-events-none'
          }`}
        >
          <span className="w-6 h-6 rounded-lg bg-[#7770E8] text-white font-display font-bold text-xs flex items-center justify-center shadow-sm">
            T
          </span>
          <span className="font-display font-semibold text-xs tracking-tight text-[#191A1D]">
            TaskPilot
          </span>
          <span className="text-[10px] font-mono text-[#85858D] border-l border-black/10 pl-2">
            3D TOUR
          </span>
        </div>

        <button
          type="button"
          onClick={onSkip}
          className={`inline-flex items-center gap-2 px-4 py-2 rounded-full bg-[#191A1D] hover:bg-[#2B2D33] text-white text-xs font-medium shadow-md transition-all duration-200 hover:scale-[1.02] active:scale-[0.98] cursor-pointer ${
            interactive ? 'pointer-events-auto' : 'pointer-events-none'
          }`}
          title="Jump straight to workspace (scroll up anytime to return)"
        >
          <span>Skip Intro</span>
          <SkipForward className="w-3.5 h-3.5" />
        </button>
      </div>

      {/* Bottom Stage Indicator + Step Controls */}
      <div
        className={`fixed bottom-5 left-1/2 -translate-x-1/2 z-30 flex flex-col items-center gap-2 max-w-[94vw] ${
          interactive ? 'pointer-events-auto' : 'pointer-events-none'
        }`}
      >
        <div className="inline-flex items-center gap-3 px-4 py-2 rounded-full bg-white/85 backdrop-blur-md border border-black/10 shadow-lg">
          <button
            type="button"
            disabled={!canPrev}
            onClick={() => onJumpToStage(activeStageIndex - 1)}
            aria-label="Previous intro stage"
            className="w-7 h-7 rounded-full flex items-center justify-center text-[#191A1D] hover:bg-black/5 disabled:opacity-30 disabled:pointer-events-none transition-colors cursor-pointer"
          >
            <ArrowUp className="w-3.5 h-3.5" />
          </button>

          <div className="flex items-center gap-2.5">
            <span className="text-[11px] font-mono font-semibold text-[#7770E8] tabular-nums">
              {String(stageNum).padStart(2, '0')} / {totalStages}
            </span>
            <span className="text-xs font-medium text-[#191A1D] hidden sm:inline">
              {stageLabel}
            </span>
          </div>

          <div className="flex items-center gap-1.5 px-1" role="tablist" aria-label="Intro stages">
            {INTRO_STAGES.map((stage, idx) => {
              const isActive = idx === activeStageIndex;
              const isPassed = idx < activeStageIndex;
              return (
                <button
                  key={stage.key}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  aria-label={`Stage ${stage.id}: ${stage.label}`}
                  title={`Stage ${stage.id}: ${stage.label}`}
                  onClick={() => onJumpToStage(idx)}
                  className={`h-2 rounded-full transition-all duration-200 cursor-pointer ${
                    isActive
                      ? 'w-5 bg-[#7770E8]'
                      : isPassed
                        ? 'w-2 bg-[#7770E8]/45 hover:bg-[#7770E8]/75'
                        : 'w-2 bg-black/15 hover:bg-black/30'
                  }`}
                />
              );
            })}
          </div>

          <button
            type="button"
            disabled={!canNext}
            onClick={() => (canNext ? onJumpToStage(activeStageIndex + 1) : onSkip())}
            aria-label="Next intro stage"
            className="w-7 h-7 rounded-full flex items-center justify-center text-[#191A1D] hover:bg-black/5 disabled:opacity-30 disabled:pointer-events-none transition-colors cursor-pointer"
          >
            <ArrowDown className="w-3.5 h-3.5" />
          </button>

          <span className="hidden md:inline text-[10px] font-mono text-[#85858D] tabular-nums pl-1 border-l border-black/10">
            {pct}%
          </span>
        </div>

        {reducedMotion && (
          <div className="text-[11px] text-[#5C5D66] bg-white/80 backdrop-blur px-3 py-1 rounded-full border border-black/10">
            Reduced motion active · Use arrows or dots to step through
          </div>
        )}
      </div>
    </div>
  );
}
