import {
  FileText,
  Folder,
  Image as ImageIcon,
  Film,
  Music,
  Archive,
  ShieldCheck,
  Sparkles,
  CopyCheck,
} from 'lucide-react';
import { clamp01 } from './CameraController';

const MINI_CATEGORIES = [
  { label: 'Docs', color: '#2563EB', bg: '#DBEAFE', Icon: FileText },
  { label: 'Media', color: '#EC4899', bg: '#FCE7F3', Icon: ImageIcon },
  { label: 'Video', color: '#8B5CF6', bg: '#EDE9FE', Icon: Film },
  { label: 'Audio', color: '#10B981', bg: '#D1FAE5', Icon: Music },
  { label: 'Packs', color: '#FF6B4A', bg: '#FFEDD5', Icon: Archive },
];

/**
 * Purely visual 3D document/folder vignette representing one of TaskPilot's
 * 5 core capabilities (no real filesystem items or interactive dashboard controls).
 */
export default function AnimatedDocument3D({ doc, reducedMotion = false }) {
  if (!doc || !doc.isVisible) return null;

  const { id, presence, openAngle, liftY, translateZ, local } = doc;
  const opacity = clamp01(presence * 1.15);
  const scale = 0.8 + presence * 0.24;

  const transform = reducedMotion
    ? `translate3d(0, ${Math.round((1 - presence) * 14)}px, 0) scale(${0.95 + presence * 0.05})`
    : `translate3d(0, ${liftY.toFixed(1)}px, ${translateZ.toFixed(1)}px) rotateX(${openAngle.toFixed(1)}deg) scale(${scale.toFixed(3)})`;

  return (
    <div
      className="pointer-events-none select-none flex items-center justify-center w-full"
      style={{
        opacity,
        transform,
        transformStyle: 'preserve-3d',
        willChange: 'transform, opacity',
      }}
    >
      {id === 'scan' && <ScanDocumentCard local={local} />}
      {id === 'organize' && <OrganizeDocumentCard local={local} />}
      {id === 'duplicates' && <DuplicateTwinCards local={local} />}
      {id === 'empty' && <EmptyFolderCard local={local} />}
      {id === 'recovery' && <RecoveryShieldFolder local={local} />}
    </div>
  );
}

