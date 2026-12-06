import { useState } from 'react';
import {
  X,
  ExternalLink,
  Copy,
  Check,
  FolderOpen,
  Calendar,
  HardDrive,
  ShieldCheck,
  AlertTriangle,
  Layers,
  RefreshCw,
} from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import { formatShortcutDisplay } from '../../utils/conversionShortcuts';
import {
  formatShortDate,
  getCategoryStyle,
  tryOpenFileSafe,
} from '../../utils/workspaceHelpers';

/**
 * Displays inspected file metadata, safety/organization eligibility, and safe Open File action.
 */
export default function FileDetailsPanel({
  file,
  planEntry = null,
  duplicateGroup = null,
  onClose,
  onHighlightCategory,
  compact = false,
}) {
  const { openRadialWheelForFiles, converterShortcut } = useWorkspace();
  const [actionNotice, setActionNotice] = useState(null);
  const [copiedPath, setCopiedPath] = useState(false);

  if (!file) return null;

  const handleConvertFile = () => {
    if (file.isDemo) {
      setActionNotice('Demonstration item — scan a real folder to convert live files.');
      return;
    }
    openRadialWheelForFiles([file.path]);
  };

  const catStyle = getCategoryStyle(file.category);

  const handleOpenFile = async () => {
    if (file.isDemo) {
      setActionNotice('Demonstration item — scan a real folder to open live files on disk.');
      return;
    }
    const res = await tryOpenFileSafe(file.path);
    setActionNotice(res.message);
  };

  const handleCopyPath = async () => {
    try {
      await navigator.clipboard.writeText(file.path);
      setCopiedPath(true);
      setTimeout(() => setCopiedPath(false), 1800);
    } catch {
      setActionNotice('Could not copy path automatically.');
    }
  };

  return (
    <div
      className={`rounded-2xl bg-white border border-[#191A1D]/[0.09] shadow-[0_18px_40px_-14px_rgba(20,20,25,0.14)] animate-fade-in ${
        compact ? 'p-4' : 'p-5'
      } space-y-3.5`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5 mb-1.5">
            <button
              type="button"
              onClick={() => onHighlightCategory?.(file.category)}
              style={{ backgroundColor: catStyle.badgeBg, color: catStyle.badgeText }}
              className="px-2 py-0.5 rounded-full text-[10px] font-semibold cursor-pointer hover:opacity-85 transition-opacity"
            >
              {catStyle.shortLabel}
            </button>
            {file.extension && (
              <span className="px-2 py-0.5 rounded-full bg-[#F5F5F2] border border-[#191A1D]/[0.08] text-[10px] font-mono text-[#5A5B63]">
                {file.extension}
              </span>
            )}
            {file.isDemo && (
              <span className="px-2 py-0.5 rounded-full bg-[#7770E8]/10 text-[#5E56D6] text-[10px] font-semibold">
                Demonstration Data
              </span>
            )}
          </div>
          <h4 className="text-sm font-bold text-[#191A1D] font-display break-all leading-snug">
            {file.name}
          </h4>
        </div>

        {onClose && (
          <button
            type="button"
            onClick={onClose}
            className="w-7 h-7 rounded-lg bg-[#F5F5F2] hover:bg-[#EAEAE4] flex items-center justify-center text-[#85858D] hover:text-[#191A1D] transition-colors flex-shrink-0 cursor-pointer"
            aria-label="Close file details"
          >
            <X size={14} />
          </button>
        )}
      </div>

      {/* Core Metadata Grid */}
      <div className="grid grid-cols-2 gap-2.5 text-xs">
        <div className="p-2.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.06]">
          <div className="flex items-center gap-1 text-[10px] text-[#85858D] mb-0.5">
            <HardDrive size={11} />
            <span>Size</span>
          </div>
          <div className="font-mono font-semibold text-[#191A1D]">{file.size_formatted}</div>
        </div>
        <div className="p-2.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.06]">
          <div className="flex items-center gap-1 text-[10px] text-[#85858D] mb-0.5">
            <Calendar size={11} />
            <span>Modified</span>
          </div>
          <div className="font-medium text-[#191A1D] truncate">
            {formatShortDate(file.modified_date)}
          </div>
        </div>
      </div>

      {/* Location on Disk */}
      <div className="p-2.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.06] space-y-1">
        <div className="flex items-center justify-between text-[10px] text-[#85858D]">
          <span className="flex items-center gap-1 font-medium">
            <FolderOpen size={11} />
            Location
          </span>
          <button
            type="button"
            onClick={handleCopyPath}
            className="inline-flex items-center gap-1 text-[#7770E8] hover:text-[#5E56D6] font-semibold cursor-pointer"
          >
            {copiedPath ? <Check size={11} /> : <Copy size={11} />}
            {copiedPath ? 'Copied' : 'Copy Path'}
          </button>
        </div>
        <p className="text-[11px] font-mono text-[#191A1D]/85 break-all leading-relaxed">
          {file.path}
        </p>
      </div>

      {/* Organization / Duplicate Badges */}
      {(planEntry || duplicateGroup || file.can_organize === false) && (
        <div className="space-y-1.5">
          {file.can_organize === false ? (
            <div className="p-2.5 rounded-xl bg-amber-50 border border-amber-200/80 text-[11px] text-amber-800 flex items-start gap-2">
              <AlertTriangle size={14} className="flex-shrink-0 mt-0.5 text-amber-600" />
              <span>
                {file.organization_exclusion_reason ||
                  'Protected from automatic category organization.'}
              </span>
            </div>
          ) : planEntry ? (
            <div className="p-2.5 rounded-xl bg-[#7770E8]/[0.07] border border-[#7770E8]/20 text-[11px] text-[#191A1D] flex items-center gap-2">
              <ShieldCheck size={14} className="text-[#7770E8] flex-shrink-0" />
              <span className="truncate">
                Plan:{' '}
                <strong className="font-semibold">{planEntry.proposed_action}</strong> →{' '}
                <span className="font-mono text-[#5E56D6]">{planEntry.destination_folder}/</span>
              </span>
            </div>
          ) : null}

          {duplicateGroup && (
            <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200/70 text-[11px] text-rose-800 flex items-center gap-2">
              <Layers size={14} className="text-rose-600 flex-shrink-0" />
              <span>
                Part of duplicate group ({duplicateGroup.copy_count} identical copies ·{' '}
                <span className="font-mono">{duplicateGroup.file_hash.slice(0, 8)}</span>)
              </span>
            </div>
          )}
        </div>
      )}

      {/* Actions */}
      <div className="flex items-center gap-2 pt-1">
        <button
          type="button"
          onClick={handleOpenFile}
          className="flex-1 inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] text-white text-xs font-semibold transition-colors cursor-pointer"
        >
          <ExternalLink size={13} />
          Open File
        </button>
        <button
          type="button"
          onClick={handleConvertFile}
          title={`Convert with radial wheel (${formatShortcutDisplay(converterShortcut)})`}
          className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold transition-colors cursor-pointer"
        >
          <RefreshCw size={13} />
          Convert
        </button>
      </div>

      {actionNotice && (
        <p className="text-[11px] text-[#85858D] leading-snug bg-[#F5F5F2] rounded-lg px-2.5 py-1.5">
          {actionNotice}
        </p>
      )}
    </div>
  );
}
