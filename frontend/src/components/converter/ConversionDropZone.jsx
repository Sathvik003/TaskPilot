import { useState } from 'react';
import { FolderOpen, Upload, ClipboardPaste, RefreshCw } from 'lucide-react';
import { formatShortcutDisplay } from '../../utils/conversionShortcuts';

/**
 * Three-way file intake surface for File Converter:
 * 1. Choose Files button (Electron / native OS multi-file picker)
 * 2. Interactive Drag & Drop zone
 * 3. Clipboard Paste (Ctrl+V button + listener feedback)
 */
export default function ConversionDropZone({
  onBrowseFiles,
  onDropFiles,
  onPasteFiles,
  pickingFiles = false,
  inspecting = false,
  shortcut = 'Ctrl+Shift+Space',
  intakeNotice = null,
}) {
  const [isDragging, setIsDragging] = useState(false);

  const handleDragOver = (event) => {
    event.preventDefault();
    event.stopPropagation();
    if (!isDragging) setIsDragging(true);
  };

  const handleDragLeave = (event) => {
    event.preventDefault();
    event.stopPropagation();
    if (!event.currentTarget.contains(event.relatedTarget)) {
      setIsDragging(false);
    }
  };

  const handleDrop = (event) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
    onDropFiles?.(event.dataTransfer);
  };

  return (
    <div
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
      className={`rounded-2xl border-2 border-dashed p-6 sm:p-7 text-center transition-all duration-150 ${
        isDragging
          ? 'border-[#7770E8] bg-[#7770E8]/[0.07] shadow-[0_0_0_4px_rgba(119,112,232,0.12)]'
          : 'border-[#191A1D]/[0.14] bg-white hover:border-[#7770E8]/50'
      }`}
    >
      <div className="w-12 h-12 rounded-2xl bg-[#7770E8]/12 border border-[#7770E8]/25 text-[#7770E8] flex items-center justify-center mx-auto mb-3">
        {pickingFiles || inspecting ? (
          <RefreshCw size={22} className="animate-spin" />
        ) : (
          <Upload size={22} />
        )}
      </div>

      <h3 className="text-sm font-bold text-[#191A1D] font-display">
        {isDragging
          ? 'Drop files to inspect conversion targets'
          : 'Drag & drop files here, or choose how to add files'}
      </h3>
      <p className="text-xs text-[#85858D] mt-1 max-w-lg mx-auto">
        Supports images (PNG, JPG, WEBP, GIF, BMP), PDFs, Word (.docx), spreadsheets (.xlsx, .csv), and text documents. Press{' '}
        <kbd className="px-1.5 py-0.5 rounded bg-[#F5F5F2] border border-[#191A1D]/10 font-mono text-[10px] text-[#191A1D]">
          Ctrl + V
        </kbd>{' '}
        to paste copied files, or{' '}
        <kbd className="px-1.5 py-0.5 rounded bg-[#F5F5F2] border border-[#191A1D]/10 font-mono text-[10px] text-[#191A1D]">
          {formatShortcutDisplay(shortcut)}
        </kbd>{' '}
        to open the radial wheel.
      </p>

      <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
        <button
          type="button"
          onClick={onBrowseFiles}
          disabled={pickingFiles || inspecting}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] transition-all cursor-pointer disabled:cursor-not-allowed"
        >
          <FolderOpen size={15} />
          {pickingFiles ? 'Selecting Files...' : 'Choose Files'}
        </button>

        <button
          type="button"
          onClick={() => onPasteFiles?.()}
          disabled={pickingFiles || inspecting}
          className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-[#191A1D] text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50"
        >
          <ClipboardPaste size={14} className="text-[#7770E8]" />
          Paste Copied Files (Ctrl+V)
        </button>
      </div>

      {intakeNotice && (
        <div className="mt-4 inline-flex items-center gap-2 px-3.5 py-2 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 text-left max-w-xl">
          <span>{intakeNotice}</span>
        </div>
      )}
    </div>
  );
}
