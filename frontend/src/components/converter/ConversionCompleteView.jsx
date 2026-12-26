import { useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  AlertTriangle,
  Download,
  FolderOpen,
  ExternalLink,
  ArrowRight,
  RotateCcw,
  XCircle,
  ShieldCheck,
  Eye,
} from 'lucide-react';
import { formatBytes } from '../../utils/workspaceHelpers';
import { getConversionFileUrl } from '../../services/conversionApi';
import OutputPreviewPanel from './OutputPreviewPanel';
import QualityBadge from './QualityBadge';
import { burst } from '../motion/particleBurst';

function getBasename(pathStr) {
  if (!pathStr) return '';
  return pathStr.split(/[/\\]/).pop() || pathStr;
}

/**
 * Automatic Conversion Complete summary + embedded real output preview +
 * native Download / Save As + Open Output Folder controls + Close/Reopen Preview toggle.
 * Never hides failures or reports PARTIALLY_COMPLETED / FAILED as pure success.
 */
export default function ConversionCompleteView({
  job,
  onOpenOutputFolder,
  onResetForNew,
  saveAsAction,
}) {
  const items = useMemo(() => job?.items || [], [job]);
  const firstValidIdx = useMemo(() => {
    const idx = items.findIndex((it) => it.status === 'COMPLETED' && it.output_path);
    return idx >= 0 ? idx : 0;
  }, [items]);

  const [selectionState, setSelectionState] = useState({
    jobId: job?.job_id,
    idx: firstValidIdx,
  });
  const selectedIdx =
    selectionState.jobId === job?.job_id ? selectionState.idx : firstValidIdx;
  const setSelectedIdx = (idx) =>
    setSelectionState({ jobId: job?.job_id, idx });

  const previewKey = `${job?.job_id || ''}:${selectedIdx}`;
  const [closedPreviews, setClosedPreviews] = useState({});
  const isPreviewOpen = !closedPreviews[previewKey];

  const setPreviewOpen = (open) => {
    setClosedPreviews((prev) => ({
      ...prev,
      [previewKey]: !open,
    }));
  };

  // Particle burst once when a job finishes with every file converted.
  const successIconRef = useRef(null);
  const burstJobRef = useRef(null);
  const jobDone = job?.status === 'COMPLETED' ? job.job_id : null;
  useEffect(() => {
    if (!jobDone || burstJobRef.current === jobDone) return;
    burstJobRef.current = jobDone;
    burst(successIconRef.current);
  }, [jobDone]);

  if (!job || ['QUEUED', 'PROCESSING'].includes(job.status)) return null;

  const activeItem = items[selectedIdx] || items[0] || null;
  const isPureSuccess = job.status === 'COMPLETED';
  const isPartial = job.status === 'PARTIALLY_COMPLETED' || job.status === 'CANCELLED';

  const {
    savingAs,
    saveFeedback,
    pendingOverwrite,
    executeSaveAs,
    confirmPendingOverwrite,
    cancelPendingOverwrite,
    clearSaveFeedback,
  } = saveAsAction;

  const activeOutputPath = activeItem?.output_path || null;
  const outputFilename = getBasename(activeOutputPath);
  const itemWarnings =
    activeItem?.warnings && activeItem.warnings.length > 0
      ? activeItem.warnings
      : job.warnings || [];

  const activeQuality = activeItem?.quality || null;
  const extraOutputs = Array.isArray(activeItem?.extra_outputs) ? activeItem.extra_outputs : [];

  const openPath = async (path) => {
    if (!path) return;
    if (typeof window !== 'undefined' && window.electronAPI?.openPath) {
      await window.electronAPI.openPath(path);
      return;
    }
    window.open(getConversionFileUrl(path, { download: false }), '_blank', 'noopener,noreferrer');
  };
  const handleOpenFile = () => openPath(activeOutputPath);

  return (
    <div
      className={`desk-card rounded-2xl p-6 space-y-5 animate-slide-up border ${
        isPureSuccess
          ? 'border-emerald-300/70 bg-emerald-50/25'
          : isPartial
            ? 'border-amber-300/70 bg-amber-50/25'
            : 'border-rose-300/70 bg-rose-50/25'
      }`}
    >
      {/* Honest Top Banner */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="flex items-start gap-3">
          <div
            ref={successIconRef}
            className={`p-2.5 rounded-2xl flex-shrink-0 ${
              isPureSuccess
                ? 'bg-emerald-500/15 text-emerald-700'
                : isPartial
                  ? 'bg-amber-500/15 text-amber-700'
                  : 'bg-rose-500/15 text-rose-700'
            }`}
          >
            {isPureSuccess ? (
              <CheckCircle2 size={22} />
            ) : isPartial ? (
              <AlertTriangle size={22} />
            ) : (
              <XCircle size={22} />
            )}
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[10px] font-mono uppercase tracking-wider font-bold px-2.5 py-0.5 rounded-full bg-white border border-[#191A1D]/[0.1] text-[#191A1D]">
                {job.status.replace('_', ' ')}
              </span>
              {job.conversion_mode && (
                <span className="text-[10px] font-mono font-semibold px-2 py-0.5 rounded-full bg-[#7770E8]/12 text-[#5E56D6]">
                  {job.conversion_mode === 'preserve_appearance'
                    ? 'Preserve Appearance'
                    : 'Editable Document'}
                </span>
              )}
              <span className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-700">
                <ShieldCheck size={12} />
                Originals untouched
              </span>
            </div>
            <h3 className="text-lg font-bold text-[#191A1D] font-display mt-1">
              {isPureSuccess
                ? `Conversion Complete (${job.completed_count} ${job.completed_count === 1 ? 'file' : 'files'})`
                : isPartial
                  ? `Finished with Notices (${job.completed_count} succeeded, ${job.failed_count} failed, ${job.cancelled_count} cancelled)`
                  : `Conversion Failed (${job.failed_count} failed)`}
            </h3>
            <p className="text-xs text-[#5A5B63] mt-0.5">{job.phase_label}</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {job.destination_dir && (
            <button
              type="button"
              onClick={() => onOpenOutputFolder?.(activeOutputPath || job.destination_dir)}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.12] text-xs font-semibold text-[#191A1D] cursor-pointer"
            >
              <FolderOpen size={14} className="text-[#7770E8]" />
              Open Output Folder
            </button>
          )}
          {onResetForNew && (
            <button
              type="button"
              onClick={() => {
                clearSaveFeedback?.();
                onResetForNew();
              }}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#5A5B63] cursor-pointer"
            >
              <RotateCcw size={13} />
              Convert Another
            </button>
          )}
        </div>
      </div>

      {/* Multi-file switcher when batch contains multiple files */}
      {items.length > 1 && (
        <div className="flex flex-wrap gap-2">
          {items.map((item, idx) => {
            const ok = item.status === 'COMPLETED';
            const selected = idx === selectedIdx;
            return (
              <button
                key={`${item.index}-${item.original_name}`}
                type="button"
                onClick={() => {
                  clearSaveFeedback?.();
                  setSelectedIdx(idx);
                }}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium border transition-colors cursor-pointer ${
                  selected
                    ? 'bg-[#191A1D] text-white border-[#191A1D]'
                    : ok
                      ? 'bg-white text-[#191A1D] border-[#191A1D]/[0.1] hover:bg-[#F5F5F2]'
                      : 'bg-rose-50 text-rose-700 border-rose-200 hover:bg-rose-100'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    ok ? 'bg-emerald-500' : 'bg-rose-500'
                  }`}
                />
                <span className="truncate max-w-[180px]">{item.original_name}</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Selected File Details + Actions */}
      {activeItem && (
        <div className="rounded-2xl bg-white border border-[#191A1D]/[0.08] p-4 space-y-4">
          <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-semibold text-[#5A5B63] truncate max-w-[220px]">
                  {activeItem.original_name}
                </span>
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#7770E8]/10 text-[#5E56D6] font-mono text-[10px] font-bold">
                  {activeItem.source_format}
                  <ArrowRight size={10} />
                  {activeItem.target_format}
                </span>
                {outputFilename && (
                  <span className="font-bold text-[#191A1D] truncate max-w-[260px]">
                    {outputFilename}
                  </span>
                )}
                {activeItem.output_size_bytes != null && (
                  <span className="font-mono text-[11px] text-[#85858D]">
                    {formatBytes(activeItem.output_size_bytes)}
                  </span>
                )}
                {activeItem.status === 'COMPLETED' && <QualityBadge quality={activeQuality} />}
              </div>
              {activeItem.status === 'COMPLETED' && activeQuality?.summary && (
                <p className="text-[11px] text-[#5A5B63]">{activeQuality.summary}</p>
              )}
              <div className="text-[11px] font-mono text-[#85858D] truncate">
                {activeOutputPath || activeItem.error_message || 'No output generated'}
              </div>
            </div>

            {activeItem.status === 'COMPLETED' && activeOutputPath && (
              <div className="flex flex-wrap items-center gap-2 flex-shrink-0">
                {!isPreviewOpen && (
                  <button
                    type="button"
                    onClick={() => setPreviewOpen(true)}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] text-white text-xs font-semibold cursor-pointer"
                  >
                    <Eye size={13} />
                    Reopen Preview
                  </button>
                )}
                <button
                  type="button"
                  disabled={savingAs}
                  onClick={() => executeSaveAs(activeOutputPath)}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold shadow-sm cursor-pointer disabled:opacity-60"
                >
                  <Download size={14} />
                  {savingAs ? 'Saving...' : 'Download / Save As'}
                </button>
                <a
                  href={getConversionFileUrl(activeOutputPath, { download: true })}
                  download={outputFilename}
                  className="inline-flex items-center gap-1 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#191A1D]"
                  title="Direct browser download"
                >
                  Download
                </a>
                <button
                  type="button"
                  onClick={handleOpenFile}
                  className="inline-flex items-center gap-1 px-3 py-2 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] cursor-pointer"
                >
                  <ExternalLink size={13} className="text-[#7770E8]" />
                  Open File
                </button>
              </div>
            )}
          </div>

          {/* Font, OCR, or Appearance Mode Warnings */}
          {itemWarnings.length > 0 && activeItem.status === 'COMPLETED' && (
            <div className="p-3.5 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-1">
              <div className="font-bold flex items-center gap-1.5">
                <AlertTriangle size={14} className="text-amber-600 flex-shrink-0" />
                Conversion & Font Notices
              </div>
              <ul className="list-disc pl-4 space-y-0.5 text-[11px]">
                {itemWarnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          {/* Companion outputs, e.g. the image-based exact-layout copy of a PDF -> Word conversion */}
          {activeItem.status === 'COMPLETED' && extraOutputs.length > 0 && (
            <div className="p-3.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.08] text-xs space-y-2">
              {extraOutputs.map((extra) => (
                <div key={extra.path} className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-semibold text-[#191A1D] truncate">{getBasename(extra.path)}</div>
                    <div className="text-[11px] text-[#5A5B63]">
                      {extra.label || 'Additional output'}
                      {extra.kind === 'exact_layout' &&
                        ' — each page is an image, so it looks like the PDF but its text cannot be edited.'}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 flex-shrink-0">
                    <button
                      type="button"
                      disabled={savingAs}
                      onClick={() => executeSaveAs(extra.path)}
                      aria-label={`Save As ${getBasename(extra.path)}`}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] font-semibold text-[#191A1D] cursor-pointer disabled:opacity-60"
                    >
                      <Download size={13} />
                      Save As
                    </button>
                    <button
                      type="button"
                      onClick={() => openPath(extra.path)}
                      aria-label={`Open ${getBasename(extra.path)}`}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-white hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] font-semibold text-[#191A1D] cursor-pointer"
                    >
                      <ExternalLink size={13} className="text-[#7770E8]" />
                      Open
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Overwrite Confirmation Guard */}
          {pendingOverwrite && (
            <div className="p-3.5 rounded-xl bg-amber-50 border border-amber-300 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs text-amber-950">
              <div className="min-w-0">
                <div className="font-bold">File Already Exists at Destination</div>
                <p className="text-amber-900 mt-0.5 break-all">{pendingOverwrite.message}</p>
              </div>
              <div className="flex items-center gap-2 flex-shrink-0">
                <button
                  type="button"
                  onClick={cancelPendingOverwrite}
                  className="px-3 py-1.5 rounded-lg bg-white border border-amber-300 font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={confirmPendingOverwrite}
                  className="px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-semibold cursor-pointer"
                >
                  Replace File
                </button>
              </div>
            </div>
          )}

          {saveFeedback && (
            <div
              className={`px-3.5 py-2.5 rounded-xl text-xs border ${
                saveFeedback.type === 'error'
                  ? 'bg-rose-50 border-rose-200 text-rose-800'
                  : saveFeedback.type === 'success'
                    ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                    : 'bg-[#F5F5F2] border-[#191A1D]/[0.1] text-[#5A5B63]'
              }`}
            >
              {saveFeedback.text}
            </div>
          )}

          {activeItem.status === 'FAILED' ? (
            <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-800">
              <span className="font-bold">Failed: </span>
              {activeItem.error_message || 'Conversion error occurred.'}
            </div>
          ) : activeOutputPath && isPreviewOpen ? (
            <OutputPreviewPanel
              filePath={activeOutputPath}
              onClosePreview={() => setPreviewOpen(false)}
            />
          ) : null}
        </div>
      )}
    </div>
  );
}