function ScanDocumentCard({ local }) {
  const beamPct = 15 + Math.sin(local * Math.PI * 2.2) * 35 + 35;

  return (
    <div className="relative w-[340px] sm:w-[390px] h-[255px] preserve-3d">
      {/* Ambient blue halo */}
      <div
        className="absolute -inset-6 rounded-[36px] blur-2xl opacity-75"
        style={{ background: 'radial-gradient(circle, rgba(37,99,235,0.38) 0%, transparent 72%)' }}
      />

      {/* Back colorful sheet layer */}
      <div
        className="absolute inset-0 rounded-[26px] border border-blue-300/60"
        style={{
          background: 'linear-gradient(135deg, #3B82F6 0%, #1D4ED8 100%)',
          transform: 'translate3d(-14px, 14px, -22px) rotateZ(-4deg)',
          boxShadow: '0 22px 46px -14px rgba(37, 99, 235, 0.45)',
        }}
      />

      {/* Main crisp blue-framed 3D document */}
      <div
        className="relative w-full h-full rounded-[26px] bg-white border-2 border-blue-500/80 overflow-hidden p-6 flex flex-col justify-between"
        style={{
          boxShadow: '0 30px 60px -18px rgba(37, 99, 235, 0.35), 0 8px 20px rgba(15,23,42,0.08)',
        }}
      >
        {/* Top colorful strip */}
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-blue-600 text-white flex items-center justify-center shadow-md shadow-blue-500/30">
              <Sparkles className="w-4 h-4" />
            </div>
            <div>
              <div className="h-2.5 w-28 rounded-full bg-blue-600/90" />
              <div className="h-1.5 w-18 rounded-full bg-blue-200 mt-1.5" />
            </div>
          </div>
          <span className="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold tracking-wider bg-blue-50 text-blue-700 border border-blue-200">
            DEEP SCAN
          </span>
        </div>

        {/* Visual folder & file outlines */}
        <div className="grid grid-cols-3 gap-3 my-2 relative">
          <div className="rounded-xl bg-blue-50/90 border border-blue-200/80 p-3 flex flex-col items-center gap-2">
            <Folder className="w-7 h-7 text-blue-600" />
            <div className="w-full space-y-1">
              <div className="h-1.5 rounded-full bg-blue-300/80" />
              <div className="h-1.5 w-2/3 mx-auto rounded-full bg-blue-200" />
            </div>
          </div>
          <div className="rounded-xl bg-cyan-50/90 border border-cyan-200/80 p-3 flex flex-col items-center gap-2">
            <FileText className="w-7 h-7 text-cyan-600" />
            <div className="w-full space-y-1">
              <div className="h-1.5 rounded-full bg-cyan-300/80" />
              <div className="h-1.5 w-3/4 mx-auto rounded-full bg-cyan-200" />
            </div>
          </div>
          <div className="rounded-xl bg-indigo-50/90 border border-indigo-200/80 p-3 flex flex-col items-center gap-2">
            <Folder className="w-7 h-7 text-indigo-600" />
            <div className="w-full space-y-1">
              <div className="h-1.5 rounded-full bg-indigo-300/80" />
              <div className="h-1.5 w-1/2 mx-auto rounded-full bg-indigo-200" />
            </div>
          </div>
        </div>

        {/* Bottom signal bar */}
        <div className="flex items-center gap-3">
          <div className="flex-1 h-2 rounded-full bg-blue-100 overflow-hidden">
            <div
              className="h-full rounded-full bg-gradient-to-r from-blue-600 via-cyan-400 to-indigo-500"
              style={{ width: `${Math.round(35 + clamp01(local) * 65)}%` }}
            />
          </div>
          <span className="text-[11px] font-mono font-semibold text-blue-700">INDEXING</span>
        </div>

        {/* Glowing animated scan light beam */}
        <div
          className="absolute inset-x-0 h-14 pointer-events-none animate-scan-beam"
          style={{
            top: `${beamPct * 0.25}%`,
            background:
              'linear-gradient(180deg, rgba(59,130,246,0) 0%, rgba(37,99,235,0.22) 48%, rgba(6,182,212,0.55) 50%, rgba(37,99,235,0) 100%)',
          }}
        >
          <div className="h-[2px] w-full bg-gradient-to-r from-transparent via-cyan-400 to-transparent shadow-[0_0_16px_rgba(34,211,238,0.9)]" />
        </div>
      </div>
    </div>
  );
}

