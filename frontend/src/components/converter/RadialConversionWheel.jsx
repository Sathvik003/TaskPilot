import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  FileText,
  Image as ImageIcon,
  FileSpreadsheet,
  Layers,
  Sparkles,
  AlertCircle,
  FileCode,
  Braces,
  Presentation,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';

function polarToCartesian(cx, cy, r, angleDeg) {
  const rad = ((angleDeg - 90) * Math.PI) / 180;
  return {
    x: cx + r * Math.cos(rad),
    y: cy + r * Math.sin(rad),
  };
}

function buildAnnularWedgePath(cx, cy, innerR, outerR, startAngle, endAngle) {
  const outerStart = polarToCartesian(cx, cy, outerR, startAngle);
  const outerEnd = polarToCartesian(cx, cy, outerR, endAngle);
  const innerEnd = polarToCartesian(cx, cy, innerR, endAngle);
  const innerStart = polarToCartesian(cx, cy, innerR, startAngle);
  const largeArc = endAngle - startAngle > 180 ? 1 : 0;

  return [
    `M ${outerStart.x.toFixed(2)} ${outerStart.y.toFixed(2)}`,
    `A ${outerR} ${outerR} 0 ${largeArc} 1 ${outerEnd.x.toFixed(2)} ${outerEnd.y.toFixed(2)}`,
    `L ${innerEnd.x.toFixed(2)} ${innerEnd.y.toFixed(2)}`,
    `A ${innerR} ${innerR} 0 ${largeArc} 0 ${innerStart.x.toFixed(2)} ${innerStart.y.toFixed(2)}`,
    'Z',
  ].join(' ');
}

function getTargetIcon(targetFormat) {
  if (['PNG', 'JPG', 'WEBP', 'GIF', 'BMP'].includes(targetFormat)) return ImageIcon;
  if (['CSV', 'XLSX'].includes(targetFormat)) return FileSpreadsheet;
  if (targetFormat === 'HTML') return FileCode;
  if (targetFormat === 'JSON') return Braces;
  if (targetFormat === 'PPTX') return Presentation;
  if (targetFormat === 'MERGE_PDF') return Layers;
  return FileText;
}

const WHEEL_PAGE_SIZE = 8;

/**
 * Dark-charcoal circular radial conversion wheel reproducing TaskPilot's rotary
 * format selector. Supports click selection, mouse-wheel step rotation, Tab/Arrow
 * keyboard cycling, Reduced Motion mode, and Escape/outside dismissal.
 */
