import { createContext, useContext } from 'react';

/**
 * Web (cloud runtime) data adapter for the File Organizer, Duplicate Review and Empty
 * Section pages. One uploaded batch is shared by the three pages, the way the desktop app
 * scans one folder for all three; each page keeps its own selection and builds its own ZIP.
 * On the desktop the provider is inert and the context holds null.
 */
export const CloudOrganizerContext = createContext(null);

export const SCOPE_ORGANIZE = 'organize';
export const SCOPE_DUPLICATES = 'duplicates';
export const SCOPE_EMPTY = 'empty';

export const BATCH_STORAGE_KEY = 'taskpilot.cloud.organizerBatch';
export const LEGACY_JOB_STORAGE_KEY = 'taskpilot.cloud.organizerJob';

export function useCloudOrganizer() {
  const ctx = useContext(CloudOrganizerContext);
  if (!ctx) throw new Error('useCloudOrganizer must be used inside an enabled CloudOrganizerProvider.');
  return ctx;
}

/** The store when the web organizer is active, otherwise null (desktop). */
export function useOptionalCloudOrganizer() {
  return useContext(CloudOrganizerContext);
}

/** Only this scope's approvals, in the shape the export API takes. */
export function requestForScope(scope, selections) {
  const list = (set) => [...(set || [])].sort();
  if (scope === SCOPE_ORGANIZE) return { scope, approvedMoves: list(selections.moves) };
  if (scope === SCOPE_DUPLICATES) return { scope, approvedDuplicates: list(selections.duplicates) };
  if (scope === SCOPE_EMPTY) {
    return { scope, approvedEmptyFiles: list(selections.emptyFiles), approvedEmptyFolders: list(selections.emptyFolders) };
  }
  throw new Error(`Unknown export scope: ${scope}`);
}

export function selectionCount(scope, selections) {
  if (scope === SCOPE_ORGANIZE) return selections.moves.size;
  if (scope === SCOPE_DUPLICATES) return selections.duplicates.size;
  return selections.emptyFiles.size + selections.emptyFolders.size;
}

/** Counts the sidebar and the pages show for an analysis. */
export function analysisCounts(analysis) {
  const plan = analysis?.organization_plan || {};
  const groups = analysis?.duplicates?.groups || [];
  let copies = 0;
  for (const g of groups) {
    for (const f of g.files || []) if (!f.is_suggested_retained && f.path !== g.suggested_retained_path) copies += 1;
  }
  return {
    moves: plan.move_count ?? (plan.entries || []).filter((e) => e.proposed_action === 'MOVE').length,
    duplicateGroups: analysis?.duplicates?.total_duplicate_groups ?? groups.length,
    duplicateCopies: copies,
    emptyFiles: (analysis?.empty_items?.empty_files || []).length,
    emptyFolders: (analysis?.empty_items?.empty_folders || []).length,
  };
}

export function toggled(set, value) {
  const next = new Set(set);
  if (next.has(value)) next.delete(value);
  else next.add(value);
  return next;
}
