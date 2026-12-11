import { useRef, useState } from 'react';
import { FolderOpen, FolderUp, Upload, RefreshCw } from 'lucide-react';
import { formatBytes } from '../../services/cloudApi';

/**
 * Phase 3 (cloud mode): the only way files reach the server. The user explicitly chooses
 * files (or a folder) with the browser picker or drops them here; nothing is read from the
 * computer otherwise. Folder picking keeps sub-folder paths for the organizer.
 */
export default function CloudFilePicker({
  onFiles,
  busy = false,
  allowFolder = false,
  accept,
  limits,
  title = 'Drag & drop files here, or choose files to upload',
  hint,
}) {
  const [isDragging, setIsDragging] = useState(false);
  const filesRef = useRef(null);
  const folderRef = useRef(null);

  const deliver = (fileList, { fromFolder = false } = {}) => {
    const files = Array.from(fileList || []).filter((f) => f && typeof f.size === 'number');
    if (files.length > 0) onFiles?.(files, { fromFolder });
  };

  const handleDrop = (event) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
    if (busy) return;
    deliver(event.dataTransfer?.files);
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        if (!isDragging) setIsDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setIsDragging(false);
      }}
      onDrop={handleDrop}
      data-testid="cloud-file-picker"
      className={`rounded-2xl border-2 border-dashed p-6 sm:p-7 text-center transition-all duration-150 ${
        isDragging
          ? 'border-[#7770E8] bg-[#7770E8]/[0.07] shadow-[0_0_0_4px_rgba(119,112,232,0.12)]'
          : 'border-[#191A1D]/[0.14] bg-white hover:border-[#7770E8]/50'
      }`}
    >
      <div className="w-12 h-12 rounded-2xl bg-[#7770E8]/12 border border-[#7770E8]/25 text-[#7770E8] flex items-center justify-center mx-auto mb-3">
        {busy ? <RefreshCw size={22} className="animate-spin" /> : <Upload size={22} />}
      </div>
      <h3 className="text-sm font-bold text-[#191A1D] font-display">{isDragging ? 'Drop to upload' : title}</h3>
      <p className="text-xs text-[#85858D] mt-1 max-w-lg mx-auto">
        {hint ||
          'Only the files you choose are uploaded. They are processed in a private, temporary workspace and deleted automatically.'}
        {limits && (
          <>
            {' '}
            Up to {formatBytes(limits.max_file_bytes)} per file and {formatBytes(limits.max_batch_bytes)} per batch.
          </>
        )}
      </p>

      <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
        <button
          type="button"
          onClick={() => filesRef.current?.click()}
          disabled={busy}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] transition-all cursor-pointer disabled:cursor-not-allowed"
        >
          <FolderOpen size={15} />
          Choose Files
        </button>
        {allowFolder && (
          <button
            type="button"
            onClick={() => folderRef.current?.click()}
            disabled={busy}
            className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-[#191A1D] text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50"
          >
            <FolderUp size={14} className="text-[#7770E8]" />
            Choose Folder
          </button>
        )}
      </div>

      <input
        ref={filesRef}
        type="file"
        multiple
        accept={accept}
        className="hidden"
        data-testid="cloud-file-input"
        onChange={(e) => {
          deliver(e.target.files);
          e.target.value = '';
        }}
      />
      {allowFolder && (
        <input
          ref={folderRef}
          type="file"
          multiple
          webkitdirectory=""
          directory=""
          className="hidden"
          data-testid="cloud-folder-input"
          onChange={(e) => {
            deliver(e.target.files, { fromFolder: true });
            e.target.value = '';
          }}
        />
      )}
    </div>
  );
}
