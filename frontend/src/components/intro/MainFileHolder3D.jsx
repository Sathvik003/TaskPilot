import AnimatedFolder3D from './AnimatedFolder3D';
import { clamp01 } from './CameraController';

const LEFT_SIDE_FOLDERS = [
  {
    color: 'linear-gradient(160deg, #FF7B59 0%, #EA580C 100%)',
    shadow: 'rgba(255, 107, 74, 0.35)',
    tabBg: '#FF8D70',
    offsetX: -195,
    offsetZ: -56,
    rotateY: -10,
    rotateZ: -7,
    height: 184,
  },
  {
    color: 'linear-gradient(160deg, #38BDF8 0%, #2563EB 100%)',
    shadow: 'rgba(37, 99, 235, 0.35)',
    tabBg: '#60A5FA',
    offsetX: -118,
    offsetZ: -28,
    rotateY: -6,
    rotateZ: -3.5,
    height: 196,
  },
];

const RIGHT_SIDE_FOLDERS = [
  {
    color: 'linear-gradient(160deg, #FACC15 0%, #F59E0B 100%)',
    shadow: 'rgba(245, 158, 11, 0.35)',
    tabBg: '#FDE047',
    offsetX: 118,
    offsetZ: -28,
    rotateY: 6,
    rotateZ: 3.5,
    height: 196,
  },
  {
    color: 'linear-gradient(160deg, #34D399 0%, #059669 100%)',
    shadow: 'rgba(16, 185, 129, 0.35)',
    tabBg: '#6EE7B7',
    offsetX: 195,
    offsetZ: -56,
    rotateY: 10,
    rotateZ: 7,
    height: 184,
  },
];

/**
 * Hero bright 3D file holder positioned centrally in the full-screen canvas.
 * Houses colorful side folders, paper edges, floating decorative documents,
 * and the hero central AnimatedFolder3D.
 */
