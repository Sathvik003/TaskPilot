import { useEffect, useState, useMemo } from 'react';
import {
  FolderTree,
  FolderOpen,
  Folder,
  ShieldCheck,
  AlertCircle,
  AlertTriangle,
  X,
  Search,
  HardDrive,
  Files,
  Copy,
  ChevronDown,
  ChevronRight,
  ChevronLeft,
  ArrowRight,
  CheckCircle2,
  RefreshCw,
  Filter,
  Sparkles,
  Play,
  RotateCcw,
  Clock,
  History,
  Lock,
  FileText,
  FolderMinus,
} from 'lucide-react';
import { useWorkspace } from '../context/workspaceStore';
import { formatBytes, formatShortDate, getCategoryStyle } from '../utils/workspaceHelpers';
import { formatShortcutDisplay } from '../utils/conversionShortcuts';
import { getVisibleRollbackNotifications } from '../utils/rollbackNotificationUtils';
import OrganizationAnimation from './workspace/OrganizationAnimation';
import FileDetailsPanel from './workspace/FileDetailsPanel';
import {
  RollbackNotificationCard,
  RollbackResultBanner,
} from './workspace/RollbackNotificationCard';

const PAGE_SIZE_PLAN = 50;
const PAGE_SIZE_FILES = 50;
const PAGE_SIZE_DUP = 25;
const PAGE_SIZE_EMPTY = 40;

function PaginationControls({ currentPage, totalItems, pageSize, onPageChange }) {
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  if (totalItems <= pageSize) return null;

  const start = (currentPage - 1) * pageSize + 1;
  const end = Math.min(totalItems, currentPage * pageSize);

  return (
    <div className="px-4 py-3 border-t border-[#191A1D]/[0.08] bg-[#F5F5F2]/70 flex items-center justify-between text-xs text-[#5A5B63]">
      <span>
        Showing <strong className="text-[#191A1D]">{start.toLocaleString()}</strong>–
        <strong className="text-[#191A1D]">{end.toLocaleString()}</strong> of{' '}
        <strong className="text-[#191A1D]">{totalItems.toLocaleString()}</strong> items
      </span>
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => onPageChange(Math.max(1, currentPage - 1))}
          disabled={currentPage === 1}
          className="px-2.5 py-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 hover:bg-[#EAEAE4] text-[#191A1D] flex items-center gap-1 cursor-pointer disabled:cursor-not-allowed"
        >
          <ChevronLeft size={13} /> Prev
        </button>
        <span className="px-2 font-mono text-[11px] text-[#85858D]">
          Page {currentPage} / {totalPages}
        </span>
        <button
          type="button"
          onClick={() => onPageChange(Math.min(totalPages, currentPage + 1))}
          disabled={currentPage >= totalPages}
          className="px-2.5 py-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 hover:bg-[#EAEAE4] text-[#191A1D] flex items-center gap-1 cursor-pointer disabled:cursor-not-allowed"
        >
          Next <ChevronRight size={13} />
        </button>
      </div>
    </div>
  );
}

