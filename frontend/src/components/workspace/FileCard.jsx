import FilePreview from './FilePreview';
import { getCategoryStyle } from '../../utils/workspaceHelpers';

/**
 * Physical emerging document card with realistic 3D cover unfold (`rotateX` + subtle `rotateY`),
 * layered desk depth shadow, and smooth entrance/exit kinematics driven by `stageProgress`.
 */
export default function FileCard({
  file,
  emergeProgress = 1,
  openProgress = 1,
  exitProgress = 0,
  isSelected = false,
  onClick,
}) {
  if (!file) return null;

  const catStyle = getCategoryStyle(file.category);

  // Physical transform interpolation (transform & opacity only for 60fps performance)
  const translateY = (1 - emergeProgress) * 145 - exitProgress * 34;
  const translateX = -exitProgress * 46;
  const scale = 0.74 + emergeProgress * 0.26 - exitProgress * 0.08;
  const tiltX = (1 - emergeProgress) * 18;
  const tiltY = exitProgress * -12;
  const opacity = Math.min(1, emergeProgress * 1.35) * (1 - exitProgress);

  // Front folder cover opens downward/forward along hinge when openProgress rises
  const coverAngle = Math.min(115, openProgress * 115);
  const coverOpacity = Math.max(0, 1 - Math.max(0, openProgress - 0.35) * 1.6);

  return (
    <div
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onClick?.();
        }
      }}
      style={{
        transform: `translate3d(${translateX}px, ${translateY}px, 0) scale(${scale}) perspective(1200px) rotateX(${tiltX}deg) rotateY(${tiltY}deg)`,
        opacity,
        transition: 'box-shadow 0.25s cubic-bezier(0.22, 1, 0.36, 1)',
      }}
      className={`relative w-[290px] sm:w-[330px] h-[230px] rounded-[18px] preserve-3d cursor-pointer select-none ${
        isSelected
          ? 'ring-2 ring-[#7770E8] shadow-[0_28px_60px_-14px_rgba(119,112,232,0.30)]'
          : 'shadow-[0_24px_50px_-14px_rgba(20,20,25,0.22),0_4px_14px_-2px_rgba(20,20,25,0.08)]'
      }`}
    >
      {/* Backing folder sleeve tab */}
      <div
        style={{ backgroundColor: catStyle.folderShade }}
        className="absolute -top-3 left-5 px-3 py-1 rounded-t-lg text-[10px] font-semibold text-white tracking-wide shadow-xs"
      >
        {catStyle.shortLabel}
      </div>

      {/* Main interior card preview */}
      <div className="w-full h-full rounded-[18px] p-1.5 bg-white border border-[#191A1D]/[0.1]">
        <FilePreview file={file} revealProgress={openProgress} />
      </div>

      {/* Physical front cover flap that unfolds as the card emerges */}
      <div
        style={{
          background: `linear-gradient(155deg, ${catStyle.folderColor} 0%, ${catStyle.folderShade} 100%)`,
          transformOrigin: 'bottom center',
          transform: `rotateX(-${coverAngle}deg)`,
          opacity: coverOpacity,
          pointerEvents: 'none',
        }}
        className="absolute inset-0 rounded-[18px] p-5 flex flex-col justify-between text-white backface-hidden shadow-lg"
      >
        <div className="flex items-center justify-between">
          <span className="px-2.5 py-0.5 rounded-full bg-white/20 text-[10px] font-mono font-semibold">
            {(file.extension || 'FILE').replace(/^\./, '').toUpperCase()}
          </span>
          {file.isDemo && (
            <span className="px-2 py-0.5 rounded-full bg-black/20 text-[9px] uppercase tracking-wider">
              Demo
            </span>
          )}
        </div>
        <div>
          <p className="text-[11px] uppercase tracking-wider text-white/75 font-semibold">
            {catStyle.shortLabel}
          </p>
          <p className="text-sm font-bold tracking-tight font-display line-clamp-2 mt-0.5">
            {file.name}
          </p>
        </div>
      </div>
    </div>
  );
}
