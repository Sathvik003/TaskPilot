import { clamp01 } from './CameraController';

/**
 * Large luminous hero center folder housed inside MainFileHolder3D.
 * Lifts smoothly forward, hinges open to reveal brightly lit documents inside,
 * and welcomes visual docs returning in Stage 9 before closing in Stage 10.
 */
export default function AnimatedFolder3D({
  lift = 0,
  open = 0,
  returnProgress = 0,
  reducedMotion = false,
}) {
  const safeLift = clamp01(lift);
  const safeOpen = clamp01(open);
  const safeReturn = clamp01(returnProgress);

  const translateY = reducedMotion ? 0 : -safeLift * 28;
  const translateZ = reducedMotion ? 0 : safeLift * 68;
  const flapAngle = reducedMotion ? -safeOpen * 22 : -safeOpen * 58;
  const sheetRise = reducedMotion ? safeOpen * 10 : safeOpen * 26 - safeReturn * 16;

  return (
    <div
      className="relative w-[240px] sm:w-[278px] h-[212px] preserve-3d select-none"
      style={{
        transform: `translate3d(0, ${translateY.toFixed(1)}px, ${translateZ.toFixed(1)}px)`,
        willChange: 'transform',
      }}
    >
      {/* Back Folder Wall + Signature Tab */}
      <div
        className="absolute inset-0 rounded-[24px] border border-indigo-300/60"
        style={{
          background: 'linear-gradient(155deg, #6366F1 0%, #4F46E5 55%, #4338CA 100%)',
          boxShadow:
            safeOpen > 0.1
              ? '0 28px 56px -14px rgba(79, 70, 229, 0.55)'
              : '0 20px 40px -16px rgba(49, 46, 129, 0.45)',
        }}
      >
        <div
          className="absolute -top-5 left-5 w-28 h-7 rounded-t-2xl flex items-center px-3"
          style={{ background: 'linear-gradient(180deg, #818CF8 0%, #6366F1 100%)' }}
        >
          <span className="text-[10px] font-mono font-bold tracking-widest text-white/95 uppercase">
            TaskPilot
          </span>
        </div>

        {/* Left & right side depth panels */}
        <div
          className="absolute left-0 top-4 bottom-4 w-3 rounded-l-xl opacity-80"
          style={{
            background: 'linear-gradient(90deg, #3730A3 0%, #4F46E5 100%)',
            transform: 'rotateY(70deg)',
            transformOrigin: 'left center',
          }}
        />
        <div
          className="absolute right-0 top-4 bottom-4 w-3 rounded-r-xl opacity-80"
          style={{
            background: 'linear-gradient(270deg, #3730A3 0%, #4F46E5 100%)',
            transform: 'rotateY(-70deg)',
            transformOrigin: 'right center',
          }}
        />
      </div>

      {/* Interior glow when open */}
      <div
        className="absolute inset-x-3 top-3 bottom-6 rounded-2xl pointer-events-none transition-opacity duration-300"
        style={{
          opacity: safeOpen * 0.9,
          background:
            'radial-gradient(circle at 50% 25%, rgba(255,255,255,0.65) 0%, rgba(199,210,254,0.22) 60%, transparent 100%)',
          transform: 'translate3d(0, 0, 8px)',
        }}
      />

      {/* Five colorful interior documents standing inside the main folder */}
      <div
        className="absolute inset-x-4 top-5 bottom-8 preserve-3d pointer-events-none"
        style={{ transform: 'translate3d(0, 0, 14px)' }}
      >
        <div
          className="absolute inset-x-3 h-[126px] rounded-xl border border-blue-200/80 shadow-sm"
          style={{
            background: 'linear-gradient(180deg, #EFF6FF 0%, #DBEAFE 100%)',
            transform: `translate3d(-8px, ${(-6 - sheetRise * 0.55).toFixed(1)}px, 2px) rotateZ(-3deg)`,
          }}
        />
        <div
          className="absolute inset-x-3 h-[126px] rounded-xl border border-amber-200/80 shadow-sm"
          style={{
            background: 'linear-gradient(180deg, #FEFCE8 0%, #FEF08A 100%)',
            transform: `translate3d(8px, ${(-9 - sheetRise * 0.72).toFixed(1)}px, 6px) rotateZ(2.5deg)`,
          }}
        />
        <div
          className="absolute inset-x-3 h-[126px] rounded-xl border border-pink-200/80 shadow-sm"
          style={{
            background: 'linear-gradient(180deg, #FDF2F8 0%, #FBCFE8 100%)',
            transform: `translate3d(-4px, ${(-12 - sheetRise * 0.85).toFixed(1)}px, 10px) rotateZ(-1.5deg)`,
          }}
        />
        <div
          className="absolute inset-x-3 h-[126px] rounded-xl border border-orange-200/80 shadow-sm"
          style={{
            background: 'linear-gradient(180deg, #FFF7ED 0%, #FED7AA 100%)',
            transform: `translate3d(5px, ${(-14 - sheetRise * 0.95).toFixed(1)}px, 14px) rotateZ(1deg)`,
          }}
        />
        <div
          className="absolute inset-x-2 h-[128px] rounded-xl bg-white border border-emerald-200 shadow-md flex flex-col justify-between p-3"
          style={{
            transform: `translate3d(0, ${(-16 - sheetRise).toFixed(1)}px, 18px)`,
          }}
        >
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-full bg-[#2563EB]" />
              <span className="w-2.5 h-2.5 rounded-full bg-[#FACC15]" />
              <span className="w-2.5 h-2.5 rounded-full bg-[#EC4899]" />
              <span className="w-2.5 h-2.5 rounded-full bg-[#FF6B4A]" />
              <span className="w-2.5 h-2.5 rounded-full bg-[#10B981]" />
            </div>
            <span className="text-[9px] font-mono font-bold text-indigo-600">
              {safeReturn > 0.2 ? 'SYNCED' : 'WORKSPACE'}
            </span>
          </div>
          <div className="space-y-1.5 opacity-60">
            <div className="h-1.5 rounded-full bg-indigo-200 w-3/4" />
            <div className="h-1.5 rounded-full bg-indigo-100 w-1/2" />
          </div>
        </div>
      </div>

      {/* Hinged Front Flap */}
      <div
        className="absolute inset-x-0 bottom-0 h-[156px] rounded-[24px] border-t border-white/40 flex flex-col justify-between p-5"
        style={{
          background: 'linear-gradient(155deg, #7C73F2 0%, #5B53E8 58%, #4338CA 100%)',
          transformOrigin: 'bottom center',
          transform: `translate3d(0, 0, 26px) rotateX(${flapAngle.toFixed(1)}deg)`,
          boxShadow: '0 18px 34px -10px rgba(67, 56, 202, 0.48)',
          willChange: 'transform',
        }}
      >
        <div className="flex items-center justify-between">
          <span className="px-2.5 py-0.5 rounded-full bg-white/18 text-[10px] font-mono font-semibold text-white tracking-wider">
            MAIN FOLDER
          </span>
          <span className="w-2.5 h-2.5 rounded-full bg-emerald-300 shadow-[0_0_10px_rgba(110,231,183,0.9)]" />
        </div>

        <div className="flex items-end justify-between">
          <div>
            <div className="text-white font-display font-semibold text-base tracking-tight">
              Core Workspace
            </div>
            <div className="text-[11px] text-indigo-100/90">5 guided workflows inside</div>
          </div>
          <div className="w-9 h-9 rounded-xl bg-white/15 border border-white/25 flex items-center justify-center">
            <div className="w-3.5 h-3.5 rounded-md bg-white/85" />
          </div>
        </div>
      </div>
    </div>
  );
}
