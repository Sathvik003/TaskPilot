import {
  FileText,
  Image as ImageIcon,
  Play,
  Archive,
  Music,
  Folder,
  Code2,
  FileSpreadsheet,
  Presentation,
} from 'lucide-react';
import { getCategoryStyle, getFileKind } from '../../utils/workspaceHelpers';

/**
 * Renders an authentic tactile preview sheet inside a FileCard strictly from
 * real available file metadata (never fabricates file contents).
 */
export default function FilePreview({ file, revealProgress = 1 }) {
  const kind = getFileKind(file);
  const catStyle = getCategoryStyle(file?.category);
  const extLabel = (file?.extension || (kind === 'folder' ? 'FOLDER' : 'FILE'))
    .replace(/^\./, '')
    .toUpperCase();

  // Clip-path vertical reveal for smooth physical page reveal
  const hiddenBottom = Math.max(0, Math.round((1 - revealProgress) * 18));
  const revealStyle = {
    clipPath: `inset(0% 0% ${hiddenBottom}% 0% round 14px)`,
    opacity: Math.min(1, 0.35 + revealProgress * 0.65),
  };

  if (kind === 'code') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-[#202126] text-white p-4 flex flex-col justify-between shadow-inner overflow-hidden select-none"
      >
        <div className="flex items-center justify-between border-b border-white/10 pb-2.5">
          <div className="flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full bg-white/20" />
            <span className="w-2 h-2 rounded-full bg-white/20" />
            <span className="w-2 h-2 rounded-full bg-white/20" />
          </div>
          <span className="px-2 py-0.5 rounded-md bg-[#7770E8]/25 text-[#B6B1FA] font-mono text-[10px] font-semibold">
            {extLabel}
          </span>
        </div>

        {/* Syntax bar geometry (visual representation only, never fabricated source lines) */}
        <div className="my-3 space-y-2">
          <div className="flex items-center gap-2">
            <span className="w-4 text-[9px] font-mono text-white/25">01</span>
            <span className="h-2 w-12 rounded-full bg-[#7770E8]/80" />
            <span className="h-2 w-24 rounded-full bg-white/30" />
          </div>
          <div className="flex items-center gap-2">
            <span className="w-4 text-[9px] font-mono text-white/25">02</span>
            <span className="h-2 w-8 rounded-full bg-sky-400/70 ml-3" />
            <span className="h-2 w-28 rounded-full bg-white/20" />
          </div>
          <div className="flex items-center gap-2">
            <span className="w-4 text-[9px] font-mono text-white/25">03</span>
            <span className="h-2 w-16 rounded-full bg-emerald-400/70 ml-3" />
            <span className="h-2 w-16 rounded-full bg-white/15" />
          </div>
          <div className="flex items-center gap-2">
            <span className="w-4 text-[9px] font-mono text-white/25">04</span>
            <span className="h-2 w-10 rounded-full bg-amber-300/70 ml-6" />
            <span className="h-2 w-20 rounded-full bg-white/20" />
          </div>
          <div className="flex items-center gap-2">
            <span className="w-4 text-[9px] font-mono text-white/25">05</span>
            <span className="h-2 w-14 rounded-full bg-[#7770E8]/60" />
          </div>
        </div>

        <div className="flex items-center justify-between text-[10px] font-mono text-white/55 pt-2 border-t border-white/10">
          <span className="flex items-center gap-1.5 truncate">
            <Code2 size={12} className="text-[#8D87EC] flex-shrink-0" />
            <span className="truncate">{file?.name}</span>
          </span>
          <span className="flex-shrink-0 ml-2">{file?.size_formatted}</span>
        </div>
      </div>
    );
  }

  if (kind === 'video') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-gradient-to-br from-[#25262E] to-[#191A1D] text-white p-4 flex flex-col justify-between overflow-hidden select-none"
      >
        <div className="flex items-center justify-between">
          <span className="px-2 py-0.5 rounded-md bg-white/10 text-[10px] font-mono tracking-wide text-white/85">
            {extLabel} VIDEO
          </span>
          <span className="text-[10px] font-mono text-white/60">{file?.size_formatted}</span>
        </div>

        <div className="my-auto flex flex-col items-center justify-center py-3">
          <div className="w-12 h-12 rounded-full bg-white/15 backdrop-blur-md border border-white/20 flex items-center justify-center shadow-lg">
            <Play size={18} className="text-white ml-0.5" fill="currentColor" />
          </div>
        </div>

        <div className="space-y-2">
          <div className="w-full h-1.5 rounded-full bg-white/15 overflow-hidden">
            <div className="w-2/5 h-full rounded-full bg-[#7770E8]" />
          </div>
          <div className="text-[11px] font-medium text-white/85 truncate">{file?.name}</div>
        </div>
      </div>
    );
  }

  if (kind === 'image') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-white p-3 flex flex-col justify-between border border-[#191A1D]/[0.08] overflow-hidden select-none"
      >
        <div className="flex-1 rounded-xl bg-gradient-to-br from-[#EAF2EE] via-[#DCEAE3] to-[#CFE2D9] border border-[#5E9E82]/20 flex flex-col items-center justify-center p-3 relative overflow-hidden">
          <div className="w-11 h-11 rounded-2xl bg-white/85 shadow-sm flex items-center justify-center text-[#5E9E82] mb-2">
            <ImageIcon size={20} />
          </div>
          <span className="px-2 py-0.5 rounded-full bg-white/85 text-[10px] font-mono font-semibold text-[#3D785E] shadow-xs">
            {extLabel} IMAGE
          </span>
        </div>
        <div className="pt-2.5 flex items-center justify-between gap-2 text-[11px]">
          <span className="font-semibold text-[#191A1D] truncate">{file?.name}</span>
          <span className="font-mono text-[10px] text-[#85858D] flex-shrink-0">
            {file?.size_formatted}
          </span>
        </div>
      </div>
    );
  }

  if (kind === 'spreadsheet') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-white p-4 flex flex-col justify-between border border-[#191A1D]/[0.08] overflow-hidden select-none"
      >
        <div className="flex items-center justify-between pb-2 border-b border-[#191A1D]/[0.07]">
          <div className="flex items-center gap-1.5">
            <div className="w-6 h-6 rounded-lg bg-[#4C9187]/15 text-[#2F6E65] flex items-center justify-center">
              <FileSpreadsheet size={13} />
            </div>
            <span className="text-[11px] font-semibold text-[#2F6E65]">Spreadsheet</span>
          </div>
          <span className="px-2 py-0.5 rounded-md bg-[#4C9187]/12 text-[#2F6E65] font-mono text-[10px] font-semibold">
            {extLabel}
          </span>
        </div>

        {/* Crisp structured grid visual */}
        <div className="my-2.5 grid grid-cols-4 gap-1 border border-[#191A1D]/[0.08] rounded-lg p-1.5 bg-[#F9FAF9]">
          {[...Array(16)].map((_, idx) => (
            <div
              key={idx}
              className={`h-3.5 rounded-[3px] ${
                idx < 4
                  ? 'bg-[#4C9187]/22'
                  : idx === 5
                  ? 'bg-[#4C9187]/12 ring-1 ring-[#4C9187]/40'
                  : 'bg-white border border-[#191A1D]/[0.06]'
              }`}
            />
          ))}
        </div>

        <div className="flex items-center justify-between gap-2 text-[11px]">
          <span className="font-medium text-[#191A1D] truncate">{file?.name}</span>
          <span className="font-mono text-[10px] text-[#85858D] flex-shrink-0">
            {file?.size_formatted}
          </span>
        </div>
      </div>
    );
  }

  if (kind === 'archive') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-[#FAF8F4] p-4 flex flex-col justify-between border border-[#B89352]/25 overflow-hidden select-none relative"
      >
        <div className="flex items-center justify-between">
          <span className="px-2 py-0.5 rounded-md bg-[#B89352]/15 text-[#87652C] font-mono text-[10px] font-semibold">
            {extLabel} ARCHIVE
          </span>
          <span className="text-[10px] font-mono text-[#85858D]">{file?.size_formatted}</span>
        </div>

        <div className="my-auto flex flex-col items-center justify-center">
          <div className="relative">
            <div className="w-16 h-12 rounded-xl bg-white border border-[#B89352]/30 shadow-sm flex items-center justify-center text-[#9B783B]">
              <Archive size={22} />
            </div>
            <div className="absolute -bottom-1.5 inset-x-2 h-2 rounded-b-lg bg-[#E9DFC8] -z-10" />
          </div>
        </div>

        <div className="pt-2 border-t border-[#B89352]/15 text-[11px] font-semibold text-[#191A1D] truncate text-center">
          {file?.name}
        </div>
      </div>
    );
  }

  if (kind === 'audio') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-white p-4 flex flex-col justify-between border border-[#191A1D]/[0.08] overflow-hidden select-none"
      >
        <div className="flex items-center justify-between">
          <span className="px-2 py-0.5 rounded-md bg-[#B5789A]/15 text-[#8A4F70] font-mono text-[10px] font-semibold">
            {extLabel} AUDIO
          </span>
          <Music size={14} className="text-[#B5789A]" />
        </div>
        <div className="my-auto flex items-end justify-center gap-1.5 h-12 px-4">
          {[35, 65, 90, 50, 82, 42, 74, 58, 86, 40].map((pct, i) => (
            <div
              key={i}
              style={{ height: `${pct}%` }}
              className="w-1.5 rounded-full bg-[#B5789A]/65"
            />
          ))}
        </div>
        <div className="flex items-center justify-between text-[11px] pt-2 border-t border-[#191A1D]/[0.06]">
          <span className="font-medium text-[#191A1D] truncate">{file?.name}</span>
          <span className="font-mono text-[10px] text-[#85858D] ml-2">{file?.size_formatted}</span>
        </div>
      </div>
    );
  }

  if (kind === 'folder') {
    return (
      <div
        style={revealStyle}
        className="w-full h-full rounded-[14px] bg-[#F4F3FE] p-4 flex flex-col justify-between border border-[#7770E8]/25 overflow-hidden select-none"
      >
        <div className="flex items-center justify-between">
          <span className="px-2 py-0.5 rounded-md bg-[#7770E8]/15 text-[#554ED1] font-mono text-[10px] font-semibold">
            FOLDER
          </span>
          <Folder size={15} className="text-[#7770E8]" />
        </div>
        <div className="my-auto text-center">
          <p className="text-sm font-bold text-[#191A1D] font-display truncate">{file?.name}</p>
          <p className="text-[11px] text-[#85858D] mt-0.5">
            {typeof file?.containedCount === 'number'
              ? `${file.containedCount.toLocaleString()} items inside`
              : 'Directory'}
          </p>
        </div>
        <div className="text-[10px] font-mono text-[#85858D] truncate">{file?.path}</div>
      </div>
    );
  }

  // Default & PDF / Word / Presentation document sheet with authentic folded corner on PDF
  const isPdf = kind === 'pdf';
  const isPres = kind === 'presentation';
  const indicatorBg = isPdf
    ? 'bg-[#C96F6D]'
    : isPres
    ? 'bg-[#C28258]'
    : 'bg-[#6488B4]';
  const badgeBg = isPdf
    ? 'bg-[#C96F6D]/12 text-[#A84846]'
    : isPres
    ? 'bg-[#C28258]/14 text-[#965A34]'
    : 'bg-[#6488B4]/13 text-[#3E608A]';

  return (
    <div
      style={revealStyle}
      className="w-full h-full rounded-[14px] bg-white p-4 flex flex-col justify-between border border-[#191A1D]/[0.09] overflow-hidden select-none relative"
    >
      {/* Folded top-right paper corner for PDF / Document realism */}
      {isPdf && (
        <div
          className="absolute top-0 right-0 w-7 h-7 pointer-events-none"
          style={{
            background: 'linear-gradient(225deg, #E8E8E2 48%, #FFFFFF 50%)',
            boxShadow: '-2px 2px 4px rgba(20,20,25,0.08)',
            borderBottomLeftRadius: '6px',
          }}
        />
      )}

      <div className="flex items-center justify-between pr-6">
        <div className="flex items-center gap-2">
          <span className={`w-2 h-5 rounded-full ${indicatorBg}`} />
          <span className={`px-2 py-0.5 rounded-md font-mono text-[10px] font-semibold ${badgeBg}`}>
            {extLabel || 'DOC'}
          </span>
        </div>
        {isPres ? (
          <Presentation size={14} className="text-[#C28258]" />
        ) : (
          <FileText size={14} style={{ color: catStyle.dotColor }} />
        )}
      </div>

      {/* Document body silhouette lines */}
      <div className="my-2.5 space-y-2">
        <div className="h-2.5 w-3/4 rounded-full bg-[#191A1D]/15" />
        <div className="space-y-1.5 pt-1">
          <div className="h-1.5 w-full rounded-full bg-[#191A1D]/[0.07]" />
          <div className="h-1.5 w-11/12 rounded-full bg-[#191A1D]/[0.07]" />
          <div className="h-1.5 w-4/5 rounded-full bg-[#191A1D]/[0.07]" />
          <div className="h-1.5 w-9/12 rounded-full bg-[#191A1D]/[0.07]" />
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 pt-2 border-t border-[#191A1D]/[0.07] text-[11px]">
        <span className="font-semibold text-[#191A1D] truncate">{file?.name}</span>
        <span className="font-mono text-[10px] text-[#85858D] flex-shrink-0">
          {file?.size_formatted}
        </span>
      </div>
    </div>
  );
}
