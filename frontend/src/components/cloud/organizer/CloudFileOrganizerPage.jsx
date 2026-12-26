import { useMemo, useRef, useState } from 'react';
import { AlertTriangle, ArrowDown, ArrowRight, ArrowUp, Copy, Files, Filter, FolderTree, Lock, PackageCheck, Sparkles } from 'lucide-react';
import { formatBytes } from '../../../services/cloudApi';
import { getCategoryStyle } from '../../../utils/workspaceHelpers';
import { ErrorBanner } from '../cloudShared';
import {
  BatchBar,
  BatchPicker,
  BatchProgress,
  CloudFileDetails,
  EmptyState,
  ExportResultCard,
  ExportReviewModal,
  PageHeader,
  RecentBatches,
  SearchInput,
  SkippedNotice,
  StatCard,
} from './cloudOrganizerParts';
import { usePaged, useSectionNavigation } from './cloudOrganizerHooks';
import { SCOPE_ORGANIZE, toggled, useCloudOrganizer } from './cloudOrganizerStore';
import { SORTS, sortFiles } from './organizerSort';
import TabIndicator from '../../motion/TabIndicator';
import IconMorph from '../../motion/IconMorph';
import SelectionToolbar from '../../motion/SelectionToolbar';
import useFlipList from '../../motion/useFlipList';
import useElasticOverscroll from '../../motion/useElasticOverscroll';
import { EmptySwap } from '../../motion/Presence';
import { useMagnetic } from '../../motion/pointerEffects';

const PAGE_SIZE_PLAN = 50;
const PAGE_SIZE_FILES = 50;

const PLAN_FILTERS = [
  { id: 'ALL', label: 'All', count: (p) => p.total_files ?? (p.entries || []).length },
  { id: 'MOVE', label: 'Move', count: (p) => p.move_count || 0 },
  { id: 'CONFLICT', label: 'Conflicts', count: (p) => p.conflict_count || 0 },
  { id: 'EXCLUDED', label: 'Excluded', count: (p) => p.excluded_count || 0 },
  { id: 'ALREADY_ORGANIZED', label: 'Organized', count: (p) => p.already_organized_count || 0 },
];

const FILTER_ACTION = { MOVE: 'MOVE', CONFLICT: 'CONFLICT', EXCLUDED: 'EXCLUDE', ALREADY_ORGANIZED: 'KEEP_IN_PLACE' };

// The active tab's white card is the sliding TabIndicator behind the buttons (interaction 2).
function tabClass(active) {
  return `relative z-[1] flex items-center gap-2 px-4 py-2 rounded-xl border border-transparent text-xs font-semibold transition-colors cursor-pointer ${
    active ? 'text-[#191A1D]' : 'text-[#85858D] hover:text-[#191A1D] hover:bg-white/60'
  }`;
}

function pillClass(active, idle = 'bg-[#F5F5F2] text-[#5A5B63] hover:text-[#191A1D]') {
  return `relative z-[1] px-3 py-1.5 rounded-xl text-xs font-medium transition-colors cursor-pointer ${active ? 'text-white' : idle}`;
}

/**
 * Web File Organizer: the organization plan of an uploaded batch. The user approves moves
 * one by one (nothing is preselected) and downloads a ZIP holding only the approved files,
 * placed in their category folders.
 */
