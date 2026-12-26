import {
  Files,
  Folder,
  HardDrive,
  Copy,
  FolderMinus,
  Clock,
  ArrowRight,
  History,
  Sparkles,
} from 'lucide-react';
import AnimatedNumber from '../motion/AnimatedNumber';
import {
  DEMO_FOLDERS,
  formatShortDate,
  getCategoryStyle,
} from '../../utils/workspaceHelpers';

/**
 * Stage 5 Workspace Overview populated from actual TaskPilot backend data
 * (or clearly labeled demonstration statistics before a folder scan runs).
 */
export default function WorkspaceSummary({
  scanResult = null,
  lastScanAt = null,
  sessionsList = [],
  onOpenOrganizer,
  onOpenDuplicates,
  onOpenEmptyFiles,
  onOpenHistory,
  onScanNow,
}) {
  const isDemo = !scanResult;
  const totalFiles = scanResult?.summary?.total_files ?? 355;
  const totalFolders = scanResult?.summary?.total_folders ?? 24;
  const totalStorage = scanResult?.summary?.total_size_formatted ?? '2.16 GB';
  const dupGroups = scanResult?.duplicates?.total_duplicate_groups ?? 0;
  const emptyCount =
    (scanResult?.empty_items?.total_empty_files || 0) +
    (scanResult?.empty_items?.total_empty_folders || 0);

  const categories = (scanResult?.summary?.categories || DEMO_FOLDERS)
    .filter((c) => c.count > 0)
    .sort((a, b) => b.count - a.count)
    .slice(0, 7);

  const maxCatCount = categories[0]?.count || 1;
  const latestSession = sessionsList[0] || null;

  return (
    <div className="w-full max-w-4xl mx-auto rounded-3xl bg-white/95 backdrop-blur-xl border border-[#191A1D]/[0.09] shadow-[0_28px_70px_-20px_rgba(20,20,25,0.18)] p-6 sm:p-7 space-y-6 animate-fade-in">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-[#191A1D]/[0.07]">
        <div>
          <div className="flex items-center gap-2">
            <h3 className="text-xl font-bold text-[#191A1D] font-display tracking-tight">
              Workspace Summary
            </h3>
            {isDemo && (
              <span className="px-2 py-0.5 rounded-full bg-[#7770E8]/10 text-[#5E56D6] text-[10px] font-semibold">
                Sample Metrics
              </span>
            )}
          </div>
          <p className="text-xs text-[#85858D] mt-0.5 flex items-center gap-1.5">
            <Clock size={12} />
            {lastScanAt
              ? `Last scanned ${formatShortDate(lastScanAt)} · ${scanResult.folder_path}`
              : 'Scan a real folder on your PC to populate live metrics'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isDemo && onScanNow && (
            <button
              type="button"
              onClick={onScanNow}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.09] text-xs font-semibold text-[#191A1D] transition-colors cursor-pointer"
            >
              <Sparkles size={13} className="text-[#7770E8]" />
              Scan Folder
            </button>
          )}
          <button
            type="button"
            onClick={onOpenOrganizer}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.55)] transition-all cursor-pointer"
          >
            <span>Open File Organizer</span>
            <ArrowRight size={13} />
          </button>
        </div>
      </div>

      {/* Stat Cards */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
        <div className="p-3.5 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06]">
          <div className="flex items-center justify-between text-[#85858D] text-[11px] mb-1">
            <span>Files Scanned</span>
            <Files size={13} className="text-[#7770E8]" />
          </div>
          <div className="text-lg font-bold font-display text-[#191A1D]">
            <AnimatedNumber value={totalFiles} />
          </div>
        </div>

        <div className="p-3.5 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06]">
          <div className="flex items-center justify-between text-[#85858D] text-[11px] mb-1">
            <span>Folders</span>
            <Folder size={13} className="text-[#6488B4]" />
          </div>
          <div className="text-lg font-bold font-display text-[#191A1D]">
            <AnimatedNumber value={totalFolders} />
          </div>
        </div>

        <div className="p-3.5 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06]">
          <div className="flex items-center justify-between text-[#85858D] text-[11px] mb-1">
            <span>Storage Used</span>
            <HardDrive size={13} className="text-[#5E9E82]" />
          </div>
          <div className="text-lg font-bold font-mono text-[#191A1D] truncate">
            {totalStorage}
          </div>
        </div>

        <div className="p-3.5 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06]">
          <div className="flex items-center justify-between text-[#85858D] text-[11px] mb-1">
            <span>Duplicate Groups</span>
            <Copy size={13} className="text-[#C28258]" />
          </div>
          <div className="text-lg font-bold font-display text-[#191A1D]">
            <AnimatedNumber value={dupGroups} />
          </div>
        </div>

        <div className="p-3.5 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06] col-span-2 sm:col-span-1">
          <div className="flex items-center justify-between text-[#85858D] text-[11px] mb-1">
            <span>Empty Items</span>
            <FolderMinus size={13} className="text-[#4C9187]" />
          </div>
          <div className="text-lg font-bold font-display text-[#191A1D]">
            <AnimatedNumber value={emptyCount} />
          </div>
        </div>
      </div>

      {/* Category Distribution Visualization + Recent Activity */}
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
        <div className="lg:col-span-3 p-4 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06] space-y-3">
          <div className="flex items-center justify-between">
            <h4 className="text-xs font-bold uppercase tracking-wider text-[#191A1D]">
              Files by Category
            </h4>
            <span className="text-[11px] text-[#85858D]">Top {categories.length} categories</span>
          </div>
          <div className="space-y-2">
            {categories.map((cat) => {
              const st = getCategoryStyle(cat.category);
              const pct = Math.max(4, Math.round((cat.count / maxCatCount) * 100));
              return (
                <div key={cat.category} className="space-y-1">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-medium text-[#191A1D]">{st.shortLabel}</span>
                    <span className="font-mono text-[#85858D]">
                      {cat.count.toLocaleString()} · {cat.total_size_formatted}
                    </span>
                  </div>
                  <div className="w-full h-1.5 rounded-full bg-white overflow-hidden border border-[#191A1D]/[0.05]">
                    <div
                      style={{ width: `${pct}%`, backgroundColor: st.folderColor }}
                      className="h-full rounded-full transition-all duration-300"
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        <div className="lg:col-span-2 p-4 rounded-2xl bg-[#F5F5F2] border border-[#191A1D]/[0.06] flex flex-col justify-between space-y-3">
          <div>
            <h4 className="text-xs font-bold uppercase tracking-wider text-[#191A1D] mb-2">
              Recent Activity
            </h4>
            {latestSession ? (
              <div className="p-3 rounded-xl bg-white border border-[#191A1D]/[0.07] space-y-1 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] font-semibold text-[#7770E8] truncate">
                    {latestSession.session_id}
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-[#F5F5F2] text-[10px] font-semibold text-[#191A1D]">
                    {latestSession.status}
                  </span>
                </div>
                <p className="text-[11px] text-[#85858D] truncate">{latestSession.root_path}</p>
                <p className="text-[11px] font-mono text-[#191A1D]">
                  {latestSession.completed_count.toLocaleString()} completed ·{' '}
                  {latestSession.rolled_back_count.toLocaleString()} restored
                </p>
              </div>
            ) : (
              <div className="p-4 rounded-xl bg-white border border-[#191A1D]/[0.07] text-xs text-[#85858D]">
                No completed organization sessions recorded yet.
              </div>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <button
              type="button"
              onClick={onOpenDuplicates}
              className="w-full px-3 py-2 rounded-xl bg-white hover:bg-[#EAEAE4]/60 border border-[#191A1D]/[0.08] text-xs font-semibold text-[#191A1D] text-left flex items-center justify-between transition-colors cursor-pointer"
            >
              <span>Review Duplicates</span>
              <Copy size={13} className="text-[#C28258]" />
            </button>
            <button
              type="button"
              onClick={onOpenEmptyFiles}
              className="w-full px-3 py-2 rounded-xl bg-white hover:bg-[#EAEAE4]/60 border border-[#191A1D]/[0.08] text-xs font-semibold text-[#191A1D] text-left flex items-center justify-between transition-colors cursor-pointer"
            >
              <span>Review Empty Files</span>
              <FolderMinus size={13} className="text-[#4C9187]" />
            </button>
            <button
              type="button"
              onClick={onOpenHistory}
              className="w-full px-3 py-2 rounded-xl bg-white hover:bg-[#EAEAE4]/60 border border-[#191A1D]/[0.08] text-xs font-semibold text-[#191A1D] text-left flex items-center justify-between transition-colors cursor-pointer"
            >
              <span>View Scan History</span>
              <History size={13} className="text-[#7770E8]" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
