import { useMemo, useState } from 'react';
import { FileText, Folder, FolderMinus, PackageCheck } from 'lucide-react';
import { ErrorBanner } from '../cloudShared';
import {
  BatchBar,
  BatchPicker,
  BatchProgress,
  EmptyState,
  ExportResultCard,
  ExportReviewModal,
  FolderSupportNotice,
  Notice,
  PageHeader,
  SearchInput,
  SkippedNotice,
  StatCard,
} from './cloudOrganizerParts';
import { usePaged } from './cloudOrganizerHooks';
import { SCOPE_EMPTY, toggled, useCloudOrganizer } from './cloudOrganizerStore';
import SelectionToolbar from '../../motion/SelectionToolbar';

const PAGE_SIZE_EMPTY = 40;

function matches(item, q) {
  return !q || item.name.toLowerCase().includes(q) || item.path.toLowerCase().includes(q);
}

/**
 * Web Empty Section: zero-byte files and empty folders of the uploaded batch. Empty folders
 * can only be found when the browser reported the folder structure (directory picker or a
 * dropped folder); otherwise the page says so instead of claiming there are none.
 */
export default function CloudEmptySectionPage() {
  const { analysis, meta, stage, error, setError, selections, setSelection, exportingScope } = useCloudOrganizer();
  const [query, setQuery] = useState('');
  const [reviewing, setReviewing] = useState(false);
  const q = query.trim().toLowerCase();

  const emptyFiles = useMemo(() => analysis?.empty_items?.empty_files || [], [analysis]);
  const emptyFolders = useMemo(() => analysis?.empty_items?.empty_folders || [], [analysis]);
  const shownFiles = useMemo(() => emptyFiles.filter((e) => matches(e, q)), [emptyFiles, q]);
  const shownFolders = useMemo(() => emptyFolders.filter((e) => matches(e, q)), [emptyFolders, q]);
  const filesPage = usePaged(shownFiles, PAGE_SIZE_EMPTY, q);
  const foldersPage = usePaged(shownFolders, PAGE_SIZE_EMPTY, q);

  const foldersKnown = Boolean(meta?.foldersKnown) || emptyFolders.length > 0;
  const selected = selections.emptyFiles.size + selections.emptyFolders.size;
  const selectedNames = useMemo(
    () => [...selections.emptyFiles, ...selections.emptyFolders].slice(-3).map((p) => p.split('/').filter(Boolean).pop() || p),
    [selections.emptyFiles, selections.emptyFolders],
  );

  return (
    <div className="max-w-6xl mx-auto px-6 py-8 space-y-6 animate-fade-in" data-testid="cloud-empty-page">
      <PageHeader
        icon={FolderMinus}
        accent="text-teal-600"
        title="Empty Section"
        subtitle="Find zero-byte files and empty folders in a folder you choose, review them, and download the ones you approve. Nothing on your computer is deleted."
      />

      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      <SkippedNotice />

      {stage === 'idle' && (
        <>
          <FolderSupportNotice />
          <BatchPicker emphasis="folder" title="Choose or drop a folder to look for empty files and folders" />
        </>
      )}
      <BatchProgress />

      {analysis && stage !== 'restoring' && (
        <div className="space-y-6 animate-slide-up">
          <BatchBar />

          {!foldersKnown && (
            <Notice tone="warn" title="Empty folders could not be checked for this batch" testId="empty-folders-unknown">
              This batch was uploaded {meta?.source === 'files' ? 'as individual files' : "with the browser's folder upload"}, which does not tell
              TaskPilot about folders that contain no files. Empty files are listed below. To find empty folders, start a{' '}
              <strong>New batch</strong> and use <strong>Choose Folder</strong> in Chrome or Edge, or drag the folder onto the page.
            </Notice>
          )}

          <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
            <StatCard label="Empty Files" value={emptyFiles.length} tone="text-teal-700" />
            <StatCard label="Empty Folders" value={foldersKnown ? emptyFolders.length : 'Not checked'} tone="text-teal-700" />
            <StatCard label="Selected" value={selected} />
          </div>

          {emptyFiles.length === 0 && emptyFolders.length === 0 ? (
            <EmptyState title={foldersKnown ? 'No empty files or folders found.' : 'No empty files found.'}>
              {foldersKnown
                ? 'Every uploaded file has content and every folder holds something.'
                : 'Every uploaded file has content.'}
            </EmptyState>
          ) : (
            <>
              <div className="desk-card rounded-2xl p-5 flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-teal-300/60">
                <div>
                  <h4 className="text-sm font-bold text-[#191A1D] font-display">Empty Section — Zero-Byte Files &amp; Empty Folders</h4>
                  <p className="text-xs text-[#85858D] mt-0.5" data-testid="empty-selection-summary">
                    {selections.emptyFiles.size.toLocaleString()} of {emptyFiles.length.toLocaleString()} empty files and{' '}
                    {selections.emptyFolders.size.toLocaleString()} of {emptyFolders.length.toLocaleString()} empty folders selected. They go into{' '}
                    <code className="font-mono text-[#191A1D]">Empty Section/</code> in the ZIP.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setReviewing(true)}
                    disabled={selected === 0 || Boolean(exportingScope)}
                    className="flex items-center gap-2 px-4 py-2 rounded-xl bg-teal-600 hover:bg-teal-700 disabled:opacity-45 text-white text-xs font-bold cursor-pointer disabled:cursor-not-allowed"
                  >
                    <PackageCheck size={14} />
                    Review &amp; Export ({selected.toLocaleString()})
                  </button>
                  <button
                    type="button"
                    onClick={() => setSelection('emptyFiles', emptyFiles.map((e) => e.path))}
                    disabled={emptyFiles.length === 0}
                    className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] text-xs font-medium text-[#191A1D] cursor-pointer disabled:opacity-50"
                  >
                    All Empty Files
                  </button>
                  <button
                    type="button"
                    onClick={() => setSelection('emptyFolders', emptyFolders.map((e) => e.path))}
                    disabled={emptyFolders.length === 0}
                    className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] text-xs font-medium text-[#191A1D] cursor-pointer disabled:opacity-50"
                  >
                    All Empty Folders
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSelection('emptyFiles', []);
                      setSelection('emptyFolders', []);
                    }}
                    className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] text-xs font-medium text-[#85858D] cursor-pointer"
                  >
                    Clear
                  </button>
                  <SearchInput value={query} onChange={setQuery} placeholder="Search empty items..." />
                </div>
              </div>

              <ExportResultCard scope={SCOPE_EMPTY} readyLabel="Empty-items ZIP is ready" downloadLabel="Download empty-items ZIP" />

              <div className="desk-card rounded-2xl overflow-hidden">
                <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold text-[#191A1D]">
                  <span className="flex items-center gap-2">
                    <FileText size={14} className="text-teal-600" />
                    Empty Files ({shownFiles.length.toLocaleString()})
                  </span>
                  <span className="font-mono text-[11px] text-[#85858D]">0 B</span>
                </div>
                {shownFiles.length === 0 ? (
                  <div className="p-8 text-center text-xs text-[#85858D]">{emptyFiles.length === 0 ? 'No zero-byte files found.' : 'No empty files match your search.'}</div>
                ) : (
                  <>
                    <div className="divide-y divide-[#191A1D]/[0.06] max-h-72 overflow-y-auto" data-testid="empty-files-list">
                      {filesPage.rows.map((ef) => (
                        <label key={ef.path} className="p-3.5 flex items-start gap-3 text-xs hover:bg-[#F5F5F2]/70 cursor-pointer">
                          <input
                            type="checkbox"
                            aria-label={`Select empty file ${ef.path}`}
                            checked={selections.emptyFiles.has(ef.path)}
                            onChange={() => setSelection('emptyFiles', (s) => toggled(s, ef.path))}
                            className="w-4 h-4 mt-0.5 cursor-pointer"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="font-semibold text-[#191A1D] truncate">{ef.name}</div>
                            <div className="text-[11px] font-mono text-[#85858D] truncate">{ef.path}</div>
                          </div>
                        </label>
                      ))}
                    </div>
                    {filesPage.controls}
                  </>
                )}
              </div>

              {foldersKnown && (
                <div className="desk-card rounded-2xl overflow-hidden">
                  <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold text-[#191A1D]">
                    <span className="flex items-center gap-2">
                      <Folder size={14} className="text-teal-600" />
                      Empty Folders ({shownFolders.length.toLocaleString()})
                    </span>
                  </div>
                  {shownFolders.length === 0 ? (
                    <div className="p-8 text-center text-xs text-[#85858D]">
                      {emptyFolders.length === 0 ? 'No empty folders found.' : 'No empty folders match your search.'}
                    </div>
                  ) : (
                    <>
                      <div className="divide-y divide-[#191A1D]/[0.06] max-h-72 overflow-y-auto" data-testid="empty-folders-list">
                        {foldersPage.rows.map((ed) => (
                          <label key={ed.path} className="p-3.5 flex items-start gap-3 text-xs hover:bg-[#F5F5F2]/70 cursor-pointer">
                            <input
                              type="checkbox"
                              aria-label={`Select empty folder ${ed.path}`}
                              checked={selections.emptyFolders.has(ed.path)}
                              onChange={() => setSelection('emptyFolders', (s) => toggled(s, ed.path))}
                              className="w-4 h-4 mt-0.5 cursor-pointer"
                            />
                            <div className="min-w-0 flex-1">
                              <div className="font-semibold text-[#191A1D] truncate">
                                {ed.name}
                                {ed.empty_subfolder_count > 0 && (
                                  <span className="ml-2 text-[10px] font-normal text-[#85858D]">
                                    holds {ed.empty_subfolder_count} empty sub-folder{ed.empty_subfolder_count === 1 ? '' : 's'}
                                  </span>
                                )}
                              </div>
                              <div className="text-[11px] font-mono text-[#85858D] truncate">{ed.path}/</div>
                            </div>
                          </label>
                        ))}
                      </div>
                      {foldersPage.controls}
                    </>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {analysis && stage !== 'restoring' && !reviewing && (
        <SelectionToolbar
          count={selected}
          names={selectedNames}
          label="Selected empty items"
          onClear={() => {
            setSelection('emptyFiles', []);
            setSelection('emptyFolders', []);
          }}
        >
          <button
            type="button"
            onClick={() => setReviewing(true)}
            disabled={Boolean(exportingScope)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-teal-600 hover:bg-teal-700 disabled:opacity-50 text-white text-xs font-semibold cursor-pointer"
          >
            <PackageCheck size={13} />
            Review selection
          </button>
        </SelectionToolbar>
      )}

      {reviewing && (
        <ExportReviewModal
          scope={SCOPE_EMPTY}
          title="Confirm Empty-Items Export"
          confirmLabel={`Build empty-items ZIP (${selected.toLocaleString()})`}
          onClose={() => setReviewing(false)}
        />
      )}
    </div>
  );
}
