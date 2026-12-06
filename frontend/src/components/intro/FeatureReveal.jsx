import { clamp01 } from './CameraController';

/**
 * Clean, spacious feature caption synced to whichever 3D document card
 * is currently emerged during Stages 4–8.
 */
export default function FeatureReveal({ activeFeature, reducedMotion = false }) {
  if (!activeFeature) return null;

  const opacity = clamp01(activeFeature.textOpacity);
  if (opacity <= 0.01) return null;

  const shiftY = reducedMotion ? 0 : (1 - opacity) * 16;

  return (
    <div
      className="pointer-events-none select-none flex flex-col items-center text-center max-w-lg px-6"
      style={{
        opacity,
        transform: `translate3d(0, ${shiftY.toFixed(1)}px, 0)`,
        willChange: 'transform, opacity',
      }}
    >
      <div
        className="inline-flex items-center gap-2 px-3.5 py-1 rounded-full border text-[11px] font-mono font-semibold tracking-[0.16em] uppercase mb-3 bg-white/85 backdrop-blur-md shadow-sm"
        style={{
          color: activeFeature.accentHex,
          borderColor: `${activeFeature.accentHex}38`,
        }}
      >
        <span
          className="w-2 h-2 rounded-full"
          style={{ backgroundColor: activeFeature.accentHex }}
        />
        {activeFeature.eyebrow}
      </div>

      <h2 className="font-display text-3xl sm:text-4xl font-bold tracking-tight text-[#191A1D]">
        {activeFeature.title}
      </h2>

      <p className="mt-2.5 text-base sm:text-[17px] text-[#5C5D66] font-normal leading-relaxed">
        {activeFeature.subtitle}
      </p>
    </div>
  );
}