export default function RadialConversionWheel({
  targets = [],
  selectedTarget = null,
  sourceCategory = 'Files',
  sourceFormatLabel = '',
  fileCount = 0,
  onSelectTarget,
  onClose,
  reducedMotion = false,
  compact = false,
}) {
  const containerRef = useRef(null);
  const [hoveredIdx, setHoveredIdx] = useState(null);

  const safeTargets = useMemo(() => targets.filter((t) => t.supported !== false), [targets]);
  const totalPages = Math.max(1, Math.ceil(safeTargets.length / WHEEL_PAGE_SIZE));

  const selectedGlobalIdx = useMemo(() => {
    if (!selectedTarget) return -1;
    return safeTargets.findIndex((t) => t.target_format === selectedTarget);
  }, [safeTargets, selectedTarget]);

  const [navState, setNavState] = useState({
    forSelected: selectedTarget,
    page: 0,
    focusedIdx: 0,
  });

  const safePage =
    navState.forSelected === selectedTarget
      ? Math.min(navState.page, totalPages - 1)
      : selectedGlobalIdx >= 0
        ? Math.floor(selectedGlobalIdx / WHEEL_PAGE_SIZE)
        : 0;

  const pageTargets = useMemo(() => {
    const start = safePage * WHEEL_PAGE_SIZE;
    return safeTargets.slice(start, start + WHEEL_PAGE_SIZE);
  }, [safePage, safeTargets]);

  const focusedIdx =
    navState.forSelected === selectedTarget
      ? navState.focusedIdx
      : selectedGlobalIdx >= 0
        ? selectedGlobalIdx % WHEEL_PAGE_SIZE
        : 0;

  const setPage = useCallback(
    (updater) => {
      setNavState((prev) => {
        const curPage =
          prev.forSelected === selectedTarget
            ? Math.min(prev.page, totalPages - 1)
            : selectedGlobalIdx >= 0
              ? Math.floor(selectedGlobalIdx / WHEEL_PAGE_SIZE)
              : 0;
        const curFocus =
          prev.forSelected === selectedTarget
            ? prev.focusedIdx
            : selectedGlobalIdx >= 0
              ? selectedGlobalIdx % WHEEL_PAGE_SIZE
              : 0;
        const nextPage = typeof updater === 'function' ? updater(curPage) : updater;
        return { forSelected: selectedTarget, page: nextPage, focusedIdx: curFocus };
      });
    },
    [selectedGlobalIdx, selectedTarget, totalPages],
  );

  const setFocusedIdx = useCallback(
    (updater) => {
      setNavState((prev) => {
        const curPage =
          prev.forSelected === selectedTarget
            ? Math.min(prev.page, totalPages - 1)
            : selectedGlobalIdx >= 0
              ? Math.floor(selectedGlobalIdx / WHEEL_PAGE_SIZE)
              : 0;
        const curFocus =
          prev.forSelected === selectedTarget
            ? prev.focusedIdx
            : selectedGlobalIdx >= 0
              ? selectedGlobalIdx % WHEEL_PAGE_SIZE
              : 0;
        const nextFocus = typeof updater === 'function' ? updater(curFocus) : updater;
        return { forSelected: selectedTarget, page: curPage, focusedIdx: nextFocus };
      });
    },
    [selectedGlobalIdx, selectedTarget, totalPages],
  );

  const count = pageTargets.length;
  const stepAngle = count > 0 ? 360 / count : 360;

  const activeIndex = useMemo(() => {
    if (hoveredIdx !== null && hoveredIdx < count) return hoveredIdx;
    if (selectedTarget) {
      const selIdx = pageTargets.findIndex((t) => t.target_format === selectedTarget);
      if (selIdx >= 0) return selIdx;
    }
    return count > 0 ? Math.min(focusedIdx, count - 1) : 0;
  }, [count, focusedIdx, hoveredIdx, pageTargets, selectedTarget]);

  const activeOption = count > 0 ? pageTargets[activeIndex] : null;

  const cycleIndex = useCallback(
    (delta) => {
      if (count <= 0) return;
      setHoveredIdx(null);
      if (totalPages > 1) {
        const currentGlobal = safePage * WHEEL_PAGE_SIZE + Math.min(focusedIdx, count - 1);
        const nextGlobal = (currentGlobal + delta + safeTargets.length) % safeTargets.length;
        const nextPage = Math.floor(nextGlobal / WHEEL_PAGE_SIZE);
        setNavState({
          forSelected: selectedTarget,
          page: nextPage,
          focusedIdx: nextGlobal % WHEEL_PAGE_SIZE,
        });
      } else {
        setFocusedIdx((prev) => (prev + delta + count) % count);
      }
    },
    [count, focusedIdx, safePage, safeTargets.length, selectedTarget, setFocusedIdx, totalPages],
  );

  // Mouse wheel rotation over wheel
  const handleWheel = useCallback(
    (event) => {
      if (count <= 1) return;
      event.preventDefault();
      event.stopPropagation();
      const dir = event.deltaY > 0 ? 1 : -1;
      cycleIndex(dir);
    },
    [count, cycleIndex],
  );

  // Keyboard navigation inside the wheel (Arrow keys, Tab cycling, Enter to pick, Esc to close)
  useEffect(() => {
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose?.();
        return;
      }
      if (count <= 0) return;

      if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
        event.preventDefault();
        cycleIndex(1);
      } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
        event.preventDefault();
        cycleIndex(-1);
      } else if (event.key === 'Tab') {
        if (containerRef.current?.contains(document.activeElement) || !onClose) {
          event.preventDefault();
          cycleIndex(event.shiftKey ? -1 : 1);
        }
      } else if (event.key === 'Enter' && activeOption) {
        if (containerRef.current?.contains(document.activeElement)) {
          event.preventDefault();
          onSelectTarget?.(activeOption);
        }
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [activeOption, count, cycleIndex, onClose, onSelectTarget]);

  // Size geometry cleanly for responsive desktop windows
  const size = compact ? 320 : 388;
  const cx = size / 2;
  const cy = size / 2;
  const outerR = compact ? 148 : 178;
  const innerR = compact ? 64 : 76;
  const midR = (outerR + innerR) / 2;
  const gapDeg = count > 1 ? 2.6 : 0;

  const dialRotation = count > 0 ? activeIndex * stepAngle : 0;

  if (count === 0) {
    return (
      <div
        ref={containerRef}
        className="w-[320px] sm:w-[370px] h-[320px] sm:h-[370px] rounded-full bg-[#1C1E22] border border-white/10 shadow-[0_28px_70px_-14px_rgba(12,14,18,0.65)] flex flex-col items-center justify-center p-8 text-center select-none"
      >
        <div className="w-12 h-12 rounded-2xl bg-white/8 text-amber-400 flex items-center justify-center mb-3">
          <AlertCircle size={22} />
        </div>
        <h4 className="text-sm font-bold text-white font-display">No Compatible Formats</h4>
        <p className="text-xs text-[#A1A3AD] mt-1.5 leading-relaxed">
          Select valid supported files of a compatible category to unlock conversion targets.
        </p>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center gap-3">
      <div
        ref={containerRef}
        tabIndex={0}
        onWheel={handleWheel}
        role="listbox"
        aria-label="Conversion target format wheel"
        className="relative flex flex-col items-center justify-center focus:outline-none select-none"
        style={{ width: `${size}px`, height: `${size}px`, maxWidth: '92vw', maxHeight: '92vw' }}
      >
      {/* Subtle dark ambient drop shadow beneath circular wheel */}
      <div
        className="absolute inset-4 rounded-full pointer-events-none"
        style={{
          boxShadow: '0 30px 65px -12px rgba(10, 12, 18, 0.55), 0 0 0 1px rgba(255,255,255,0.06)',
        }}
      />

      {/* Precision SVG Circular Wheel */}
      <svg
        viewBox={`0 0 ${size} ${size}`}
        className="w-full h-full overflow-visible drop-shadow-2xl"
      >
        {/* Outer charcoal bezel */}
        <circle
          cx={cx}
          cy={cy}
          r={outerR + 6}
          fill="#15171A"
          stroke="rgba(255,255,255,0.08)"
          strokeWidth="1.5"
        />

        {/* Smooth rotary highlight ring segment following active wedge */}
        {count > 1 && (
          <g
            style={{
              transformOrigin: `${cx}px ${cy}px`,
              transform: `rotate(${dialRotation.toFixed(1)}deg)`,
              transition: reducedMotion
                ? 'none'
                : 'transform 260ms cubic-bezier(0.22, 1, 0.36, 1)',
            }}
          >
            <path
              d={buildAnnularWedgePath(
                cx,
                cy,
                outerR + 1,
                outerR + 6,
                -stepAngle / 2 + gapDeg / 2,
                stepAngle / 2 - gapDeg / 2,
              )}
              fill="#7770E8"
              opacity="0.92"
            />
          </g>
        )}

        {/* Wedge segments */}
        {pageTargets.map((opt, idx) => {
          const centerAngle = idx * stepAngle;
          const startAngle = centerAngle - stepAngle / 2 + gapDeg / 2;
          const endAngle = centerAngle + stepAngle / 2 - gapDeg / 2;
          const pathData =
            count === 1
              ? ''
              : buildAnnularWedgePath(cx, cy, innerR + 4, outerR, startAngle, endAngle);

          const isSelected = selectedTarget === opt.target_format;
          const isHighlighted = idx === activeIndex;
          const labelPos =
            count === 1
              ? { x: cx, y: cy - (outerR + innerR) / 2 }
              : polarToCartesian(cx, cy, midR, centerAngle);
          const Icon = getTargetIcon(opt.target_format);

          return (
            <g
              key={opt.target_format}
              role="option"
              aria-selected={isSelected}
              tabIndex={-1}
              onMouseEnter={() => setHoveredIdx(idx)}
              onMouseLeave={() => setHoveredIdx(null)}
              onClick={() => {
                setFocusedIdx(idx);
                onSelectTarget?.(opt);
              }}
              className="cursor-pointer group"
            >
              {count === 1 ? (
                <circle
                  cx={cx}
                  cy={cy}
                  r={(outerR + innerR) / 2}
                  fill="none"
                  stroke={isSelected ? '#7770E8' : isHighlighted ? '#2F333C' : '#23262C'}
                  strokeWidth={outerR - innerR - 6}
                />
              ) : (
                <path
                  d={pathData}
                  fill={
                    isSelected
                      ? '#7770E8'
                      : isHighlighted
                        ? '#2E323B'
                        : '#21242A'
                  }
                  stroke={isSelected ? '#A5A0FF' : 'rgba(255,255,255,0.08)'}
                  strokeWidth={isSelected ? '1.6' : '1'}
                  style={{
                    transition: reducedMotion ? 'none' : 'fill 160ms ease, stroke 160ms ease',
                  }}
                />
              )}

              {/* Label + Icon centered within wedge */}
              <foreignObject
                x={labelPos.x - 42}
                y={labelPos.y - 22}
                width="84"
                height="44"
                className="pointer-events-none"
              >
                <div className="w-full h-full flex flex-col items-center justify-center text-center leading-tight">
                  <Icon
                    size={compact ? 14 : 16}
                    className={
                      isSelected
                        ? 'text-white mb-0.5'
                        : isHighlighted
                          ? 'text-[#A5A0FF] mb-0.5'
                          : 'text-[#C4C6D0] mb-0.5'
                    }
                  />
                  <span
                    className={`font-display font-bold tracking-tight ${
                      compact ? 'text-[10px]' : 'text-[11px]'
                    } ${isSelected ? 'text-white' : isHighlighted ? 'text-white' : 'text-[#E4E5EA]'}`}
                  >
                    {opt.short_label}
                    {(opt.requires_optional || opt.limitation_note) ? ' •' : ''}
                  </span>
                </div>
              </foreignObject>
            </g>
          );
        })}

        {/* Central Circular Hub */}
        <circle
          cx={cx}
          cy={cy}
          r={innerR}
          fill="#141619"
          stroke="rgba(255,255,255,0.12)"
          strokeWidth="1.5"
        />
      </svg>

      {/* Crisp Central Hub HTML Overlay */}
      <div
        className="pointer-events-none absolute rounded-full flex flex-col items-center justify-center text-center px-3"
        style={{ width: `${innerR * 1.9}px`, height: `${innerR * 1.9}px` }}
      >
        <span className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-widest text-[#9C97F2]">
          <Sparkles size={10} />
          {sourceCategory}
        </span>
        <div className="text-sm font-bold text-white font-display mt-0.5 leading-tight truncate max-w-full">
          {sourceFormatLabel || 'READY'}
        </div>
        <div className="text-[10px] font-mono text-[#9A9CA6] mt-0.5">
          {fileCount} {fileCount === 1 ? 'file' : 'files'}
        </div>
        {activeOption && (
          <div className="mt-1 px-2 py-0.5 rounded-full bg-white/10 text-[9px] font-mono font-semibold text-white/90">
            → {activeOption.short_label}
          </div>
        )}
      </div>
    </div>

      {totalPages > 1 && (
        <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-full bg-[#1C1E22] border border-white/10 text-[#E4E5EA] text-[11px] font-mono shadow-sm">
          <button
            type="button"
            onClick={() => {
              setHoveredIdx(null);
              setFocusedIdx(0);
              setPage((prev) => (prev - 1 + totalPages) % totalPages);
            }}
            className="p-0.5 rounded-full hover:bg-white/10 transition-colors"
            title="Previous format wheel page"
          >
            <ChevronLeft size={13} />
          </button>
          <span className="px-1">
            Formats {safePage + 1} / {totalPages}
          </span>
          <button
            type="button"
            onClick={() => {
              setHoveredIdx(null);
              setFocusedIdx(0);
              setPage((prev) => (prev + 1) % totalPages);
            }}
            className="p-0.5 rounded-full hover:bg-white/10 transition-colors"
            title="Next format wheel page"
          >
            <ChevronRight size={13} />
          </button>
        </div>
      )}
    </div>
  );
}
