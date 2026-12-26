import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  FileText,
  FolderOpen,
  FolderUp,
  History,
  Info,
  PackageCheck,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { cloudApi, formatBytes } from '../../../services/cloudApi';
import {
  batchFromFiles,
  batchFromFolderInput,
  captureDrop,
  pickDirectory,
  readDrop,
  SOURCE_DIRECTORY_PICKER,
  SOURCE_DROP,
  SOURCE_FILES,
  SOURCE_FOLDER_INPUT,
  supportsDirectoryPicker,
} from '../../../services/browserFolders';
import { usePaged, useSectionNavigation } from './cloudOrganizerHooks';
import { getCategoryStyle } from '../../../utils/workspaceHelpers';
import { DownloadLink, ErrorBanner, ProgressCard } from '../cloudShared';
import { uploadDetail } from '../cloudHelpers';
import { selectionCount, useCloudOrganizer } from './cloudOrganizerStore';
import AnimatedNumber from '../../motion/AnimatedNumber';
import HoldToConfirmButton from '../../motion/HoldToConfirmButton';
import { burst } from '../../motion/particleBurst';
import { useSpotlight } from '../../motion/pointerEffects';

export function PageHeader({ icon: Icon, accent = 'text-[#7770E8]', title, subtitle, children }) {
  return (
    <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
      <div className="flex items-center gap-3 min-w-0">
        <div className={`w-10 h-10 rounded-xl bg-white border border-[#191A1D]/[0.1] flex items-center justify-center ${accent} flex-shrink-0`}>
          <Icon size={19} />
        </div>
        <div className="min-w-0">
          <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">{title}</h2>
          <p className="text-sm text-[#85858D]">{subtitle}</p>
        </div>
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export function StatCard({ label, value, tone = 'text-[#191A1D]', mono = false }) {
  return (
    <div className="desk-card p-4 rounded-xl">
      <div className="text-xs text-[#85858D] mb-1">{label}</div>
      <div className={`text-xl font-bold ${mono ? 'font-mono' : 'font-display'} ${tone}`}>
        {/* Numbers count to their new value (interaction 3); text values show as they are. */}
        {typeof value === 'number' ? <AnimatedNumber value={value} /> : value}
      </div>
    </div>
  );
}

export function SearchInput({ value, onChange, placeholder, label }) {
  return (
    <div className="relative flex items-center">
      <Search size={13} className="absolute left-3 text-[#85858D]" />
      <input
        type="search"
        aria-label={label || placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="w-52 bg-[#F5F5F2] border border-[#191A1D]/[0.1] rounded-xl pl-8 pr-3 py-1.5 text-xs text-[#191A1D] outline-none focus:bg-white focus:border-[#7770E8]"
      />
    </div>
  );
}

export function EmptyState({ icon: Icon = CheckCircle2, title, children }) {
  return (
    <div className="desk-card p-10 rounded-2xl text-center space-y-2">
      <div className="w-11 h-11 rounded-xl bg-emerald-50 border border-emerald-200 flex items-center justify-center mx-auto text-emerald-600">
        <Icon size={20} />
      </div>
      <h4 className="text-sm font-bold text-[#191A1D] font-display">{title}</h4>
      {children && <p className="text-xs text-[#85858D] max-w-md mx-auto">{children}</p>}
    </div>
  );
}

export function Notice({ tone = 'info', title, children, testId }) {
  const tones = {
    info: 'bg-[#7770E8]/[0.06] border-[#7770E8]/25 text-[#3F3A8C]',
    warn: 'bg-amber-50 border-amber-200 text-amber-900',
  };
  return (
    <div className={`flex items-start gap-2.5 px-4 py-3 rounded-xl border text-xs ${tones[tone]}`} data-testid={testId}>
      {tone === 'warn' ? <AlertTriangle size={15} className="flex-shrink-0 mt-0.5" /> : <Info size={15} className="flex-shrink-0 mt-0.5" />}
      <div className="space-y-1">
        {title && <p className="font-semibold">{title}</p>}
        <div className="leading-relaxed">{children}</div>
      </div>
    </div>
  );
}

const SOURCE_LABEL = {
  [SOURCE_FILES]: 'Chosen files',
  [SOURCE_FOLDER_INPUT]: 'Chosen folder',
  [SOURCE_DIRECTORY_PICKER]: 'Chosen folder',
  [SOURCE_DROP]: 'Dropped items',
};

/**
 * Starts a batch. Files, a folder (directory picker where the browser has one, otherwise the
 * folder input) or a drop. Only what the user picks is read, and nothing is ever changed on
 * the computer.
 */
export function BatchPicker({ emphasis = 'files', title, hint }) {
  const { startBatch, limits, setError } = useCloudOrganizer();
  const [dragging, setDragging] = useState(false);
  const [reading, setReading] = useState(false);
  const filesRef = useRef(null);
  const folderRef = useRef(null);
  const zoneRef = useRef(null);
  useSpotlight(zoneRef); // a soft light follows the mouse across the drop zone (interaction 6)
  const canPickDirectory = supportsDirectoryPicker();

  const run = async (read) => {
    setReading(true);
    try {
      const batch = await read();
      if (batch) await startBatch(batch);
    } catch (err) {
      setError(err?.message || 'The selection could not be read.');
    } finally {
      setReading(false);
    }
  };

  const chooseFolder = () => {
    if (canPickDirectory) run(pickDirectory);
    else folderRef.current?.click();
  };

  const onDrop = (event) => {
    event.preventDefault();
    event.stopPropagation();
    setDragging(false);
    if (reading) return;
    const captured = captureDrop(event.dataTransfer); // synchronously, before the event ends
    run(() => readDrop(captured));
  };

  const folderFirst = emphasis === 'folder';
  const primary = 'inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] transition-all cursor-pointer disabled:cursor-not-allowed';
  const secondary = 'inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-[#191A1D] text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50';

  const filesButton = (
    <button key="files" type="button" onClick={() => filesRef.current?.click()} disabled={reading} className={folderFirst ? secondary : primary}>
      <FolderOpen size={15} className={folderFirst ? 'text-[#7770E8]' : ''} />
      Choose Files
    </button>
  );
  const folderButton = (
    <button key="folder" type="button" onClick={chooseFolder} disabled={reading} className={folderFirst ? primary : secondary}>
      <FolderUp size={15} className={folderFirst ? '' : 'text-[#7770E8]'} />
      Choose Folder
    </button>
  );

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        if (!dragging) setDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setDragging(false);
      }}
      onDrop={onDrop}
      ref={zoneRef}
      data-testid="cloud-batch-picker"
      className={`tp-spotlight relative rounded-2xl border-2 border-dashed p-6 sm:p-7 text-center transition-all duration-150 ${
        dragging ? 'border-[#7770E8] bg-[#7770E8]/[0.07]' : 'border-[#191A1D]/[0.14] bg-white hover:border-[#7770E8]/50'
      }`}
    >
      <div className="w-12 h-12 rounded-2xl bg-[#7770E8]/12 border border-[#7770E8]/25 text-[#7770E8] flex items-center justify-center mx-auto mb-3">
        {reading ? <RefreshCw size={22} className="animate-spin" /> : <Upload size={22} />}
      </div>
      <h3 className="text-sm font-bold text-[#191A1D] font-display">{dragging ? 'Drop to upload' : reading ? 'Reading your selection...' : title}</h3>
      <p className="text-xs text-[#85858D] mt-1 max-w-lg mx-auto">
        {hint ||
          'Only what you choose is uploaded, to a private, temporary workspace that is deleted automatically. Nothing on your computer is moved, changed or deleted.'}{' '}
        Up to {formatBytes(limits.max_file_bytes)} per file and {formatBytes(limits.max_batch_bytes)} per batch.
      </p>
      <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">{folderFirst ? [folderButton, filesButton] : [filesButton, folderButton]}</div>

      <input
        ref={filesRef}
        type="file"
        multiple
        className="hidden"
        data-testid="cloud-file-input"
        onChange={(e) => {
          const batch = batchFromFiles(e.target.files);
          e.target.value = '';
          if (batch.entries.length) run(async () => batch);
        }}
      />
      <input
        ref={folderRef}
        type="file"
        multiple
        webkitdirectory=""
        directory=""
        className="hidden"
        data-testid="cloud-folder-input"
        onChange={(e) => {
          const batch = batchFromFolderInput(e.target.files);
          e.target.value = '';
          if (batch.entries.length) run(async () => batch);
        }}
      />
    </div>
  );
}

