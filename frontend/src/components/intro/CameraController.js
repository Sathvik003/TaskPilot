/**
 * Scroll-driven 11-stage timeline & 3D camera choreography for TaskPilot's
 * full-screen intro experience.
 *
 * Pure deterministic math — performs no DOM mutations, timers, or backend calls.
 */

export const INTRO_STAGES = [
  { id: 1, key: 'hero', label: 'Workspace Intro', start: 0.0, end: 0.085, target: 0.0 },
  { id: 2, key: 'approach', label: 'Enter File Holder', start: 0.085, end: 0.175, target: 0.135 },
  { id: 3, key: 'open-folder', label: 'Open Main Folder', start: 0.175, end: 0.275, target: 0.23 },
  { id: 4, key: 'scan', label: 'Smart File Scanning', start: 0.275, end: 0.385, target: 0.33 },
  { id: 5, key: 'organize', label: 'Intelligent Organization', start: 0.385, end: 0.495, target: 0.44 },
  { id: 6, key: 'duplicates', label: 'Duplicate Detection', start: 0.495, end: 0.605, target: 0.55 },
  { id: 7, key: 'empty', label: 'Empty File Detection', start: 0.605, end: 0.715, target: 0.66 },
  { id: 8, key: 'recovery', label: 'Safe File Recovery', start: 0.715, end: 0.825, target: 0.77 },
  { id: 9, key: 'return', label: 'Documents Return', start: 0.825, end: 0.885, target: 0.855 },
  { id: 10, key: 'close-pullback', label: 'Close & Pull Back', start: 0.885, end: 0.935, target: 0.91 },
  { id: 11, key: 'reveal', label: 'Enter TaskPilot', start: 0.935, end: 1.0, target: 1.0 },
];

export const FEATURE_FILES = [
  {
    id: 'scan',
    stageIndex: 3,
    stageNumber: 4,
    eyebrow: '01 · SMART FILE SCANNING',
    title: 'Scan your workspace',
    subtitle: 'Discover files and folders in one place.',
    accentHex: '#2563EB',
    surfaceHex: '#EFF6FF',
    glowRgba: 'rgba(37, 99, 235, 0.26)',
    start: 0.275,
    end: 0.385,
  },
  {
    id: 'organize',
    stageIndex: 4,
    stageNumber: 5,
    eyebrow: '02 · INTELLIGENT ORGANIZATION',
    title: 'Organize effortlessly',
    subtitle: 'Keep your files organized by category.',
    accentHex: '#FACC15',
    surfaceHex: '#FEFCE8',
    glowRgba: 'rgba(250, 204, 21, 0.28)',
    start: 0.385,
    end: 0.495,
  },
  {
    id: 'duplicates',
    stageIndex: 5,
    stageNumber: 6,
    eyebrow: '03 · DUPLICATE DETECTION',
    title: 'Find duplicate files',
    subtitle: 'Identify duplicate content and review redundant copies.',
    accentHex: '#EC4899',
    secondaryHex: '#8B5CF6',
    surfaceHex: '#FDF2F8',
    glowRgba: 'rgba(236, 72, 153, 0.26)',
    start: 0.495,
    end: 0.605,
  },
  {
    id: 'empty',
    stageIndex: 6,
    stageNumber: 7,
    eyebrow: '04 · EMPTY FILE DETECTION',
    title: 'Find empty files',
    subtitle: 'Identify empty files and folders for review.',
    accentHex: '#FF6B4A',
    surfaceHex: '#FFF5F2',
    glowRgba: 'rgba(255, 107, 74, 0.26)',
    start: 0.605,
    end: 0.715,
  },
  {
    id: 'recovery',
    stageIndex: 7,
    stageNumber: 8,
    eyebrow: '05 · SAFE FILE RECOVERY',
    title: 'Stay in control',
    subtitle: 'Review operations and safely restore files when needed.',
    accentHex: '#10B981',
    surfaceHex: '#ECFDF5',
    glowRgba: 'rgba(16, 185, 129, 0.26)',
    start: 0.715,
    end: 0.825,
  },
];

export function clamp01(value) {
  if (value <= 0) return 0;
  if (value >= 1) return 1;
  return value;
}

export function rangeProgress(value, start, end) {
  if (end <= start) return value >= end ? 1 : 0;
  return clamp01((value - start) / (end - start));
}

export function easeOutCubic(t) {
  const x = clamp01(t);
  return 1 - Math.pow(1 - x, 3);
}

export function easeInOutCubic(t) {
  const x = clamp01(t);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
}

export function lerp(a, b, t) {
  return a + (b - a) * clamp01(t);
}

/**
 * Computes normalized lifecycle weights for each emerging feature document.
 * Each file smoothly emerges (0..0.24), holds prominently open (0.24..0.76),
 * and retracts back toward the main folder (0.76..1.0).
 */
