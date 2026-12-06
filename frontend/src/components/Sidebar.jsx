import {
  LayoutDashboard,
  FolderTree,
  RefreshCw,
  Copy,
  FolderMinus,
  History,
  ShieldAlert,
  User,
  Settings,
  Layers,
  HardDrive,
} from 'lucide-react';
import { useWorkspace } from '../context/workspaceStore';

const NAV_ITEMS = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'file-organizer', label: 'File Organizer', icon: FolderTree },
  { id: 'file-converter', label: 'File Converter', icon: RefreshCw },
  { id: 'duplicate-review', label: 'Duplicate Review', icon: Copy },
  { id: 'empty-section', label: 'Empty Section', icon: FolderMinus },
  { id: 'scan-history', label: 'Scan History', icon: History },
  { id: 'quarantine-recovery', label: 'Quarantine / Recovery', icon: ShieldAlert },
  { id: 'profile', label: 'Profile', icon: User },
  { id: 'settings', label: 'Settings', icon: Settings },
];

export default function Sidebar() {
  const {
    activeNav,
    navigateToSection,
    scanResult,
    scanning,
    selectedFolder,
    sessionsList,
    converterPaths,
  } = useWorkspace();

  const dupCount = scanResult?.duplicates?.total_duplicate_groups || 0;
  const emptyTotal =
    (scanResult?.empty_items?.total_empty_files || 0) +
    (scanResult?.empty_items?.total_empty_folders || 0);
  const moveCount = scanResult?.organization_plan?.move_count || 0;

  return (
    <aside
      className="w-60 h-screen flex-shrink-0 flex flex-col select-none bg-white/85 backdrop-blur-xl border-r"
      style={{ borderColor: 'rgba(20, 20, 25, 0.09)' }}
    >
      {/* ── Brand Header (Navigates cleanly to Dashboard) ─────── */}
      <div className="px-5 pt-6 pb-5">
        <button
          type="button"
          onClick={() => navigateToSection('dashboard')}
          title="Return to Dashboard"
          className="w-full text-left flex items-center gap-3 p-1.5 -m-1.5 rounded-2xl hover:bg-[#191A1D]/[0.04] transition-colors cursor-pointer group"
        >
          <div className="w-9 h-9 rounded-xl bg-[#7770E8] group-hover:bg-[#645CE0] text-white flex items-center justify-center shadow-[0_6px_18px_-4px_rgba(119,112,232,0.55)] transition-colors flex-shrink-0">
            <Layers size={18} strokeWidth={2.1} />
          </div>
          <div className="min-w-0">
            <h1 className="text-[16px] font-bold tracking-tight text-[#191A1D] leading-none font-display">
              TaskPilot
            </h1>
            <p className="text-[11px] text-[#85858D] mt-1 font-medium">
              Desktop File Workspace
            </p>
          </div>
        </button>
      </div>

      {/* ── Primary Navigation ─────────────────────────────────── */}
      <nav className="px-3 flex-1 overflow-y-auto">
        <p className="px-3 mb-2 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#85858D]">
          Workspace
        </p>
        <ul className="space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = activeNav === item.id;

            let badge = null;
            if (item.id === 'file-organizer' && moveCount > 0) {
              badge = moveCount.toLocaleString();
            } else if (item.id === 'file-converter' && converterPaths.length > 0) {
              badge = converterPaths.length.toLocaleString();
            } else if (item.id === 'duplicate-review' && dupCount > 0) {
              badge = dupCount.toLocaleString();
            } else if (item.id === 'empty-section' && emptyTotal > 0) {
              badge = emptyTotal.toLocaleString();
            } else if (item.id === 'scan-history' && sessionsList.length > 0) {
              badge = sessionsList.length;
            }

            return (
              <li key={item.id}>
                <button
                  type="button"
                  onClick={() => {
                    if (item.id === 'duplicate-review') {
                      navigateToSection('duplicate-review', 'duplicates');
                    } else if (item.id === 'empty-section') {
                      navigateToSection('empty-section', 'empty');
                    } else if (item.id === 'file-organizer') {
                      navigateToSection('file-organizer', 'preview');
                    } else {
                      navigateToSection(item.id);
                    }
                  }}
                  className={`w-full flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-[13px] font-medium transition-all duration-150 cursor-pointer ${
                    isActive
                      ? 'bg-[#7770E8]/10 text-[#191A1D] shadow-[inset_0_0_0_1px_rgba(119,112,232,0.18)]'
                      : 'text-[#5A5B63] hover:text-[#191A1D] hover:bg-[#191A1D]/[0.035]'
                  }`}
                >
                  <Icon
                    size={16}
                    className={isActive ? 'text-[#7770E8]' : 'text-[#85858D]'}
                    strokeWidth={isActive ? 2.2 : 1.85}
                  />
                  <span className="truncate">{item.label}</span>
                  {badge !== null && (
                    <span
                      className={`ml-auto px-1.5 py-0.5 rounded-md text-[10px] font-mono font-semibold ${
                        isActive
                          ? 'bg-[#7770E8]/15 text-[#5E56D6]'
                          : 'bg-[#191A1D]/[0.05] text-[#85858D]'
                      }`}
                    >
                      {badge}
                    </span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      </nav>

      {/* ── Active Root Status Footer ──────────────────────────── */}
      <div
        className="p-3.5 m-3 rounded-2xl bg-[#F5F5F2] border space-y-2"
        style={{ borderColor: 'rgba(20, 20, 25, 0.08)' }}
      >
        <div className="flex items-center gap-2">
          <div className="w-6 h-6 rounded-lg bg-white border border-[#191A1D]/10 flex items-center justify-center text-[#7770E8]">
            <HardDrive size={13} />
          </div>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-semibold text-[#191A1D] truncate">
              {scanResult?.folder_name || (selectedFolder ? selectedFolder.split(/[/\\]/).pop() : 'No Folder Active')}
            </p>
            <p className="text-[10px] text-[#85858D] truncate font-mono">
              {scanning
                ? 'Scanning files...'
                : scanResult
                ? `${scanResult.summary.total_files.toLocaleString()} files indexed`
                : 'Ready to scan'}
            </p>
          </div>
        </div>
      </div>
    </aside>
  );
}
