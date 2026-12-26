import { ChevronLeft, ChevronRight } from 'lucide-react';

// Shared by the desktop File Organizer and the web organizer pages.
export default function PaginationControls({ currentPage, totalItems, pageSize, onPageChange }) {
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  if (totalItems <= pageSize) return null;

  const start = (currentPage - 1) * pageSize + 1;
  const end = Math.min(totalItems, currentPage * pageSize);

  return (
    <div className="px-4 py-3 border-t border-[#191A1D]/[0.08] bg-[#F5F5F2]/70 flex items-center justify-between text-xs text-[#5A5B63]">
      <span>
        Showing <strong className="text-[#191A1D]">{start.toLocaleString()}</strong>–
        <strong className="text-[#191A1D]">{end.toLocaleString()}</strong> of{' '}
        <strong className="text-[#191A1D]">{totalItems.toLocaleString()}</strong> items
      </span>
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => onPageChange(Math.max(1, currentPage - 1))}
          disabled={currentPage === 1}
          className="px-2.5 py-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 hover:bg-[#EAEAE4] text-[#191A1D] flex items-center gap-1 cursor-pointer disabled:cursor-not-allowed"
        >
          <ChevronLeft size={13} /> Prev
        </button>
        <span className="px-2 font-mono text-[11px] text-[#85858D]">
          Page {currentPage} / {totalPages}
        </span>
        <button
          type="button"
          onClick={() => onPageChange(Math.min(totalPages, currentPage + 1))}
          disabled={currentPage >= totalPages}
          className="px-2.5 py-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 hover:bg-[#EAEAE4] text-[#191A1D] flex items-center gap-1 cursor-pointer disabled:cursor-not-allowed"
        >
          Next <ChevronRight size={13} />
        </button>
      </div>
    </div>
  );
}
