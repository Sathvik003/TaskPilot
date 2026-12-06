import { useState, useEffect, useMemo } from 'react';
import {
  History,
  RotateCcw,
  RefreshCw,
  AlertTriangle,
  ShieldAlert,
  Play,
  FolderOpen,
  Search,
  ShieldCheck,
  BellOff,
  X,
} from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import { getVisibleRollbackNotifications } from '../../utils/rollbackNotificationUtils';
import {
  RollbackNotificationCard,
  RollbackResultBanner,
} from './RollbackNotificationCard';

export default function HistoryAndRecoveryView({ mode = 'history' }) {
  const {
    sessionsList,
    executionJobsList,
    loadingHistory,
    historyError,
    refreshHistory,
    activeExecJob,
    rollingBackId,
    rollbackResult,
    dismissedRollbackIds,
    dismissRollbackNotification,
    restoreAllDismissedRollbackNotifications,
    resumingJobId,
    handleRollback,
    handleResumeJob,
    recoveryPreview,
    loadingRecovery,
    handleLoadQuarantineRecoveryPreview,
  } = useWorkspace();

  const [sessionIdInput, setSessionIdInput] = useState('');

  const { rollbackJobNotifications, visibleRollbackResult } = useMemo(
    () =>
      mode === 'history'
        ? getVisibleRollbackNotifications({
            activeExecJob,
            executionJobsList,
            rollbackResult,
            dismissedRollbackIds,
          })
        : { rollbackJobNotifications: [], visibleRollbackResult: null },
    [mode, activeExecJob, executionJobsList, rollbackResult, dismissedRollbackIds],
  );

  useEffect(() => {
    refreshHistory();
  }, [refreshHistory]);

  const trimmedSessionId = sessionIdInput.trim();

  if (mode === 'recovery') {
    return (
      <div className="max-w-5xl mx-auto px-6 py-8 space-y-6 animate-fade-in">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2.5">
              <div className="w-9 h-9 rounded-xl bg-amber-500/12 border border-amber-500/25 flex items-center justify-center text-amber-600">
                <ShieldAlert size={18} />
              </div>
              <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">
                Quarantine & Recovery Inspection
              </h2>
            </div>
            <p className="text-sm text-[#85858D] mt-1">
              Read-only SHA-256 verification and retained-copy analysis for sessions containing legacy{' '}
              <code className="font-mono text-[#191A1D]">.TaskPilot_Quarantine</code> entries.
            </p>
          </div>
          <button
            type="button"
            onClick={refreshHistory}
            disabled={loadingHistory}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] hover:bg-[#EAEAE4]/60 cursor-pointer self-start"
          >
            <RefreshCw size={13} className={loadingHistory ? 'animate-spin' : ''} />
            Refresh Sessions
          </button>
        </div>

        {/* Session selector + Read-Only Preview trigger */}
        <div className="desk-card rounded-2xl p-5 space-y-4">
          <div className="flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1">
              <input
                type="text"
                value={sessionIdInput}
                onChange={(e) => setSessionIdInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape' && sessionIdInput) {
                    e.preventDefault();
                    e.stopPropagation();
                    setSessionIdInput('');
                  }
                }}
                placeholder="Enter session ID (e.g., session-20261202-232338-a76ab9)..."
                aria-label="Session ID search"
                className="w-full h-10 pl-3.5 pr-9 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-xs font-mono text-[#191A1D] outline-none focus:bg-white focus:border-[#7770E8]"
              />
              {sessionIdInput.length > 0 && (
                <button
                  type="button"
                  onClick={() => setSessionIdInput('')}
                  aria-label="Clear session search"
                  title="Clear search"
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 w-5 h-5 rounded-md bg-[#EAEAE4] hover:bg-[#DFDFD8] flex items-center justify-center text-[#5A5B63] hover:text-[#191A1D] transition-colors cursor-pointer"
                >
                  <X size={12} />
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={() => handleLoadQuarantineRecoveryPreview(trimmedSessionId)}
              disabled={loadingRecovery || !trimmedSessionId}
              className="inline-flex items-center justify-center gap-2 px-5 h-10 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] disabled:opacity-45 text-white text-xs font-semibold transition-colors cursor-pointer disabled:cursor-not-allowed"
            >
              {loadingRecovery ? (
                <RefreshCw size={14} className="animate-spin" />
              ) : (
                <Search size={14} />
              )}
              {loadingRecovery ? 'Analyzing...' : 'Inspect Quarantine (Read-Only)'}
            </button>
          </div>

          {sessionsList.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="text-[#85858D] mr-1">Recent sessions:</span>
              {sessionsList.slice(0, 6).map((s) => (
                <button
                  key={s.session_id}
                  type="button"
                  onClick={() => setSessionIdInput(s.session_id)}
                  className={`px-2.5 py-1 rounded-lg font-mono border cursor-pointer transition-colors ${
                    trimmedSessionId === s.session_id
                      ? 'bg-[#7770E8]/12 border-[#7770E8]/35 text-[#5E56D6]'
                      : 'bg-[#F5F5F2] border-[#191A1D]/[0.08] text-[#5A5B63] hover:text-[#191A1D]'
                  }`}
                >
                  {s.session_id}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Recovery Preview Result */}
        {recoveryPreview && (
          <div className="desk-card rounded-2xl p-6 space-y-5 animate-slide-up">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-[#191A1D]/[0.08]">
              <div>
                <h3 className="text-sm font-bold text-[#191A1D] font-display">
                  {recoveryPreview.session_id}
                </h3>
                <p className="text-xs text-[#85858D] mt-0.5">{recoveryPreview.message}</p>
              </div>
              <span className="px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-700 text-[11px] font-semibold inline-flex items-center gap-1">
                <ShieldCheck size={12} />
                Read-Only Analysis
              </span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
              <div className="p-3 rounded-xl bg-[#F5F5F2]">
                <div className="text-[11px] text-[#85858D]">Total Quarantined</div>
                <div className="text-lg font-bold font-display text-[#191A1D]">
                  {recoveryPreview.total_quarantined_records.toLocaleString()}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200/70">
                <div className="text-[11px] text-emerald-700">Verified Eligible</div>
                <div className="text-lg font-bold font-display text-emerald-800">
                  {recoveryPreview.eligible_count.toLocaleString()}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-amber-50 border border-amber-200/70">
                <div className="text-[11px] text-amber-700">Changed on Disk</div>
                <div className="text-lg font-bold font-display text-amber-800">
                  {recoveryPreview.changed_count.toLocaleString()}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-[#F5F5F2]">
                <div className="text-[11px] text-[#85858D]">Missing</div>
                <div className="text-lg font-bold font-display text-[#191A1D]">
                  {recoveryPreview.missing_count.toLocaleString()}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-rose-50 border border-rose-200/70">
                <div className="text-[11px] text-rose-700">No Retained Copy</div>
                <div className="text-lg font-bold font-display text-rose-800">
                  {recoveryPreview.unretained_count.toLocaleString()}
                </div>
              </div>
            </div>

            <div className="p-3 rounded-xl bg-[#F5F5F2] text-xs space-y-1 font-mono text-[#5A5B63]">
              <div className="flex items-center gap-2">
                <FolderOpen size={13} className="text-[#7770E8]" />
                <span>Quarantine: {recoveryPreview.quarantine_dir}</span>
              </div>
              <div className="flex items-center gap-2">
                <FolderOpen size={13} className="text-emerald-600" />
                <span>Desktop Duplicates: {recoveryPreview.target_desktop_duplicates_dir}</span>
              </div>
            </div>

            {recoveryPreview.sample_eligible?.length > 0 && (
              <div className="space-y-2">
                <h4 className="text-xs font-bold uppercase tracking-wider text-[#85858D]">
                  Sample Eligible Entries ({recoveryPreview.sample_eligible.length})
                </h4>
                <div className="rounded-xl border border-[#191A1D]/[0.08] divide-y divide-[#191A1D]/[0.06] max-h-56 overflow-y-auto">
                  {recoveryPreview.sample_eligible.map((entry, idx) => (
                    <div key={idx} className="p-2.5 text-xs space-y-0.5">
                      <div className="font-semibold text-[#191A1D]">{entry.filename}</div>
                      <div className="text-[10px] font-mono text-[#85858D] truncate">
                        Quarantined: {entry.quarantined_path}
                      </div>
                      <div className="text-[10px] font-mono text-emerald-700 truncate">
                        Retained copy: {entry.verified_retained_path}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="max-w-5xl mx-auto px-6 py-8 space-y-6 animate-fade-in">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
              <History size={18} />
            </div>
            <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">
              Scan History & Rollback
            </h2>
          </div>
          <p className="text-sm text-[#85858D] mt-1">
            Audit transaction history, monitor persistent background jobs, and safely roll back sessions without overwriting files.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 self-start">
          {dismissedRollbackIds.length > 0 && (
            <button
              type="button"
              onClick={restoreAllDismissedRollbackNotifications}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-amber-50 border border-amber-200 text-xs font-semibold text-amber-800 hover:bg-amber-100/70 transition-colors cursor-pointer"
              title="Restore dismissed rollback notification cards"
            >
              <BellOff size={13} />
              <span>
                {dismissedRollbackIds.length} dismissed · Show all
              </span>
            </button>
          )}
          <button
            type="button"
            onClick={refreshHistory}
            disabled={loadingHistory}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] hover:bg-[#EAEAE4]/60 cursor-pointer"
          >
            <RefreshCw size={13} className={loadingHistory ? 'animate-spin' : ''} />
            Refresh
          </button>
        </div>
      </div>

      {/* Dismissible Rollback Job Notifications + Partially Rolled-Back Alerts */}
      {(rollbackJobNotifications.length > 0 || visibleRollbackResult) && (
        <div className="space-y-3">
          {rollbackJobNotifications.map((job) => (
            <RollbackNotificationCard
              key={job.job_id}
              job={job}
              onResumeJob={handleResumeJob}
              onDismiss={dismissRollbackNotification}
              resumingJobId={resumingJobId}
              disableResume={Boolean(rollingBackId)}
            />
          ))}
          {visibleRollbackResult && (
            <RollbackResultBanner
              rollbackResult={visibleRollbackResult}
              onResumeJob={handleResumeJob}
              onDismiss={dismissRollbackNotification}
              resumingJobId={resumingJobId}
              disableResume={Boolean(rollingBackId)}
            />
          )}
        </div>
      )}

      {/* Active or Resumable Non-Rollback Background Job Banner */}
      {activeExecJob &&
        activeExecJob.job_type !== 'ROLLBACK' &&
        (activeExecJob.status === 'RUNNING' ||
          (activeExecJob.can_resume &&
            ['INTERRUPTED', 'PARTIALLY_COMPLETED', 'PARTIALLY_ROLLED_BACK', 'FAILED'].includes(
              activeExecJob.status
            ))) && (
          <div className="desk-card rounded-2xl p-5 border-[#7770E8]/30 space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                {activeExecJob.status === 'RUNNING' ? (
                  <RefreshCw size={18} className="animate-spin text-[#7770E8]" />
                ) : (
                  <AlertTriangle size={18} className="text-amber-600" />
                )}
                <div>
                  <h4 className="text-sm font-bold text-[#191A1D] font-display">
                    {activeExecJob.job_type} — {activeExecJob.session_id}
                  </h4>
                  <p className="text-xs text-[#85858D]">{activeExecJob.phase_label}</p>
                </div>
              </div>

              {activeExecJob.status !== 'RUNNING' && activeExecJob.can_resume && (
                <button
                  type="button"
                  onClick={() => handleResumeJob(activeExecJob.job_id)}
                  disabled={resumingJobId === activeExecJob.job_id || Boolean(rollingBackId)}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-semibold cursor-pointer"
                >
                  <Play size={13} />
                  Resume Remaining ({activeExecJob.remaining_count.toLocaleString()})
                </button>
              )}
            </div>

            <div className="w-full h-2 rounded-full bg-[#F5F5F2] overflow-hidden">
              <div
                className="h-full bg-[#7770E8] transition-all duration-300"
                style={{
                  width: `${
                    activeExecJob.total_requested > 0
                      ? Math.min(
                          100,
                          Math.round(
                            (activeExecJob.processed_count / activeExecJob.total_requested) * 100
                          )
                        )
                      : 0
                  }%`,
                }}
              />
            </div>

            <div className="flex flex-wrap gap-3 text-xs font-mono text-[#5A5B63]">
              <span>
                Completed:{' '}
                <strong className="text-emerald-700">
                  {activeExecJob.completed_count.toLocaleString()}
                </strong>
              </span>
              <span>
                Remaining:{' '}
                <strong className="text-[#191A1D]">
                  {activeExecJob.remaining_count.toLocaleString()}
                </strong>
              </span>
              <span>Skipped: {activeExecJob.skipped_count.toLocaleString()}</span>
              <span>Failed: {activeExecJob.failed_count.toLocaleString()}</span>
              {activeExecJob.items_per_second > 0 && (
                <span>{activeExecJob.items_per_second.toFixed(1)} items/sec</span>
              )}
            </div>
          </div>
        )}

      {historyError && (
        <div className="p-4 rounded-2xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
          {historyError}
        </div>
      )}

      {/* Sessions List */}
      <div className="space-y-3">
        {sessionsList.length === 0 && !loadingHistory ? (
          <div className="desk-card rounded-2xl p-10 text-center text-xs text-[#85858D]">
            No organization or rollback sessions recorded yet.
          </div>
        ) : (
          sessionsList.map((s) => (
            <div key={s.session_id} className="desk-card rounded-2xl p-5 space-y-3">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs font-bold text-[#191A1D]">
                    {s.session_id}
                  </span>
                  <span
                    className={`px-2.5 py-0.5 rounded-full text-[10px] font-bold ${
                      s.status === 'COMPLETED'
                        ? 'bg-emerald-500/12 text-emerald-700'
                        : s.status === 'ROLLED_BACK'
                        ? 'bg-[#7770E8]/12 text-[#5E56D6]'
                        : s.status === 'FAILED'
                        ? 'bg-rose-500/12 text-rose-700'
                        : 'bg-amber-500/15 text-amber-800'
                    }`}
                  >
                    {s.status}
                  </span>
                </div>
                <span className="text-[11px] font-mono text-[#85858D]">
                  {new Date(s.created_at).toLocaleString()}
                </span>
              </div>

              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-[#5A5B63]">
                <span className="font-mono truncate">{s.root_path}</span>
                <span className="font-mono flex-shrink-0">
                  <strong className="text-[#191A1D]">{s.completed_count.toLocaleString()}</strong>{' '}
                  completed / {s.total_requested.toLocaleString()} requested ·{' '}
                  <strong className="text-[#7770E8]">
                    {s.rolled_back_count.toLocaleString()}
                  </strong>{' '}
                  restored
                </span>
              </div>

              <div className="pt-2.5 border-t border-[#191A1D]/[0.07] flex items-center justify-between">
                <span className="text-[11px] text-[#85858D]">
                  {s.skipped_count > 0 ? `${s.skipped_count.toLocaleString()} skipped · ` : ''}
                  {s.failed_count > 0 ? `${s.failed_count.toLocaleString()} failed · ` : ''}
                  {s.can_rollback ? 'Eligible for background rollback' : 'No pending operations to revert'}
                </span>

                {s.can_rollback && (
                  <button
                    type="button"
                    onClick={() => handleRollback(s.session_id)}
                    disabled={rollingBackId === s.session_id}
                    className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-800 text-xs font-semibold transition-colors cursor-pointer"
                  >
                    <RotateCcw
                      size={12}
                      className={rollingBackId === s.session_id ? 'animate-spin' : ''}
                    />
                    {rollingBackId === s.session_id ? 'Restoring...' : 'Rollback Session'}
                  </button>
                )}
              </div>
            </div>
          ))
        )}
      </div>

      {/* Recent Background Jobs Log */}
      {executionJobsList.length > 0 && (
        <div className="desk-card rounded-2xl p-5 space-y-3">
          <h3 className="text-xs font-bold uppercase tracking-wider text-[#85858D]">
            Recent Background Execution & Rollback Jobs
          </h3>
          <div className="divide-y divide-[#191A1D]/[0.07]">
            {executionJobsList.slice(0, 8).map((job) => (
              <div
                key={job.job_id}
                className="py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-semibold text-[#191A1D]">{job.job_id}</span>
                    <span className="px-2 py-0.5 rounded bg-[#F5F5F2] text-[10px] font-semibold text-[#5A5B63]">
                      {job.job_type}
                    </span>
                    <span className="text-[10px] font-mono text-[#7770E8]">{job.status}</span>
                  </div>
                  <p className="text-[11px] text-[#85858D] truncate mt-0.5">{job.phase_label}</p>
                </div>

                {job.can_resume && (
                  <button
                    type="button"
                    onClick={() => handleResumeJob(job.job_id)}
                    className="px-3 py-1.5 rounded-xl bg-[#7770E8] text-white text-[11px] font-semibold cursor-pointer self-start"
                  >
                    Resume ({job.remaining_count.toLocaleString()})
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
