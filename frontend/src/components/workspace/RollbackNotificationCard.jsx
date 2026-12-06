import { AlertTriangle, CheckCircle2, Play, RefreshCw, X, AlertCircle } from 'lucide-react';
import {
  getRollbackJobNotificationId,
  getRollbackResultNotificationId,
} from '../../utils/rollbackNotificationUtils';

/**
 * Dismissible notification card for active, interrupted, failed, or partially rolled-back
 * background rollback jobs. Dismissing only hides the UI card without altering backend jobs.
 */
export function RollbackNotificationCard({
  job,
  onResumeJob,
  onDismiss,
  resumingJobId = null,
  disableResume = false,
}) {
  if (!job) return null;

  const isRunning = job.status === 'RUNNING';
  const isFailed = job.status === 'FAILED';
  const total = job.total_requested || 0;
  const processed = job.processed_count || 0;
  const completed = job.completed_count || 0;
  const skipped = job.skipped_count || 0;
  const failed = job.failed_count || 0;
  const remaining = job.remaining_count || 0;
  const pct = total > 0 ? Math.min(100, Math.round((processed / total) * 100)) : 0;
  const notifId = getRollbackJobNotificationId(job);

  const cardClasses = isRunning
    ? 'bg-white border-[#7770E8]/35 shadow-sm'
    : isFailed
      ? 'bg-rose-50/80 border-rose-300'
      : 'bg-amber-50/75 border-amber-300';

  const iconClasses = isRunning
    ? 'bg-[#7770E8]/15 text-[#7770E8]'
    : isFailed
      ? 'bg-rose-500/15 text-rose-700'
      : 'bg-amber-500/15 text-amber-700';

  const barClasses = isRunning
    ? 'bg-[#7770E8]'
    : isFailed
      ? 'bg-rose-500'
      : 'bg-amber-500';

  return (
    <div className={`relative p-5 rounded-2xl border animate-slide-up space-y-3 ${cardClasses}`}>
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
        <div className="flex items-start gap-3 min-w-0">
          <div className={`p-2 rounded-xl flex-shrink-0 ${iconClasses}`}>
            {isRunning ? (
              <RefreshCw size={19} className="animate-spin" />
            ) : isFailed ? (
              <AlertCircle size={19} />
            ) : (
              <AlertTriangle size={19} />
            )}
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h4 className="text-sm font-bold text-[#191A1D] font-display">
                {isRunning
                  ? 'Running Session Rollback (Restoring Original Paths)'
                  : `${job.status} Session Rollback (Restoring Original Paths)`}
              </h4>
              <span className="px-2 py-0.5 rounded-full text-[10px] font-mono bg-[#F5F5F2] border border-[#191A1D]/[0.08] text-[#5A5B63]">
                {job.session_id}
              </span>
            </div>
            <p className="text-xs text-[#5A5B63] mt-0.5">
              {job.phase_label || 'Restoring approved session operations safely...'}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 flex-shrink-0 self-end sm:self-start">
          {!isRunning && job.can_resume && onResumeJob && (
            <button
              type="button"
              onClick={() => onResumeJob(job.job_id)}
              disabled={resumingJobId === job.job_id || disableResume}
              className="flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-50 text-white text-xs font-bold transition-all cursor-pointer disabled:cursor-not-allowed"
            >
              <Play size={13} />
              {resumingJobId === job.job_id
                ? 'Resuming...'
                : `Resume Rollback (${remaining.toLocaleString()})`}
            </button>
          )}
          {onDismiss && notifId && (
            <button
              type="button"
              onClick={() => onDismiss(notifId)}
              aria-label="Dismiss rollback notification"
              title="Dismiss notification"
              className="w-7 h-7 rounded-lg bg-white/80 hover:bg-white border border-[#191A1D]/[0.09] flex items-center justify-center text-[#85858D] hover:text-[#191A1D] transition-colors cursor-pointer"
            >
              <X size={14} />
            </button>
          )}
        </div>
      </div>

      <div className="w-full h-2 rounded-full bg-[#F5F5F2] overflow-hidden border border-[#191A1D]/[0.08]">
        <div className={`h-full transition-all duration-300 ${barClasses}`} style={{ width: `${pct}%` }} />
      </div>

      <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
        <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[#191A1D]">
          Processed: {processed.toLocaleString()} / {total.toLocaleString()} ({pct}%)
        </span>
        <span className="px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200/70">
          Restored: {completed.toLocaleString()}
        </span>
        <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[#5A5B63]">
          Skipped: {skipped.toLocaleString()}
        </span>
        {failed > 0 && (
          <span className="px-2.5 py-1 rounded-lg bg-rose-50 text-rose-700 border border-rose-200">
            Failed: {failed.toLocaleString()}
          </span>
        )}
        <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[#85858D]">
          Remaining: {remaining.toLocaleString()}
        </span>
        {job.items_per_second > 0 && (
          <span className="px-2.5 py-1 rounded-lg bg-[#7770E8]/10 text-[#5E56D6]">
            {job.items_per_second.toFixed(1)} items/sec
          </span>
        )}
      </div>

      {job.recent_errors?.length > 0 && (
        <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200 text-[11px] text-rose-700 space-y-1 max-h-24 overflow-y-auto">
          {job.recent_errors.slice(-5).map((msg, i) => (
            <div key={i} className="truncate" title={msg}>
              {msg}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * Dismissible completed/summary rollback notification banner.
 */
export function RollbackResultBanner({
  rollbackResult,
  onResumeJob,
  onDismiss,
  resumingJobId = null,
  disableResume = false,
}) {
  if (!rollbackResult) return null;

  const notifId = getRollbackResultNotificationId(rollbackResult);
  const status = rollbackResult.status;
  const restored =
    rollbackResult.cumulative_rolled_back_count ?? rollbackResult.restored_count ?? 0;

  return (
    <div
      className={`p-4 rounded-2xl border text-xs flex items-center justify-between gap-3 animate-slide-up ${
        status === 'ROLLED_BACK'
          ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
          : status === 'FAILED'
            ? 'bg-rose-50 border-rose-200 text-rose-800'
            : 'bg-amber-50 border-amber-200 text-amber-800'
      }`}
    >
      <div className="flex items-center gap-2.5 min-w-0">
        {status === 'ROLLED_BACK' ? (
          <CheckCircle2 size={16} className="flex-shrink-0" />
        ) : status === 'FAILED' ? (
          <AlertCircle size={16} className="flex-shrink-0" />
        ) : (
          <AlertTriangle size={16} className="flex-shrink-0" />
        )}
        <div className="min-w-0">
          <div className="font-semibold">{rollbackResult.message}</div>
          <div className="font-mono text-[11px] opacity-85 mt-0.5">
            Restored (cumulative): {restored.toLocaleString()} | Skipped:{' '}
            {(rollbackResult.skipped_count || 0).toLocaleString()} | Failed:{' '}
            {(rollbackResult.failed_count || 0).toLocaleString()}
          </div>
        </div>
      </div>

      <div className="flex items-center gap-2 flex-shrink-0">
        {rollbackResult._job?.can_resume && onResumeJob && (
          <button
            type="button"
            onClick={() => onResumeJob(rollbackResult._job.job_id)}
            disabled={resumingJobId === rollbackResult._job.job_id || disableResume}
            className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-50 text-white font-semibold cursor-pointer"
          >
            {resumingJobId === rollbackResult._job.job_id ? 'Resuming...' : 'Resume Rollback'}
          </button>
        )}
        {onDismiss && notifId && (
          <button
            type="button"
            onClick={() => onDismiss(notifId)}
            aria-label="Dismiss rollback notification"
            title="Dismiss notification"
            className="w-7 h-7 rounded-lg bg-white/75 hover:bg-white border border-current/15 flex items-center justify-center opacity-80 hover:opacity-100 transition-opacity cursor-pointer"
          >
            <X size={14} />
          </button>
        )}
      </div>
    </div>
  );
}
