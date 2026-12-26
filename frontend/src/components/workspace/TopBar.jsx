import { useState, useMemo, useRef } from 'react';
import {
  Search,
  Bell,
  Settings,
  CheckCircle2,
  RefreshCw,
  AlertCircle,
  X,
  FileText,
  Sparkles,
} from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import { accountInitials, useSignedInAccount } from '../../context/authStore';
import { getRollbackJobNotificationId } from '../../utils/rollbackNotificationUtils';
import ViewportPopover from './ViewportPopover';
import ThemeToggle from '../motion/ThemeToggle';

const WORKSPACE_TITLES = {
  dashboard: 'Workspace Holder',
  'file-organizer': 'File Organizer',
  'file-converter': 'File Converter',
  'duplicate-review': 'Duplicate Review',
  'empty-section': 'Empty Section',
  'scan-history': 'Scan History & Rollback',
  'quarantine-recovery': 'Quarantine & Recovery',
  profile: 'User Profile',
  settings: 'Workspace Settings',
  'code-optimizer': 'Code Optimizer',
};

export default function TopBar() {
  const {
    activeNav,
    navigateToSection,
    globalSearchQuery,
    setGlobalSearchQuery,
    scanResult,
    scanning,
    scanProgress,
    backendOnline,
    activeExecJob,
    executionJobsList,
    dismissedRollbackIds,
    userProfile,
    setInspectedFile,
    error,
    setError,
  } = useWorkspace();
  // Signed in: show the TaskPilot account; otherwise the local desktop profile.
  const account = useSignedInAccount();
  const avatarName = account ? account.full_name || account.email : userProfile.displayName;
  const avatarInitials = account ? accountInitials(account) : userProfile.initials;

  const [showNotifications, setShowNotifications] = useState(false);
  const [searchFocused, setSearchFocused] = useState(false);
  const notifRef = useRef(null);
  const searchRef = useRef(null);

  // Fast bounded search across up to 8 matching real scanned files
  const quickSearchMatches = useMemo(() => {
    const q = globalSearchQuery.trim().toLowerCase();
    if (!q || !scanResult?.files) return [];
    const matches = [];
    for (let i = 0; i < scanResult.files.length; i += 1) {
      const f = scanResult.files[i];
      if (
        f.name.toLowerCase().includes(q) ||
        f.extension.toLowerCase().includes(q) ||
        f.category.toLowerCase().includes(q)
      ) {
        matches.push(f);
        if (matches.length >= 8) break;
      }
    }
    return matches;
  }, [globalSearchQuery, scanResult]);

  const dismissedSet = useMemo(() => new Set(dismissedRollbackIds), [dismissedRollbackIds]);
  const isDismissedRollback = (job) =>
    job?.job_type === 'ROLLBACK' && dismissedSet.has(getRollbackJobNotificationId(job));

  const activeJobsCount =
    (activeExecJob?.status === 'RUNNING' && !isDismissedRollback(activeExecJob) ? 1 : 0) +
    executionJobsList.filter(
      (j) =>
        ['INTERRUPTED', 'PARTIALLY_ROLLED_BACK', 'PARTIALLY_COMPLETED', 'FAILED'].includes(
          j.status
        ) &&
        j.can_resume &&
        !isDismissedRollback(j)
    ).length;

  return (
    <header
      className="h-14 px-6 flex items-center justify-between gap-4 flex-shrink-0 frosted-panel border-t-0 border-l-0 border-r-0 z-30"
      style={{ borderBottom: '1px solid rgba(20, 20, 25, 0.09)' }}
    >
      {/* ── Workspace Title & Folder Subtitle ──────────────────── */}
      <div className="flex items-center gap-3 min-w-0">
        <h2 className="text-[15px] font-bold tracking-tight text-[#191A1D] font-display truncate">
          {WORKSPACE_TITLES[activeNav] || 'TaskPilot'}
        </h2>
        {scanResult?.folder_path && (
          <span
            className="hidden md:inline-flex items-center px-2.5 py-0.5 rounded-full text-[11px] font-mono bg-[#F5F5F2] border border-[#191A1D]/10 text-[#85858D] max-w-[260px] truncate"
            title={scanResult.folder_path}
          >
            {scanResult.folder_path}
          </span>
        )}
      </div>

      {/* ── Global File Search Input ───────────────────────────── */}
      <div ref={searchRef} className="relative flex-1 max-w-md">
        <Search
          size={14}
          className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[#85858D] pointer-events-none"
        />
        <input
          type="text"
          value={globalSearchQuery}
          onFocus={() => setSearchFocused(true)}
          onClick={() => setSearchFocused(true)}
          onChange={(e) => {
            setGlobalSearchQuery(e.target.value);
            setSearchFocused(true);
          }}
          placeholder={
            scanResult
              ? `Search ${scanResult.summary.total_files.toLocaleString()} scanned files...`
              : 'Search files by name, extension, or category...'
          }
          className="w-full h-9 pl-9 pr-8 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.09] text-xs text-[#191A1D] placeholder-[#85858D] outline-none focus:bg-white focus:border-[#7770E8] focus:ring-2 focus:ring-[#7770E8]/15 transition-all"
        />
        {globalSearchQuery && (
          <button
            type="button"
            onClick={() => setGlobalSearchQuery('')}
            className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[#85858D] hover:text-[#191A1D]"
            aria-label="Clear search"
          >
            <X size={13} />
          </button>
        )}

        <ViewportPopover
          open={Boolean(searchFocused && globalSearchQuery.trim())}
          anchorRef={searchRef}
          align="match-width"
          offsetY={8}
          onClose={() => setSearchFocused(false)}
          className="p-2 space-y-1"
        >
          {!scanResult ? (
            <div className="px-3 py-4 text-center text-xs text-[#85858D]">
              Scan a folder first to search real files.
            </div>
          ) : quickSearchMatches.length === 0 ? (
            <div className="px-3 py-4 text-center text-xs text-[#85858D]">
              No scanned files match "{globalSearchQuery}".
            </div>
          ) : (
            <>
              <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-[#85858D]">
                Quick Matches
              </div>
              {quickSearchMatches.map((f) => (
                <button
                  key={f.path}
                  type="button"
                  onClick={() => {
                    setInspectedFile(f);
                    setSearchFocused(false);
                    if (activeNav !== 'dashboard' && activeNav !== 'file-organizer') {
                      navigateToSection('file-organizer', 'files');
                    }
                  }}
                  className="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-xl hover:bg-[#F5F5F2] text-left transition-colors cursor-pointer"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <FileText size={14} className="text-[#7770E8] flex-shrink-0" />
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-[#191A1D] truncate">{f.name}</div>
                      <div className="text-[10px] font-mono text-[#85858D] truncate">{f.path}</div>
                    </div>
                  </div>
                  <span className="text-[10px] font-mono text-[#85858D] flex-shrink-0">
                    {f.size_formatted}
                  </span>
                </button>
              ))}
            </>
          )}
        </ViewportPopover>
      </div>

      {/* ── Right Controls: Status, Notifications, Settings, Profile ── */}
      <div className="flex items-center gap-2">
        {/* Scan / Backend Status Indicator */}
        <div
          className={`hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border ${
            scanning
              ? 'bg-[#7770E8]/10 border-[#7770E8]/25 text-[#5E56D6]'
              : backendOnline === false
              ? 'bg-rose-500/10 border-rose-500/25 text-rose-600'
              : 'bg-emerald-500/10 border-emerald-500/20 text-emerald-700'
          }`}
          title={
            backendOnline === false
              ? 'FastAPI backend offline (http://127.0.0.1:8000)'
              : 'TaskPilot backend connected'
          }
        >
          {scanning ? (
            <>
              <RefreshCw size={12} className="animate-spin" />
              <span>
                {scanProgress?.files_discovered
                  ? `Scanning ${scanProgress.files_discovered.toLocaleString()}`
                  : 'Scanning...'}
              </span>
            </>
          ) : backendOnline === false ? (
            <>
              <AlertCircle size={12} />
              <span>Backend Offline</span>
            </>
          ) : (
            <>
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
              <span>{scanResult ? 'Indexed' : 'Ready'}</span>
            </>
          )}
        </div>

        <ThemeToggle />

        {/* Notifications Bell */}
        <div ref={notifRef} className="relative">
          <button
            type="button"
            onClick={() => setShowNotifications((v) => !v)}
            className="relative w-8 h-8 rounded-xl bg-white border border-[#191A1D]/[0.09] flex items-center justify-center text-[#5A5B63] hover:text-[#191A1D] hover:bg-[#F5F5F2] transition-colors cursor-pointer"
            aria-label="Notifications"
          >
            <Bell size={15} />
            {(activeJobsCount > 0 || error) && (
              <span className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 rounded-full bg-[#7770E8] ring-2 ring-white" />
            )}
          </button>

          <ViewportPopover
            open={showNotifications}
            anchorRef={notifRef}
            align="right"
            offsetY={10}
            preferredWidth={320}
            onClose={() => setShowNotifications(false)}
            className="p-3.5 space-y-2.5"
          >
            <div className="flex items-center justify-between">
              <h4 className="text-xs font-bold text-[#191A1D]">Workspace Activity</h4>
              <button
                type="button"
                onClick={() => setShowNotifications(false)}
                aria-label="Close notifications"
                className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
              >
                <X size={13} />
              </button>
            </div>

            {error && (
              <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200 text-[11px] text-rose-700 flex items-start justify-between gap-2">
                <span>{error}</span>
                <button
                  type="button"
                  onClick={() => setError(null)}
                  className="text-rose-500 hover:text-rose-800 cursor-pointer"
                >
                  <X size={12} />
                </button>
              </div>
            )}

            {activeExecJob ? (
              <div className="p-2.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.07] text-[11px] space-y-1">
                <div className="flex items-center justify-between font-semibold text-[#191A1D]">
                  <span>{activeExecJob.job_type}</span>
                  <span className="font-mono text-[#7770E8]">{activeExecJob.status}</span>
                </div>
                <p className="text-[#85858D] leading-snug">{activeExecJob.phase_label}</p>
              </div>
            ) : executionJobsList.length === 0 ? (
              <div className="py-4 text-center text-xs text-[#85858D] flex flex-col items-center gap-1.5">
                <Sparkles size={15} className="text-[#7770E8]" />
                <span>No active background jobs.</span>
              </div>
            ) : (
              <div className="space-y-1.5 max-h-48 overflow-y-auto">
                {executionJobsList.slice(0, 4).map((job) => (
                  <div
                    key={job.job_id}
                    className="p-2 rounded-xl bg-[#F5F5F2] text-[11px] flex items-center justify-between gap-2"
                  >
                    <div className="min-w-0">
                      <div className="font-medium text-[#191A1D] truncate">{job.job_type}</div>
                      <div className="text-[10px] font-mono text-[#85858D] truncate">
                        {job.completed_count.toLocaleString()} / {job.total_requested.toLocaleString()}
                      </div>
                    </div>
                    <CheckCircle2 size={13} className="text-[#7770E8] flex-shrink-0" />
                  </div>
                ))}
              </div>
            )}
          </ViewportPopover>
        </div>

        {/* Settings Shortcut */}
        <button
          type="button"
          onClick={() => navigateToSection('settings')}
          className={`w-8 h-8 rounded-xl border flex items-center justify-center transition-colors cursor-pointer ${
            activeNav === 'settings'
              ? 'bg-[#7770E8] border-[#7770E8] text-white'
              : 'bg-white border-[#191A1D]/[0.09] text-[#5A5B63] hover:text-[#191A1D] hover:bg-[#F5F5F2]'
          }`}
          aria-label="Settings"
        >
          <Settings size={15} />
        </button>

        {/* User Profile Avatar */}
        <button
          type="button"
          onClick={() => navigateToSection('profile')}
          aria-label="Open User Profile"
          title={account ? `${avatarName} (${account.email}) — Open Profile` : `${avatarName} — Open Profile`}
          className={`w-8 h-8 rounded-full text-xs font-semibold flex items-center justify-center shadow-sm transition-all cursor-pointer select-none ${
            activeNav === 'profile'
              ? 'bg-[#7770E8] text-white ring-2 ring-[#7770E8]/35'
              : 'bg-[#202126] hover:bg-[#32343C] text-white'
          }`}
        >
          {avatarInitials}
        </button>
      </div>
    </header>
  );
}