/** What this browser can tell about folders, said plainly. */
export function FolderSupportNotice() {
  const canPick = supportsDirectoryPicker();
  return (
    <Notice title="How the browser shares folders" testId="folder-support-notice">
      {canPick ? (
        <>
          This browser can open a folder with <strong>Choose Folder</strong>, which lists every sub-folder, so empty
          folders can be found. Dragging a folder onto this page works too.
        </>
      ) : (
        <>
          This browser's <strong>Choose Folder</strong> only reports folders that contain files, so empty folders
          cannot be found that way. <strong>Drag the folder onto this page</strong> instead, or use Chrome or Edge.
        </>
      )}{' '}
      Files chosen with <strong>Choose Files</strong> carry no folder information at all. Empty (0-byte) files are
      found either way.
    </Notice>
  );
}

export function BatchProgress() {
  const { stage, job, uploadProgress, exportingScope, recheck, closeBatch } = useCloudOrganizer();
  if (stage === 'restoring') return <ProgressCard label="Opening your batch..." />;
  if (stage === 'uploading') {
    return (
      <ProgressCard
        label="Step 1 of 3 · Uploading files..."
        pct={uploadProgress?.totalBytes ? (100 * uploadProgress.sentBytes) / uploadProgress.totalBytes : 0}
        detail={uploadDetail(uploadProgress)}
      />
    );
  }
  if (stage === 'folders') return <ProgressCard label="Step 2 of 3 · Recording the folder structure..." />;
  if (stage === 'analyzing') {
    return <ProgressCard label={`Step 3 of 3 · ${job?.phase_label || 'Analyzing files...'}`} pct={job?.progress_pct ?? null} />;
  }
  if (stage === 'exporting' && !exportingScope) {
    return <ProgressCard label={job?.phase_label || 'Building a ZIP...'} pct={job?.progress_pct ?? null} />;
  }
  if (stage === 'failed') {
    return (
      <div className="desk-card rounded-2xl p-5 flex flex-wrap items-center gap-3" data-testid="cloud-batch-failed">
        <AlertTriangle size={18} className="text-amber-600" />
        <p className="flex-1 min-w-[220px] text-xs text-[#191A1D]">This batch did not finish. Check again, or start over with a new batch.</p>
        <button type="button" onClick={recheck} className="px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-xs font-semibold cursor-pointer">
          Check again
        </button>
        <button type="button" onClick={closeBatch} className="px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-xs font-semibold cursor-pointer">
          Start over
        </button>
      </div>
    );
  }
  return null;
}

