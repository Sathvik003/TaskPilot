import { useCallback, useEffect, useState } from 'react';
import { History, RefreshCw, Trash2 } from 'lucide-react';
import { cloudApi, formatBytes } from '../../services/cloudApi';
import { DownloadLink, ErrorBanner } from './cloudShared';
import { SkeletonSwap } from '../motion/Presence';

const KIND_LABEL = { organizer: 'Organizer', converter: 'Converter' };

/**
 * Cloud-mode history: the signed-in user's own processing jobs (the server lists only
 * those). Cloud jobs never move files in place, so there is nothing to roll back; outputs
 * stay downloadable until the job expires.
 */
export default function CloudJobsView({ mode = 'history' }) {
  const [jobs, setJobs] = useState(null);
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setJobs(await cloudApi.listJobs());
    } catch (err) {
      setError(err.message);
      setJobs([]);
    }
  }, []);

  useEffect(() => {
    let active = true;
    cloudApi
      .listJobs()
      .then((rows) => active && setJobs(rows))
      .catch((err) => {
        if (!active) return;
        setError(err.message);
        setJobs([]);
      });
    return () => {
      active = false;
    };
  }, []);

  const remove = async (jobId) => {
    setBusyId(jobId);
    try {
      await cloudApi.deleteJob(jobId);
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="max-w-5xl mx-auto px-6 py-8 space-y-5 animate-fade-in">
      <div className="flex items-center gap-2.5">
        <div className="w-9 h-9 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
          <History size={18} />
        </div>
        <div className="flex-1">
          <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">
            {mode === 'recovery' ? 'Recovery' : 'Processing History'}
          </h2>
          <p className="text-sm text-[#85858D]">
            {mode === 'recovery'
              ? 'In the web app your original files are never moved, so there is nothing to restore. Your recent results are below.'
              : 'Your recent cloud jobs. Uploaded files and results are deleted automatically when a job expires.'}
          </p>
        </div>
        <button
          type="button"
          onClick={load}
          className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.12] text-xs font-semibold text-[#191A1D] cursor-pointer"
        >
          <RefreshCw size={13} /> Refresh
        </button>
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {/* Placeholder rows hold the space until the list arrives, then fade into it (interaction 16). */}
      <SkeletonSwap loading={jobs === null && !error} rows={3} rowHeight={88} label="Loading cloud jobs...">
      {jobs?.length === 0 && !error && <p className="text-xs text-[#85858D]">No cloud jobs yet.</p>}

      <div className="space-y-3">
        {(jobs || []).map((job) => (
          <div key={job.job_id} className="desk-card rounded-2xl p-4 space-y-3" data-testid="cloud-job-row">
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <span className="px-2 py-1 rounded-lg bg-[#7770E8]/10 text-[#7770E8] font-semibold">{KIND_LABEL[job.kind] || job.kind}</span>
              <span className="font-semibold text-[#191A1D]">{job.status}</span>
              <span className="text-[#85858D]">
                {job.file_count} file{job.file_count === 1 ? '' : 's'} · {formatBytes(job.total_bytes)} ·{' '}
                {new Date(job.created_at).toLocaleString()}
              </span>
              <span className="flex-1 text-[#85858D] truncate">{job.phase_label}</span>
              {job.files_available && (
                <button
                  type="button"
                  disabled={busyId === job.job_id}
                  onClick={() => remove(job.job_id)}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white hover:bg-red-50 border border-[#191A1D]/[0.12] font-semibold text-red-700 cursor-pointer disabled:opacity-50"
                >
                  <Trash2 size={12} /> Delete files
                </button>
              )}
            </div>
            {job.files_available && job.outputs?.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {job.outputs.map((o) => (
                  <DownloadLink key={o.file_id} jobId={job.job_id} file={o} />
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
      </SkeletonSwap>
    </div>
  );
}
