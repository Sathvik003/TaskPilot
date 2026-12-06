import { RotateCcw, X } from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';

/**
 * Compact 5-second undo toast displayed after dismissing a rollback notification.
 * Unobtrusive floating bar at the bottom of the workspace that never blocks scroll.
 */
export default function RollbackUndoToast() {
  const {
    dismissUndoToast,
    undoDismissRollbackNotification,
    clearDismissUndoToast,
  } = useWorkspace();

  if (!dismissUndoToast) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-5 left-1/2 -translate-x-1/2 z-[80] pointer-events-auto animate-slide-up"
    >
      <div className="flex items-center gap-3 px-4 py-2.5 rounded-2xl bg-[#191A1D] text-white text-xs shadow-[0_14px_34px_-8px_rgba(25,26,29,0.45)] border border-white/10">
        <span className="font-medium">{dismissUndoToast.message}</span>
        <button
          type="button"
          onClick={undoDismissRollbackNotification}
          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#7770E8] hover:bg-[#8A84F0] text-white font-semibold transition-colors cursor-pointer"
        >
          <RotateCcw size={12} />
          Undo
        </button>
        <button
          type="button"
          onClick={clearDismissUndoToast}
          aria-label="Close toast"
          className="p-1 rounded-lg text-white/60 hover:text-white hover:bg-white/10 transition-colors cursor-pointer"
        >
          <X size={13} />
        </button>
      </div>
    </div>
  );
}