function OrganizeDocumentCard({ local }) {
  const routeSpread = clamp01(local * 1.45);

  return (
    <div className="relative w-[360px] sm:w-[415px] h-[265px] preserve-3d">
      <div
        className="absolute -inset-6 rounded-[36px] blur-2xl opacity-75"
        style={{ background: 'radial-gradient(circle, rgba(250,204,21,0.42) 0%, transparent 72%)' }}
      />

      {/* Tilted yellow back backing sheet */}
      <div
        className="absolute inset-0 rounded-[26px]"
        style={{
          background: 'linear-gradient(135deg, #FACC15 0%, #F59E0B 100%)',
          transform: 'translate3d(14px, 14px, -24px) rotateZ(4deg)',
          boxShadow: '0 22px 44px -14px rgba(245, 158, 11, 0.42)',
        }}
      />

      <div
        className="relative w-full h-full rounded-[26px] bg-white border-2 border-amber-400 p-6 flex flex-col justify-between"
        style={{
          boxShadow: '0 30px 60px -18px rgba(245, 158, 11, 0.34), 0 8px 20px rgba(15,23,42,0.08)',
        }}
      >
        {/* Top colorful routing header */}
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <span className="w-3.5 h-3.5 rounded-full bg-amber-400 shadow-sm" />
            <span className="w-3.5 h-3.5 rounded-full bg-blue-500 shadow-sm" />
            <span className="w-3.5 h-3.5 rounded-full bg-emerald-500 shadow-sm" />
            <span className="w-3.5 h-3.5 rounded-full bg-pink-500 shadow-sm" />
          </div>
          <span className="px-2.5 py-1 rounded-full text-[10px] font-mono font-bold tracking-wider bg-amber-50 text-amber-800 border border-amber-300">
            SMART CATEGORIES
          </span>
        </div>

        {/* Mini visual documents routing into colored mini folders */}
        <div className="grid grid-cols-5 gap-2.5 my-2">
          {MINI_CATEGORIES.map((cat, idx) => {
            const Icon = cat.Icon;
            const slideY = Math.sin(routeSpread * Math.PI + idx * 0.5) * -6;
            return (
              <div
                key={cat.label}
                className="flex flex-col items-center gap-2 transition-transform duration-300"
                style={{ transform: `translateY(${slideY.toFixed(1)}px)` }}
              >
                {/* Floating mini visual page */}
                <div
                  className="w-10 h-7 rounded-lg border shadow-sm flex items-center justify-center bg-white"
                  style={{ borderColor: `${cat.color}66` }}
                >
                  <div className="w-5 h-1 rounded-full" style={{ backgroundColor: cat.color }} />
                </div>

                {/* Colored mini folder */}
                <div
                  className="w-full rounded-xl py-2.5 px-1.5 flex flex-col items-center gap-1 border"
                  style={{ backgroundColor: cat.bg, borderColor: `${cat.color}44` }}
                >
                  <Icon className="w-5 h-5" style={{ color: cat.color }} />
                  <span
                    className="text-[10px] font-semibold tracking-tight"
                    style={{ color: cat.color }}
                  >
                    {cat.label}
                  </span>
                </div>
              </div>
            );
          })}
        </div>

        <div className="flex items-center justify-between text-[11px] font-medium text-amber-900/75 bg-amber-50/90 rounded-xl px-3.5 py-2 border border-amber-200/80">
          <span>Sorted cleanly into folders</span>
          <span className="font-mono font-bold text-amber-700">5 GROUPS</span>
        </div>
      </div>
    </div>
  );
}

