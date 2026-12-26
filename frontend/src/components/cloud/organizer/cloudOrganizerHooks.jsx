import { useContext, useState } from 'react';
import { WorkspaceContext } from '../../../context/workspaceStore';
import PaginationControls from '../../workspace/PaginationControls';

/** Moves to another section when the workspace router is present (it is, in the app). */
export function useSectionNavigation() {
  const ws = useContext(WorkspaceContext);
  return ws?.navigateToSection || null;
}

/** One page of `items`, back to the first page whenever `resetKey` (filters) changes. */
export function usePaged(items, pageSize, resetKey) {
  const [page, setPage] = useState(1);
  const [lastKey, setLastKey] = useState(resetKey);
  if (lastKey !== resetKey) {
    setLastKey(resetKey);
    setPage(1);
  }
  const pages = Math.max(1, Math.ceil(items.length / pageSize));
  const current = Math.min(page, pages);
  const start = (current - 1) * pageSize;
  return {
    rows: items.slice(start, start + pageSize),
    controls: <PaginationControls currentPage={current} totalItems={items.length} pageSize={pageSize} onPageChange={setPage} />,
  };
}
