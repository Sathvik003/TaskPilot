import { CheckCircle2, AlertTriangle, RefreshCw, FolderOpen, XCircle } from 'lucide-react';

/**
 * Displays live per-file and overall batch conversion progress, plus safe Cancel
 * and Open Output Folder controls.
 */
export default function ConversionProgress({
  job,
  onCancelJob,
  onOpenOutputFolder,
  cancelling = false,
}) {
  if (!job) return null;

  const isRunning = job.status === 'QUEUED' || job.status === 'PROCESSING';
  const isSuccess = job.status === 'COMPLETED';
  const isPartial = job.status === 'PARTIALLY_COMPLETED' || job.status === 'CANCELLED';

  return (
    <div
      className={`desk-card rounded-2xl p-5 space-y-4 animate-slide-up border ${
        isRunning
          ? 'border-[#7770E8]/40'
          : isSuccess
            ? 'border-emerald-200 bg-emerald-50/40'
            : isPartial
              ? 'border-amber-200 bg-amber-50/50'
              : 'border-rose-200 bg-rose-50/50'
      }`}
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-start gap-3">
          <div
            className={`p-2 rounded-xl flex-shrink-0 ${
              isRunning
                ? 'bg-[#7770E8]/15 text-[#7770E8]'
                : isSuccess
                  ? 'bg-emerald-500/15 text-emerald-700'
                  : isPartial
                    ? 'bg-amber-500/15 text-amber-700'
                    : 'bg-rose-500/15 text-rose-700'
            }`}
          >
            {isRunning ? (
              <RefreshCw size={18} className="animate-spin" />
            ) : isSuccess ? (
              <CheckCircle2 size={18} />
            ) : (
              <AlertTriangle size={18} />
            )}
          </div>

          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h4 className="text-sm font-bold text-[#191A1D] font-display">
                {job.status} · {job.target_format}
              </h4>
              <span className="px-2 py-0.5 rounded-full bg-[#F5F5F2] border border-[#191A1D]/[0.08] font-mono text-[10px] text-[#5A5B63]">
                {job.job_id}
              </span>
            </div>
            <p className="text-xs text-[#5A5B63] mt-0.5">{job.phase_label}</p>
            {isRunning && job.current_filename && (
              <p className="text-[11px] font-mono text-[#5E56D6] mt-0.5 truncate">
                Processing: {job.current_filename} ({job.current_source_format} →{' '}
                {job.current_target_format})
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center gap-2 flex-shrink-0">
          {isRunning && onCancelJob && (
            <button
              type="button"
              onClick={() => onCancelJob(job.job_id)}
              disabled={cancelling}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 hover:bg-rose-100 text-xs font-semibold cursor-pointer"
            >
              <XCircle size={13} />
              {cancelling ? 'Cancelling...' : 'Cancel'}
            </button>
          )}
          {!isRunning && job.completed_count > 0 && onOpenOutputFolder && (
            <button
              type="button"
              onClick={() => onOpenOutputFolder(job.destination_dir)}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] text-white text-xs font-semibold cursor-pointer"
            >
              <FolderOpen size={13} />
              Open Output Folder
            </button>
          )}
        </div>
      </div>

      {/* Overall progress bar */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-[11px] font-mono text-[#5A5B63]">
          <span>
            {job.completed_count} completed · {job.failed_count} failed ·{' '}
            {job.cancelled_count > 0 ? `${job.cancelled_count} cancelled · ` : ''}
            {job.total_files} total
          </span>
          <span className="font-bold text-[#191A1D]">{job.progress_pct}%</span>
        </div>
        <div className="w-full h-2 rounded-full bg-[#F5F5F2] overflow-hidden border border-[#191A1D]/[0.08]">
          <div
            className={`h-full transition-all duration-300 ${
              isSuccess
                ? 'bg-emerald-500'
                : isRunning
                  ? 'bg-[#7770E8]'
                  : isPartial
                    ? 'bg-amber-500'
                    : 'bg-rose-500'
            }`}
            style={{ width: `${job.progress_pct}%` }}
          />
        </div>
      </div>

      {/* Per-file status breakdown */}
      {job.items?.length > 0 && (
        <div className="rounded-xl bg-white border border-[#191A1D]/[0.08] divide-y divide-[#191A1D]/[0.06] max-h-56 overflow-y-auto">
          {job.items.map((item) => (
            <div
              key={`${item.index}-${item.original_path}`}
              className="px-3.5 py-2.5 flex items-center justify-between gap-3 text-xs"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-[#191A1D] truncate">
                    {item.original_name}
                  </span>
                  <span className="text-[10px] font-mono text-[#85858D]">
                    {item.source_format} → {item.target_format}
                  </span>
                </div>
                {item.output_path ? (
                  <div className="text-[10px] font-mono text-emerald-700 truncate">
                    Saved: {item.output_path}
                  </div>
                ) : item.error_message ? (
                  <div className="text-[10px] text-rose-600 truncate">{item.error_message}</div>
                ) : null}
              </div>

              <span
                className={`px-2 py-0.5 rounded-full text-[10px] font-mono font-semibold flex-shrink-0 ${
                  item.status === 'COMPLETED'
                    ? 'bg-emerald-50 text-emerald-700'
                    : item.status === 'FAILED'
                      ? 'bg-rose-50 text-rose-700'
                      : item.status === 'CANCELLED'
                        ? 'bg-[#F5F5F2] text-[#85858D]'
                        : item.status === 'PROCESSING'
                          ? 'bg-[#7770E8]/15 text-[#5E56D6]'
                          : 'bg-[#F5F5F2] text-[#5A5B63]'
                }`}
              >
                {item.status}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