function computeDocumentTimeline(progress, feature) {
  const local = rangeProgress(progress, feature.start, feature.end);
  const emerge = easeOutCubic(rangeProgress(local, 0.0, 0.26));
  const close = easeInOutCubic(rangeProgress(local, 0.76, 1.0));
  const presence = clamp01(emerge * (1 - close));
  const openAngle = lerp(22, 0, emerge) + lerp(0, 18, close);
  const liftY = lerp(96, -8, emerge) + lerp(0, 82, close);
  const translateZ = lerp(-90, 120, emerge) + lerp(0, -140, close);
  const textOpacity = clamp01(
    rangeProgress(local, 0.14, 0.34) * (1 - rangeProgress(local, 0.74, 0.92)),
  );

  return {
    id: feature.id,
    local,
    emerge,
    close,
    presence,
    isVisible: local > 0.002 && local < 0.998,
    openAngle,
    liftY,
    translateZ,
    textOpacity,
  };
}

/**
 * Computes full camera and scene choreography from normalized scroll progress [0..1].
 */
export function computeIntroCameraState(rawProgress, reducedMotion = false) {
  const p = clamp01(rawProgress);

  let activeStageIndex = INTRO_STAGES.findIndex((stage) => p >= stage.start && p < stage.end);
  if (activeStageIndex === -1) {
    activeStageIndex = p >= 0.935 ? 10 : 0;
  }
  const currentStage = INTRO_STAGES[activeStageIndex];

  // Hero text fades quickly as scrolling starts
  const heroTitleOpacity = 1 - easeOutCubic(rangeProgress(p, 0.015, 0.085));
  const heroTitleTranslateY = lerp(0, -28, easeOutCubic(rangeProgress(p, 0.015, 0.085)));

  // Camera zoom into holder during Stage 2..3, hold closer during docs 4..8, pull back in Stage 10..11
  const zoomIn = easeInOutCubic(rangeProgress(p, 0.08, 0.24));
  const pullBack = easeInOutCubic(rangeProgress(p, 0.87, 0.94));
  const finalReveal = easeInOutCubic(rangeProgress(p, 0.925, 1.0));

  const cameraScale = reducedMotion
    ? lerp(1, 0.94, finalReveal)
    : lerp(1, 1.32, zoomIn) * lerp(1, 0.76, pullBack) * lerp(1, 0.88, finalReveal);

  const cameraY = reducedMotion
    ? 0
    : lerp(18, -14, zoomIn) + lerp(0, 26, pullBack);

  const holderRotateX = reducedMotion
    ? 4
    : lerp(14, 5, zoomIn) + lerp(0, 9, pullBack);

  const holderRotateY = reducedMotion
    ? 0
    : lerp(-9, 0, zoomIn) + lerp(0, 4, pullBack);

  // Main folder lift & hinge opening (Stage 3..9)
  const folderLiftIn = easeOutCubic(rangeProgress(p, 0.165, 0.255));
  const folderLiftOut = easeInOutCubic(rangeProgress(p, 0.88, 0.935));
  const mainFolderLift = clamp01(folderLiftIn * (1 - folderLiftOut));

  const folderOpenIn = easeOutCubic(rangeProgress(p, 0.19, 0.275));
  const folderCloseOut = easeInOutCubic(rangeProgress(p, 0.885, 0.935));
  const mainFolderOpen = clamp01(folderOpenIn * (1 - folderCloseOut));

  // Return animation indicator (Stage 9)
  const docsReturnProgress = easeInOutCubic(rangeProgress(p, 0.825, 0.885));

  // Dim the background holder slightly while individual feature docs take center stage
  const stageFocusIn = easeInOutCubic(rangeProgress(p, 0.265, 0.315));
  const stageFocusOut = easeInOutCubic(rangeProgress(p, 0.81, 0.865));
  const holderSpotlightDim = clamp01(stageFocusIn * (1 - stageFocusOut));

  const documents = FEATURE_FILES.map((feature) => ({
    ...feature,
    ...computeDocumentTimeline(p, feature),
  }));

  const activeFeature =
    documents.find((doc) => doc.local > 0 && doc.local < 1 && doc.presence > 0.08) || null;

  // Stage 11 fade/scale out of entire intro stage
  const introSceneOpacity = 1 - finalReveal;

  return {
    progress: p,
    activeStageIndex,
    currentStage,
    heroTitleOpacity,
    heroTitleTranslateY,
    cameraScale,
    cameraY,
    holderRotateX,
    holderRotateY,
    mainFolderLift,
    mainFolderOpen,
    docsReturnProgress,
    holderSpotlightDim,
    documents,
    activeFeature,
    appRevealProgress: finalReveal,
    introSceneOpacity,
  };
}
