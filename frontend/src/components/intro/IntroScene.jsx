import { ChevronDown } from 'lucide-react';
import MainFileHolder3D from './MainFileHolder3D';
import AnimatedDocument3D from './AnimatedDocument3D';
import FeatureReveal from './FeatureReveal';

/**
 * Pure stateless visual renderer for all 11 3D file-holder stages.
 * Driven symmetrically (forwards and backwards) by the single normalized
 * scroll state `scene` computed in CameraController.js.
 */
export default function IntroScene({ scene, reducedMotion = false }) {
  const cameraTransform = reducedMotion
    ? `scale(${scene.cameraScale.toFixed(3)})`
    : `translate3d(0, ${scene.cameraY.toFixed(1)}px, 0) scale(${scene.cameraScale.toFixed(3)}) rotateX(${scene.holderRotateX.toFixed(2)}deg) rotateY(${scene.holderRotateY.toFixed(2)}deg)`;

  const introScaleOut = reducedMotion ? 1 : 1 - scene.appRevealProgress * 0.06;

  return (
    <div
      className="pointer-events-none absolute inset-0 z-10 overflow-hidden flex flex-col items-center justify-center perspective-desk"
      style={{
        opacity: scene.introSceneOpacity,
        transform: `scale(${introScaleOut.toFixed(4)})`,
        visibility: scene.introSceneOpacity > 0.005 ? 'visible' : 'hidden',
        willChange: 'transform, opacity',
      }}
    >
      {/* Ambient Decorative Color Blurs */}
      <div
        className="pointer-events-none absolute -top-24 left-1/4 w-[420px] h-[420px] rounded-full blur-3xl opacity-45"
        style={{ background: 'radial-gradient(circle, rgba(119,112,232,0.22), transparent 70%)' }}
      />
      <div
        className="pointer-events-none absolute -bottom-24 right-1/5 w-[440px] h-[440px] rounded-full blur-3xl opacity-40"
        style={{ background: 'radial-gradient(circle, rgba(16,185,129,0.16), transparent 70%)' }}
      />

      {/* Stage 1 Hero Typography Overlay (fades symmetrically with scroll) */}
      {scene.heroTitleOpacity > 0.01 && (
        <div
          className="pointer-events-none select-none absolute top-14 sm:top-16 inset-x-0 z-20 flex flex-col items-center text-center px-6"
          style={{
            opacity: scene.heroTitleOpacity,
            transform: `translate3d(0, ${scene.heroTitleTranslateY.toFixed(1)}px, 0)`,
          }}
        >
          <h1 className="font-display text-4xl sm:text-5xl md:text-6xl font-bold tracking-tight text-[#191A1D]">
            Everything in its place.
          </h1>
          <p className="mt-3 text-base sm:text-lg text-[#5C5D66] max-w-md font-normal">
            Meet your smarter file workspace.
          </p>
          <div className="mt-5 inline-flex items-center gap-2 px-4 py-1.5 rounded-full bg-white/75 backdrop-blur border border-black/10 text-[11px] font-mono font-semibold tracking-[0.22em] text-[#7770E8] shadow-sm">
            <span>SCROLL TO EXPLORE</span>
            <ChevronDown className="w-3.5 h-3.5 animate-scroll-cue" />
          </div>
        </div>
      )}

      {/* 3D Camera Rig holding Central File Holder */}
      <div
        className="relative w-full max-w-4xl flex flex-col items-center justify-center preserve-3d mt-8 sm:mt-10"
        style={{
          transform: cameraTransform,
          willChange: 'transform',
        }}
      >
        <MainFileHolder3D
          mainFolderLift={scene.mainFolderLift}
          mainFolderOpen={scene.mainFolderOpen}
          docsReturnProgress={scene.docsReturnProgress}
          spotlightDim={scene.holderSpotlightDim}
          reducedMotion={reducedMotion}
        />
      </div>

      {/* Active Emerging Feature 3D Document Overlay + Editorial Caption (Stages 4–8) */}
      {scene.activeFeature && (
        <div className="pointer-events-none absolute inset-0 z-20 flex flex-col items-center justify-center gap-5 pt-4 pb-16 px-4 perspective-desk">
          <div className="w-full max-w-xl flex items-center justify-center min-h-[270px] preserve-3d">
            {scene.documents.map((doc) => (
              <AnimatedDocument3D
                key={doc.id}
                doc={doc}
                reducedMotion={reducedMotion}
              />
            ))}
          </div>
          <FeatureReveal
            activeFeature={scene.activeFeature}
            reducedMotion={reducedMotion}
          />
        </div>
      )}

      {/* Stage 9 & Stage 10/11 atmospheric status labels */}
      {scene.activeStageIndex === 8 && (
        <div className="pointer-events-none absolute top-20 inset-x-0 z-20 flex flex-col items-center text-center px-6">
          <span className="text-[11px] font-mono font-semibold uppercase tracking-[0.2em] text-[#7770E8] mb-2">
            09 · UNIFIED WORKSPACE
          </span>
          <h2 className="font-display text-2xl sm:text-3xl font-bold text-[#191A1D]">
            Ready when you are.
          </h2>
        </div>
      )}

      {scene.activeStageIndex >= 9 && scene.introSceneOpacity > 0.15 && (
        <div className="pointer-events-none absolute top-20 inset-x-0 z-20 flex flex-col items-center text-center px-6">
          <span className="text-[11px] font-mono font-semibold uppercase tracking-[0.2em] text-[#10B981] mb-2">
            {scene.activeStageIndex === 10 ? '11 · LAUNCHING' : '10 · CLOSING'}
          </span>
          <h2 className="font-display text-2xl sm:text-3xl font-bold text-[#191A1D]">
            Opening TaskPilot Workspace
          </h2>
        </div>
      )}
    </div>
  );
}
