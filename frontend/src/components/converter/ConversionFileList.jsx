import { useCallback, useEffect, useRef, useState } from 'react';
import { X, AlertTriangle, CheckCircle2, Trash2, GripVertical, Undo2, Inbox } from 'lucide-react';
import { getCategoryStyle } from '../../utils/workspaceHelpers';
import useFlipList, { animateLeave } from '../motion/useFlipList';
import useDragReorder from '../motion/useDragReorder';
import useElasticOverscroll from '../motion/useElasticOverscroll';
import SwipeToAction from '../motion/SwipeToAction';
import { EmptySwap } from '../motion/Presence';

function mapConverterCategoryToStyle(category) {
  if (category === 'Image') return getCategoryStyle('Images');
  if (category === 'PDF') return getCategoryStyle('PDFs');
  if (category === 'Word Document') return getCategoryStyle('Word Documents');
  if (category === 'Spreadsheet') return getCategoryStyle('Excel/Spreadsheets');
  if (category === 'Presentation') return getCategoryStyle('PowerPoint/Presentations');
  return getCategoryStyle('Other');
}

const UNDO_MS = 6000;

/**
 * Displays queued files selected for conversion with metadata, validity status,
 * per-file removal, and Clear All action.
 *
 * Micro-interactions: rows can be dragged into a new order (the order a merge uses; other
 * rows shift aside), swiped left to remove, and a removed row can be brought back with Undo
 * (it slides back into its old place). Removing only takes the file off this list: the file
 * on disk is never touched, and the Undo message says exactly that.
 */
export default function ConversionFileList({ files = [], onRemoveFile, onRestoreFile, onReorder, onClearAll }) {
  const listRef = useRef(null);
  const [undo, setUndo] = useState(null); // { path, name, index }
  const [returning, setReturning] = useState(null);

  const order = files.map((f) => f.original_path).join('\n');
  const { dragKey, handleProps } = useDragReorder({ count: files.length, onMove: (from, to) => onReorder?.(from, to) });
  useFlipList(listRef, [order], { skipKeys: dragKey ? new Set([dragKey]) : null });
  const elasticRef = useElasticOverscroll();

  useEffect(() => {
    if (!undo) return undefined;
    const t = window.setTimeout(() => setUndo(null), UNDO_MS);
    return () => window.clearTimeout(t);
  }, [undo]);

  const remove = useCallback(
    async (file, index, rowEl, alreadyAway = false) => {
      if (!alreadyAway) await animateLeave(rowEl);
      setUndo({ path: file.original_path, name: file.name, index });
      onRemoveFile?.(file.original_path);
    },
    [onRemoveFile],
  );

  const restore = () => {
    if (!undo) return;
    setReturning(undo.path);
    onRestoreFile?.(undo.path, undo.index);
    setUndo(null);
  };

  if (files.length === 0 && !undo) return null;

  return (
    <div className="desk-card rounded-2xl overflow-hidden">
      <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h4 className="text-xs font-bold uppercase tracking-wider text-[#191A1D]">
            Selected Files ({files.length})
          </h4>
          {files.length > 1 && onReorder && (
            <span className="text-[10px] text-[#85858D] hidden sm:inline">Drag to reorder · swipe left to remove</span>
          )}
        </div>
        {files.length > 0 && (
          <button
            type="button"
            onClick={onClearAll}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium text-[#85858D] hover:text-rose-600 hover:bg-rose-50 transition-colors cursor-pointer"
          >
            <Trash2 size={12} />
            Clear All
          </button>
        )}
      </div>

      <EmptySwap
        empty={files.length === 0}
        emptyState={
          <div className="px-4 py-8 flex flex-col items-center gap-2 text-center" data-testid="converter-list-empty">
            <span className="w-10 h-10 rounded-xl bg-[#F5F5F2] flex items-center justify-center text-[#85858D]">
              <Inbox size={18} />
            </span>
            <p className="text-xs text-[#85858D]">No files in the list.</p>
          </div>
        }
      >
        <div ref={elasticRef} className="max-h-72 overflow-y-auto">
          <div ref={listRef} className="divide-y divide-[#191A1D]/[0.06]" data-testid="converter-file-rows">
            {files.map((file, index) => {
              const style = mapConverterCategoryToStyle(file.category);
              const Icon = style.icon;
              return (
                <div
                  key={file.original_path}
                  data-flip-key={file.original_path}
                  data-flip-enter={returning === file.original_path ? 'side' : undefined}
                >
                  <SwipeToAction
                    actionLabel="Remove"
                    actionIcon={<X size={13} />}
                    onAction={() => remove(file, index, null, true)}
                  >
                    <div className="px-4 py-3 flex items-center justify-between gap-3 text-xs hover:bg-[#F5F5F2]/60">
                      <div className="flex items-center gap-3 min-w-0 flex-1">
                        {onReorder && files.length > 1 && (
                          <button
                            type="button"
                            {...handleProps(file.original_path, index, file.name)}
                            className="w-5 h-8 -ml-1 flex items-center justify-center text-[#85858D] hover:text-[#191A1D] cursor-grab rounded"
                          >
                            <GripVertical size={14} />
                          </button>
                        )}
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
                          <div className="text-[11px] font-mono text-[#85858D] truncate">{file.original_path}</div>
                          {file.error_message && <div className="text-[11px] text-rose-600 mt-0.5">{file.error_message}</div>}
                        </div>
                      </div>

                      <div className="flex items-center gap-3 flex-shrink-0">
                        <span className="font-mono text-[11px] text-[#85858D]">{file.size_formatted}</span>
                        <button
                          type="button"
                          onClick={(e) => remove(file, index, e.currentTarget.closest('[data-flip-key]'))}
                          aria-label={`Remove ${file.name}`}
                          className="w-7 h-7 rounded-lg bg-[#F5F5F2] hover:bg-rose-50 text-[#85858D] hover:text-rose-600 flex items-center justify-center transition-colors cursor-pointer"
                        >
                          <X size={13} />
                        </button>
                      </div>
                    </div>
                  </SwipeToAction>
                </div>
              );
            })}
          </div>
        </div>
      </EmptySwap>

      {undo && (
        <div
          role="status"
          className="tp-swap-in px-4 py-2.5 border-t border-[#191A1D]/[0.08] bg-[#F5F5F2] flex items-center justify-between gap-3 text-xs"
        >
          <span className="text-[#5A5B63] min-w-0 truncate">
            Removed <strong className="text-[#191A1D]">{undo.name}</strong> from the list. The file itself is untouched.
          </span>
          {onRestoreFile && (
            <button
              type="button"
              onClick={restore}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white border border-[#191A1D]/[0.1] font-semibold text-[#191A1D] hover:bg-[#EAEAE4] cursor-pointer"
            >
              <Undo2 size={13} />
              Undo
            </button>
          )}
        </div>
      )}
    </div>
  );
}
