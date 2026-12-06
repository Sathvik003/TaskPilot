import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useWorkspace } from '../../context/workspaceStore';
import {
  INTRO_STAGES,
  clamp01,
  computeIntroCameraState,
} from './CameraController';
import IntroScene from './IntroScene';
import IntroProgress from './IntroProgress';
import ApplicationReveal from './ApplicationReveal';

const RUNWAY_VH = 720;

/**
 * Unified, single-progress scroll controller spanning the entire 11-stage
 * 3D introduction AND the continuous reversible reveal of the live TaskPilot
 * application (`progress ∈ [0, 1]`).
 *
 * - Scrolling down (`0 -> 1`): plays Stage 1 -> Stage 11 -> TaskPilot Dashboard.
 * - Scrolling up from top (`1 -> 0`): reverses Stage 11 -> ... -> Stage 1 cleanly.
 * - Never writes completion locks to storage and never remounts WorkspaceProvider.
 */
export default function IntroExperience({ children }) {
  const { reducedMotion, mainScrollRef, activeNav, navigateToSection } = useWorkspace();

  const masterScrollRef = useRef(null);
  const rawProgressRef = useRef(0);
  const smoothProgressRef = useRef(0);
  const wasLockedRef = useRef(false);

  const [progress, setProgress] = useState(0);
  const isOnDashboard = activeNav === 'dashboard';

  // Continuous symmetric rAF smoothing across forward and reverse scrolling
  useEffect(() => {
    let rafId = 0;

    const tick = () => {
      const target = rawProgressRef.current;
      const current = smoothProgressRef.current;
      const diff = target - current;

      if (reducedMotion || Math.abs(diff) < 0.0006) {
        if (current !== target) {
          smoothProgressRef.current = target;
          setProgress(target);
        }
      } else {
        const next = current + diff * 0.16;
        smoothProgressRef.current = next;
        setProgress(next);
      }

      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(rafId);
  }, [reducedMotion]);

  const handleMasterScroll = useCallback(() => {
    const el = masterScrollRef.current;
    if (!el) return;
    const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
    rawProgressRef.current = clamp01(el.scrollTop / maxScroll);
  }, []);

  const scrollToProgress = useCallback(
    (targetNorm, { immediate = false } = {}) => {
      const el = masterScrollRef.current;
      if (!el) return;

      const clamped = clamp01(targetNorm);
      const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
      const destTop = clamped * maxScroll;

      if (immediate || reducedMotion) {
        el.scrollTop = destTop;
        rawProgressRef.current = clamped;
        if (reducedMotion) {
          smoothProgressRef.current = clamped;
          setProgress(clamped);
        }
      } else {
        el.scrollTo({
          top: destTop,
          behavior: 'smooth',
        });
      }
    },
    [reducedMotion],
  );

  const jumpToStage = useCallback(
    (stageIndex) => {
      const clampedIdx = Math.max(0, Math.min(INTRO_STAGES.length - 1, stageIndex));
      const stage = INTRO_STAGES[clampedIdx];
      if (!stage) return;
      scrollToProgress(stage.target);
    },
    [scrollToProgress],
  );

  const handleSkip = useCallback(() => {
    const el = masterScrollRef.current;
    if (!el) return;
    const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);

    // Jump outer scrollbar cleanly to 100%, keeping reverse scroll ready immediately
    el.scrollTop = maxScroll;
    rawProgressRef.current = 1;
    if (!reducedMotion && smoothProgressRef.current < 0.925) {
      smoothProgressRef.current = 0.925;
      setProgress(0.925);
    } else {
      smoothProgressRef.current = 1;
      setProgress(1);
    }
  }, [reducedMotion]);

  // Forward upward wheel events from top of Dashboard straight back into the shared scroll runway
  const handleDashboardReverseWheel = useCallback(
    (deltaY) => {
      if (!isOnDashboard) return;
      const el = masterScrollRef.current;
      if (!el) return;
      const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
      const nextTop = Math.max(0, el.scrollTop + deltaY * 1.35);
      el.scrollTop = nextTop;
      rawProgressRef.current = clamp01(nextTop / maxScroll);
    },
    [isOnDashboard],
  );

  // SettingsView optional trigger smoothly navigates to Dashboard and returns to Stage 1
  useEffect(() => {
    const handleReplay = () => {
      if (mainScrollRef?.current) {
        mainScrollRef.current.scrollTop = 0;
      }
      navigateToSection('dashboard');
      window.requestAnimationFrame(() => {
        scrollToProgress(0);
      });
    };

    window.addEventListener('taskpilot:replay-intro', handleReplay);
    return () => window.removeEventListener('taskpilot:replay-intro', handleReplay);
  }, [mainScrollRef, navigateToSection, scrollToProgress]);

  const scene = useMemo(
    () => computeIntroCameraState(progress, reducedMotion),
    [progress, reducedMotion],
  );

  const isDashboardInteractive = progress >= 0.985;
  const lockOuterScroll = isDashboardInteractive && !isOnDashboard;

  // Preserve outer runway at 100% while navigating non-Dashboard pages, and restore seamlessly on return
  useEffect(() => {
    const el = masterScrollRef.current;
    if (!el) return;

    if (lockOuterScroll) {
      wasLockedRef.current = true;
      const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
      if (el.scrollTop < maxScroll) {
        el.scrollTop = maxScroll;
      }
      rawProgressRef.current = 1;
      return;
    }

    if (wasLockedRef.current) {
      wasLockedRef.current = false;
      const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
      el.scrollTop = maxScroll;
      rawProgressRef.current = 1;
      smoothProgressRef.current = 1;
    }
  }, [lockOuterScroll]);

  // Keyboard navigation while in the 3D intro sequence
  useEffect(() => {
    const onKeyDown = (event) => {
      if (isDashboardInteractive) return;

      const tag = event.target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

      if (event.key === 'Escape') {
        event.preventDefault();
        handleSkip();
        return;
      }

      if (event.key === 'ArrowDown' || event.key === 'PageDown' || event.key === ' ') {
        event.preventDefault();
        if (scene.activeStageIndex >= INTRO_STAGES.length - 1) {
          handleSkip();
        } else {
          jumpToStage(scene.activeStageIndex + 1);
        }
      } else if (event.key === 'ArrowUp' || event.key === 'PageUp') {
        event.preventDefault();
        jumpToStage(scene.activeStageIndex - 1);
      } else if (event.key === 'Home') {
        event.preventDefault();
        jumpToStage(0);
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleSkip, isDashboardInteractive, jumpToStage, scene.activeStageIndex]);

  // Focus master scroll container on launch and when reversing back from the workspace
  useEffect(() => {
    if (isDashboardInteractive) return;
    const el = masterScrollRef.current;
    if (el) {
      el.focus({ preventScroll: true });
    }
  }, [isDashboardInteractive]);

  return (
    <div
      ref={masterScrollRef}
      onScroll={() => {
        if (!lockOuterScroll) handleMasterScroll();
      }}
      tabIndex={0}
      aria-label="TaskPilot Continuous Scroll Workspace"
      className={`h-screen w-screen overflow-x-hidden intro-desk-backdrop focus:outline-none ${
        lockOuterScroll ? 'overflow-y-hidden' : 'overflow-y-auto'
      }`}
    >
      {/* Unified scroll runway controlling both forward & reverse progression */}
      <div style={{ height: `${RUNWAY_VH}vh` }} className="relative w-full">
        <div className="sticky top-0 h-screen w-full overflow-hidden">
          <IntroScene scene={scene} reducedMotion={reducedMotion} />

          <ApplicationReveal
            revealProgress={scene.appRevealProgress}
            isInteractive={isDashboardInteractive}
            isReverseScrollAllowed={isOnDashboard}
            onReverseScrollUp={handleDashboardReverseWheel}
          >
            {children}
          </ApplicationReveal>

          <IntroProgress
            progress={progress}
            appRevealProgress={scene.appRevealProgress}
            activeStageIndex={scene.activeStageIndex}
            currentStage={scene.currentStage}
            onJumpToStage={jumpToStage}
            onSkip={handleSkip}
            reducedMotion={reducedMotion}
          />
        </div>
      </div>
    </div>
  );
}
