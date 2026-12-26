import { useState } from 'react';
import {
  History,
  FolderOpen,
  RefreshCw,
  ArrowRight,
  Eye,
  EyeOff,
  Download,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import { formatShortDate } from '../../utils/workspaceHelpers';
import OutputPreviewPanel from './OutputPreviewPanel';
import { SkeletonSwap } from '../motion/Presence';
import { useSaveAsAction } from './useSaveAsAction';

function getBasename(pathStr) {
  if (!pathStr) return '';
  return pathStr.split(/[/\\]/).pop() || pathStr;
}

/**
 * Isolated Conversion History table inside File Converter.
 * Supports Preview, Save As / Download (with overwrite guard), and Open Output Folder
 * directly from completed historical entries, and reports missing files honestly.
 */
export default function ConversionHistory({
  history = [],
  loading = false,
  onRefresh,
  onOpenFolder,
}) {
  const [expanded, setExpanded] = useState(false);
  const [previewEntryId, setPreviewEntryId] = useState(null);
  const {
    savingAs,
    saveFeedback,
    pendingOverwrite,
    executeSaveAs,
    confirmPendingOverwrite,
    cancelPendingOverwrite,
    clearSaveFeedback,
  } = useSaveAsAction();

  return (
    <div className="desk-card rounded-2xl overflow-hidden">
      <div
        className={`px-5 py-3.5 flex flex-wrap items-center justify-between gap-3 ${
          expanded ? 'border-b border-[#191A1D]/[0.08]' : ''
        }`}
      >
        <div className="flex items-center gap-2">
          <History size={15} className="text-[#7770E8]" />
          <h3 className="text-xs font-bold uppercase tracking-wider text-[#191A1D]">
            Conversion History ({history.length})
          </h3>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-[11px] font-semibold text-[#191A1D] cursor-pointer disabled:opacity-60"
          >
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
            Refresh
          </button>
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
            className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl border text-[11px] font-semibold transition-colors cursor-pointer ${
              expanded
                ? 'bg-[#191A1D] text-white border-[#191A1D]'
                : 'bg-white hover:bg-[#F5F5F2] text-[#191A1D] border-[#191A1D]/[0.12]'
            }`}
          >
            {expanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
            {expanded ? 'Hide History' : 'Show History'}
          </button>
        </div>
      </div>

      {expanded && (
        <>
          {pendingOverwrite && (
            <div className="mx-5 mt-3 p-3 rounded-xl bg-amber-50 border border-amber-300 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-amber-950">
              <span className="break-all">{pendingOverwrite.message}</span>
              <div className="flex items-center gap-2 flex-shrink-0">
                <button
                  type="button"
                  onClick={cancelPendingOverwrite}
                  className="px-2.5 py-1 rounded-lg bg-white border border-amber-300 font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={confirmPendingOverwrite}
                  className="px-2.5 py-1 rounded-lg bg-amber-600 text-white font-semibold cursor-pointer"
                >
                  Replace File
                </button>
              </div>
            </div>
          )}

          {saveFeedback && (
            <div
              className={`mx-5 mt-3 px-3.5 py-2 rounded-xl text-xs border ${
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

          {/* Skeleton rows hold the space while the first load runs, then the list fades in. */}
          <SkeletonSwap loading={loading && history.length === 0} rows={3} rowHeight={56} label="Loading conversion history...">
          {history.length === 0 ? (
            <div className="p-8 text-center text-xs text-[#85858D]">
              No file conversions recorded yet. Converted outputs appear here cleanly once created and validated.
            </div>
          ) : (
        <div className="divide-y divide-[#191A1D]/[0.06] max-h-[540px] overflow-y-auto">
          {history.map((entry) => {
            const isOk = entry.status === 'COMPLETED';
            const canInspect = isOk && Boolean(entry.output_path);
            const isPreviewOpen = previewEntryId === entry.id;
            const outName = getBasename(entry.output_path);

            return (
              <div key={entry.id} className="px-5 py-3 space-y-3 hover:bg-[#F5F5F2]/50">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                  <div
                    className={`min-w-0 flex-1 space-y-0.5 ${canInspect ? 'cursor-pointer' : ''}`}
                    onClick={() => {
                      if (!canInspect) return;
                      clearSaveFeedback();
                      setPreviewEntryId(isPreviewOpen ? null : entry.id);
                    }}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-[#191A1D] truncate max-w-[210px]">
                        {entry.original_filename}
                      </span>
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#F5F5F2] border border-[#191A1D]/[0.08] font-mono text-[10px] text-[#5A5B63]">
                        {entry.source_format}
                        <ArrowRight size={10} />
                        {entry.target_format}
                      </span>
                      {outName && (
                        <span className="font-medium text-[#5E56D6] truncate max-w-[210px]">
                          {outName}
                        </span>
                      )}
                      <span
                        className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                          isOk
                            ? 'bg-emerald-50 text-emerald-700'
                            : 'bg-rose-50 text-rose-700'
                        }`}
                      >
                        {entry.status}
                      </span>
                    </div>
                    <div className="text-[11px] font-mono text-[#85858D] truncate">
                      {entry.output_path || entry.error_message || 'No output path'}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 flex-shrink-0">
                    <span className="text-[11px] text-[#85858D] mr-1">
                      {formatShortDate(entry.converted_at)}
                    </span>
                    {canInspect && (
                      <>
                        <button
                          type="button"
                          onClick={() => {
                            clearSaveFeedback();
                            setPreviewEntryId(isPreviewOpen ? null : entry.id);
                          }}
                          className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[11px] font-semibold cursor-pointer ${
                            isPreviewOpen
                              ? 'bg-[#7770E8] text-white border-[#7770E8]'
                              : 'bg-white hover:bg-[#F5F5F2] border-[#191A1D]/[0.1] text-[#191A1D]'
                          }`}
                        >
                          {isPreviewOpen ? <EyeOff size={12} /> : <Eye size={12} className="text-[#7770E8]" />}
                          {isPreviewOpen ? 'Hide Preview' : 'Preview'}
                        </button>
                        <button
                          type="button"
                          disabled={savingAs}
                          onClick={() => executeSaveAs(entry.output_path)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-[11px] font-semibold text-[#191A1D] cursor-pointer"
                        >
                          <Download size={12} className="text-[#7770E8]" />
                          Save As
                        </button>
                      </>
                    )}
                    {isOk && (entry.output_dir || entry.output_path) && (
                      <button
                        type="button"
                        onClick={() => onOpenFolder?.(entry.output_dir || entry.output_path)}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-[11px] font-semibold text-[#191A1D] cursor-pointer"
                      >
                        <FolderOpen size={12} className="text-[#7770E8]" />
                        Open Folder
                      </button>
                    )}
                  </div>
                </div>

                {isPreviewOpen && entry.output_path && (
                  <div className="pt-1">
                    <OutputPreviewPanel
                      filePath={entry.output_path}
                      maxHeightClass="max-h-[460px]"
                      onClosePreview={() => setPreviewEntryId(null)}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
          )}
          </SkeletonSwap>
        </>
      )}
    </div>
  );
}
