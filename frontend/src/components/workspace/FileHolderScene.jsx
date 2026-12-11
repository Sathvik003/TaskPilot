import { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import {
  X,
  FolderOpen,
  RefreshCw,
  Search,
  ChevronLeft,
  ChevronRight,
  Sparkles,
  FileText,
} from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import {
  DEMO_FOLDERS,
  DEMO_FILES,
  getCategoryStyle,
  formatBytes,
} from '../../utils/workspaceHelpers';
import FileHolder from './FileHolder';
import FileCard from './FileCard';
import FileDetailsPanel from './FileDetailsPanel';
import WorkspaceSummary from './WorkspaceSummary';

const FOLDER_PAGE_SIZE = 30;

/**
 * Normal interactive TaskPilot Dashboard:
 * - Workspace Root selector & quick scan trigger
 * - Always-visible 3D File Holder (never covered by drawers/tooltips)
 * - Dedicated non-overlapping Selected Folder Inspection Panel rendered cleanly below the holder
 * - Live Workspace Summary metrics and quick workflow launchers
 */
export default function FileHolderScene() {
  const {
    scanResult,
    scanning,
    scanSeconds,
    scanProgress,
    selectedFolder,
    setSelectedFolder,
    quickFolders,
    handleOpenPicker,
    openingPicker,
    handleScan,
    lastScanAt,
    sessionsList,
    inspectedFile,
    setInspectedFile,
    selectedCategoryBrowse,
    setSelectedCategoryBrowse,
    navigateToSection,
    cloudMode,
  } = useWorkspace();

  const [folderPage, setFolderPage] = useState(1);
  const categoryPanelRef = useRef(null);

  const holderCategories = useMemo(() => {
    const raw = scanResult?.summary?.categories || DEMO_FOLDERS;
    const nonEmpty = raw.filter((c) => c.count > 0);
    return nonEmpty.length > 0 ? nonEmpty : DEMO_FOLDERS;
  }, [scanResult]);

  // Pre-build quick lookup maps for real plan entry & duplicate membership (O(1) per inspected card)
  const planByPath = useMemo(() => {
    const map = new Map();
    if (scanResult?.organization_plan?.entries) {
      for (const e of scanResult.organization_plan.entries) {
        map.set(e.original_path, e);
      }
    }
    return map;
  }, [scanResult]);

  const dupGroupByPath = useMemo(() => {
    const map = new Map();
    if (scanResult?.duplicates?.groups) {
      for (const g of scanResult.duplicates.groups) {
        for (const f of g.files) {
          map.set(f.path, g);
        }
      }
    }
    return map;
  }, [scanResult]);

  const handleClosePreview = useCallback(() => {
    if (inspectedFile) {
      setInspectedFile(null);
      return;
    }
    if (selectedCategoryBrowse) {
      setSelectedCategoryBrowse(null);
    }
  }, [inspectedFile, selectedCategoryBrowse, setInspectedFile, setSelectedCategoryBrowse]);

  // Allow Escape to close an opened file preview or category inspection panel without interfering with inputs
  useEffect(() => {
    const onKeyDown = (e) => {
      const tag = document.activeElement?.tagName?.toLowerCase();
      if (
        tag === 'input' ||
        tag === 'textarea' ||
        tag === 'select' ||
        document.activeElement?.isContentEditable
      ) {
        return;
      }
      if (e.key === 'Escape') {
        handleClosePreview();
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleClosePreview]);

  // Category files and summary metadata for the currently selected folder
  const selectedCategoryMeta = useMemo(() => {
    if (!selectedCategoryBrowse) return null;
    return holderCategories.find((c) => c.category === selectedCategoryBrowse) || null;
  }, [holderCategories, selectedCategoryBrowse]);

  const browsedCategoryFiles = useMemo(() => {
    if (!selectedCategoryBrowse) return [];
    const source = scanResult?.files || DEMO_FILES;
    return source.filter((f) => f.category === selectedCategoryBrowse);
  }, [scanResult, selectedCategoryBrowse]);

  const pagedCategoryFiles = useMemo(() => {
    const start = (folderPage - 1) * FOLDER_PAGE_SIZE;
    return browsedCategoryFiles.slice(start, start + FOLDER_PAGE_SIZE);
  }, [browsedCategoryFiles, folderPage]);

  const highlightedCategory = selectedCategoryBrowse || inspectedFile?.category || null;
  const selectedCatStyle = selectedCategoryBrowse
    ? getCategoryStyle(selectedCategoryBrowse)
    : null;

  const computedTotalBytes = useMemo(
    () => browsedCategoryFiles.reduce((acc, f) => acc + (f.size_bytes || 0), 0),
    [browsedCategoryFiles],
  );

  return (
    <div className="px-4 sm:px-6 pt-5 pb-12 max-w-6xl mx-auto space-y-6">
      {/* ── Workspace Root & Live Scan Strip ──────────────────── */}
      {cloudMode ? (
        <div className="rounded-2xl bg-white border border-[#191A1D]/[0.09] px-4 py-3 flex flex-wrap items-center justify-between gap-3 shadow-xs">
          <span className="text-xs text-[#85858D]">
            Web workspace: upload a batch of files to organize, review duplicates and empty files, or convert formats.
          </span>
          <button
            type="button"
            onClick={() => navigateToSection('file-organizer')}
            className="inline-flex items-center gap-1.5 h-8 px-3.5 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] text-white text-xs font-semibold cursor-pointer"
          >
            <FolderOpen size={13} />
            Upload files
          </button>
        </div>
      ) : (
      <div className="rounded-2xl bg-white border border-[#191A1D]/[0.09] px-4 py-3 flex flex-col lg:flex-row lg:items-center justify-between gap-3 shadow-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-[#85858D] mr-1">
            Workspace Root:
          </span>
          {quickFolders.map((qf) => (
            <button
              key={qf.id}
              type="button"
              onClick={() => handleScan(qf.path)}
              disabled={scanning}
              className={`px-3 py-1.5 rounded-xl text-xs font-medium border transition-all cursor-pointer ${
                selectedFolder === qf.path
                  ? 'bg-[#7770E8] border-[#7770E8] text-white shadow-xs'
                  : 'bg-[#F5F5F2] border-[#191A1D]/[0.08] text-[#191A1D] hover:bg-[#EAEAE4]'
              }`}
            >
              {qf.name}
            </button>
          ))}
          <button
            type="button"
            onClick={handleOpenPicker}
            disabled={openingPicker || scanning}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.12] text-xs font-semibold text-[#191A1D] transition-colors cursor-pointer"
          >
            <FolderOpen size={13} className="text-[#7770E8]" />
            {openingPicker ? 'Selecting...' : 'Browse...'}
          </button>
        </div>

        <div className="flex items-center gap-2">
          <input
            type="text"
            value={selectedFolder}
            onChange={(e) => setSelectedFolder(e.target.value)}
            placeholder="Paste folder path or select a quick folder..."
            className="flex-1 lg:w-64 h-8 px-3 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.09] text-[11px] font-mono text-[#191A1D] placeholder-[#85858D] outline-none focus:bg-white focus:border-[#7770E8]"
          />
          <button
            type="button"
            onClick={() => handleScan()}
            disabled={scanning || !selectedFolder.trim()}
            className="inline-flex items-center gap-1.5 h-8 px-3.5 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] disabled:opacity-45 text-white text-xs font-semibold transition-colors cursor-pointer disabled:cursor-not-allowed"
          >
            {scanning ? <RefreshCw size={13} className="animate-spin" /> : <Search size={13} />}
            {scanning ? `${scanSeconds}s` : 'Scan'}
          </button>
        </div>
      </div>
      )}

      {scanning && (
        <div className="px-4 py-3 rounded-2xl bg-white border border-[#7770E8]/30 flex flex-wrap items-center justify-between gap-2 text-xs shadow-sm animate-fade-in">
          <div className="flex items-center gap-2.5">
            <RefreshCw size={15} className="animate-spin text-[#7770E8]" />
            <span className="font-semibold text-[#191A1D]">
              {scanProgress?.phase_label || 'Scanning directory safely...'}
            </span>
          </div>
          <div className="flex items-center gap-3 font-mono text-[11px] text-[#85858D]">
            <span>Files: {(scanProgress?.files_discovered || 0).toLocaleString()}</span>
            <span>Folders: {(scanProgress?.folders_discovered || 0).toLocaleString()}</span>
            <span>{scanSeconds}s</span>
          </div>
        </div>
      )}

      {/* ── Static Interactive Physical File Holder Card ─────────── */}
      <section className="relative rounded-3xl bg-gradient-to-b from-[#FAF9F6] to-[#F0EFEA] border border-[#191A1D]/[0.08] shadow-[inset_0_1px_0_rgba(255,255,255,0.9)] px-4 sm:px-6 py-6 space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-bold tracking-tight text-[#191A1D] font-display">
              Workspace Holder
            </h2>
            <p className="text-xs text-[#85858D] mt-0.5">
              {scanResult
                ? `${scanResult.summary.total_files.toLocaleString()} indexed files in ${scanResult.folder_name} · Click any folder to inspect contents below`
                : 'Select a folder above to scan real files, or click any folder below to inspect.'}
            </p>
          </div>
          {!scanResult && (
            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-[#7770E8]/10 border border-[#7770E8]/20 text-[#5E56D6] text-[10px] font-semibold">
              <Sparkles size={11} />
              Preview Layout
            </span>
          )}
        </div>

        {/* Full 3D File Holder Visualization (always completely unobstructed) */}
        <div className="relative flex items-center justify-center py-2">
          <FileHolder
            categories={holderCategories}
            highlightedCategory={highlightedCategory}
            activeOpeningCategory={inspectedFile?.category || null}
            organizationPhase={false}
            scale={0.96}
            onSelectFolder={(cat) => {
              setFolderPage(1);
              setSelectedCategoryBrowse(
                selectedCategoryBrowse === cat.category ? null : cat.category,
              );
            }}
          />
        </div>

        {/* Dedicated Below-Holder Category Inspection Panel (never overlaps other folders) */}
        {selectedCategoryBrowse && selectedCatStyle && (
          <div
            ref={categoryPanelRef}
            className="w-full rounded-2xl bg-white border border-[#191A1D]/[0.1] shadow-[0_14px_34px_-16px_rgba(20,20,25,0.16)] overflow-hidden animate-fade-in"
          >
            {/* Category Color Accent Bar */}
            <div
              className="h-1.5 w-full"
              style={{ backgroundColor: selectedCatStyle.folderColor }}
            />

            <div className="p-4 sm:p-5 space-y-4">
              {/* Panel Header */}
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-[#191A1D]/[0.08]">
                <div className="flex items-center gap-3 min-w-0">
                  <div
                    className="w-9 h-9 rounded-xl flex items-center justify-center flex-shrink-0"
                    style={{
                      backgroundColor: selectedCatStyle.badgeBg,
                      color: selectedCatStyle.badgeText,
                    }}
                  >
                    {selectedCatStyle.icon ? (
                      <selectedCatStyle.icon size={17} />
                    ) : (
                      <FileText size={17} />
                    )}
                  </div>
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-sm font-bold text-[#191A1D] font-display">
                        {selectedCategoryBrowse}
                      </h3>
                      <span
                        className="px-2 py-0.5 rounded-full text-[10px] font-semibold"
                        style={{
                          backgroundColor: selectedCatStyle.badgeBg,
                          color: selectedCatStyle.badgeText,
                        }}
                      >
                        {selectedCatStyle.shortLabel}
                      </span>
                    </div>
                    <p className="text-[11px] text-[#85858D] mt-0.5">
                      {(selectedCategoryMeta?.count ?? browsedCategoryFiles.length).toLocaleString()}{' '}
                      {(selectedCategoryMeta?.count ?? browsedCategoryFiles.length) === 1
                        ? 'item'
                        : 'items'}
                      {' · '}
                      {selectedCategoryMeta?.total_size_formatted || formatBytes(computedTotalBytes)}
                      {!scanResult && ' (sample items shown before live scan)'}
                    </p>
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => setSelectedCategoryBrowse(null)}
                  aria-label="Close folder details"
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.08] text-xs font-semibold text-[#5A5B63] hover:text-[#191A1D] transition-colors cursor-pointer"
                >
                  <X size={13} />
                  Close
                </button>
              </div>

              {/* Files Grid */}
              {pagedCategoryFiles.length === 0 ? (
                <div className="py-8 text-center text-xs text-[#85858D]">
                  No indexed files available to preview in this category.
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 max-h-[340px] overflow-y-auto pr-1">
                  {pagedCategoryFiles.map((f) => {
                    const isFileActive = inspectedFile?.path === f.path;
                    return (
                      <button
                        key={f.path}
                        type="button"
                        onClick={() => setInspectedFile(f)}
                        className={`p-3 rounded-xl border text-left flex items-center justify-between gap-2.5 transition-all cursor-pointer ${
                          isFileActive
                            ? 'bg-[#7770E8]/[0.08] border-[#7770E8]/45 shadow-xs'
                            : 'bg-[#FAF9F6] hover:bg-[#F5F5F2] border-[#191A1D]/[0.08]'
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="text-xs font-semibold text-[#191A1D] truncate">
                            {f.name}
                          </div>
                          <div className="text-[10px] font-mono text-[#85858D] truncate mt-0.5">
                            {f.path}
                          </div>
                        </div>
                        <span className="px-2 py-0.5 rounded-md bg-white border border-[#191A1D]/[0.07] text-[10px] font-mono text-[#5A5B63] flex-shrink-0">
                          {f.size_formatted}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}

              {/* Pagination Footer */}
              {browsedCategoryFiles.length > FOLDER_PAGE_SIZE && (
                <div className="pt-3 border-t border-[#191A1D]/[0.08] flex items-center justify-between text-[11px] text-[#85858D]">
                  <span>
                    Showing {(folderPage - 1) * FOLDER_PAGE_SIZE + 1}–
                    {Math.min(folderPage * FOLDER_PAGE_SIZE, browsedCategoryFiles.length)} of{' '}
                    {browsedCategoryFiles.length.toLocaleString()}
                  </span>
                  <div className="flex items-center gap-1.5">
                    <span className="mr-1 font-mono">
                      Page {folderPage} / {Math.ceil(browsedCategoryFiles.length / FOLDER_PAGE_SIZE)}
                    </span>
                    <button
                      type="button"
                      disabled={folderPage === 1}
                      onClick={() => setFolderPage((p) => Math.max(1, p - 1))}
                      className="p-1.5 rounded-lg bg-white border border-[#191A1D]/10 disabled:opacity-35 cursor-pointer"
                    >
                      <ChevronLeft size={13} />
                    </button>
                    <button
                      type="button"
                      disabled={folderPage * FOLDER_PAGE_SIZE >= browsedCategoryFiles.length}
                      onClick={() => setFolderPage((p) => p + 1)}
                      className="p-1.5 rounded-lg bg-white border border-[#191A1D]/10 disabled:opacity-35 cursor-pointer"
                    >
                      <ChevronRight size={13} />
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {/* Click-to-inspect Individual File Card + Details (rendered below holder cleanly) */}
        {inspectedFile && (
          <div className="w-full pt-2 flex flex-col lg:flex-row items-center justify-center gap-6 animate-fade-in">
            <FileCard
              file={inspectedFile}
              emergeProgress={1}
              openProgress={1}
              exitProgress={0}
              isSelected
              onClick={() => setInspectedFile(inspectedFile)}
            />
            <div className="w-full max-w-md">
              <FileDetailsPanel
                file={inspectedFile}
                planEntry={planByPath.get(inspectedFile.path) || null}
                duplicateGroup={dupGroupByPath.get(inspectedFile.path) || null}
                onHighlightCategory={(cat) => {
                  setFolderPage(1);
                  setSelectedCategoryBrowse(cat);
                }}
                onClose={() => setInspectedFile(null)}
                compact
              />
            </div>
          </div>
        )}
      </section>

      {/* ── Live Workspace Summary & Quick Workflows ──────────── */}
      <WorkspaceSummary
        scanResult={scanResult}
        lastScanAt={lastScanAt}
        sessionsList={sessionsList}
        onOpenOrganizer={() => navigateToSection('file-organizer', 'preview')}
        onOpenDuplicates={() => navigateToSection('duplicate-review', 'duplicates')}
        onOpenEmptyFiles={() => navigateToSection('empty-section', 'empty')}
        onOpenHistory={() => navigateToSection('scan-history')}
        onScanNow={handleOpenPicker}
      />
    </div>
  );
}
