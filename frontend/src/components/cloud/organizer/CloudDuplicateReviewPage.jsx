import { useMemo, useState } from 'react';
import { ChevronRight, Copy, PackageCheck, ShieldCheck } from 'lucide-react';
import { formatBytes } from '../../../services/cloudApi';
import { ErrorBanner } from '../cloudShared';
import {
  BatchBar,
  BatchPicker,
  BatchProgress,
  EmptyState,
  ExportResultCard,
  ExportReviewModal,
  PageHeader,
  SearchInput,
  SkippedNotice,
  StatCard,
} from './cloudOrganizerParts';
import { usePaged } from './cloudOrganizerHooks';
import { SCOPE_DUPLICATES, toggled, useCloudOrganizer } from './cloudOrganizerStore';
import ExpandableRegion from '../../motion/ExpandableRegion';
import SelectionToolbar from '../../motion/SelectionToolbar';
import { EmptySwap } from '../../motion/Presence';

const PAGE_SIZE_DUP = 25;

function isRetained(file, group) {
  return Boolean(file.is_suggested_retained) || file.path === group.suggested_retained_path;
}

/**
 * Web Duplicate Review: groups of identical files (same SHA-256) in the uploaded batch. The
 * copy to keep is protected; the user ticks the redundant copies one by one and downloads a
 * ZIP of just those copies, each noted with the original it duplicates.
 */
