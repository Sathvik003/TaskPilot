import { useState } from 'react';
import { AlertTriangle, Clock, Download, RefreshCw, Trash2 } from 'lucide-react';
import { cloudApi, formatBytes } from '../../services/cloudApi';
import HoldToConfirmButton from '../motion/HoldToConfirmButton';

export function ErrorBanner({ message, onDismiss }) {
  if (!message) return null;
  return (
    <div role="alert" className="flex items-start gap-2.5 px-4 py-3 rounded-xl bg-red-50 border border-red-200 text-xs text-red-800">
      <AlertTriangle size={15} className="flex-shrink-0 mt-0.5" />
      <span className="flex-1">{message}</span>
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="font-semibold underline cursor-pointer">
          Dismiss
        </button>
      )}
    </div>
  );
}

export function ProgressCard({ label, pct = null, detail = null }) {
  const clamped = pct === null ? null : Math.max(0, Math.min(100, Math.round(pct)));
  return (
    <div className="desk-card rounded-2xl p-5 space-y-3" aria-live="polite">
      <div className="flex items-center gap-2.5 text-sm font-semibold text-[#191A1D]">
        <RefreshCw size={16} className="animate-spin text-[#7770E8]" />
        <span>{label}</span>
        {clamped !== null && <span className="ml-auto text-xs text-[#85858D]">{clamped}%</span>}
      </div>
      {clamped !== null && (
        <div className="h-2 rounded-full bg-[#F5F5F2] overflow-hidden">
          <div className="h-full bg-[#7770E8] transition-all" style={{ width: `${clamped}%` }} />
        </div>
      )}
      {detail && <p className="text-xs text-[#85858D]">{detail}</p>}
    </div>
  );
}

export function DownloadLink({ jobId, file, label }) {
  return (
    <a
      href={cloudApi.downloadUrl(jobId, file.file_id)}
      download={file.name}
      rel="noopener"
      className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] transition-all"
    >
      <Download size={14} />
      {label || file.name}
      <span className="opacity-75 font-normal">({formatBytes(file.size_bytes)})</span>
    </a>
  );
}

export function JobFooter({ job, onDeleted, onNew, newLabel = 'Start a new batch' }) {
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState(null);
  if (!job) return null;
  const expires = job.expires_at ? new Date(job.expires_at) : null;

  const remove = async () => {
    setDeleting(true);
    setError(null);
    try {
      await cloudApi.deleteJob(job.job_id);
      onDeleted?.();
    } catch (err) {
      setError(err.message);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-3 text-xs text-[#85858D]">
      {job.files_available && expires && (
        <span className="inline-flex items-center gap-1.5">
          <Clock size={13} />
          Files are deleted automatically at {expires.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.
        </span>
      )}
      <div className="ml-auto flex items-center gap-2">
        {job.files_available && (
          <HoldToConfirmButton
            onConfirm={remove}
            disabled={deleting}
            aria-label="Delete files now (press and hold)"
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-white hover:bg-red-50 border border-[#191A1D]/[0.12] text-xs font-semibold text-red-700 cursor-pointer disabled:opacity-50"
          >
            <Trash2 size={13} />
            {deleting ? 'Deleting...' : 'Delete files now'}
          </HoldToConfirmButton>
        )}
        {onNew && (
          <button
            type="button"
            onClick={onNew}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] cursor-pointer"
          >
            {newLabel}
          </button>
        )}
      </div>
      {error && <span className="w-full text-red-700">{error}</span>}
    </div>
  );
}