export default function FileOrganizer({ defaultTab = 'preview' }) {
  const {
    activeNav,
    navigateToSection,
    selectedFolder,
    setSelectedFolder,
    quickFolders,
    includeSubfolders,
    setIncludeSubfolders,
    openingPicker,
    scanning,
    scanSeconds,
    scanProgress,
    scanResult,
    lastScanAt,
    error,
    setError,
    selectedMoves,
    setSelectedMoves,
    selectedReviewDuplicates,
    setSelectedReviewDuplicates,
    selectedEmptyFiles,
    setSelectedEmptyFiles,
    selectedEmptyFolders,
    setSelectedEmptyFolders,
    executing,
    executingReview,
    executingEmptyReview,
    executionResult,
    setExecutionResult,
    activeExecJob,
    executionJobsList,
    resumingJobId,
    rollingBackId,
    rollbackResult,
    dismissedRollbackIds,
    dismissRollbackNotification,
    sessionsList,
    loadingHistory,
    historyError,
    refreshHistory,
    handleOpenPicker,
    handleSelectQuickFolder,
    handleScan,
    handleClear,
    handleExecuteNormalOrganization,
    handlePreviewDuplicateReview,
    handleExecuteDuplicateReview,
    handlePreviewEmptyReview,
    handleExecuteEmptyReview,
    handleRollback,
    handleResumeJob,
    inspectedFile,
    setInspectedFile,
    openRadialWheelForFiles,
    converterShortcut,
  } = useWorkspace();

  const [activeTab, setActiveTab] = useState(defaultTab);
  const [contextMenu, setContextMenu] = useState(null);

  useEffect(() => {
    if (!contextMenu) return undefined;
    const close = () => setContextMenu(null);
    const onKey = (e) => {
      if (e.key === 'Escape') setContextMenu(null);
    };
    window.addEventListener('mousedown', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('mousedown', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [contextMenu]);

  const handleFileContextMenu = (event, filePath, fileName) => {
    if (!filePath) return;
    event.preventDefault();
    event.stopPropagation();
    setContextMenu({
      x: Math.min(event.clientX, window.innerWidth - 210),
      y: Math.min(event.clientY, window.innerHeight - 90),
      path: filePath,
      name: fileName || filePath,
    });
  };
  const [selectedCategory, setSelectedCategory] = useState('ALL');
  const [filesSearchQuery, setFilesSearchQuery] = useState('');
  const [expandedGroups, setExpandedGroups] = useState({});
  const [planStatusFilter, setPlanStatusFilter] = useState('ALL');
  const [planCategoryFilter] = useState('ALL');
  const [planSearchQuery, setPlanSearchQuery] = useState('');

  const [showConfirmModal, setShowConfirmModal] = useState(false);
  const [showReviewModal, setShowReviewModal] = useState(false);
  const [reviewPreviewData, setReviewPreviewData] = useState(null);
  const [loadingReviewPreview, setLoadingReviewPreview] = useState(false);

  const [showEmptyReviewModal, setShowEmptyReviewModal] = useState(false);
  const [emptyPreviewData, setEmptyPreviewData] = useState(null);
  const [loadingEmptyPreview, setLoadingEmptyPreview] = useState(false);

  const [showHistoryModal, setShowHistoryModal] = useState(false);

  const [planPage, setPlanPage] = useState(1);
  const [filesPage, setFilesPage] = useState(1);
  const [dupPage, setDupPage] = useState(1);
  const [emptyFilesPage, setEmptyFilesPage] = useState(1);
  const [emptyFoldersPage, setEmptyFoldersPage] = useState(1);

  const isOrganizerPage = activeNav === 'file-organizer';
  const isDuplicatesPage = activeNav === 'duplicate-review';
  const isEmptySectionPage = activeNav === 'empty-section';

  const showRollbackNotifications =
    isOrganizerPage && activeTab !== 'duplicates' && activeTab !== 'empty';

  const { rollbackJobNotifications, visibleRollbackResult } = useMemo(
    () =>
      showRollbackNotifications
        ? getVisibleRollbackNotifications({
            activeExecJob,
            executionJobsList,
            rollbackResult,
            dismissedRollbackIds,
          })
        : { rollbackJobNotifications: [], visibleRollbackResult: null },
    [
      showRollbackNotifications,
      activeExecJob,
      executionJobsList,
      rollbackResult,
      dismissedRollbackIds,
    ],
  );

  const toggleGroup = (groupId) => {
    setExpandedGroups((prev) => ({ ...prev, [groupId]: !prev[groupId] }));
  };

  const toggleMoveApproval = (entry) => {
    setSelectedMoves((prev) => {
      const next = { ...prev };
      if (next[entry.original_path]) delete next[entry.original_path];
      else next[entry.original_path] = entry;
      return next;
    });
  };

  const selectAllEligibleMoves = () => {
    if (!scanResult?.organization_plan?.entries) return;
    const next = {};
    scanResult.organization_plan.entries.forEach((e) => {
      if (e.proposed_action === 'MOVE') next[e.original_path] = e;
    });
    setSelectedMoves(next);
  };

  const deselectAllMoves = () => setSelectedMoves({});

  const toggleReviewDuplicate = (file, group) => {
    if (file.is_suggested_retained) return;
    setSelectedReviewDuplicates((prev) => {
      const next = { ...prev };
      if (next[file.path]) {
        delete next[file.path];
      } else {
        next[file.path] = {
          original_path: file.path,
          filename: file.name,
          expected_hash: group.file_hash,
          expected_size_bytes: file.size_bytes,
          retained_copy_path: group.suggested_retained_path,
          group_id: group.group_id,
        };
      }
      return next;
    });
  };

  const selectAllRedundantReviewDuplicates = () => {
    if (!scanResult?.duplicates?.groups) return;
    const next = {};
    scanResult.duplicates.groups.forEach((g) => {
      g.files.forEach((f) => {
        if (!f.is_suggested_retained) {
          next[f.path] = {
            original_path: f.path,
            filename: f.name,
            expected_hash: g.file_hash,
            expected_size_bytes: f.size_bytes,
            retained_copy_path: g.suggested_retained_path,
            group_id: g.group_id,
          };
        }
      });
    });
    setSelectedReviewDuplicates(next);
  };

  const deselectAllReviewDuplicates = () => setSelectedReviewDuplicates({});
  const selectedReviewDuplicatesCount = Object.keys(selectedReviewDuplicates).length;

  const handleOpenReviewModal = async () => {
    if (selectedReviewDuplicatesCount === 0) return;
    setShowReviewModal(true);
    setLoadingReviewPreview(true);
    setError(null);
    setReviewPreviewData(null);
    try {
      const preview = await handlePreviewDuplicateReview();
      setReviewPreviewData(preview);
    } catch (err) {
      setError(err.message || 'Failed to preview duplicate moves.');
      setShowReviewModal(false);
    } finally {
      setLoadingReviewPreview(false);
    }
  };

  const onConfirmExecuteReview = async () => {
    if (!reviewPreviewData) return;
    setShowReviewModal(false);
    try {
      await handleExecuteDuplicateReview(reviewPreviewData);
    } catch {
      // handled cleanly by context
    }
  };

  const toggleEmptyFileSelection = (ef) => {
    setSelectedEmptyFiles((prev) => {
      const next = { ...prev };
      if (next[ef.path]) delete next[ef.path];
      else {
        next[ef.path] = {
          original_path: ef.path,
          expected_size_bytes: ef.size_bytes ?? 0,
          expected_modified_date: ef.modified_date,
        };
      }
      return next;
    });
  };

  const toggleEmptyFolderSelection = (ed) => {
    setSelectedEmptyFolders((prev) => {
      const next = { ...prev };
      if (next[ed.path]) delete next[ed.path];
      else next[ed.path] = { original_path: ed.path, relative_path: ed.relative_path };
      return next;
    });
  };

  const selectAllEmptyFiles = () => {
    const next = {};
    (scanResult?.empty_items?.empty_files || []).forEach((ef) => {
      next[ef.path] = {
        original_path: ef.path,
        expected_size_bytes: ef.size_bytes ?? 0,
        expected_modified_date: ef.modified_date,
      };
    });
    setSelectedEmptyFiles(next);
  };

  const selectAllEmptyFolders = () => {
    const next = {};
    (scanResult?.empty_items?.empty_folders || []).forEach((ed) => {
      next[ed.path] = { original_path: ed.path, relative_path: ed.relative_path };
    });
    setSelectedEmptyFolders(next);
  };

  const clearAllEmptySelections = () => {
    setSelectedEmptyFiles({});
    setSelectedEmptyFolders({});
  };

  const selectedEmptyFilesCount = Object.keys(selectedEmptyFiles).length;
  const selectedEmptyFoldersCount = Object.keys(selectedEmptyFolders).length;
  const totalSelectedEmptyItems = selectedEmptyFilesCount + selectedEmptyFoldersCount;

  const handleOpenEmptyReviewModal = async () => {
    if (totalSelectedEmptyItems === 0) return;
    setShowEmptyReviewModal(true);
    setLoadingEmptyPreview(true);
    setError(null);
    setEmptyPreviewData(null);
    try {
      const preview = await handlePreviewEmptyReview();
      setEmptyPreviewData(preview);
    } catch (err) {
      setError(err.message || 'Failed to preview Empty Section moves.');
      setShowEmptyReviewModal(false);
    } finally {
      setLoadingEmptyPreview(false);
    }
  };

  const onConfirmExecuteEmptyReview = async () => {
    if (!emptyPreviewData) return;
    setShowEmptyReviewModal(false);
    try {
      await handleExecuteEmptyReview(emptyPreviewData);
    } catch {
      // handled in context
    }
  };

  const approvedMovesCount = Object.keys(selectedMoves).length;
  const totalApprovedBytes = Object.values(selectedMoves).reduce(
    (sum, e) => sum + (e.size_bytes || 0),
    0
  );
  const conflictsCount = scanResult?.organization_plan?.conflict_count || 0;

  const onConfirmExecuteApproved = async () => {
    setShowConfirmModal(false);
    try {
      await handleExecuteNormalOrganization();
    } catch {
      // handled in context
    }
  };

  const handleOpenHistory = async () => {
    setShowHistoryModal(true);
    await refreshHistory();
  };

  const filesByPath = useMemo(() => {
    const map = new Map();
    if (scanResult?.files) {
      for (const f of scanResult.files) map.set(f.path, f);
    }
    return map;
  }, [scanResult]);

  const filteredFiles = useMemo(() => {
    if (!scanResult?.files) return [];
    const q = filesSearchQuery.trim().toLowerCase();
    return scanResult.files.filter((file) => {
      const matchesCategory = selectedCategory === 'ALL' || file.category === selectedCategory;
      const matchesSearch =
        !q || file.name.toLowerCase().includes(q) || file.extension.toLowerCase().includes(q);
      return matchesCategory && matchesSearch;
    });
  }, [scanResult, selectedCategory, filesSearchQuery]);

  const filteredDuplicateGroups = useMemo(
    () => scanResult?.duplicates?.groups || [],
    [scanResult]
  );

  const filteredPlanEntries = useMemo(() => {
    if (!scanResult?.organization_plan?.entries) return [];
    const q = planSearchQuery.trim().toLowerCase();
    return scanResult.organization_plan.entries.filter((entry) => {
      let matchesStatus = true;
      if (planStatusFilter === 'MOVE') matchesStatus = entry.proposed_action === 'MOVE';
      else if (planStatusFilter === 'CONFLICT') matchesStatus = entry.proposed_action === 'CONFLICT';
      else if (planStatusFilter === 'EXCLUDED') matchesStatus = entry.proposed_action === 'EXCLUDE';
      else if (planStatusFilter === 'ALREADY_ORGANIZED')
        matchesStatus = entry.proposed_action === 'KEEP_IN_PLACE';

      const matchesCategory =
        planCategoryFilter === 'ALL' || entry.category === planCategoryFilter;

      const matchesSearch =
        !q ||
        entry.filename.toLowerCase().includes(q) ||
        entry.original_path.toLowerCase().includes(q) ||
        entry.destination_folder.toLowerCase().includes(q);

      return matchesStatus && matchesCategory && matchesSearch;
    });
  }, [scanResult, planStatusFilter, planCategoryFilter, planSearchQuery]);

  const safePlanPage = Math.min(
    planPage,
    Math.max(1, Math.ceil(filteredPlanEntries.length / PAGE_SIZE_PLAN))
  );
  const pagedPlanEntries = useMemo(() => {
    const start = (safePlanPage - 1) * PAGE_SIZE_PLAN;
    return filteredPlanEntries.slice(start, start + PAGE_SIZE_PLAN);
  }, [filteredPlanEntries, safePlanPage]);

  const safeDupPage = Math.min(
    dupPage,
    Math.max(1, Math.ceil(filteredDuplicateGroups.length / PAGE_SIZE_DUP))
  );
  const pagedDuplicateGroups = useMemo(() => {
    const start = (safeDupPage - 1) * PAGE_SIZE_DUP;
    return filteredDuplicateGroups.slice(start, start + PAGE_SIZE_DUP);
  }, [filteredDuplicateGroups, safeDupPage]);

  const safeFilesPage = Math.min(
    filesPage,
    Math.max(1, Math.ceil(filteredFiles.length / PAGE_SIZE_FILES))
  );
  const pagedFiles = useMemo(() => {
    const start = (safeFilesPage - 1) * PAGE_SIZE_FILES;
    return filteredFiles.slice(start, start + PAGE_SIZE_FILES);
  }, [filteredFiles, safeFilesPage]);

  const emptyFilesList = useMemo(
    () => scanResult?.empty_items?.empty_files || [],
    [scanResult]
  );
  const emptyFoldersList = useMemo(
    () => scanResult?.empty_items?.empty_folders || [],
    [scanResult]
  );

  const safeEmptyFilesPage = Math.min(
    emptyFilesPage,
    Math.max(1, Math.ceil(emptyFilesList.length / PAGE_SIZE_EMPTY))
  );
  const pagedEmptyFiles = useMemo(() => {
    const start = (safeEmptyFilesPage - 1) * PAGE_SIZE_EMPTY;
    return emptyFilesList.slice(start, start + PAGE_SIZE_EMPTY);
  }, [emptyFilesList, safeEmptyFilesPage]);

  const safeEmptyFoldersPage = Math.min(
    emptyFoldersPage,
    Math.max(1, Math.ceil(emptyFoldersList.length / PAGE_SIZE_EMPTY))
  );
  const pagedEmptyFolders = useMemo(() => {
    const start = (safeEmptyFoldersPage - 1) * PAGE_SIZE_EMPTY;
    return emptyFoldersList.slice(start, start + PAGE_SIZE_EMPTY);
  }, [emptyFoldersList, safeEmptyFoldersPage]);

  return (
    <div className="max-w-6xl mx-auto px-6 lg:px-8 py-7 animate-fade-in">
      {/* ── Header ─────────────────────────────────────────────── */}
      <div className="mb-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5 mb-1">
            <div
              className={`w-9 h-9 rounded-xl border flex items-center justify-center ${
                isDuplicatesPage
                  ? 'bg-amber-500/12 border-amber-500/25 text-amber-600'
                  : isEmptySectionPage
                    ? 'bg-teal-500/12 border-teal-500/25 text-teal-600'
                    : 'bg-[#7770E8]/12 border-[#7770E8]/25 text-[#7770E8]'
              }`}
            >
              {isDuplicatesPage ? (
                <Copy size={18} />
              ) : isEmptySectionPage ? (
                <FolderMinus size={18} />
              ) : (
                <FolderTree size={18} />
              )}
            </div>
            <h2 className="text-2xl font-bold text-[#191A1D] tracking-tight font-display">
              {isDuplicatesPage
                ? 'Duplicate Review'
                : isEmptySectionPage
                  ? 'Empty Section'
                  : 'File Organizer'}
            </h2>
          </div>
          <p className="text-sm text-[#85858D]">
            {isDuplicatesPage ? (
              <>
                Inspect SHA-256 verified duplicate groups and move redundant copies safely into{' '}
                <code className="font-mono text-[#191A1D]">Desktop\Duplicates</code>.
              </>
            ) : isEmptySectionPage ? (
              <>
                Review zero-byte files and genuinely empty folders before moving selected items into{' '}
                <code className="font-mono text-[#191A1D]">Desktop\Empty Section</code>.
              </>
            ) : (
              <>
                Approval-protected organization: scan a folder once to organize categories, review duplicates in{' '}
                <code className="font-mono text-[#191A1D]">Desktop\Duplicates</code>, and inspect empty items.
              </>
            )}
          </p>
        </div>

        <div className="flex items-center gap-2 self-start sm:self-auto">
          {isOrganizerPage && (
            <button
              type="button"
              onClick={handleOpenHistory}
              className="flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] text-[#191A1D] hover:bg-[#EAEAE4]/60 text-xs font-semibold transition-all cursor-pointer shadow-xs"
            >
              <History size={14} className="text-[#7770E8]" />
              History & Rollback
            </button>
          )}
          <div className="flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/20 text-emerald-700 text-xs font-semibold">
            <ShieldCheck size={14} />
            Approval-Protected
          </div>
        </div>
      </div>

      {/* ── Error Banner ───────────────────────────────────────── */}
      {error && (
        <div className="mb-5 p-4 rounded-2xl bg-rose-50 border border-rose-200 flex items-start gap-3 animate-slide-up">
          <AlertCircle size={18} className="text-rose-600 flex-shrink-0 mt-0.5" />
          <div className="flex-1 min-w-0">
            <h4 className="text-xs font-bold text-rose-800 uppercase tracking-wider mb-0.5">
              Notice
            </h4>
            <p className="text-xs text-rose-700 leading-relaxed">{error}</p>
          </div>
          <button
            type="button"
            onClick={() => setError(null)}
            className="text-rose-500 hover:text-rose-800 p-1 cursor-pointer"
          >
            <X size={15} />
          </button>
        </div>
      )}

      {/* ── Scoped Rollback Notifications (File Organizer only, never Duplicate Review / Empty Section) ── */}
      {showRollbackNotifications &&
        (rollbackJobNotifications.length > 0 || visibleRollbackResult) && (
          <div className="mb-6 space-y-3">
            {rollbackJobNotifications.map((job) => (
              <RollbackNotificationCard
                key={job.job_id}
                job={job}
                onResumeJob={handleResumeJob}
                onDismiss={dismissRollbackNotification}
                resumingJobId={resumingJobId}
                disableResume={executing || executingReview || Boolean(rollingBackId)}
              />
            ))}
            {visibleRollbackResult && (
              <RollbackResultBanner
                rollbackResult={visibleRollbackResult}
                onResumeJob={handleResumeJob}
                onDismiss={dismissRollbackNotification}
                resumingJobId={resumingJobId}
                disableResume={executing || executingReview || Boolean(rollingBackId)}
              />
            )}
          </div>
        )}

      {/* ── Live Background Organization Progress Card + Live Animation ── */}
      {activeExecJob &&
        activeExecJob.job_type !== 'ROLLBACK' &&
        ((isDuplicatesPage && activeExecJob.job_type === 'DUPLICATE_REVIEW') ||
          isOrganizerPage) &&
        (activeExecJob.status === 'RUNNING' ||
          (activeExecJob.can_resume &&
            ['INTERRUPTED', 'PARTIALLY_COMPLETED', 'PARTIALLY_ROLLED_BACK', 'FAILED'].includes(
              activeExecJob.status
            ))) &&
        (() => {
          const isRunning = activeExecJob.status === 'RUNNING';
          const isDupJob = activeExecJob.job_type === 'DUPLICATE_REVIEW';
          const pct =
            activeExecJob.total_requested > 0
              ? Math.min(
                  100,
                  Math.round(
                    (activeExecJob.processed_count / activeExecJob.total_requested) * 100
                  )
                )
              : 0;
          const jobTitle = isDupJob
            ? 'Duplicate Review (Desktop\\Duplicates)'
            : 'Normal File Organization (Categories Only)';

          return (
            <div className="mb-6 space-y-4">
              <OrganizationAnimation scanResult={scanResult} activeExecJob={activeExecJob} />
              <div
                className={`p-5 rounded-2xl border animate-slide-up space-y-3 ${
                  isRunning
                    ? 'bg-white border-[#7770E8]/35 shadow-sm'
                    : 'bg-amber-50/70 border-amber-300'
                }`}
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div className="flex items-start gap-3">
                    <div
                      className={`p-2 rounded-xl flex-shrink-0 ${
                        isRunning
                          ? 'bg-[#7770E8]/15 text-[#7770E8]'
                          : 'bg-amber-500/15 text-amber-700'
                      }`}
                    >
                      {isRunning ? (
                        <RefreshCw size={20} className="animate-spin" />
                      ) : (
                        <AlertTriangle size={20} />
                      )}
                    </div>
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h4 className="text-sm font-bold text-[#191A1D] font-display">
                          {isRunning ? `Running ${jobTitle}` : `${activeExecJob.status} ${jobTitle}`}
                        </h4>
                        <span className="px-2 py-0.5 rounded-full text-[10px] font-mono bg-[#F5F5F2] border border-[#191A1D]/[0.08] text-[#5A5B63]">
                          {activeExecJob.session_id}
                        </span>
                      </div>
                      <p className="text-xs text-[#5A5B63] mt-0.5">
                        {activeExecJob.phase_label || 'Processing approved operations...'}
                      </p>
                    </div>
                  </div>

                  {!isRunning && activeExecJob.can_resume && (
                    <button
                      type="button"
                      onClick={() => handleResumeJob(activeExecJob.job_id)}
                      disabled={
                        resumingJobId === activeExecJob.job_id ||
                        executing ||
                        executingReview ||
                        Boolean(rollingBackId)
                      }
                      className="flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-50 text-white text-xs font-bold transition-all cursor-pointer"
                    >
                      <Play size={13} />
                      {resumingJobId === activeExecJob.job_id
                        ? 'Resuming...'
                        : `Resume Remaining (${activeExecJob.remaining_count.toLocaleString()})`}
                    </button>
                  )}
                </div>

                <div className="w-full h-2 rounded-full bg-[#F5F5F2] overflow-hidden border border-[#191A1D]/[0.08]">
                  <div
                    className={`h-full transition-all duration-300 ${
                      isRunning ? 'bg-[#7770E8]' : 'bg-amber-500'
                    }`}
                    style={{ width: `${pct}%` }}
                  />
                </div>

                <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
                  <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[#191A1D]">
                    Processed: {activeExecJob.processed_count.toLocaleString()} /{' '}
                    {activeExecJob.total_requested.toLocaleString()} ({pct}%)
                  </span>
                  <span className="px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200/70">
                    Moved: {activeExecJob.completed_count.toLocaleString()}
                  </span>
                  <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[#5A5B63]">
                    Skipped: {activeExecJob.skipped_count.toLocaleString()}
                  </span>
                  {activeExecJob.failed_count > 0 && (
                    <span className="px-2.5 py-1 rounded-lg bg-rose-50 text-rose-700 border border-rose-200">
                      Failed: {activeExecJob.failed_count.toLocaleString()}
                    </span>
                  )}
                  <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[#85858D]">
                    Remaining: {activeExecJob.remaining_count.toLocaleString()}
                  </span>
                  {activeExecJob.items_per_second > 0 && (
                    <span className="px-2.5 py-1 rounded-lg bg-[#7770E8]/10 text-[#5E56D6]">
                      {activeExecJob.items_per_second.toFixed(1)} items/sec
                    </span>
                  )}
                </div>

                {activeExecJob.recent_errors?.length > 0 && (
                  <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200 text-[11px] text-rose-700 space-y-1 max-h-24 overflow-y-auto">
                    {activeExecJob.recent_errors.slice(-5).map((msg, i) => (
                      <div key={i} className="truncate" title={msg}>
                        {msg}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          );
        })()}

      {/* ── Execution Result Banner ────────────────────────────── */}
      {executionResult &&
        (() => {
          const jobType = executionResult._job?.job_type;
          const isDesktopReviewMove =
            jobType === 'DUPLICATE_REVIEW' ||
            executionResult.operations?.some(
              (op) => op.operation_type === 'DUPLICATE_REVIEW_MOVE'
            );
          const isEmptySectionMove =
            jobType === 'EMPTY_SECTION' ||
            executionResult.operations?.some(
              (op) =>
                op.operation_type === 'EMPTY_FILE_MOVE' || op.operation_type === 'EMPTY_FOLDER_MOVE'
            );
          const workflowLabel = isEmptySectionMove
            ? 'Empty Section Transfer'
            : isDesktopReviewMove
            ? 'Duplicate Review'
            : 'Normal File Organization';

          if (isDuplicatesPage && !isDesktopReviewMove) return null;
          if (isEmptySectionPage && !isEmptySectionMove) return null;

          const statusStr = executionResult.status || 'COMPLETED';
          const isFailed = statusStr === 'FAILED';
          const isNonComplete = statusStr !== 'COMPLETED' || executionResult.failed_count > 0;
          const failedOps = (executionResult.operations || []).filter(
            (op) => op.status === 'FAILED'
          );
          const canResumeJob = Boolean(
            executionResult._job?.can_resume && executionResult._job?.job_id
          );

          const bannerHeadline = isFailed
            ? `${workflowLabel} Failed — Session: ${executionResult.session_id}`
            : statusStr === 'INTERRUPTED'
            ? `${workflowLabel} Interrupted — Session: ${executionResult.session_id}`
            : statusStr === 'PARTIALLY_COMPLETED' || executionResult.failed_count > 0
            ? `${workflowLabel} Partially Completed — Session: ${executionResult.session_id}`
            : statusStr === 'SKIPPED'
            ? `${workflowLabel} Skipped (0 Moved) — Session: ${executionResult.session_id}`
            : `${workflowLabel} Complete — Session: ${executionResult.session_id}`;

          return (
            <div
              className={`mb-6 p-5 rounded-2xl border animate-slide-up space-y-3 bg-white ${
                isFailed
                  ? 'border-rose-300'
                  : isNonComplete
                  ? 'border-amber-300'
                  : 'border-emerald-300'
              }`}
            >
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="flex items-start gap-3">
                  <div
                    className={`p-2 rounded-xl flex-shrink-0 ${
                      isFailed
                        ? 'bg-rose-500/15 text-rose-600'
                        : isNonComplete
                        ? 'bg-amber-500/15 text-amber-600'
                        : 'bg-emerald-500/15 text-emerald-600'
                    }`}
                  >
                    {isNonComplete ? <AlertTriangle size={20} /> : <CheckCircle2 size={20} />}
                  </div>
                  <div>
                    <h4 className="text-sm font-bold text-[#191A1D] font-display">
                      {bannerHeadline}
                    </h4>
                    <p className="text-xs text-[#5A5B63] mt-0.5">
                      Moved{' '}
                      <strong className="text-emerald-700">
                        {(executionResult.completed_count || 0).toLocaleString()} items
                      </strong>{' '}
                      of {(executionResult.total_requested || 0).toLocaleString()} requested (
                      {(executionResult.skipped_count || 0).toLocaleString()} skipped,{' '}
                      <strong className={executionResult.failed_count > 0 ? 'text-rose-600' : ''}>
                        {(executionResult.failed_count || 0).toLocaleString()} failed
                      </strong>
                      ).
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2 self-end sm:self-auto">
                  {canResumeJob && (
                    <button
                      type="button"
                      onClick={() => handleResumeJob(executionResult._job.job_id)}
                      className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-amber-500 text-white hover:bg-amber-600 text-xs font-semibold cursor-pointer"
                    >
                      <Play size={13} />
                      Resume Remaining
                    </button>
                  )}

                  {executionResult.completed_count > 0 && (
                    <button
                      type="button"
                      onClick={() => handleRollback(executionResult.session_id)}
                      disabled={rollingBackId === executionResult.session_id}
                      className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-amber-500/15 border border-amber-500/30 text-amber-800 hover:bg-amber-500/25 text-xs font-semibold cursor-pointer"
                    >
                      <RotateCcw
                        size={14}
                        className={
                          rollingBackId === executionResult.session_id ? 'animate-spin' : ''
                        }
                      />
                      Rollback This Session
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => handleScan()}
                    className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-[#7770E8] text-white text-xs font-semibold hover:bg-[#5E56D6] cursor-pointer"
                  >
                    <RefreshCw size={13} />
                    Re-Scan Folder
                  </button>
                </div>
              </div>

              {failedOps.length > 0 && (
                <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-700 space-y-1 max-h-32 overflow-y-auto">
                  {failedOps.slice(0, 5).map((op, i) => (
                    <div key={i} className="truncate" title={op.message}>
                      <span className="font-mono font-semibold">{op.original_path}:</span>{' '}
                      {op.message}
                    </div>
                  ))}
                </div>
              )}

              <div className="pt-2 border-t border-[#191A1D]/[0.07] text-[11px] text-[#85858D] flex items-center justify-between">
                <span>
                  {isEmptySectionMove
                    ? 'Selected empty files and folders were moved into Desktop\\Empty Section\\ without deletion.'
                    : isDesktopReviewMove
                    ? 'Selected duplicate copies were moved into Desktop\\Duplicates\\ with SHA-256 verification.'
                    : 'Approved category files were organized safely without touching duplicates or applications.'}
                </span>
                <button
                  type="button"
                  onClick={() => setExecutionResult(null)}
                  className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
                >
                  Dismiss
                </button>
              </div>
            </div>
          );
        })()}

      {/* ── Folder Selection Card (File Organizer only — single scan entry point) ── */}
      {isOrganizerPage && (
        <div className="desk-card rounded-2xl p-5 mb-6 space-y-4">
          <h3 className="text-xs font-bold uppercase tracking-wider text-[#85858D] flex items-center gap-2">
            <FolderOpen size={14} className="text-[#7770E8]" />
            Target Folder Selection
          </h3>

          <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-3">
            <button
              type="button"
              onClick={handleOpenPicker}
              disabled={openingPicker || scanning || executing}
              className="flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl text-sm font-semibold bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] transition-all cursor-pointer"
            >
              {openingPicker ? (
                <>
                  <RefreshCw size={16} className="animate-spin" />
                  Opening Dialog...
                </>
              ) : (
                <>
                  <FolderOpen size={16} />
                  Choose Folder...
                </>
              )}
            </button>

            <div className="flex-1 relative flex items-center min-w-0">
              <input
                type="text"
                value={selectedFolder}
                onChange={(e) => {
                  setSelectedFolder(e.target.value);
                  if (error) setError(null);
                }}
                placeholder="Select a folder above or enter an absolute path..."
                className="w-full bg-[#F5F5F2] border border-[#191A1D]/[0.1] rounded-xl px-4 py-2.5 text-xs text-[#191A1D] placeholder-[#85858D] font-mono outline-none focus:bg-white focus:border-[#7770E8]"
              />
              {selectedFolder && (
                <button
                  type="button"
                  onClick={handleClear}
                  className="absolute right-3 p-1 text-[#85858D] hover:text-[#191A1D] cursor-pointer"
                  title="Clear selected folder and active scan results"
                >
                  <X size={14} />
                </button>
              )}
            </div>

            <button
              type="button"
              onClick={() => handleScan()}
              disabled={!selectedFolder.trim() || scanning}
              className="flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] disabled:opacity-45 text-white text-sm font-semibold transition-all cursor-pointer disabled:cursor-not-allowed"
            >
              {scanning ? <RefreshCw size={15} className="animate-spin" /> : <Search size={15} />}
              {scanning ? `Scanning (${scanSeconds}s)` : 'Scan Folder'}
            </button>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            {quickFolders.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] text-[#85858D] mr-1">Quick folders:</span>
                {quickFolders.map((qf) => (
                  <button
                    key={qf.id}
                    type="button"
                    onClick={() => handleSelectQuickFolder(qf.path)}
                    className={`px-3 py-1 rounded-xl text-xs font-medium border transition-colors cursor-pointer ${
                      selectedFolder === qf.path
                        ? 'bg-[#7770E8]/12 border-[#7770E8]/35 text-[#5E56D6]'
                        : 'bg-[#F5F5F2] border-[#191A1D]/[0.08] text-[#191A1D] hover:bg-[#EAEAE4]'
                    }`}
                  >
                    {qf.name}
                  </button>
                ))}
              </div>
            )}

            <label className="inline-flex items-center gap-2 text-xs text-[#5A5B63] cursor-pointer select-none">
              <input
                type="checkbox"
                checked={includeSubfolders}
                onChange={(e) => setIncludeSubfolders(e.target.checked)}
                className="w-4 h-4 rounded border-[#191A1D]/25 text-[#7770E8] focus:ring-0 cursor-pointer"
              />
              <span>Include subfolders recursively</span>
            </label>
          </div>

          {/* Pending Folder vs Active Scan Notice */}
          {scanResult?.folder_path &&
            selectedFolder.trim() &&
            selectedFolder.trim() !== scanResult.folder_path && (
              <div className="p-3 rounded-xl bg-amber-50/80 border border-amber-200 text-xs text-amber-900 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                <span>
                  Currently displaying active scan results for{' '}
                  <code className="font-mono font-semibold">{scanResult.folder_path}</code>. Click{' '}
                  <strong>Scan Folder</strong> to update results for{' '}
                  <code className="font-mono font-semibold">{selectedFolder.trim()}</code>.
                </span>
              </div>
            )}
        </div>
      )}

      {/* ── Live Scan Progress Banner ─────────────────────────── */}
      {scanning && (
        <div className="desk-card p-7 rounded-2xl text-center animate-fade-in space-y-4 mb-6">
          <div className="w-12 h-12 rounded-2xl bg-[#7770E8]/12 text-[#7770E8] flex items-center justify-center mx-auto">
            <RefreshCw size={22} className="animate-spin" />
          </div>
          <div>
            <h4 className="text-sm font-bold text-[#191A1D] font-display">
              {scanProgress?.phase_label || 'Scanning & Analyzing Folder...'}
            </h4>
            <p className="text-xs text-[#85858D] mt-1">
              Traversing directories safely, evaluating app exclusions, and computing chunked SHA-256 duplicates.
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2 text-xs font-mono">
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-[#7770E8]/10 text-[#5E56D6]">
              <Clock size={12} /> {scanSeconds}s
            </span>
            {scanProgress && (
              <>
                <span className="px-3 py-1 rounded-full bg-[#F5F5F2] text-[#191A1D]">
                  Files: {(scanProgress.files_discovered || 0).toLocaleString()}
                </span>
                <span className="px-3 py-1 rounded-full bg-[#F5F5F2] text-[#5A5B63]">
                  Folders: {(scanProgress.folders_discovered || 0).toLocaleString()}
                </span>
              </>
            )}
          </div>
        </div>
      )}

      {/* ── Distinct Pre-Scan Empty States ─────────────────────── */}
      {!scanResult && !scanning && (
        <div className="desk-card p-10 rounded-2xl text-center animate-fade-in space-y-3">
          <div className="w-12 h-12 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.08] flex items-center justify-center mx-auto text-[#85858D]">
            {isDuplicatesPage ? (
              <Copy size={22} className="text-amber-600" />
            ) : isEmptySectionPage ? (
              <FolderMinus size={22} className="text-teal-600" />
            ) : (
              <HardDrive size={22} />
            )}
          </div>
          <h4 className="text-sm font-bold text-[#191A1D] font-display">
            No scan available yet
          </h4>
          <p className="text-xs text-[#85858D] max-w-md mx-auto">
            {isDuplicatesPage
              ? 'Scan a folder in File Organizer to discover duplicate files.'
              : isEmptySectionPage
                ? 'Scan a folder in File Organizer to identify zero-byte files and empty folders.'
                : 'Select or enter a folder above and click Scan Folder to preview category organization moves, duplicate copies, and empty items.'}
          </p>
          {(isDuplicatesPage || isEmptySectionPage) && (
            <div className="pt-1">
              <button
                type="button"
                onClick={() => navigateToSection('file-organizer', 'preview')}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold shadow-sm transition-colors cursor-pointer"
              >
                <FolderTree size={14} />
                Go to File Organizer
              </button>
            </div>
          )}
        </div>
      )}

      {/* ── Active Scan Results ────────────────────────────────── */}
      {scanResult && (
        <div className="space-y-6 animate-slide-up">
          {/* Active Scan Folder Source Bar for dedicated views (Duplicate Review / Empty Section) */}
          {!isOrganizerPage && (
            <div className="rounded-2xl bg-white border border-[#191A1D]/[0.09] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3 shadow-xs">
              <div className="min-w-0">
                <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider text-[#85858D]">
                  <span>Scanned Folder</span>
                  {lastScanAt && (
                    <span className="font-normal normal-case">
                      · {formatShortDate(lastScanAt)}
                    </span>
                  )}
                </div>
                <div className="text-xs font-mono font-semibold text-[#191A1D] truncate mt-0.5">
                  {scanResult.folder_path}
                </div>
              </div>
              <div className="flex items-center gap-2 flex-shrink-0">
                <span className="px-2.5 py-1 rounded-lg bg-[#F5F5F2] text-[11px] font-mono text-[#5A5B63]">
                  {scanResult.summary.total_files.toLocaleString()} indexed files
                </span>
                <button
                  type="button"
                  onClick={() => navigateToSection('file-organizer', 'preview')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] transition-colors cursor-pointer"
                >
                  <FolderTree size={13} className="text-[#7770E8]" />
                  Change Folder in File Organizer
                </button>
              </div>
            </div>
          )}

          {/* Organization Summary Stat Cards + Plan Bar + Section Tabs (File Organizer only) */}
          {isOrganizerPage && (
            <>
              <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
                <div className="desk-card p-4 rounded-xl">
                  <div className="text-xs text-[#85858D] mb-1">Total Files</div>
                  <div className="text-xl font-bold font-display text-[#191A1D]">
                    {scanResult.summary.total_files.toLocaleString()}
                  </div>
                </div>
                <div className="desk-card p-4 rounded-xl">
                  <div className="text-xs text-[#85858D] mb-1">Subfolders</div>
                  <div className="text-xl font-bold font-display text-[#191A1D]">
                    {scanResult.summary.total_folders.toLocaleString()}
                  </div>
                </div>
                <div className="desk-card p-4 rounded-xl">
                  <div className="text-xs text-[#85858D] mb-1">Total Size</div>
                  <div className="text-xl font-bold font-mono text-[#191A1D]">
                    {scanResult.summary.total_size_formatted}
                  </div>
                </div>
                <div className="desk-card p-4 rounded-xl">
                  <div className="text-xs text-[#85858D] mb-1">Duplicate Groups</div>
                  <div className="text-xl font-bold font-display text-amber-700">
                    {(scanResult.duplicates?.total_duplicate_groups || 0).toLocaleString()}
                  </div>
                </div>
                <div className="desk-card p-4 rounded-xl col-span-2 md:col-span-1">
                  <div className="text-xs text-[#85858D] mb-1">Skipped / Protected</div>
                  <div className="text-xl font-bold font-display text-[#191A1D]">
                    {(
                      conflictsCount + (scanResult.organization_plan?.excluded_count || 0)
                    ).toLocaleString()}
                  </div>
                </div>
              </div>

              {/* Persistent Approval Summary Bar */}
              <div className="p-4 rounded-2xl bg-white border border-[#7770E8]/25 flex flex-col md:flex-row md:items-center justify-between gap-4 shadow-sm">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8] flex-shrink-0">
                    <Sparkles size={18} />
                  </div>
                  <div>
                    <h4 className="text-xs font-bold uppercase tracking-wider text-[#5E56D6]">
                      Approved Normal Organization Plan
                    </h4>
                    <div className="text-xs text-[#5A5B63] mt-0.5 flex flex-wrap items-center gap-2">
                      <span>
                        <strong className="text-[#191A1D]">
                          {approvedMovesCount.toLocaleString()}
                        </strong>{' '}
                        category files to organize
                      </span>
                      <span>·</span>
                      <span>
                        <strong className="text-emerald-700">
                          {formatBytes(totalApprovedBytes)}
                        </strong>{' '}
                        total
                      </span>
                      {conflictsCount > 0 && (
                        <>
                          <span>·</span>
                          <span className="text-rose-600 font-medium">
                            {conflictsCount.toLocaleString()} conflicts skipped
                          </span>
                        </>
                      )}
                    </div>
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => setShowConfirmModal(true)}
                  disabled={approvedMovesCount === 0 || executing}
                  className={`flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold transition-all cursor-pointer ${
                    approvedMovesCount > 0 && !executing
                      ? 'bg-[#7770E8] hover:bg-[#5E56D6] text-white shadow-[0_8px_20px_-6px_rgba(119,112,232,0.55)]'
                      : 'bg-[#F5F5F2] text-[#85858D] border border-[#191A1D]/[0.08] cursor-not-allowed'
                  }`}
                >
                  {executing ? (
                    <>
                      <RefreshCw size={14} className="animate-spin" />
                      Executing Organization...
                    </>
                  ) : (
                    <>
                      <Play size={14} />
                      Review & Execute Plan ({approvedMovesCount.toLocaleString()})
                    </>
                  )}
                </button>
              </div>

              {/* Navigation Tabs */}
              <div className="flex flex-wrap items-center gap-2 border-b border-[#191A1D]/[0.08] pb-2">
                <button
                  type="button"
                  onClick={() => setActiveTab('preview')}
                  className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all cursor-pointer ${
                    activeTab === 'preview'
                      ? 'bg-white text-[#191A1D] border border-[#191A1D]/[0.12] shadow-xs'
                      : 'text-[#85858D] hover:text-[#191A1D] hover:bg-white/60'
                  }`}
                >
                  <ArrowRight size={14} className={activeTab === 'preview' ? 'text-[#7770E8]' : ''} />
                  Organization Preview
                  <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[#7770E8]/12 text-[#5E56D6] font-bold">
                    {approvedMovesCount.toLocaleString()}
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab('duplicates')}
                  className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all cursor-pointer ${
                    activeTab === 'duplicates'
                      ? 'bg-white text-[#191A1D] border border-[#191A1D]/[0.12] shadow-xs'
                      : 'text-[#85858D] hover:text-[#191A1D] hover:bg-white/60'
                  }`}
                >
                  <Copy size={14} className={activeTab === 'duplicates' ? 'text-amber-600' : ''} />
                  Duplicate Review
                  {scanResult.duplicates?.total_duplicate_groups > 0 && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-700 font-bold">
                      {selectedReviewDuplicatesCount.toLocaleString()}
                    </span>
                  )}
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab('empty')}
                  className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all cursor-pointer ${
                    activeTab === 'empty'
                      ? 'bg-white text-[#191A1D] border border-[#191A1D]/[0.12] shadow-xs'
                      : 'text-[#85858D] hover:text-[#191A1D] hover:bg-white/60'
                  }`}
                >
                  <Folder size={14} className={activeTab === 'empty' ? 'text-teal-600' : ''} />
                  Empty Section
                  {((scanResult.empty_items?.total_empty_files || 0) +
                    (scanResult.empty_items?.total_empty_folders || 0)) >
                    0 && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-teal-500/15 text-teal-700 font-bold">
                      {(
                        (scanResult.empty_items?.total_empty_files || 0) +
                        (scanResult.empty_items?.total_empty_folders || 0)
                      ).toLocaleString()}
                    </span>
                  )}
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab('files')}
                  className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all cursor-pointer ${
                    activeTab === 'files'
                      ? 'bg-white text-[#191A1D] border border-[#191A1D]/[0.12] shadow-xs'
                      : 'text-[#85858D] hover:text-[#191A1D] hover:bg-white/60'
                  }`}
                >
                  <Files size={14} className={activeTab === 'files' ? 'text-[#7770E8]' : ''} />
                  All Scanned Files
                </button>
              </div>
            </>
          )}

          {/* ── TAB 1: ORGANIZATION PREVIEW ────────────────────── */}
          {isOrganizerPage && activeTab === 'preview' && (
            <div className="space-y-4 animate-fade-in">
              <div className="desk-card rounded-2xl p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-1.5">
                  {[
                    { id: 'ALL', label: `All (${scanResult.organization_plan?.total_files || 0})` },
                    { id: 'MOVE', label: `Move (${scanResult.organization_plan?.move_count || 0})` },
                    {
                      id: 'CONFLICT',
                      label: `Conflicts (${scanResult.organization_plan?.conflict_count || 0})`,
                    },
                    {
                      id: 'EXCLUDED',
                      label: `Excluded (${scanResult.organization_plan?.excluded_count || 0})`,
                    },
                    {
                      id: 'ALREADY_ORGANIZED',
                      label: `Organized (${
                        scanResult.organization_plan?.already_organized_count || 0
                      })`,
                    },
                  ].map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      onClick={() => {
                        setPlanPage(1);
                        setPlanStatusFilter(f.id);
                      }}
                      className={`px-3 py-1.5 rounded-xl text-xs font-medium transition-colors cursor-pointer ${
                        planStatusFilter === f.id
                          ? 'bg-[#7770E8] text-white'
                          : 'bg-[#F5F5F2] text-[#5A5B63] hover:text-[#191A1D]'
                      }`}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={selectAllEligibleMoves}
                    className="px-2.5 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#191A1D] cursor-pointer"
                  >
                    Select All Moves
                  </button>
                  <button
                    type="button"
                    onClick={deselectAllMoves}
                    className="px-2.5 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#85858D] cursor-pointer"
                  >
                    Clear Moves
                  </button>
                  <div className="relative flex items-center">
                    <Search size={13} className="absolute left-3 text-[#85858D]" />
                    <input
                      type="text"
                      value={planSearchQuery}
                      onChange={(e) => {
                        setPlanPage(1);
                        setPlanSearchQuery(e.target.value);
                      }}
                      placeholder="Search plan..."
                      className="w-44 bg-[#F5F5F2] border border-[#191A1D]/[0.1] rounded-xl pl-8 pr-3 py-1.5 text-xs text-[#191A1D] outline-none focus:bg-white focus:border-[#7770E8]"
                    />
                  </div>
                </div>
              </div>

              <div className="desk-card rounded-2xl overflow-hidden">
                <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold uppercase tracking-wider text-[#85858D]">
                  <span>Organization Plan & Move Approval</span>
                  <span>{filteredPlanEntries.length.toLocaleString()} items</span>
                </div>

                {filteredPlanEntries.length === 0 ? (
                  <div className="p-10 text-center text-xs text-[#85858D]">
                    No entries match the current filter.
                  </div>
                ) : (
                  <>
                    <div className="max-h-[500px] overflow-y-auto divide-y divide-[#191A1D]/[0.06]">
                      {pagedPlanEntries.map((entry, idx) => {
                        const style = getCategoryStyle(entry.category);
                        const Icon = style.icon;
                        const isConflict = entry.proposed_action === 'CONFLICT';
                        const isExcluded = entry.proposed_action === 'EXCLUDE';
                        const isOrganized = entry.proposed_action === 'KEEP_IN_PLACE';
                        const isMove = entry.proposed_action === 'MOVE';
                        const isSelected = Boolean(selectedMoves[entry.original_path]);

                        return (
                          <div
                            key={`${entry.original_path}-${idx}`}
                            onContextMenu={(e) =>
                              handleFileContextMenu(e, entry.original_path, entry.filename)
                            }
                            className="px-4 py-3.5 flex flex-col md:flex-row md:items-center justify-between gap-3 text-xs hover:bg-[#F5F5F2]/70 transition-colors"
                          >
                            <div className="flex items-start gap-3 min-w-0 flex-1">
                              <div className="pt-0.5 flex-shrink-0">
                                {isMove ? (
                                  <input
                                    type="checkbox"
                                    checked={isSelected}
                                    onChange={() => toggleMoveApproval(entry)}
                                    className="w-4 h-4 rounded border-[#191A1D]/25 text-[#7770E8] cursor-pointer"
                                  />
                                ) : (
                                  <Lock size={13} className="text-[#85858D]" />
                                )}
                              </div>

                              <button
                                type="button"
                                onClick={() => {
                                  const match = filesByPath.get(entry.original_path);
                                  if (match) setInspectedFile(match);
                                }}
                                className="min-w-0 flex-1 space-y-1 text-left cursor-pointer"
                              >
                                <div className="flex items-center gap-2 flex-wrap">
                                  <Icon size={14} style={{ color: style.dotColor }} />
                                  <span className="font-semibold text-[#191A1D] truncate">
                                    {entry.filename}
                                  </span>
                                  <span
                                    style={{
                                      backgroundColor: style.badgeBg,
                                      color: style.badgeText,
                                    }}
                                    className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                                  >
                                    {style.shortLabel}
                                  </span>
                                </div>
                                <div className="flex items-center gap-2 text-[11px] font-mono text-[#85858D]">
                                  <span className="truncate max-w-[240px]">
                                    {entry.original_path}
                                  </span>
                                  <ArrowRight size={11} className="flex-shrink-0" />
                                  <span className="truncate max-w-[260px] text-[#5E56D6] font-medium">
                                    {entry.destination_folder}/{entry.filename}
                                  </span>
                                </div>
                                {entry.conflict_reason && (
                                  <div className="text-[11px] text-rose-600 flex items-center gap-1">
                                    <AlertTriangle size={12} />
                                    <span>{entry.conflict_reason}</span>
                                  </div>
                                )}
                              </button>
                            </div>

                            <div className="flex items-center gap-3 self-end md:self-auto flex-shrink-0">
                              <span
                                className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold ${
                                  isConflict
                                    ? 'bg-rose-50 text-rose-700 border border-rose-200'
                                    : isExcluded
                                    ? 'bg-amber-50 text-amber-800 border border-amber-200'
                                    : isOrganized
                                    ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                    : isSelected
                                    ? 'bg-[#7770E8]/12 text-[#5E56D6] border border-[#7770E8]/25'
                                    : 'bg-[#F5F5F2] text-[#85858D]'
                                }`}
                              >
                                {isConflict
                                  ? 'Conflict (Skipped)'
                                  : isExcluded
                                  ? 'Excluded (Protected)'
                                  : isOrganized
                                  ? 'Already Organized'
                                  : isSelected
                                  ? 'Approved to Move'
                                  : 'Unapproved'}
                              </span>
                              <span className="font-mono text-[#85858D] text-[11px] w-16 text-right">
                                {entry.size_formatted}
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                    <PaginationControls
                      currentPage={safePlanPage}
                      totalItems={filteredPlanEntries.length}
                      pageSize={PAGE_SIZE_PLAN}
                      onPageChange={setPlanPage}
                    />
                  </>
                )}
              </div>
            </div>
          )}

          {/* ── TAB 2: DUPLICATE REVIEW ────────────────────────── */}
          {(isDuplicatesPage || (isOrganizerPage && activeTab === 'duplicates')) && (
            <div className="space-y-4 animate-fade-in">
              {filteredDuplicateGroups.length === 0 ? (
                <div className="desk-card p-10 rounded-2xl text-center space-y-2">
                  <div className="w-11 h-11 rounded-xl bg-emerald-50 border border-emerald-200 flex items-center justify-center mx-auto text-emerald-600">
                    <CheckCircle2 size={20} />
                  </div>
                  <h4 className="text-sm font-bold text-[#191A1D] font-display">
                    No duplicate files found.
                  </h4>
                  <p className="text-xs text-[#85858D] max-w-md mx-auto">
                    Content hash verification found zero redundant copies in{' '}
                    <code className="font-mono text-[#191A1D]">{scanResult.folder_path}</code>.
                  </p>
                </div>
              ) : (
                <>
                  <div className="desk-card rounded-2xl p-5 space-y-3 border-amber-300/60">
                    <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                      <div className="flex items-start gap-3">
                        <div className="p-2.5 rounded-xl bg-amber-500/12 text-amber-600 flex-shrink-0">
                          <Copy size={20} />
                        </div>
                        <div>
                          <h4 className="text-sm font-bold text-[#191A1D] font-display">
                            Content-Based Duplicate Files Review (SHA-256 Verified)
                          </h4>
                          <p className="text-xs text-[#85858D] mt-0.5">
                            {filteredDuplicateGroups.length.toLocaleString()} duplicate groups ·{' '}
                            Move selected redundant copies into central{' '}
                            <code className="font-mono text-[#191A1D]">Desktop\Duplicates</code>. Retained originals stay safely in place.
                          </p>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={handleOpenReviewModal}
                          disabled={selectedReviewDuplicatesCount === 0 || executingReview}
                          className="flex items-center gap-2 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-45 text-white text-xs font-bold cursor-pointer disabled:cursor-not-allowed"
                        >
                          <FolderOpen size={14} />
                          Move Selected to Desktop ({selectedReviewDuplicatesCount.toLocaleString()})
                        </button>
                        <button
                          type="button"
                          onClick={selectAllRedundantReviewDuplicates}
                          className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#191A1D] cursor-pointer"
                        >
                          Select Redundant
                        </button>
                        <button
                          type="button"
                          onClick={deselectAllReviewDuplicates}
                          className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#85858D] cursor-pointer"
                        >
                          Clear
                        </button>
                      </div>
                    </div>
                  </div>

                  <div className="space-y-3">
                    {pagedDuplicateGroups.map((group) => {
                    const isExpanded = Boolean(expandedGroups[group.group_id]);
                    return (
                      <div key={group.group_id} className="desk-card rounded-2xl overflow-hidden">
                        <div
                          onClick={() => toggleGroup(group.group_id)}
                          className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-2 cursor-pointer hover:bg-[#F5F5F2]/70"
                        >
                          <div className="flex items-center gap-3 min-w-0">
                            {isExpanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                            <div className="min-w-0">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="text-xs font-bold text-[#191A1D] truncate">
                                  {group.files[0]?.name}
                                </span>
                                <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-semibold">
                                  SHA-256 Verified
                                </span>
                              </div>
                              <div className="text-[11px] text-[#85858D]">
                                {group.copy_count} copies · {group.file_size_formatted} each ·{' '}
                                {group.file_hash.substring(0, 12)}...
                              </div>
                            </div>
                          </div>
                          <span className="px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 text-xs font-mono font-semibold self-end sm:self-auto">
                            +{group.reclaimable_size_formatted} Reclaimable
                          </span>
                        </div>

                        {isExpanded && (
                          <div className="border-t border-[#191A1D]/[0.07] bg-[#F5F5F2]/50 p-3 space-y-1.5">
                            {group.files.map((file, idx) => {
                              const checked = Boolean(selectedReviewDuplicates[file.path]);
                              return (
                                <div
                                  key={idx}
                                  onContextMenu={(e) => handleFileContextMenu(e, file.path, file.name)}
                                  className={`p-3 rounded-xl flex items-center justify-between gap-3 text-xs ${
                                    file.is_suggested_retained
                                      ? 'bg-emerald-50 border border-emerald-200'
                                      : 'bg-white border border-[#191A1D]/[0.07]'
                                  }`}
                                >
                                  <div className="flex items-start gap-2.5 min-w-0">
                                    {file.is_suggested_retained ? (
                                      <ShieldCheck size={16} className="text-emerald-600 mt-0.5 flex-shrink-0" />
                                    ) : (
                                      <input
                                        type="checkbox"
                                        checked={checked}
                                        onChange={() => toggleReviewDuplicate(file, group)}
                                        className="w-4 h-4 mt-0.5 cursor-pointer"
                                      />
                                    )}
                                    <div className="min-w-0">
                                      <div className="font-semibold text-[#191A1D] truncate">
                                        {file.name}{' '}
                                        {file.is_suggested_retained && (
                                          <span className="ml-1 text-[10px] text-emerald-700 font-bold">
                                            (Retained Original — Protected)
                                          </span>
                                        )}
                                      </div>
                                      <div className="text-[11px] font-mono text-[#85858D] truncate">
                                        {file.path}
                                      </div>
                                    </div>
                                  </div>
                                  <span className="font-mono text-[11px] text-[#85858D]">
                                    {file.size_formatted}
                                  </span>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                  <PaginationControls
                    currentPage={safeDupPage}
                    totalItems={filteredDuplicateGroups.length}
                    pageSize={PAGE_SIZE_DUP}
                    onPageChange={setDupPage}
                  />
                  </div>
                </>
              )}
            </div>
          )}

          {/* ── TAB 3: EMPTY SECTION ───────────────────────────── */}
          {(isEmptySectionPage || (isOrganizerPage && activeTab === 'empty')) && (
            <div className="space-y-4 animate-fade-in">
              {emptyFilesList.length === 0 && emptyFoldersList.length === 0 ? (
                <div className="desk-card p-10 rounded-2xl text-center space-y-2">
                  <div className="w-11 h-11 rounded-xl bg-emerald-50 border border-emerald-200 flex items-center justify-center mx-auto text-emerald-600">
                    <CheckCircle2 size={20} />
                  </div>
                  <h4 className="text-sm font-bold text-[#191A1D] font-display">
                    No empty files or folders found.
                  </h4>
                  <p className="text-xs text-[#85858D] max-w-md mx-auto">
                    No zero-byte files or genuinely empty directories were detected inside{' '}
                    <code className="font-mono text-[#191A1D]">{scanResult.folder_path}</code>.
                  </p>
                </div>
              ) : (
                <>
                  <div className="desk-card rounded-2xl p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-teal-300/60">
                    <div>
                      <h4 className="text-sm font-bold text-[#191A1D] font-display">
                        Empty Section — Zero-Byte Files & Empty Folders
                      </h4>
                      <p className="text-xs text-[#85858D] mt-0.5">
                        {emptyFilesList.length.toLocaleString()} empty files ·{' '}
                        {emptyFoldersList.length.toLocaleString()} empty folders · Stage items to{' '}
                        <code className="font-mono text-[#191A1D]">Desktop\Empty Section</code> for inspection.
                      </p>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={handleOpenEmptyReviewModal}
                        disabled={totalSelectedEmptyItems === 0 || executingEmptyReview}
                        className="flex items-center gap-2 px-4 py-2 rounded-xl bg-teal-600 hover:bg-teal-700 disabled:opacity-45 text-white text-xs font-bold cursor-pointer disabled:cursor-not-allowed"
                      >
                        <FolderOpen size={14} />
                        Move Selected ({totalSelectedEmptyItems.toLocaleString()})
                      </button>
                      <button
                        type="button"
                        onClick={selectAllEmptyFiles}
                        className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] text-xs font-medium text-[#191A1D] cursor-pointer"
                      >
                        All Empty Files
                      </button>
                      <button
                        type="button"
                        onClick={selectAllEmptyFolders}
                        className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] text-xs font-medium text-[#191A1D] cursor-pointer"
                      >
                        All Empty Folders
                      </button>
                      <button
                        type="button"
                        onClick={clearAllEmptySelections}
                        className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] text-xs font-medium text-[#85858D] cursor-pointer"
                      >
                        Clear
                      </button>
                    </div>
                  </div>

                  {/* Empty Files Table */}
                  <div className="desk-card rounded-2xl overflow-hidden">
                    <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold text-[#191A1D]">
                      <span className="flex items-center gap-2">
                        <FileText size={14} className="text-teal-600" />
                        Empty Files ({emptyFilesList.length.toLocaleString()})
                      </span>
                      <span className="font-mono text-[11px] text-[#85858D]">0 B</span>
                    </div>
                    {emptyFilesList.length === 0 ? (
                      <div className="p-8 text-center text-xs text-[#85858D]">
                        No zero-byte files found.
                      </div>
                    ) : (
                      <>
                        <div className="divide-y divide-[#191A1D]/[0.06] max-h-72 overflow-y-auto">
                          {pagedEmptyFiles.map((ef) => (
                            <label
                              key={ef.path}
                              className="p-3.5 flex items-start gap-3 text-xs hover:bg-[#F5F5F2]/70 cursor-pointer"
                            >
                              <input
                                type="checkbox"
                                checked={Boolean(selectedEmptyFiles[ef.path])}
                                onChange={() => toggleEmptyFileSelection(ef)}
                                className="w-4 h-4 mt-0.5 cursor-pointer"
                              />
                              <div className="min-w-0 flex-1">
                                <div className="font-semibold text-[#191A1D] truncate">{ef.name}</div>
                                <div className="text-[11px] font-mono text-[#85858D] truncate">
                                  {ef.path}
                                </div>
                              </div>
                            </label>
                          ))}
                        </div>
                        <PaginationControls
                          currentPage={safeEmptyFilesPage}
                          totalItems={emptyFilesList.length}
                          pageSize={PAGE_SIZE_EMPTY}
                          onPageChange={setEmptyFilesPage}
                        />
                      </>
                    )}
                  </div>

                  {/* Empty Folders Table */}
                  <div className="desk-card rounded-2xl overflow-hidden">
                    <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold text-[#191A1D]">
                      <span className="flex items-center gap-2">
                        <Folder size={14} className="text-teal-600" />
                        Empty Folders ({emptyFoldersList.length.toLocaleString()})
                      </span>
                    </div>
                    {emptyFoldersList.length === 0 ? (
                      <div className="p-8 text-center text-xs text-[#85858D]">
                        No empty directories found.
                      </div>
                    ) : (
                      <>
                        <div className="divide-y divide-[#191A1D]/[0.06] max-h-72 overflow-y-auto">
                          {pagedEmptyFolders.map((ed) => (
                            <label
                              key={ed.path}
                              className="p-3.5 flex items-start gap-3 text-xs hover:bg-[#F5F5F2]/70 cursor-pointer"
                            >
                              <input
                                type="checkbox"
                                checked={Boolean(selectedEmptyFolders[ed.path])}
                                onChange={() => toggleEmptyFolderSelection(ed)}
                                className="w-4 h-4 mt-0.5 cursor-pointer"
                              />
                              <div className="min-w-0 flex-1">
                                <div className="font-semibold text-[#191A1D] truncate">{ed.name}</div>
                                <div className="text-[11px] font-mono text-[#85858D] truncate">
                                  {ed.path}
                                </div>
                              </div>
                            </label>
                          ))}
                        </div>
                        <PaginationControls
                          currentPage={safeEmptyFoldersPage}
                          totalItems={emptyFoldersList.length}
                          pageSize={PAGE_SIZE_EMPTY}
                          onPageChange={setEmptyFoldersPage}
                        />
                      </>
                    )}
                  </div>
                </>
              )}
            </div>
          )}

          {/* ── TAB 4: ALL SCANNED FILES ───────────────────────── */}
          {isOrganizerPage && activeTab === 'files' && (
            <div className="space-y-4 animate-fade-in">
              <div className="desk-card rounded-2xl p-4 flex flex-wrap items-center gap-2">
                <Filter size={14} className="text-[#7770E8] mr-1" />
                <button
                  type="button"
                  onClick={() => {
                    setFilesPage(1);
                    setSelectedCategory('ALL');
                  }}
                  className={`px-3 py-1.5 rounded-xl text-xs font-medium cursor-pointer ${
                    selectedCategory === 'ALL'
                      ? 'bg-[#7770E8] text-white'
                      : 'bg-[#F5F5F2] text-[#191A1D]'
                  }`}
                >
                  All ({scanResult.summary.total_files.toLocaleString()})
                </button>
                {scanResult.summary.categories.map((cat) => {
                  const style = getCategoryStyle(cat.category);
                  return (
                    <button
                      key={cat.category}
                      type="button"
                      onClick={() => {
                        setFilesPage(1);
                        setSelectedCategory(cat.category);
                      }}
                      className={`px-3 py-1.5 rounded-xl text-xs font-medium cursor-pointer ${
                        selectedCategory === cat.category
                          ? 'bg-[#7770E8] text-white'
                          : 'bg-[#F5F5F2] text-[#5A5B63] hover:text-[#191A1D]'
                      }`}
                    >
                      {style.shortLabel} ({cat.count.toLocaleString()})
                    </button>
                  );
                })}
              </div>

              <div className="desk-card rounded-2xl overflow-hidden">
                <div className="p-4 border-b border-[#191A1D]/[0.08] flex items-center justify-between gap-3">
                  <span className="text-xs font-bold text-[#191A1D]">
                    Scanned Files ({filteredFiles.length.toLocaleString()})
                  </span>
                  <div className="relative flex items-center">
                    <Search size={13} className="absolute left-3 text-[#85858D]" />
                    <input
                      type="text"
                      value={filesSearchQuery}
                      onChange={(e) => {
                        setFilesPage(1);
                        setFilesSearchQuery(e.target.value);
                      }}
                      placeholder="Filter files..."
                      className="w-52 bg-[#F5F5F2] border border-[#191A1D]/[0.1] rounded-xl pl-8 pr-3 py-1.5 text-xs text-[#191A1D] outline-none focus:bg-white focus:border-[#7770E8]"
                    />
                  </div>
                </div>

                <div className="divide-y divide-[#191A1D]/[0.06] max-h-[480px] overflow-y-auto">
                  {pagedFiles.map((file) => {
                    const style = getCategoryStyle(file.category);
                    return (
                      <button
                        key={file.path}
                        type="button"
                        onClick={() => setInspectedFile(file)}
                        onContextMenu={(e) => handleFileContextMenu(e, file.path, file.name)}
                        className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left text-xs hover:bg-[#F5F5F2] transition-colors cursor-pointer"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="font-semibold text-[#191A1D] truncate">
                              {file.name}
                            </span>
                            <span
                              style={{ backgroundColor: style.badgeBg, color: style.badgeText }}
                              className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                            >
                              {style.shortLabel}
                            </span>
                          </div>
                          <div className="text-[11px] font-mono text-[#85858D] truncate">
                            {file.path}
                          </div>
                        </div>
                        <span className="font-mono text-[11px] text-[#85858D] flex-shrink-0">
                          {file.size_formatted}
                        </span>
                      </button>
                    );
                  })}
                </div>
                <PaginationControls
                  currentPage={safeFilesPage}
                  totalItems={filteredFiles.length}
                  pageSize={PAGE_SIZE_FILES}
                  onPageChange={setFilesPage}
                />
              </div>
            </div>
          )}
        </div>
      )}

      {/* ── Right-Click File Context Menu ("Convert") ──────────── */}
      {contextMenu && (
        <div
          onMouseDown={(e) => e.stopPropagation()}
          style={{ top: `${contextMenu.y}px`, left: `${contextMenu.x}px` }}
          className="fixed z-[72] w-52 rounded-xl bg-white border border-[#191A1D]/[0.12] shadow-[0_18px_40px_-10px_rgba(20,20,25,0.25)] p-1.5 animate-fade-in"
        >
          <div className="px-2.5 py-1 text-[10px] font-mono text-[#85858D] truncate border-b border-[#191A1D]/[0.06] mb-1">
            {contextMenu.name}
          </div>
          <button
            type="button"
            onClick={() => {
              const targetPath = contextMenu.path;
              setContextMenu(null);
              openRadialWheelForFiles([targetPath]);
            }}
            className="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg hover:bg-[#7770E8]/10 text-xs font-semibold text-[#191A1D] cursor-pointer"
          >
            <span className="inline-flex items-center gap-2">
              <RefreshCw size={13} className="text-[#7770E8]" />
              Convert...
            </span>
            <span className="text-[10px] font-mono text-[#85858D]">
              {formatShortcutDisplay(converterShortcut).split(' + ').map((s) => s[0]).join('+')}
            </span>
          </button>
        </div>
      )}

      {/* ── Inspected File Drawer Modal (from clicking rows / Search) ── */}
      {inspectedFile && (
        <div className="fixed bottom-5 right-6 z-40 w-full max-w-sm">
          <FileDetailsPanel
            file={inspectedFile}
            onClose={() => setInspectedFile(null)}
          />
        </div>
      )}

      {/* ── Confirm Normal Organization Modal ──────────────────── */}
      {showConfirmModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-xs">
          <div className="bg-white border border-[#191A1D]/15 rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-bold text-[#191A1D] font-display">
                Confirm Organization Execution
              </h3>
              <button
                type="button"
                onClick={() => setShowConfirmModal(false)}
                className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
              >
                <X size={16} />
              </button>
            </div>

            <div className="p-4 rounded-xl bg-[#F5F5F2] text-xs space-y-2">
              <div className="flex justify-between">
                <span className="text-[#85858D]">Root Folder:</span>
                <span className="font-mono text-[#191A1D] truncate max-w-[240px]">
                  {selectedFolder}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#85858D]">Category Moves Approved:</span>
                <span className="font-bold text-[#7770E8]">
                  {approvedMovesCount.toLocaleString()} files
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#85858D]">Total Size:</span>
                <span className="font-mono font-bold text-emerald-700">
                  {formatBytes(totalApprovedBytes)}
                </span>
              </div>
            </div>

            <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-xs text-emerald-800 flex items-start gap-2">
              <ShieldCheck size={16} className="flex-shrink-0 mt-0.5 text-emerald-600" />
              <span>
                <strong>Safety Guarantee:</strong> No files are deleted. Only approved non-application category moves will execute, and full Rollback is supported.
              </span>
            </div>

            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowConfirmModal(false)}
                className="px-4 py-2 rounded-xl bg-[#F5F5F2] text-[#191A1D] text-xs font-semibold cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={onConfirmExecuteApproved}
                className="px-5 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-bold cursor-pointer"
              >
                Confirm & Execute Plan
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Duplicate Review Modal ─────────────────────────────── */}
      {showReviewModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-xs">
          <div className="bg-white border border-[#191A1D]/15 rounded-2xl max-w-2xl w-full p-6 shadow-2xl space-y-4 max-h-[85vh] flex flex-col">
            <div className="flex items-center justify-between pb-2 border-b border-[#191A1D]/[0.08]">
              <h3 className="text-base font-bold text-[#191A1D] font-display">
                Move Selected Duplicates to Desktop\Duplicates
              </h3>
              <button
                type="button"
                onClick={() => setShowReviewModal(false)}
                className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
              >
                <X size={16} />
              </button>
            </div>

            {loadingReviewPreview ? (
              <div className="p-10 text-center text-xs text-[#85858D]">
                <RefreshCw size={20} className="animate-spin mx-auto text-amber-500 mb-2" />
                Resolving Desktop\Duplicates destination and verifying SHA-256 integrity...
              </div>
            ) : reviewPreviewData ? (
              <div className="flex-1 overflow-y-auto space-y-3">
                <div className="p-4 rounded-xl bg-[#F5F5F2] text-xs space-y-1.5">
                  <div className="flex justify-between">
                    <span className="text-[#85858D]">Central Destination:</span>
                    <span className="font-mono text-amber-700 font-semibold">
                      {reviewPreviewData.review_folder_path}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#85858D]">Eligible Copies to Move:</span>
                    <span className="font-bold text-[#191A1D]">
                      {reviewPreviewData.eligible_moves_count.toLocaleString()}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#85858D]">Retained Originals Protected:</span>
                    <span className="font-bold text-emerald-700">
                      {reviewPreviewData.retained_copies_protected}
                    </span>
                  </div>
                </div>
                <div className="border border-[#191A1D]/[0.08] rounded-xl divide-y divide-[#191A1D]/[0.06] max-h-56 overflow-y-auto">
                  {reviewPreviewData.entries?.slice(0, 100).map((entry, idx) => (
                    <div key={idx} className="p-2.5 text-xs space-y-0.5">
                      <div className="font-semibold text-[#191A1D]">{entry.filename}</div>
                      <div className="text-[10px] font-mono text-[#85858D] truncate">
                        {entry.original_path} → {entry.proposed_destination_path}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}

            <div className="pt-2 border-t border-[#191A1D]/[0.08] flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowReviewModal(false)}
                className="px-4 py-2 rounded-xl bg-[#F5F5F2] text-[#191A1D] text-xs font-semibold cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={onConfirmExecuteReview}
                disabled={!reviewPreviewData || reviewPreviewData.eligible_moves_count === 0}
                className="px-5 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-45 text-white text-xs font-bold cursor-pointer"
              >
                Confirm Move ({reviewPreviewData?.eligible_moves_count || 0})
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Empty Section Modal ────────────────────────────────── */}
      {showEmptyReviewModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-xs">
          <div className="bg-white border border-[#191A1D]/15 rounded-2xl max-w-2xl w-full p-6 shadow-2xl space-y-4 max-h-[85vh] flex flex-col">
            <div className="flex items-center justify-between pb-2 border-b border-[#191A1D]/[0.08]">
              <h3 className="text-base font-bold text-[#191A1D] font-display">
                Move Empty Items to Desktop\Empty Section
              </h3>
              <button
                type="button"
                onClick={() => setShowEmptyReviewModal(false)}
                className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
              >
                <X size={16} />
              </button>
            </div>

            {loadingEmptyPreview ? (
              <div className="p-10 text-center text-xs text-[#85858D]">
                <RefreshCw size={20} className="animate-spin mx-auto text-teal-600 mb-2" />
                Validating zero-byte files and empty folders...
              </div>
            ) : emptyPreviewData ? (
              <div className="flex-1 overflow-y-auto space-y-3">
                <div className="p-4 rounded-xl bg-[#F5F5F2] text-xs space-y-1.5">
                  <div className="flex justify-between">
                    <span className="text-[#85858D]">Destination:</span>
                    <span className="font-mono text-teal-700 font-semibold">
                      {emptyPreviewData.empty_section_path}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#85858D]">Eligible Items:</span>
                    <span className="font-bold text-[#191A1D]">
                      {emptyPreviewData.eligible_moves_count}
                    </span>
                  </div>
                </div>
                <div className="border border-[#191A1D]/[0.08] rounded-xl divide-y divide-[#191A1D]/[0.06] max-h-56 overflow-y-auto">
                  {emptyPreviewData.entries?.slice(0, 100).map((entry, idx) => (
                    <div key={idx} className="p-2.5 text-xs space-y-0.5">
                      <div className="font-semibold text-[#191A1D]">{entry.name}</div>
                      <div className="text-[10px] font-mono text-[#85858D] truncate">
                        {entry.original_path} → {entry.proposed_destination_path}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}

            <div className="pt-2 border-t border-[#191A1D]/[0.08] flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowEmptyReviewModal(false)}
                className="px-4 py-2 rounded-xl bg-[#F5F5F2] text-[#191A1D] text-xs font-semibold cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={onConfirmExecuteEmptyReview}
                disabled={!emptyPreviewData || emptyPreviewData.eligible_moves_count === 0}
                className="px-5 py-2 rounded-xl bg-teal-600 hover:bg-teal-700 disabled:opacity-45 text-white text-xs font-bold cursor-pointer"
              >
                Confirm Move ({emptyPreviewData?.eligible_moves_count || 0})
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── History & Rollback Modal ───────────────────────────── */}
      {showHistoryModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-xs">
          <div className="bg-white border border-[#191A1D]/15 rounded-2xl max-w-2xl w-full p-6 shadow-2xl space-y-4 max-h-[85vh] flex flex-col">
            <div className="flex items-center justify-between pb-2 border-b border-[#191A1D]/[0.08]">
              <h3 className="text-base font-bold text-[#191A1D] font-display">
                Organization History & Rollback
              </h3>
              <button
                type="button"
                onClick={() => setShowHistoryModal(false)}
                className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
              >
                <X size={16} />
              </button>
            </div>

            {visibleRollbackResult && (
              <RollbackResultBanner
                rollbackResult={visibleRollbackResult}
                onResumeJob={handleResumeJob}
                onDismiss={dismissRollbackNotification}
                resumingJobId={resumingJobId}
                disableResume={executing || executingReview || Boolean(rollingBackId)}
              />
            )}

            <div className="flex-1 overflow-y-auto space-y-3">
              {loadingHistory ? (
                <div className="p-10 text-center text-xs text-[#85858D]">
                  <RefreshCw size={18} className="animate-spin mx-auto mb-2 text-[#7770E8]" />
                  Loading session history...
                </div>
              ) : historyError ? (
                <div className="p-6 text-center text-xs text-rose-600">{historyError}</div>
              ) : sessionsList.length === 0 ? (
                <div className="p-10 text-center text-xs text-[#85858D]">
                  No past sessions recorded yet.
                </div>
              ) : (
                sessionsList.map((s) => (
                  <div
                    key={s.session_id}
                    className="p-4 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.07] space-y-2 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-bold text-[#191A1D]">{s.session_id}</span>
                        <span className="px-2 py-0.5 rounded-full bg-white text-[10px] font-bold text-[#5E56D6]">
                          {s.status}
                        </span>
                      </div>
                      <span className="text-[11px] font-mono text-[#85858D]">
                        {new Date(s.created_at).toLocaleString()}
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-[#5A5B63]">
                      <span className="font-mono truncate max-w-sm">{s.root_path}</span>
                      <span>
                        <strong className="text-[#191A1D]">{s.completed_count}</strong> /{' '}
                        {s.total_requested}
                      </span>
                    </div>
                    <div className="flex items-center justify-between pt-2 border-t border-[#191A1D]/[0.06]">
                      <span className="text-[11px] text-[#85858D]">
                        {s.rolled_back_count > 0
                          ? `${s.rolled_back_count} files restored`
                          : 'Active session'}
                      </span>
                      {s.can_rollback && (
                        <button
                          type="button"
                          onClick={() => handleRollback(s.session_id)}
                          disabled={rollingBackId === s.session_id}
                          className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-amber-500/15 text-amber-800 font-semibold cursor-pointer"
                        >
                          <RotateCcw
                            size={12}
                            className={rollingBackId === s.session_id ? 'animate-spin' : ''}
                          />
                          Rollback Session
                        </button>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