function DuplicateTwinCards({ local }) {
  const convergence = Math.sin(clamp01(local) * Math.PI) * 10;

  return (
    <div className="relative w-[380px] sm:w-[440px] h-[255px] flex items-center justify-center preserve-3d">
      <div
        className="absolute -inset-6 rounded-[36px] blur-2xl opacity-75"
        style={{
          background:
            'radial-gradient(circle, rgba(236,72,153,0.34) 0%, rgba(139,92,246,0.28) 55%, transparent 75%)',
        }}
      />

      {/* Left Pink Twin Document */}
      <div
        className="w-[170px] sm:w-[186px] h-[226px] rounded-[22px] bg-white border-2 border-pink-500 p-4 flex flex-col justify-between"
        style={{
          transform: `translate3d(${(-12 + convergence * 0.55).toFixed(1)}px, -4px, 16px) rotateY(10deg) rotateZ(-3deg)`,
          boxShadow: '0 26px 50px -16px rgba(236, 72, 153, 0.36)',
        }}
      >
        <div className="flex items-center justify-between">
          <span className="w-7 h-7 rounded-lg bg-pink-500 text-white text-[11px] font-bold flex items-center justify-center">
            A
          </span>
          <span className="text-[10px] font-mono font-semibold text-pink-600 bg-pink-50 px-2 py-0.5 rounded-full">
            HASH #1
          </span>
        </div>
        <div className="space-y-2.5 my-2">
          <div className="h-14 rounded-xl bg-gradient-to-br from-pink-100 to-rose-50 border border-pink-200/80" />
          <div className="h-2 rounded-full bg-pink-400/75" />
          <div className="h-2 w-4/5 rounded-full bg-pink-200" />
          <div className="h-2 w-3/5 rounded-full bg-pink-200" />
        </div>
        <div className="h-1.5 rounded-full bg-gradient-to-r from-pink-500 to-rose-400" />
      </div>

      {/* Central Glowing Match Symbol */}
      <div
        className="z-20 -mx-4 w-14 h-14 rounded-2xl bg-gradient-to-br from-pink-500 via-violet-500 to-indigo-600 text-white flex flex-col items-center justify-center border-2 border-white"
        style={{
          transform: 'translate3d(0, 0, 48px) scale(1.06)',
          boxShadow: '0 16px 36px rgba(139, 92, 246, 0.55)',
        }}
      >
        <CopyCheck className="w-5 h-5" />
        <span className="text-[9px] font-mono font-bold tracking-wider mt-0.5">100%</span>
      </div>

      {/* Right Violet Twin Document */}
      <div
        className="w-[170px] sm:w-[186px] h-[226px] rounded-[22px] bg-white border-2 border-violet-500 p-4 flex flex-col justify-between"
        style={{
          transform: `translate3d(${(12 - convergence * 0.55).toFixed(1)}px, 4px, 16px) rotateY(-10deg) rotateZ(3deg)`,
          boxShadow: '0 26px 50px -16px rgba(139, 92, 246, 0.36)',
        }}
      >
        <div className="flex items-center justify-between">
          <span className="w-7 h-7 rounded-lg bg-violet-600 text-white text-[11px] font-bold flex items-center justify-center">
            B
          </span>
          <span className="text-[10px] font-mono font-semibold text-violet-600 bg-violet-50 px-2 py-0.5 rounded-full">
            MATCH
          </span>
        </div>
        <div className="space-y-2.5 my-2">
          <div className="h-14 rounded-xl bg-gradient-to-br from-violet-100 to-indigo-50 border border-violet-200/80" />
          <div className="h-2 rounded-full bg-violet-400/75" />
          <div className="h-2 w-4/5 rounded-full bg-violet-200" />
          <div className="h-2 w-3/5 rounded-full bg-violet-200" />
        </div>
        <div className="h-1.5 rounded-full bg-gradient-to-r from-violet-600 to-indigo-500" />
      </div>
    </div>
  );
}

function EmptyFolderCard({ local }) {
  const sheetRise = clamp01(local * 1.4) * 26;

  return (
    <div className="relative w-[330px] sm:w-[375px] h-[250px] flex items-end justify-center preserve-3d">
      <div
        className="absolute -inset-6 rounded-[36px] blur-2xl opacity-75"
        style={{ background: 'radial-gradient(circle, rgba(255,107,74,0.36) 0%, transparent 72%)' }}
      />

      {/* Coral Folder Back */}
      <div
        className="relative w-[300px] sm:w-[330px] h-[205px] rounded-[26px] preserve-3d"
        style={{
          background: 'linear-gradient(145deg, #FF7D5C 0%, #EA580C 100%)',
          boxShadow: '0 28px 54px -16px rgba(255, 107, 74, 0.48)',
        }}
      >
        {/* Top Folder Tab */}
        <div
          className="absolute -top-5 left-6 w-28 h-7 rounded-t-2xl"
          style={{ background: 'linear-gradient(180deg, #FF8A6B 0%, #FF7857 100%)' }}
        />

        {/* Blank White Paper Sheets Rising */}
        <div
          className="absolute left-7 right-7 h-[155px] rounded-2xl bg-white/95 border border-orange-200 shadow-md flex flex-col items-center justify-center"
          style={{
            bottom: '42px',
            transform: `translate3d(-10px, ${(-14 - sheetRise).toFixed(1)}px, 14px) rotateZ(-4deg)`,
          }}
        />
        <div
          className="absolute left-6 right-6 h-[162px] rounded-2xl bg-white border border-orange-200/90 shadow-lg flex flex-col items-center justify-center gap-2.5"
          style={{
            bottom: '34px',
            transform: `translate3d(6px, ${(-18 - sheetRise * 1.25).toFixed(1)}px, 28px) rotateZ(2deg)`,
          }}
        >
          <span className="px-4 py-1.5 rounded-full text-sm font-mono font-bold tracking-wider bg-orange-50 text-[#FF6B4A] border border-orange-200 shadow-sm">
            0 B · EMPTY
          </span>
          <div className="w-28 h-1.5 rounded-full bg-orange-100" />
          <div className="w-20 h-1.5 rounded-full bg-orange-100/80" />
        </div>

        {/* Hinged Coral Front Flap */}
        <div
          className="absolute inset-x-0 bottom-0 h-[142px] rounded-[26px] border-t border-white/40 flex items-center justify-between px-6"
          style={{
            background: 'linear-gradient(155deg, #FF6B4A 0%, #F97316 100%)',
            transformOrigin: 'bottom center',
            transform: 'translate3d(0, 0, 44px) rotateX(-24deg)',
            boxShadow: '0 18px 34px -10px rgba(234, 88, 12, 0.45)',
          }}
        >
          <span className="text-xs font-mono font-bold uppercase tracking-widest text-white/90">
            Empty Review
          </span>
          <span className="w-2.5 h-2.5 rounded-full bg-white/90" />
        </div>
      </div>
    </div>
  );
}