export default function CloudDuplicateReviewPage() {
  const { analysis, stage, error, setError, selections, setSelection, counts, exportingScope } = useCloudOrganizer();
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState({});
  const [reviewing, setReviewing] = useState(false);
  const picked = selections.duplicates;

  const groups = useMemo(() => analysis?.duplicates?.groups || [], [analysis]);
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return groups;
    return groups.filter((g) => (g.files || []).some((f) => f.name.toLowerCase().includes(q) || f.path.toLowerCase().includes(q)));
  }, [groups, query]);
  const paged = usePaged(filtered, PAGE_SIZE_DUP, query);

  const redundant = useMemo(() => {
    const out = [];
    for (const g of groups) for (const f of g.files || []) if (!isRetained(f, g)) out.push(f);
    return out;
  }, [groups]);
  const selectedBytes = useMemo(() => redundant.filter((f) => picked.has(f.path)).reduce((s, f) => s + (f.size_bytes || 0), 0), [redundant, picked]);
  const reclaimable = groups.reduce((s, g) => s + (g.reclaimable_size_bytes || 0), 0);
  const pickedNames = useMemo(() => [...picked].slice(-3).map((p) => p.split('/').pop()), [picked]);

  const selectGroup = (g, on) =>
    setSelection('duplicates', (s) => {
      const next = new Set(s);
      for (const f of g.files || []) {
        if (isRetained(f, g)) continue;
        if (on) next.add(f.path);
        else next.delete(f.path);
      }
      return next;
    });

  return (
    <div className="max-w-6xl mx-auto px-6 py-8 space-y-6 animate-fade-in" data-testid="cloud-duplicates-page">
      <PageHeader
        icon={Copy}
        accent="text-amber-600"
        title="Duplicate Review"
        subtitle="Find identical files by content (SHA-256), choose which copies are redundant, and download only those copies. The copy to keep is never included."
      />

      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      <SkippedNotice />

      {stage === 'idle' && <BatchPicker title="Drag & drop files or a folder here to look for duplicates" />}
      <BatchProgress />

      {analysis && stage !== 'restoring' && (
        <div className="space-y-6 animate-slide-up">
          <BatchBar />

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <StatCard label="Duplicate Groups" value={counts.duplicateGroups} tone="text-amber-700" />
            <StatCard label="Redundant Copies" value={counts.duplicateCopies} />
            <StatCard label="Reclaimable" value={formatBytes(reclaimable)} mono tone="text-emerald-700" />
            <StatCard label="Selected" value={picked.size} />
          </div>

          {groups.length === 0 ? (
            <EmptyState title="No duplicate files found.">
              Content hash verification found no identical copies among the {(analysis.summary?.total_files || 0).toLocaleString()} uploaded
              files.
            </EmptyState>
          ) : (
            <>
              <div className="desk-card rounded-2xl p-5 space-y-3 border-amber-300/60">
                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
                  <div className="flex items-start gap-3">
                    <div className="p-2.5 rounded-xl bg-amber-500/12 text-amber-600 flex-shrink-0">
                      <Copy size={20} />
                    </div>
                    <div>
                      <h4 className="text-sm font-bold text-[#191A1D] font-display">Content-Based Duplicate Review (SHA-256 Verified)</h4>
                      <p className="text-xs text-[#85858D] mt-0.5" data-testid="duplicates-selection-summary">
                        {picked.size.toLocaleString()} of {redundant.length.toLocaleString()} redundant copies selected · {formatBytes(selectedBytes)}. Selected
                        copies go into <code className="font-mono text-[#191A1D]">Duplicates/</code> in the ZIP.
                      </p>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setReviewing(true)}
                      disabled={picked.size === 0 || Boolean(exportingScope)}
                      className="flex items-center gap-2 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-45 text-white text-xs font-bold cursor-pointer disabled:cursor-not-allowed"
                    >
                      <PackageCheck size={14} />
                      Review &amp; Export ({picked.size.toLocaleString()})
                    </button>
                    <button
                      type="button"
                      onClick={() => setSelection('duplicates', redundant.map((f) => f.path))}
                      className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#191A1D] cursor-pointer"
                    >
                      Select Redundant
                    </button>
                    <button
                      type="button"
                      onClick={() => setSelection('duplicates', [])}
                      className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#85858D] cursor-pointer"
                    >
                      Clear
                    </button>
                    <SearchInput value={query} onChange={setQuery} placeholder="Search duplicates..." />
                  </div>
                </div>
              </div>

              <ExportResultCard scope={SCOPE_DUPLICATES} readyLabel="Duplicates ZIP is ready" downloadLabel="Download duplicates ZIP" />

              <EmptySwap empty={filtered.length === 0} emptyState={<EmptyState title="No duplicate groups match your search." />}>
                <div className="space-y-3" data-testid="duplicate-groups">
                  {paged.rows.map((group) => {
                    const isOpen = Boolean(expanded[group.group_id]);
                    const copies = (group.files || []).filter((f) => !isRetained(f, group));
                    const chosen = copies.filter((f) => picked.has(f.path)).length;
                    return (
                      <div key={group.group_id} className="desk-card rounded-2xl overflow-hidden">
                        <button
                          type="button"
                          aria-expanded={isOpen}
                          onClick={() => setExpanded((e) => ({ ...e, [group.group_id]: !isOpen }))}
                          className="w-full p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-2 cursor-pointer hover:bg-[#F5F5F2]/70 text-left"
                        >
                          <div className="flex items-center gap-3 min-w-0">
                            <ChevronRight size={16} className={`flex-shrink-0 transition-transform duration-200 ${isOpen ? 'rotate-90' : ''}`} />
                            <div className="min-w-0">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="text-xs font-bold text-[#191A1D] truncate">{group.files?.[0]?.name}</span>
                                <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-semibold">SHA-256 Verified</span>
                                {chosen > 0 && (
                                  <span className="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 text-[10px] font-semibold">{chosen} selected</span>
                                )}
                              </div>
                              <div className="text-[11px] text-[#85858D]">
                                {group.copy_count} copies · {group.file_size_formatted} each · {String(group.file_hash || '').substring(0, 12)}...
                              </div>
                            </div>
                          </div>
                          <span className="px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 text-xs font-mono font-semibold self-end sm:self-auto">
                            +{group.reclaimable_size_formatted} Reclaimable
                          </span>
                        </button>
                        {/* The group card grows open from its current height (interaction 4). */}
                        <ExpandableRegion open={isOpen}>
                          <div className="border-t border-[#191A1D]/[0.07] bg-[#F5F5F2]/50 p-3 space-y-1.5">
                            <div className="flex items-center justify-between px-1 pb-1 text-[11px] text-[#85858D]">
                              <span>{group.recommendation_reason}</span>
                              <span className="flex gap-2">
                                <button type="button" onClick={() => selectGroup(group, true)} className="font-semibold text-[#5E56D6] hover:underline cursor-pointer">
                                  Select copies
                                </button>
                                <button type="button" onClick={() => selectGroup(group, false)} className="font-semibold text-[#85858D] hover:underline cursor-pointer">
                                  Clear
                                </button>
                              </span>
                            </div>
                            {(group.files || []).map((file) => {
                              const keep = isRetained(file, group);
                              return (
                                <label
                                  key={file.path}
                                  className={`p-3 rounded-xl flex items-center justify-between gap-3 text-xs ${
                                    keep ? 'bg-emerald-50 border border-emerald-200' : 'bg-white border border-[#191A1D]/[0.07] cursor-pointer'
                                  }`}
                                >
                                  <div className="flex items-start gap-2.5 min-w-0">
                                    {keep ? (
                                      <ShieldCheck size={16} className="text-emerald-600 mt-0.5 flex-shrink-0" />
                                    ) : (
                                      <input
                                        type="checkbox"
                                        aria-label={`Select duplicate copy ${file.path}`}
                                        checked={picked.has(file.path)}
                                        onChange={() => setSelection('duplicates', (s) => toggled(s, file.path))}
                                        className="w-4 h-4 mt-0.5 cursor-pointer"
                                      />
                                    )}
                                    <div className="min-w-0">
                                      <div className="font-semibold text-[#191A1D] truncate">
                                        {file.name}{' '}
                                        {keep && <span className="ml-1 text-[10px] text-emerald-700 font-bold">(Kept Original — Protected)</span>}
                                      </div>
                                      <div className="text-[11px] font-mono text-[#85858D] truncate">{file.path}</div>
                                    </div>
                                  </div>
                                  <span className="font-mono text-[11px] text-[#85858D]">{file.size_formatted}</span>
                                </label>
                              );
                            })}
                          </div>
                        </ExpandableRegion>
                      </div>
                    );
                  })}
                  {paged.controls}
                </div>
              </EmptySwap>
            </>
          )}
        </div>
      )}

      {analysis && stage !== 'restoring' && !reviewing && (
        <SelectionToolbar count={picked.size} names={pickedNames} noun="copy" label="Selected duplicate copies" onClear={() => setSelection('duplicates', [])}>
          <button
            type="button"
            onClick={() => setReviewing(true)}
            disabled={Boolean(exportingScope)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-50 text-white text-xs font-semibold cursor-pointer"
          >
            <PackageCheck size={13} />
            Review selection
          </button>
        </SelectionToolbar>
      )}

      {reviewing && (
        <ExportReviewModal
          scope={SCOPE_DUPLICATES}
          title="Confirm Duplicates Export"
          confirmLabel={`Build duplicates ZIP (${picked.size.toLocaleString()})`}
          onClose={() => setReviewing(false)}
        />
      )}
    </div>
  );
}