export default function MainFileHolder3D({
  mainFolderLift = 0,
  mainFolderOpen = 0,
  docsReturnProgress = 0,
  spotlightDim = 0,
  reducedMotion = false,
}) {
  const dim = clamp01(spotlightDim);
  const holderOpacity = 1 - dim * 0.42;

  return (
    <div
      className="relative w-[560px] max-w-[94vw] h-[340px] flex items-end justify-center preserve-3d select-none transition-opacity duration-300"
      style={{ opacity: holderOpacity }}
    >
      {/* Ambient studio halo under the holder */}
      <div
        className="absolute -bottom-8 w-[84%] h-20 rounded-full blur-2xl pointer-events-none"
        style={{
          background:
            'radial-gradient(ellipse at center, rgba(119,112,232,0.28) 0%, rgba(37,99,235,0.12) 45%, transparent 75%)',
          transform: 'translate3d(0, 0, -90px)',
        }}
      />

      {/* Decorative Floating 3D Documents framing the holder */}
      <div
        className={`hidden sm:flex absolute -left-8 top-4 w-20 h-24 rounded-2xl bg-white border border-blue-200/90 shadow-lg p-2.5 flex-col justify-between pointer-events-none ${
          reducedMotion ? '' : 'animate-float-slow'
        }`}
        style={{ transform: 'translate3d(-34px, -16px, -40px) rotateZ(-11deg)' }}
      >
        <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-[#2563EB] to-[#06B6D4]" />
        <div className="space-y-1.5">
          <div className="h-1.5 rounded-full bg-blue-200 w-full" />
          <div className="h-1.5 rounded-full bg-blue-100 w-2/3" />
        </div>
      </div>

      <div
        className={`hidden sm:flex absolute -right-8 top-2 w-20 h-24 rounded-2xl bg-white border border-pink-200/90 shadow-lg p-2.5 flex-col justify-between pointer-events-none ${
          reducedMotion ? '' : 'animate-float-alt'
        }`}
        style={{ transform: 'translate3d(34px, -22px, -40px) rotateZ(12deg)' }}
      >
        <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-[#EC4899] to-[#8B5CF6]" />
        <div className="space-y-1.5">
          <div className="h-1.5 rounded-full bg-pink-200 w-full" />
          <div className="h-1.5 rounded-full bg-pink-100 w-3/4" />
        </div>
      </div>

      {/* Left & Right Colorful Side Folders inside the Holder */}
      {[...LEFT_SIDE_FOLDERS, ...RIGHT_SIDE_FOLDERS].map((folder, index) => (
        <div
          key={index}
          className="absolute bottom-[46px] w-[150px] sm:w-[172px] rounded-[20px] preserve-3d pointer-events-none"
          style={{
            height: `${folder.height}px`,
            background: folder.color,
            transform: `translate3d(${folder.offsetX}px, 0, ${folder.offsetZ}px) rotateY(${folder.rotateY}deg) rotateZ(${folder.rotateZ}deg)`,
            boxShadow: `0 22px 40px -14px ${folder.shadow}`,
          }}
        >
          {/* Side folder tab */}
          <div
            className="absolute -top-4 left-4 w-20 h-6 rounded-t-xl"
            style={{ background: folder.tabBg }}
          />
          {/* Crisp white paper edge peeking out of each colorful folder */}
          <div
            className="absolute inset-x-3 -top-2.5 h-6 rounded-t-lg bg-white/95 border border-black/5 shadow-sm"
            style={{ transform: 'translate3d(0, 0, 4px)' }}
          />
          {/* Front polish reflection line */}
          <div className="absolute inset-x-0 top-0 h-1 rounded-t-[20px] bg-white/35" />
        </div>
      ))}

      {/* Back Tray Spine */}
      <div
        className="absolute bottom-[34px] w-[470px] max-w-[90vw] h-[94px] rounded-t-[28px] border border-white/70"
        style={{
          background: 'linear-gradient(180deg, #E5E7EB 0%, #D1D5DB 100%)',
          transform: 'translate3d(0, 0, -78px)',
          boxShadow: 'inset 0 2px 6px rgba(255,255,255,0.8)',
        }}
      />

      {/* Central Hero Main Folder */}
      <div className="relative z-20 mb-[42px] preserve-3d">
        <AnimatedFolder3D
          lift={mainFolderLift}
          open={mainFolderOpen}
          returnProgress={docsReturnProgress}
          reducedMotion={reducedMotion}
        />
      </div>

      {/* Physical Front Desk Caddy Lip */}
      <div
        className="absolute bottom-2 w-[480px] max-w-[92vw] h-[72px] rounded-[24px] border border-white/80 flex items-center justify-between px-7 z-30"
        style={{
          background: 'linear-gradient(180deg, rgba(255,255,255,0.94) 0%, rgba(229,231,235,0.96) 100%)',
          transform: 'translate3d(0, 0, 52px) rotateX(-12deg)',
          boxShadow:
            '0 24px 44px -12px rgba(25, 26, 29, 0.22), inset 0 1px 0 rgba(255,255,255,0.95)',
        }}
      >
        <div className="flex items-center gap-2">
          <span className="w-2.5 h-2.5 rounded-full bg-[#2563EB]" />
          <span className="w-2.5 h-2.5 rounded-full bg-[#FACC15]" />
          <span className="w-2.5 h-2.5 rounded-full bg-[#EC4899]" />
          <span className="w-2.5 h-2.5 rounded-full bg-[#FF6B4A]" />
          <span className="w-2.5 h-2.5 rounded-full bg-[#10B981]" />
        </div>
        <span className="text-[11px] font-mono font-semibold uppercase tracking-[0.2em] text-[#5C5D66]">
          TaskPilot Holder
        </span>
        <div className="w-10 h-1.5 rounded-full bg-[#D4D4D8]" />
      </div>
    </div>
  );
}