function RecoveryShieldFolder({ local }) {
  // Smoothly glides document card back inside protective emerald folder
  const tuckOffset = clamp01((local - 0.15) * 1.35) * 32;

  return (
    <div className="relative w-[330px] sm:w-[375px] h-[255px] flex items-end justify-center preserve-3d">
      <div
        className="absolute -inset-6 rounded-[36px] blur-2xl opacity-75"
        style={{ background: 'radial-gradient(circle, rgba(16,185,129,0.36) 0%, transparent 72%)' }}
      />

      {/* Emerald Folder Back */}
      <div
        className="relative w-[300px] sm:w-[330px] h-[205px] rounded-[26px] preserve-3d"
        style={{
          background: 'linear-gradient(145deg, #34D399 0%, #059669 100%)',
          boxShadow: '0 28px 54px -16px rgba(16, 185, 129, 0.46)',
        }}
      >
        <div
          className="absolute -top-5 left-6 w-32 h-7 rounded-t-2xl"
          style={{ background: 'linear-gradient(180deg, #34D399 0%, #10B981 100%)' }}
        />

        {/* Restored Document Gliding Safely Inside */}
        <div
          className="absolute left-7 right-7 h-[155px] rounded-2xl bg-white border border-emerald-200 shadow-lg px-5 py-4 flex flex-col justify-between"
          style={{
            bottom: '42px',
            transform: `translate3d(0, ${(-42 + tuckOffset).toFixed(1)}px, 24px)`,
          }}
        >
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-mono font-bold text-emerald-700 bg-emerald-50 px-2.5 py-0.5 rounded-full border border-emerald-200">
              SHA-256 VERIFIED
            </span>
            <ShieldCheck className="w-5 h-5 text-emerald-600" />
          </div>
          <div className="space-y-1.5">
            <div className="h-2 rounded-full bg-emerald-500/75" />
            <div className="h-2 w-3/4 rounded-full bg-emerald-200" />
          </div>
        </div>

        {/* Front Emerald Flap with Shield Emblem */}
        <div
          className="absolute inset-x-0 bottom-0 h-[146px] rounded-[26px] border-t border-white/40 flex items-center justify-between px-6"
          style={{
            background: 'linear-gradient(155deg, #10B981 0%, #059669 100%)',
            transformOrigin: 'bottom center',
            transform: 'translate3d(0, 0, 44px) rotateX(-16deg)',
            boxShadow: '0 18px 34px -10px rgba(5, 150, 105, 0.45)',
          }}
        >
          <div className="flex items-center gap-2.5 text-white">
            <div className="w-9 h-9 rounded-xl bg-white/20 backdrop-blur flex items-center justify-center">
              <ShieldCheck className="w-5 h-5 text-white" />
            </div>
            <div>
              <div className="text-xs font-semibold tracking-wide">Safe Restore</div>
              <div className="text-[10px] text-emerald-100 font-mono">PROTECTED ROLLBACK</div>
            </div>
          </div>
          <span className="w-2.5 h-2.5 rounded-full bg-white/90" />
        </div>
      </div>
    </div>
  );
}
