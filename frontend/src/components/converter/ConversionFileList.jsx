import { X, AlertTriangle, CheckCircle2, Trash2 } from 'lucide-react';
import { getCategoryStyle } from '../../utils/workspaceHelpers';

function mapConverterCategoryToStyle(category) {
  if (category === 'Image') return getCategoryStyle('Images');
  if (category === 'PDF') return getCategoryStyle('PDFs');
  if (category === 'Word Document') return getCategoryStyle('Word Documents');
  if (category === 'Spreadsheet') return getCategoryStyle('Excel/Spreadsheets');
  if (category === 'Presentation') return getCategoryStyle('PowerPoint/Presentations');
  return getCategoryStyle('Other');
}

/**
 * Displays queued files selected for conversion with metadata, validity status,
 * per-file removal, and Clear All action.
 */
export default function ConversionFileList({
  files = [],
  onRemoveFile,
  onClearAll,
}) {
  if (!files || files.length === 0) return null;

  return (
    <div className="desk-card rounded-2xl overflow-hidden">
      <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h4 className="text-xs font-bold uppercase tracking-wider text-[#191A1D]">
            Selected Files ({files.length})
          </h4>
        </div>
        <button
          type="button"
          onClick={onClearAll}
          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium text-[#85858D] hover:text-rose-600 hover:bg-rose-50 transition-colors cursor-pointer"
        >
          <Trash2 size={12} />
          Clear All
        </button>
      </div>

      <div className="divide-y divide-[#191A1D]/[0.06] max-h-72 overflow-y-auto">
        {files.map((file) => {
          const style = mapConverterCategoryToStyle(file.category);
          const Icon = style.icon;
          return (
            <div
              key={file.original_path}
              className="px-4 py-3 flex items-center justify-between gap-3 text-xs hover:bg-[#F5F5F2]/60"
            >
              <div className="flex items-center gap-3 min-w-0 flex-1">
                <div
                  className="w-8 h-8 rounded-xl flex items-center justify-center flex-shrink-0"
                  style={{ backgroundColor: style.badgeBg, color: style.badgeText }}
                >
                  <Icon size={15} />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-semibold text-[#191A1D] truncate">{file.name}</span>
                    <span className="px-1.5 py-0.5 rounded bg-[#F5F5F2] border border-[#191A1D]/[0.08] font-mono text-[10px] text-[#5A5B63]">
                      {file.source_format}
                    </span>
                    {file.valid ? (
                      <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-emerald-700">
                        <CheckCircle2 size={11} />
                        Ready
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-rose-700">
                        <AlertTriangle size={11} />
                        Unavailable
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] font-mono text-[#85858D] truncate">
                    {file.original_path}
                  </div>
                  {file.error_message && (
                    <div className="text-[11px] text-rose-600 mt-0.5">{file.error_message}</div>
                  )}
                </div>
              </div>

              <div className="flex items-center gap-3 flex-shrink-0">
                <span className="font-mono text-[11px] text-[#85858D]">
                  {file.size_formatted}
                </span>
                <button
                  type="button"
                  onClick={() => onRemoveFile?.(file.original_path)}
                  aria-label={`Remove ${file.name}`}
                  className="w-7 h-7 rounded-lg bg-[#F5F5F2] hover:bg-rose-50 text-[#85858D] hover:text-rose-600 flex items-center justify-center transition-colors cursor-pointer"
                >
                  <X size={13} />
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
