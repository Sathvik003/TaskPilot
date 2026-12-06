import { CheckCircle2, AlertTriangle, RefreshCw, ArrowRight, FolderOpen, ShieldCheck } from 'lucide-react';
import { getCategoryStyle } from '../../utils/workspaceHelpers';

const DEMO_SLOTS = [
  { category: 'PDFs', file: 'Report.pdf' },
  { category: 'Images', file: 'Preview.png' },
  { category: 'Code', file: 'router.py' },
  { category: 'Archives', file: 'Bundle.zip' },
];

/**
 * Stage 4 Organization Sequence:
 * - During scroll preview: illustrates documents sliding into their category folders with open/close motion.
 * - During active/finished real backend execution (`activeExecJob`): reflects true live backend
 *   progress & never displays success before backend confirms completion.
 */
export default function OrganizationAnimation({
  stageProgress = 0.5,
  scanResult = null,
  activeExecJob = null,
  onOpenOrganizer,
}) {
  const realSlots = scanResult?.organization_plan?.entries
    ?.filter((e) => e.proposed_action === 'MOVE')
    .slice(0, 4)
    .map((e) => ({ category: e.category, file: e.filename }));

  const slots = realSlots && realSlots.length > 0 ? realSlots : DEMO_SLOTS;
  const moveCount = scanResult?.organization_plan?.move_count || 0;

  const isRealJob =
    activeExecJob &&
    (activeExecJob.job_type === 'NORMAL_ORGANIZATION' ||
      activeExecJob.job_type === 'DUPLICATE_REVIEW');
  const jobRunning = isRealJob && activeExecJob.status === 'RUNNING';
  const jobCompleted = isRealJob && activeExecJob.status === 'COMPLETED';
  const jobErrored =
    isRealJob &&
    (activeExecJob.status === 'FAILED' ||
      activeExecJob.status === 'PARTIALLY_COMPLETED' ||
      activeExecJob.status === 'INTERRUPTED' ||
      activeExecJob.failed_count > 0);

  // Determine how far documents have slid into folders [0..1]
  const visualCycle = jobRunning
    ? activeExecJob.total_requested > 0
      ? activeExecJob.processed_count / activeExecJob.total_requested
      : 0.5
    : jobCompleted
    ? 1
    : Math.max(0, Math.min(1, stageProgress));

  return (
    <div className="w-full max-w-2xl mx-auto rounded-3xl bg-white/90 backdrop-blur-xl border border-[#191A1D]/[0.09] shadow-[0_24px_60px_-18px_rgba(20,20,25,0.16)] p-6 space-y-5 animate-fade-in">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
        <div>
          <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[#7770E8]/10 text-[#5E56D6] text-[10px] font-semibold uppercase tracking-wider">
            <ShieldCheck size={12} />
            {isRealJob ? 'Live Organization Execution' : 'Organization Routing Preview'}
          </span>
          <h3 className="text-base font-bold text-[#191A1D] font-display mt-1">
            {jobRunning
              ? activeExecJob.phase_label
              : jobCompleted
              ? `Confirmed: ${activeExecJob.completed_count.toLocaleString()} files organized`
              : jobErrored
              ? `Attention: ${activeExecJob.completed_count.toLocaleString()} moved, ${activeExecJob.failed_count.toLocaleString()} failed`
              : scanResult
              ? `${moveCount.toLocaleString()} files mapped cleanly into category folders`
              : 'Preview: documents route into matching category folders'}
          </h3>
        </div>

        {onOpenOrganizer && (
          <button
            type="button"
            onClick={onOpenOrganizer}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] text-white text-xs font-semibold transition-colors cursor-pointer self-start sm:self-auto"
          >
            <span>Open Organizer</span>
            <ArrowRight size={13} />
          </button>
        )}
      </div>

      {/* Physical Slide-into-Folder Lane Visualization */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {slots.map((slot, idx) => {
          const catStyle = getCategoryStyle(slot.category);
          // Stagger each slot slightly across visualCycle [0..1]
          const localP = Math.max(0, Math.min(1, (visualCycle - idx * 0.14) / 0.58));
          const isSliding = localP > 0.08 && localP < 0.88;
          const isSeated = localP >= 0.88;

          return (
            <div
              key={`${slot.category}-${idx}`}
              className="relative rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.07] p-3 pt-4 flex flex-col items-center overflow-hidden"
            >
              {/* Moving mini document sheet */}
              <div
                style={{
                  transform: `translate3d(0, ${isSeated ? 26 : (1 - localP) * -14 + localP * 22}px, 0) scale(${
                    isSeated ? 0.84 : 1
                  })`,
                  opacity: isSeated ? 0 : 1,
                  transition: 'transform 0.35s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.25s ease',
                }}
                className="w-20 h-11 rounded-lg bg-white border border-[#191A1D]/10 shadow-sm px-2 py-1.5 mb-2 z-10"
              >
                <div className="w-6 h-1 rounded-full mb-1" style={{ backgroundColor: catStyle.dotColor }} />
                <p className="text-[9.5px] font-medium text-[#191A1D] truncate">{slot.file}</p>
              </div>

              {/* Target Category Folder */}
              <div
                style={{
                  background: `linear-gradient(180deg, ${catStyle.folderColor} 0%, ${catStyle.folderShade} 100%)`,
                  transform: isSliding ? 'perspective(400px) rotateX(-16deg)' : 'perspective(400px) rotateX(0deg)',
                  transition: 'transform 0.35s cubic-bezier(0.22, 1, 0.36, 1)',
                }}
                className="w-full h-14 rounded-xl text-white flex flex-col items-center justify-center shadow-md relative"
              >
                <FolderOpen size={15} className="mb-0.5 opacity-90" />
                <span className="text-[10px] font-semibold tracking-tight truncate max-w-[90%]">
                  {catStyle.shortLabel}
                </span>
              </div>

              {/* Confirmation check ONLY when real backend job succeeded or purely preview step */}
              {jobCompleted && (
                <span className="mt-2 inline-flex items-center gap-1 text-[10px] font-semibold text-emerald-700">
                  <CheckCircle2 size={11} />
                  Verified
                </span>
              )}
              {!isRealJob && isSeated && (
                <span className="mt-2 text-[10px] font-medium text-[#85858D]">
                  Ready (Approval Required)
                </span>
              )}
            </div>
          );
        })}
      </div>

      {/* Real Backend Execution Status Footer */}
      {isRealJob ? (
        <div
          className={`p-3 rounded-2xl border text-xs flex items-center justify-between gap-3 ${
            jobErrored
              ? 'bg-amber-50 border-amber-200 text-amber-800'
              : jobCompleted
              ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
              : 'bg-[#F5F5F2] border-[#191A1D]/[0.08] text-[#191A1D]'
          }`}
        >
          <div className="flex items-center gap-2 min-w-0">
            {jobRunning ? (
              <RefreshCw size={14} className="animate-spin text-[#7770E8] flex-shrink-0" />
            ) : jobCompleted ? (
              <CheckCircle2 size={14} className="text-emerald-600 flex-shrink-0" />
            ) : (
              <AlertTriangle size={14} className="text-amber-600 flex-shrink-0" />
            )}
            <span className="truncate font-medium">
              {activeExecJob.completed_count.toLocaleString()} moved ·{' '}
              {activeExecJob.skipped_count.toLocaleString()} skipped ·{' '}
              {activeExecJob.failed_count.toLocaleString()} failed
            </span>
          </div>
          <span className="font-mono text-[11px] flex-shrink-0">
            {activeExecJob.elapsed_seconds.toFixed(1)}s
          </span>
        </div>
      ) : (
        <p className="text-[11px] text-[#85858D] text-center">
          No files are moved while scrolling. File changes require explicit approval inside File Organizer.
        </p>
      )}
    </div>
  );
}
