import { getCategoryStyle } from '../../utils/workspaceHelpers';

/**
 * Vertical standing category folders seated inside the CSS 3D FileHolder cavity.
 * Hover lifts each folder; clicking opens/switches that category's inspection panel.
 */
export default function FolderStack({
  categories = [],
  highlightedCategory = null,
  activeOpeningCategory = null,
  organizationPhase = false,
  onSelectFolder,
}) {
  return (
    <div className="relative w-full h-[190px] overflow-x-auto overflow-y-hidden pt-9 pb-0 px-3 sm:px-5 preserve-3d">
      <div className="min-w-fit h-full flex items-end justify-center gap-1.5 sm:gap-2.5 mx-auto">
        {categories.map((cat, idx) => {
          const style = getCategoryStyle(cat.category);
          const isHighlighted = highlightedCategory === cat.category;
          const isOpening = activeOpeningCategory === cat.category;

          // Subtle staggered vertical depth inside the physical caddy
          const staggerY = (idx % 2 === 0 ? 0 : -4) - (isHighlighted ? 14 : isOpening ? 10 : 0);

          return (
            <button
              key={cat.category}
              type="button"
              onClick={() => onSelectFolder?.(cat)}
              aria-pressed={isHighlighted}
              title={`${style.shortLabel} (${cat.count.toLocaleString()} files${cat.total_size_formatted ? ` · ${cat.total_size_formatted}` : ''})`}
              style={{
                transform: `translate3d(0, ${staggerY}px, ${idx * 2}px)`,
                transition: 'transform 0.36s cubic-bezier(0.22, 1, 0.36, 1), filter 0.25s ease',
              }}
              className="group relative flex-1 w-[46px] sm:w-[54px] max-w-[68px] min-w-[42px] h-[142px] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#7770E8] rounded-t-lg cursor-pointer hover:-translate-y-2.5"
            >
              {/* Top-left physical folder tab */}
              <div
                style={{
                  backgroundColor: style.tabColor,
                }}
                className={`absolute -top-3.5 left-0.5 right-2 h-5 rounded-t-lg px-1.5 flex items-center justify-between shadow-[0_-1px_3px_rgba(0,0,0,0.08)] ${
                  isHighlighted ? 'ring-2 ring-[#7770E8] ring-offset-1 ring-offset-[#EAEAE4]' : ''
                }`}
              >
                <span className="text-[8.5px] font-bold text-white truncate tracking-tight">
                  {style.shortLabel}
                </span>
              </div>

              {/* Subtle paper sheet edges peeking out above the folder sleeve */}
              <div
                className="absolute -top-1 left-2 right-1.5 h-3 rounded-t-sm bg-[#FAF9F6] border border-[#191A1D]/[0.08] shadow-xs pointer-events-none"
                style={{
                  transform: isOpening || isHighlighted ? 'translateY(-6px)' : 'translateY(0)',
                  transition: 'transform 0.35s cubic-bezier(0.22, 1, 0.36, 1)',
                }}
              />
              <div
                className="absolute -top-0.5 left-3 right-2.5 h-3 rounded-t-sm bg-white border border-[#191A1D]/[0.06] pointer-events-none"
                style={{
                  transform: isOpening || isHighlighted ? 'translateY(-3px)' : 'translateY(0)',
                  transition: 'transform 0.35s cubic-bezier(0.22, 1, 0.36, 1)',
                }}
              />

              {/* Standing Folder Body */}
              <div
                style={{
                  background: `linear-gradient(175deg, ${style.folderColor} 0%, ${style.folderShade} 100%)`,
                  transformOrigin: 'bottom center',
                  transform: isOpening || organizationPhase ? 'rotateX(-10deg)' : 'rotateX(0deg)',
                  transition: 'transform 0.35s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.25s ease',
                  boxShadow: isHighlighted
                    ? '0 10px 24px -4px rgba(119, 112, 232, 0.45), inset 0 0 0 2px rgba(255,255,255,0.65)'
                    : '0 6px 14px rgba(20,20,25,0.18), inset 0 1px 0 rgba(255,255,255,0.3)',
                }}
                className="relative w-full h-full rounded-t-lg rounded-b-sm flex flex-col items-center justify-start pt-3 px-1"
              >
                <span className="px-1.5 py-0.5 rounded-full bg-black/25 text-[9px] font-mono font-semibold text-white/95">
                  {cat.count > 999 ? `${(cat.count / 1000).toFixed(1)}k` : cat.count}
                </span>
                {isHighlighted && (
                  <span className="mt-1.5 w-1.5 h-1.5 rounded-full bg-white shadow-xs" />
                )}
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}
