import { Layers } from 'lucide-react';
import FolderStack from './FolderStack';

/**
 * Physical desktop file holder crafted via layered CSS 3D geometry, matte warm-stone
 * gradients, curved front rim, angled side panels, ambient grounding shadow, and engraved
 * TaskPilot emblem. Holds category FolderStack inside.
 */
export default function FileHolder({
  categories = [],
  highlightedCategory = null,
  activeOpeningCategory = null,
  organizationPhase = false,
  onSelectFolder,
  scale = 1,
}) {
  return (
    <div
      style={{
        transform: `scale(${scale})`,
        transition: 'transform 0.4s cubic-bezier(0.22, 1, 0.36, 1)',
      }}
      className="relative w-full max-w-[760px] mx-auto select-none perspective-desk"
    >
      {/* Ambient layered desk shadows beneath the physical organizer */}
      <div
        className="absolute -bottom-5 inset-x-10 h-10 rounded-full pointer-events-none"
        style={{
          background:
            'radial-gradient(ellipse at center, rgba(20,20,25,0.22) 0%, rgba(20,20,25,0.08) 48%, transparent 75%)',
          filter: 'blur(8px)',
        }}
      />
      <div
        className="absolute -bottom-1.5 inset-x-6 h-4 rounded-full pointer-events-none"
        style={{
          background: 'rgba(20, 20, 25, 0.14)',
          filter: 'blur(4px)',
        }}
      />

      {/* Main 3D Holder Assembly */}
      <div className="relative mx-auto pt-4 preserve-3d">
        {/* Backplate rim inside caddy */}
        <div
          className="relative mx-3 rounded-t-2xl pt-1 pb-1 px-2 border shadow-inner"
          style={{
            background: 'linear-gradient(180deg, #E7E6DF 0%, #D9D8D0 100%)',
            borderColor: 'rgba(20, 20, 25, 0.09)',
            boxShadow:
              'inset 0 2px 6px rgba(255,255,255,0.75), inset 0 -10px 18px rgba(20,20,25,0.10)',
          }}
        >
          {/* Left & Right visible physical side panels */}
          <div
            className="hidden sm:block absolute top-3 -left-3 bottom-0 w-3.5 rounded-tl-xl pointer-events-none"
            style={{
              background: 'linear-gradient(90deg, #D5D4CC 0%, #EAE9E3 100%)',
              transform: 'skewY(-14deg)',
              transformOrigin: 'top right',
              borderLeft: '1px solid rgba(20,20,25,0.08)',
            }}
          />
          <div
            className="hidden sm:block absolute top-3 -right-3 bottom-0 w-3.5 rounded-tr-xl pointer-events-none"
            style={{
              background: 'linear-gradient(90deg, #EAE9E3 0%, #CFCFC6 100%)',
              transform: 'skewY(14deg)',
              transformOrigin: 'top left',
              borderRight: '1px solid rgba(20,20,25,0.08)',
            }}
          />

          {/* Standing Color-Coded Folders + Protruding Paper Edges */}
          <FolderStack
            categories={categories}
            highlightedCategory={highlightedCategory}
            activeOpeningCategory={activeOpeningCategory}
            organizationPhase={organizationPhase}
            onSelectFolder={onSelectFolder}
          />
        </div>

        {/* Matte Curved Front Wall (covers lower 48% of folders realistically) */}
        <div
          className="relative -mt-16 z-20 mx-1.5 rounded-[18px] px-6 pt-5 pb-4 flex flex-col items-center justify-end overflow-hidden"
          style={{
            minHeight: '94px',
            background:
              'linear-gradient(180deg, #FFFFFF 0%, #F4F4EF 48%, #E6E6DF 100%)',
            border: '1px solid rgba(20, 20, 25, 0.11)',
            boxShadow:
              '0 14px 28px -10px rgba(20,20,25,0.18), inset 0 2px 0 rgba(255,255,255,0.95)',
          }}
        >
          {/* Subtle curved top cutout contour line */}
          <div
            className="absolute -top-5 left-1/2 -translate-x-1/2 w-56 h-8 rounded-b-[100%] pointer-events-none"
            style={{
              background: 'rgba(220, 219, 212, 0.42)',
              boxShadow: 'inset 0 -1px 2px rgba(20,20,25,0.08)',
            }}
          />

          {/* Subtle Engraved / Debossed TaskPilot Emblem on Front Lip */}
          <div
            className="relative z-10 flex items-center gap-1.5 text-[11px] font-bold tracking-[0.22em] uppercase font-display"
            style={{
              color: 'rgba(25, 26, 29, 0.28)',
              textShadow: '0 1px 0 rgba(255, 255, 255, 0.9)',
            }}
          >
            <Layers size={12} strokeWidth={2.2} />
            <span>TaskPilot</span>
          </div>
        </div>
      </div>
    </div>
  );
}