export default function CloudFileOrganizerPage() {
  const store = useCloudOrganizer();
  const { analysis, stage, error, setError, selections, setSelection, counts, exportingScope } = store;
  const navigate = useSectionNavigation();
  const [tab, setTab] = useState('preview');
  const [planFilter, setPlanFilter] = useState('ALL');
  const [planQuery, setPlanQuery] = useState('');
  const [category, setCategory] = useState('ALL');
  const [filesQuery, setFilesQuery] = useState('');
  const [inspected, setInspected] = useState(null);
  const [reviewing, setReviewing] = useState(false);
  const [sort, setSort] = useState({ key: 'upload', dir: 'asc' });
  const planListRef = useRef(null);
  const filesListRef = useRef(null);
  const exportRef = useRef(null);
  useMagnetic(exportRef);
  const planElastic = useElasticOverscroll();
  const filesElastic = useElasticOverscroll();

  const plan = analysis?.organization_plan || {};
  const files = useMemo(() => analysis?.files || [], [analysis]);
  const filesByPath = useMemo(() => new Map(files.map((f) => [f.path, f])), [files]);
  const moves = selections.moves;

  const planEntries = useMemo(() => {
    const q = planQuery.trim().toLowerCase();
    return (analysis?.organization_plan?.entries || []).filter((e) => {
      if (planFilter !== 'ALL' && e.proposed_action !== FILTER_ACTION[planFilter]) return false;
      if (!q) return true;
      return [e.filename, e.original_path, e.destination_folder].some((v) => String(v || '').toLowerCase().includes(q));
    });
  }, [analysis, planFilter, planQuery]);

  const filteredFiles = useMemo(() => {
    const q = filesQuery.trim().toLowerCase();
    const shown = files.filter(
      (f) => (category === 'ALL' || f.category === category) && (!q || f.name.toLowerCase().includes(q) || (f.extension || '').toLowerCase().includes(q)),
    );
    return sortFiles(shown, sort.key, sort.dir);
  }, [files, category, filesQuery, sort]);

  const planPage = usePaged(planEntries, PAGE_SIZE_PLAN, `${planFilter}|${planQuery}`);
  const filesPage = usePaged(filteredFiles, PAGE_SIZE_FILES, `${category}|${filesQuery}`);
  // Rows glide to their new places when the list is re-sorted or filtered (interaction 10).
  useFlipList(planListRef, [planPage.rows.map((e) => e.original_path).join('\n')]);
  useFlipList(filesListRef, [filesPage.rows.map((f) => f.path).join('\n')]);
  const selectedNames = useMemo(() => [...moves].slice(-3).map((p) => p.split('/').pop()), [moves]);

  const approvedBytes = useMemo(() => {
    let sum = 0;
    for (const p of moves) sum += filesByPath.get(p)?.size_bytes || 0;
    return sum;
  }, [moves, filesByPath]);

  const visibleMoves = planEntries.filter((e) => e.proposed_action === 'MOVE').map((e) => e.original_path);
  const selectVisible = () => setSelection('moves', (s) => new Set([...s, ...visibleMoves]));
  const conflicts = plan.conflict_count || 0;
  const busyElsewhere = Boolean(exportingScope && exportingScope !== SCOPE_ORGANIZE);

  return (
    <div className="max-w-6xl mx-auto px-6 py-8 space-y-6 animate-fade-in" data-testid="cloud-organizer-page">
      <PageHeader
        icon={FolderTree}
        title="File Organizer"
        subtitle="Upload files or a folder, review the organization plan, and download the approved files sorted into category folders. Nothing on your computer is moved or changed."
      />

      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      <SkippedNotice />

      {stage === 'idle' && (
        <>
          <BatchPicker title="Drag & drop files or a folder here to build an organization plan" />
          <RecentBatches />
        </>
      )}
      <BatchProgress />

      {analysis && stage !== 'restoring' && (
        <div className="space-y-6 animate-slide-up">
          <BatchBar />

          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <StatCard label="Total Files" value={analysis.summary?.total_files || 0} />
            <StatCard label="Subfolders" value={analysis.summary?.total_folders || 0} />
            <StatCard label="Total Size" value={analysis.summary?.total_size_formatted || '0 B'} mono />
            <StatCard label="Duplicate Groups" value={counts.duplicateGroups} tone="text-amber-700" />
            <StatCard label="Skipped / Protected" value={conflicts + (plan.excluded_count || 0)} />
          </div>

          {/* Approval summary: what this page's ZIP will hold */}
          <div className="p-4 rounded-2xl bg-white border border-[#7770E8]/25 flex flex-col md:flex-row md:items-center justify-between gap-4 shadow-sm">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8] flex-shrink-0">
                <Sparkles size={18} />
              </div>
              <div>
                <h4 className="text-xs font-bold uppercase tracking-wider text-[#5E56D6]">Approved Organization Plan</h4>
                <div className="text-xs text-[#5A5B63] mt-0.5 flex flex-wrap items-center gap-2" data-testid="organizer-approval-summary">
                  <span>
                    <strong className="text-[#191A1D]">{moves.size.toLocaleString()}</strong> of {counts.moves.toLocaleString()} proposed moves approved
                  </span>
                  <span>·</span>
                  <span>
                    <strong className="text-emerald-700">{formatBytes(approvedBytes)}</strong> total
                  </span>
                  {conflicts > 0 && (
                    <>
                      <span>·</span>
                      <span className="text-rose-600 font-medium">{conflicts.toLocaleString()} conflicts skipped</span>
                    </>
                  )}
                </div>
              </div>
            </div>
            <button
              ref={exportRef}
              type="button"
              onClick={() => setReviewing(true)}
              disabled={moves.size === 0 || Boolean(exportingScope)}
              title={busyElsewhere ? 'Another ZIP is being built. Try again in a moment.' : undefined}
              className={`flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold transition-all cursor-pointer ${
                moves.size > 0 && !exportingScope
                  ? 'bg-[#7770E8] hover:bg-[#5E56D6] text-white shadow-[0_8px_20px_-6px_rgba(119,112,232,0.55)]'
                  : 'bg-[#F5F5F2] text-[#85858D] border border-[#191A1D]/[0.08] cursor-not-allowed'
              }`}
            >
              <PackageCheck size={14} />
              Review &amp; Export ({moves.size.toLocaleString()})
            </button>
          </div>

          <ExportResultCard scope={SCOPE_ORGANIZE} readyLabel="Organized ZIP is ready" downloadLabel="Download organized ZIP" />

          <div className="relative flex flex-wrap items-center gap-2 border-b border-[#191A1D]/[0.08] pb-2" role="tablist">
            <TabIndicator activeKey={tab} />
            <button type="button" role="tab" aria-selected={tab === 'preview'} onClick={() => setTab('preview')} className={tabClass(tab === 'preview')}>
              <ArrowRight size={14} className={tab === 'preview' ? 'text-[#7770E8]' : ''} />
              Organization Preview
              <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[#7770E8]/12 text-[#5E56D6] font-bold">{counts.moves.toLocaleString()}</span>
            </button>
            <button type="button" role="tab" aria-selected={tab === 'files'} onClick={() => setTab('files')} className={tabClass(tab === 'files')}>
              <Files size={14} className={tab === 'files' ? 'text-[#7770E8]' : ''} />
              All Uploaded Files
            </button>
            {navigate && counts.duplicateGroups > 0 && (
              <button type="button" onClick={() => navigate('duplicate-review', 'duplicates')} className={tabClass(false)}>
                <Copy size={14} />
                Duplicate Review
                <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-700 font-bold">{counts.duplicateGroups.toLocaleString()}</span>
              </button>
            )}
          </div>

          {tab === 'preview' && (
            <div className="space-y-4 animate-fade-in">
              <div className="desk-card rounded-2xl p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="relative flex flex-wrap items-center gap-1.5">
                  <TabIndicator activeKey={planFilter} className="tp-indicator-accent" />
                  {PLAN_FILTERS.map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      aria-pressed={planFilter === f.id}
                      onClick={() => setPlanFilter(f.id)}
                      className={pillClass(planFilter === f.id)}
                    >
                      {f.label} ({f.count(plan)})
                    </button>
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={selectVisible}
                    disabled={visibleMoves.length === 0}
                    className="px-2.5 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#191A1D] cursor-pointer disabled:opacity-50"
                  >
                    {planFilter === 'ALL' && !planQuery ? 'Select All Moves' : `Select ${visibleMoves.length.toLocaleString()} Shown`}
                  </button>
                  <button
                    type="button"
                    onClick={() => setSelection('moves', [])}
                    className="px-2.5 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-medium text-[#85858D] cursor-pointer"
                  >
                    Clear Moves
                  </button>
                  <SearchInput value={planQuery} onChange={setPlanQuery} placeholder="Search plan..." />
                </div>
              </div>

              <div className="desk-card rounded-2xl overflow-hidden">
                <div className="px-4 py-3 border-b border-[#191A1D]/[0.08] flex items-center justify-between text-xs font-bold uppercase tracking-wider text-[#85858D]">
                  <span>Organization Plan &amp; Move Approval</span>
                  <span>{planEntries.length.toLocaleString()} items</span>
                </div>
                <EmptySwap
                  empty={planEntries.length === 0}
                  emptyState={
                    <div className="p-10 text-center text-xs text-[#85858D]">
                      {(plan.entries || []).length === 0 ? 'Nothing in this batch needs organizing.' : 'No entries match the current filter.'}
                    </div>
                  }
                >
                  <>
                    <div ref={planElastic} className="max-h-[500px] overflow-y-auto" data-testid="organizer-plan-list">
                      <div ref={planListRef} className="divide-y divide-[#191A1D]/[0.06]">
                      {planPage.rows.map((entry) => {
                        const style = getCategoryStyle(entry.category);
                        const Icon = style.icon;
                        const action = entry.proposed_action;
                        const isMove = action === 'MOVE';
                        const selected = moves.has(entry.original_path);
                        return (
                          <div key={entry.original_path} data-flip-key={entry.original_path} className="px-4 py-3.5 flex flex-col md:flex-row md:items-center justify-between gap-3 text-xs hover:bg-[#F5F5F2]/70 transition-colors">
                            <div className="flex items-start gap-3 min-w-0 flex-1">
                              <div className="pt-0.5 flex-shrink-0">
                                {isMove ? (
                                  <input
                                    type="checkbox"
                                    aria-label={`Approve moving ${entry.original_path}`}
                                    checked={selected}
                                    onChange={() => setSelection('moves', (s) => toggled(s, entry.original_path))}
                                    className="w-4 h-4 rounded border-[#191A1D]/25 text-[#7770E8] cursor-pointer"
                                  />
                                ) : (
                                  <Lock size={13} className="text-[#85858D]" aria-label="Not movable" />
                                )}
                              </div>
                              <button
                                type="button"
                                onClick={() => setInspected(filesByPath.get(entry.original_path) || null)}
                                className="min-w-0 flex-1 space-y-1 text-left cursor-pointer"
                              >
                                <div className="flex items-center gap-2 flex-wrap">
                                  {Icon && <Icon size={14} style={{ color: style.dotColor }} />}
                                  <span className="font-semibold text-[#191A1D] truncate">{entry.filename}</span>
                                  <span style={{ backgroundColor: style.badgeBg, color: style.badgeText }} className="px-2 py-0.5 rounded-full text-[10px] font-semibold">
                                    {style.shortLabel}
                                  </span>
                                </div>
                                <div className="flex items-center gap-2 text-[11px] font-mono text-[#85858D]">
                                  <span className="truncate max-w-[240px]">{entry.original_path}</span>
                                  <ArrowRight size={11} className="flex-shrink-0" />
                                  <span className="truncate max-w-[260px] text-[#5E56D6] font-medium">
                                    {entry.destination_folder}/{entry.filename}
                                  </span>
                                </div>
                                {entry.conflict_reason && (
                                  <div className="text-[11px] text-rose-600 flex items-center gap-1">
                                    <AlertTriangle size={12} />
                                    <span>{entry.conflict_reason}</span>
                                  </div>
                                )}
                              </button>
                            </div>
                            <div className="flex items-center gap-3 self-end md:self-auto flex-shrink-0">
                              <span
                                className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold ${
                                  action === 'CONFLICT'
                                    ? 'bg-rose-50 text-rose-700 border border-rose-200'
                                    : action === 'EXCLUDE'
                                      ? 'bg-amber-50 text-amber-800 border border-amber-200'
                                      : action === 'KEEP_IN_PLACE'
                                        ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                        : selected
                                          ? 'bg-[#7770E8]/12 text-[#5E56D6] border border-[#7770E8]/25'
                                          : 'bg-[#F5F5F2] text-[#85858D]'
                                }`}
                              >
                                {action === 'CONFLICT'
                                  ? 'Conflict (Skipped)'
                                  : action === 'EXCLUDE'
                                    ? 'Excluded (Protected)'
                                    : action === 'KEEP_IN_PLACE'
                                      ? 'Already Organized'
                                      : selected
                                        ? 'Approved'
                                        : 'Not approved'}
                              </span>
                              <span className="font-mono text-[#85858D] text-[11px] w-16 text-right">{entry.size_formatted}</span>
                            </div>
                          </div>
                        );
                      })}
                      </div>
                    </div>
                    {planPage.controls}
                  </>
                </EmptySwap>
              </div>
            </div>
          )}

          {tab === 'files' && (
            <div className="space-y-4 animate-fade-in">
              <div className="desk-card rounded-2xl p-4 flex flex-wrap items-center gap-2">
                <Filter size={14} className="text-[#7770E8] mr-1" />
                <div className="relative flex flex-wrap items-center gap-2">
                <TabIndicator activeKey={category} className="tp-indicator-accent" />
                <button
                  type="button"
                  aria-pressed={category === 'ALL'}
                  onClick={() => setCategory('ALL')}
                  className={pillClass(category === 'ALL', 'bg-[#F5F5F2] text-[#191A1D]')}
                >
                  All ({files.length.toLocaleString()})
                </button>
                {(analysis.summary?.categories || []).map((cat) => (
                  <button
                    key={cat.category}
                    type="button"
                    aria-pressed={category === cat.category}
                    onClick={() => setCategory(cat.category)}
                    className={pillClass(category === cat.category)}
                  >
                    {getCategoryStyle(cat.category).shortLabel} ({cat.count.toLocaleString()})
                  </button>
                ))}
                </div>
              </div>
              <div className="desk-card rounded-2xl overflow-hidden">
                <div className="p-4 border-b border-[#191A1D]/[0.08] flex flex-wrap items-center justify-between gap-3">
                  <span className="text-xs font-bold text-[#191A1D]">Uploaded Files ({filteredFiles.length.toLocaleString()})</span>
                  <div className="flex flex-wrap items-center gap-2">
                    <label className="flex items-center gap-1.5 text-[11px] text-[#85858D]">
                      Sort by
                      <select
                        value={sort.key}
                        onChange={(e) => setSort((s) => ({ ...s, key: e.target.value }))}
                        className="bg-[#F5F5F2] border border-[#191A1D]/[0.1] rounded-xl px-2 py-1.5 text-xs text-[#191A1D] outline-none focus:border-[#7770E8] cursor-pointer"
                      >
                        {SORTS.map((s) => (
                          <option key={s.id} value={s.id}>
                            {s.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <button
                      type="button"
                      onClick={() => setSort((s) => ({ ...s, dir: s.dir === 'asc' ? 'desc' : 'asc' }))}
                      aria-label={sort.dir === 'asc' ? 'Sorted ascending. Switch to descending' : 'Sorted descending. Switch to ascending'}
                      className="w-8 h-8 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-[#5A5B63] flex items-center justify-center cursor-pointer"
                    >
                      <IconMorph active={sort.dir === 'desc'} from={ArrowUp} to={ArrowDown} size={14} />
                    </button>
                    <SearchInput value={filesQuery} onChange={setFilesQuery} placeholder="Filter files..." />
                  </div>
                </div>
                <EmptySwap empty={filteredFiles.length === 0} emptyState={<EmptyState title="No files match the current filter." />}>
                  <div ref={filesElastic} className="max-h-[480px] overflow-y-auto" data-testid="organizer-files-list">
                    <div ref={filesListRef} className="divide-y divide-[#191A1D]/[0.06]">
                    {filesPage.rows.map((file) => {
                      const style = getCategoryStyle(file.category);
                      return (
                        <button
                          key={file.path}
                          data-flip-key={file.path}
                          type="button"
                          onClick={() => setInspected(file)}
                          className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left text-xs hover:bg-[#F5F5F2] transition-colors cursor-pointer"
                        >
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2">
                              <span className="font-semibold text-[#191A1D] truncate">{file.name}</span>
                              <span style={{ backgroundColor: style.badgeBg, color: style.badgeText }} className="px-2 py-0.5 rounded-full text-[10px] font-semibold">
                                {style.shortLabel}
                              </span>
                            </div>
                            <div className="text-[11px] font-mono text-[#85858D] truncate">{file.path}</div>
                          </div>
                          <span className="font-mono text-[11px] text-[#85858D] flex-shrink-0">{file.size_formatted}</span>
                        </button>
                      );
                    })}
                    </div>
                  </div>
                </EmptySwap>
                {filesPage.controls}
              </div>
            </div>
          )}
        </div>
      )}

      {inspected && (
        <div className="fixed bottom-5 right-6 z-40 w-full max-w-sm">
          <CloudFileDetails file={inspected} onClose={() => setInspected(null)} />
        </div>
      )}

      {analysis && stage !== 'restoring' && !reviewing && (
        <SelectionToolbar
          count={moves.size}
          names={selectedNames}
          noun="move"
          label="Approved moves"
          onClear={() => setSelection('moves', [])}
        >
          <button
            type="button"
            onClick={() => setReviewing(true)}
            disabled={Boolean(exportingScope)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white text-xs font-semibold cursor-pointer"
          >
            <PackageCheck size={13} />
            Review selection
          </button>
        </SelectionToolbar>
      )}

      {reviewing && (
        <ExportReviewModal
          scope={SCOPE_ORGANIZE}
          title="Confirm Organized Export"
          confirmLabel={`Build organized ZIP (${moves.size.toLocaleString()})`}
          onClose={() => setReviewing(false)}
        />
      )}
    </div>
  );
}