export function SkippedNotice() {
  const { skipped } = useCloudOrganizer();
  if (!skipped?.length) return null;
  return (
    <Notice tone="warn" title={`${skipped.length} file${skipped.length === 1 ? ' was' : 's were'} not uploaded`} testId="cloud-skipped-files">
      <ul className="space-y-0.5">
        {skipped.slice(0, 8).map((s) => (
          <li key={s.name}>
            <span className="font-mono">{s.name}</span>: {s.reason}
          </li>
        ))}
        {skipped.length > 8 && <li>and {skipped.length - 8} more.</li>}
      </ul>
    </Notice>
  );
}

/** The open batch: where it came from, how long it is kept, and how to leave it. */
export function BatchBar() {
  const { job, meta, analysis, closeBatch, deleteBatch, stage } = useCloudOrganizer();
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState(null);
  if (!job) return null;
  const expires = job.expires_at ? new Date(job.expires_at) : null;
  const files = analysis?.summary?.total_files ?? job.file_count;
  const busy = stage === 'exporting' || stage === 'uploading' || stage === 'analyzing';

  const remove = async () => {
    setDeleting(true);
    setDeleteError(null);
    try {
      await deleteBatch();
    } catch (err) {
      setDeleteError(err.message);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="rounded-2xl bg-white border border-[#191A1D]/[0.09] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3 shadow-xs" data-testid="cloud-batch-bar">
      <div className="min-w-0">
        <div className="text-[11px] font-semibold uppercase tracking-wider text-[#85858D]">
          Uploaded batch{meta?.source ? ` · ${SOURCE_LABEL[meta.source] || ''}` : ''}
        </div>
        <div className="text-xs font-semibold text-[#191A1D] truncate mt-0.5">
          {meta?.rootName ? <span className="font-mono">{meta.rootName}</span> : 'Your uploaded files'} · {Number(files || 0).toLocaleString()} files
          {expires && (
            <span className="font-normal text-[#85858D] inline-flex items-center gap-1 ml-2">
              <Clock size={12} /> deleted automatically at {expires.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
            </span>
          )}
        </div>
        {deleteError && <div className="text-[11px] text-red-700 mt-1">{deleteError}</div>}
      </div>
      <div className="flex items-center gap-2 flex-shrink-0">
        <button
          type="button"
          onClick={closeBatch}
          disabled={busy}
          className="px-3 py-1.5 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] cursor-pointer disabled:opacity-50"
        >
          New batch
        </button>
        {job.files_available && (
          <HoldToConfirmButton
            onConfirm={remove}
            disabled={deleting || busy}
            aria-label="Delete uploaded files (press and hold)"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white hover:bg-red-50 border border-[#191A1D]/[0.12] text-xs font-semibold text-red-700 cursor-pointer disabled:opacity-50"
          >
            <Trash2 size={13} />
            {deleting ? 'Deleting...' : 'Delete uploaded files'}
          </HoldToConfirmButton>
        )}
      </div>
    </div>
  );
}

/** A page's own ZIP: its progress, its failure, or its download. */
export function ExportResultCard({ scope, readyLabel, downloadLabel }) {
  const { job, exportFor, exportingScope, exportErrors } = useCloudOrganizer();
  const result = exportFor(scope);
  const iconRef = useRef(null);
  const burstFor = useRef(null);
  const readyFile = exportingScope !== scope && !exportErrors[scope] ? result?.file?.file_id || result?.file?.name || null : null;
  useEffect(() => {
    // One particle burst when this page's ZIP is ready (interaction 22).
    if (!readyFile || burstFor.current === readyFile) return;
    burstFor.current = readyFile;
    burst(iconRef.current);
  }, [readyFile]);
  if (exportingScope === scope) return <ProgressCard label={job?.phase_label || 'Building your ZIP...'} pct={job?.progress_pct ?? null} />;
  if (exportErrors[scope]) return <ErrorBanner message={exportErrors[scope]} />;
  if (!result) return null;
  const s = result.summary;
  const parts = [];
  if (s.organized) parts.push(`${s.organized} organized`);
  if (s.duplicates) parts.push(`${s.duplicates} duplicate cop${s.duplicates === 1 ? 'y' : 'ies'}`);
  if (s.empty_files) parts.push(`${s.empty_files} empty file${s.empty_files === 1 ? '' : 's'}`);
  if (s.empty_folders) parts.push(`${s.empty_folders} empty folder${s.empty_folders === 1 ? '' : 's'}`);
  return (
    <div className="desk-card rounded-2xl p-5 flex flex-wrap items-center gap-3" data-testid={`cloud-export-result-${scope}`}>
      <span ref={iconRef} className="inline-flex">
        <CheckCircle2 size={18} className="text-emerald-600" />
      </span>
      <p className="flex-1 min-w-[220px] text-xs text-[#191A1D]">
        {readyLabel}
        {parts.length > 0 && ` · ${parts.join(', ')}`}. It includes a list of every item and where it came from.
      </p>
      <DownloadLink jobId={job.job_id} file={result.file} label={downloadLabel} />
    </div>
  );
}

const ACTION_LABEL = {
  organize: 'Organize',
  duplicate: 'Duplicate copy',
  empty_file: 'Empty file',
  empty_folder: 'Empty folder',
};

/**
 * Confirmation before a page builds its ZIP. The list comes from the server's preview of
 * exactly this selection; confirming exports that same selection, nothing else.
 */
export function ExportReviewModal({ scope, title, confirmLabel, onClose }) {
  const { previewExport, runExport, selections } = useCloudOrganizer();
  const [state, setState] = useState({ loading: true, preview: null, request: null, error: null });
  const [snapshot] = useState(selections);

  useEffect(() => {
    let active = true;
    previewExport(scope)
      .then(({ preview, request }) => active && setState({ loading: false, preview, request, error: null }))
      .catch((err) => active && setState({ loading: false, preview: null, request: null, error: err.message }));
    return () => {
      active = false;
    };
    // The preview is of the selection at the moment the dialog opened.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const rows = state.preview ? [...state.preview.entries, ...state.preview.folders] : [];
  const { rows: paged, controls } = usePaged(rows, 50, state.preview ? 'ready' : 'loading');
  const count = selectionCount(scope, snapshot);

  const confirm = () => {
    const request = state.request;
    onClose();
    runExport(scope, request);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-xs">
      <div role="dialog" aria-modal="true" aria-label={title} className="bg-white border border-[#191A1D]/15 rounded-2xl max-w-2xl w-full p-6 shadow-2xl space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-base font-bold text-[#191A1D] font-display">{title}</h3>
          <button type="button" onClick={onClose} aria-label="Close" className="p-1 rounded-lg hover:bg-[#F5F5F2] text-[#85858D] cursor-pointer">
            <X size={16} />
          </button>
        </div>

        {state.loading && (
          <p className="text-xs text-[#85858D] flex items-center gap-2">
            <RefreshCw size={13} className="animate-spin" /> Checking {count.toLocaleString()} selected item{count === 1 ? '' : 's'}...
          </p>
        )}
        {state.error && <ErrorBanner message={state.error} />}

        {state.preview && (
          <>
            <div className="p-3.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.08] text-xs text-[#5A5B63] space-y-1">
              <p>
                <strong className="text-[#191A1D]">{state.preview.zip_name}</strong> will contain{' '}
                <strong className="text-[#191A1D]">{state.preview.file_count.toLocaleString()}</strong> file
                {state.preview.file_count === 1 ? '' : 's'}
                {state.preview.folder_count > 0 && (
                  <>
                    {' '}and <strong className="text-[#191A1D]">{state.preview.folder_count.toLocaleString()}</strong> empty folder
                    {state.preview.folder_count === 1 ? '' : 's'}
                  </>
                )}{' '}
                ({formatBytes(state.preview.total_bytes)}), plus a list of every item.
              </p>
              <p className="flex items-center gap-1.5">
                <ShieldCheck size={13} className="text-emerald-600" />
                Only the items below are included. Nothing on your computer is moved, changed or deleted.
              </p>
            </div>
            <div className="rounded-xl border border-[#191A1D]/[0.08] overflow-hidden">
              <div className="max-h-72 overflow-y-auto divide-y divide-[#191A1D]/[0.06]" data-testid="export-preview-list">
                {paged.map((row) => (
                  <div key={`${row.action}:${row.original_path}`} className="px-3.5 py-2.5 text-xs flex items-center gap-3">
                    <span className="w-24 flex-shrink-0 text-[10px] font-semibold uppercase tracking-wide text-[#85858D]">
                      {ACTION_LABEL[row.action] || row.action}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 font-mono text-[11px] min-w-0">
                        <span className="truncate text-[#191A1D]">{row.original_path}</span>
                        <ArrowRight size={11} className="flex-shrink-0 text-[#85858D]" />
                        <span className="truncate text-[#5E56D6]">{row.zip_path}</span>
                      </div>
                      {row.note && <div className="text-[11px] text-[#85858D] truncate">{row.note}</div>}
                    </div>
                    {row.size_bytes !== undefined && <span className="font-mono text-[11px] text-[#85858D]">{formatBytes(row.size_bytes)}</span>}
                  </div>
                ))}
              </div>
              {controls}
            </div>
          </>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#191A1D] cursor-pointer">
            Cancel
          </button>
          <button
            type="button"
            onClick={confirm}
            disabled={!state.preview}
            className="inline-flex items-center gap-2 px-5 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-45 text-white text-xs font-bold cursor-pointer disabled:cursor-not-allowed"
          >
            <PackageCheck size={14} />
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Details of an uploaded file (web): no opening or converting of local files. */
export function CloudFileDetails({ file, onClose }) {
  const style = getCategoryStyle(file.category);
  const Icon = style.icon || FileText;
  return (
    <div className="desk-card rounded-2xl p-4 space-y-3 shadow-2xl bg-white" role="dialog" aria-label={`Details of ${file.name}`}>
      <div className="flex items-start gap-3">
        <div className="w-9 h-9 rounded-xl flex items-center justify-center flex-shrink-0" style={{ backgroundColor: style.badgeBg, color: style.badgeText }}>
          <Icon size={17} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-bold text-[#191A1D] truncate">{file.name}</div>
          <div className="text-[11px] font-mono text-[#85858D] break-all">{file.path}</div>
        </div>
        <button type="button" onClick={onClose} aria-label="Close details" className="p-1 rounded-lg hover:bg-[#F5F5F2] text-[#85858D] cursor-pointer">
          <X size={15} />
        </button>
      </div>
      <dl className="grid grid-cols-2 gap-2 text-xs">
        <div className="p-2.5 rounded-xl bg-[#F5F5F2]">
          <dt className="text-[10px] uppercase tracking-wide text-[#85858D]">Category</dt>
          <dd className="font-semibold text-[#191A1D]">{file.category}</dd>
        </div>
        <div className="p-2.5 rounded-xl bg-[#F5F5F2]">
          <dt className="text-[10px] uppercase tracking-wide text-[#85858D]">Size</dt>
          <dd className="font-semibold font-mono text-[#191A1D]">{file.size_formatted}</dd>
        </div>
        <div className="p-2.5 rounded-xl bg-[#F5F5F2]">
          <dt className="text-[10px] uppercase tracking-wide text-[#85858D]">Type</dt>
          <dd className="font-semibold font-mono text-[#191A1D]">{file.extension || '—'}</dd>
        </div>
        <div className="p-2.5 rounded-xl bg-[#F5F5F2]">
          <dt className="text-[10px] uppercase tracking-wide text-[#85858D]">Organizable</dt>
          <dd className="font-semibold text-[#191A1D]">{file.can_organize === false ? 'No' : 'Yes'}</dd>
        </div>
      </dl>
      {file.organization_exclusion_reason && <p className="text-[11px] text-amber-800">{file.organization_exclusion_reason}</p>}
    </div>
  );
}

/** Earlier organizer batches of this user that can still be opened. */
export function RecentBatches() {
  const { openBatch, job } = useCloudOrganizer();
  const navigate = useSectionNavigation();
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let active = true;
    cloudApi
      .listJobs('organizer')
      .then((list) => active && setRows((list || []).filter((j) => j.kind === 'organizer')))
      .catch((err) => {
        if (!active) return;
        setError(err.message);
        setRows([]);
      });
    return () => {
      active = false;
    };
  }, [job?.job_id]);

  const openable = (rows || []).filter((j) => j.files_available && j.result?.analysis && j.job_id !== job?.job_id);
  if (!error && openable.length === 0) return null;

  return (
    <div className="desk-card rounded-2xl overflow-hidden" data-testid="cloud-recent-batches">
      <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold text-[#191A1D]">
        <span className="flex items-center gap-2">
          <History size={14} className="text-[#7770E8]" />
          Recent batches
        </span>
        {navigate && (
          <button type="button" onClick={() => navigate('scan-history')} className="text-[11px] font-semibold text-[#5E56D6] hover:underline cursor-pointer">
            All history
          </button>
        )}
      </div>
      {error && <div className="p-4 text-xs text-red-700">{error}</div>}
      <div className="divide-y divide-[#191A1D]/[0.06]">
        {openable.slice(0, 5).map((j) => (
          <div key={j.job_id} className="px-4 py-3 flex items-center justify-between gap-3 text-xs">
            <div className="min-w-0">
              <div className="font-semibold text-[#191A1D]">
                {Number(j.file_count || 0).toLocaleString()} files · {formatBytes(j.total_bytes)}
              </div>
              <div className="text-[11px] text-[#85858D]">
                {j.created_at ? new Date(j.created_at).toLocaleString() : ''} · {j.phase_label || j.status}
              </div>
            </div>
            <button
              type="button"
              onClick={() => openBatch(j.job_id)}
              className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] cursor-pointer"
            >
              Open
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

