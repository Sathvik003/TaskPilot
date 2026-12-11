import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Copy, FileX, FolderTree, PackageCheck, ShieldCheck } from 'lucide-react';
import { checkSelection, cloudApi, formatBytes, pollJob, uploadFiles, uploadNameFor } from '../../services/cloudApi';
import CloudFilePicker from './CloudFilePicker';
import { DownloadLink, ErrorBanner, JobFooter, ProgressCard } from './cloudShared';
import { rememberedJob, rememberJob, uploadDetail, useCloudLimits, proposalsFrom } from './cloudHelpers';

const JOB_KEY = 'taskpilot.cloud.organizerJob';

const TABS = [
  { id: 'preview', label: 'Organize', icon: FolderTree, title: 'File Organizer' },
  { id: 'duplicates', label: 'Duplicates', icon: Copy, title: 'Duplicate Review' },
  { id: 'empty', label: 'Empty Files', icon: FileX, title: 'Empty Section' },
];

function toggle(set, value) {
  const next = new Set(set);
  if (next.has(value)) next.delete(value);
  else next.add(value);
  return next;
}

function CheckRow({ checked, onChange, title, meta, disabled }) {
  return (
    <label className="flex items-center gap-3 px-3 py-2 rounded-xl hover:bg-[#F5F5F2] cursor-pointer">
      <input type="checkbox" checked={checked} onChange={onChange} disabled={disabled} className="accent-[#7770E8]" />
      <span className="flex-1 min-w-0 text-xs text-[#191A1D] truncate" title={title}>
        {title}
      </span>
      {meta && <span className="text-[11px] text-[#85858D] flex-shrink-0">{meta}</span>}
    </label>
  );
}

export default function CloudOrganizerView({ defaultTab = 'preview' }) {
  const limits = useCloudLimits();
  const [tab, setTab] = useState(TABS.some((t) => t.id === defaultTab) ? defaultTab : 'preview');
  const [job, setJob] = useState(null);
  const [stage, setStage] = useState('idle'); // idle | uploading | working | ready
  const [uploadProgress, setUploadProgress] = useState(null);
  const [error, setError] = useState(null);
  const [moves, setMoves] = useState(new Set());
  const [dups, setDups] = useState(new Set());
  const [empties, setEmpties] = useState(new Set());
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const analysis = job?.result?.analysis || null;
  const proposals = useMemo(() => proposalsFrom(analysis), [analysis]);

  const adoptJob = useCallback((next) => {
    if (!mounted.current) return;
    setJob(next);
    if (next?.result?.analysis) {
      const p = proposalsFrom(next.result.analysis);
      setMoves(new Set(p.moves));
      setDups(new Set(p.duplicates));
      setEmpties(new Set(p.empties));
    }
  }, []);

  const follow = useCallback(
    async (jobId) => {
      setStage('working');
      const finished = await pollJob(jobId, {
        onUpdate: (j) => mounted.current && setJob(j),
        isDone: (j) => !['UPLOADING', 'ANALYZING', 'EXPORTING'].includes(j.status),
      });
      if (!mounted.current) return finished;
      if (finished.status === 'FAILED' || finished.error_message) setError(finished.error_message || 'Processing failed.');
      adoptJob(finished);
      setStage(finished.files_available ? 'ready' : 'idle');
      return finished;
    },
    [adoptJob],
  );

  // Restore this tab's batch when coming back from another section
  useEffect(() => {
    const saved = rememberedJob(JOB_KEY);
    if (!saved) return;
    cloudApi
      .getJob(saved)
      .then((j) => {
        if (!mounted.current) return;
        if (!j || j.kind !== 'organizer' || !j.files_available || j.status === 'UPLOADING') {
          rememberJob(JOB_KEY, null);
          return;
        }
        adoptJob(j);
        if (['ANALYZING', 'EXPORTING'].includes(j.status)) follow(j.job_id).catch((e) => setError(e.message));
        else setStage('ready');
      })
      .catch(() => rememberJob(JOB_KEY, null));
  }, [adoptJob, follow]);

  const reset = useCallback(() => {
    rememberJob(JOB_KEY, null);
    setJob(null);
    setStage('idle');
    setError(null);
    setUploadProgress(null);
  }, []);

  const handleFiles = useCallback(
    async (files, { fromFolder }) => {
      setError(null);
      const check = checkSelection(files, limits);
      if (!check.ok) {
        setError(check.message);
        return;
      }
      const entries = files.map((file) => ({ file, name: uploadNameFor(file, { stripTopFolder: fromFolder }) }));
      const names = new Set();
      for (const e of entries) {
        const key = e.name.toLowerCase();
        if (names.has(key)) {
          setError(`Two selected files are both named "${e.name}". Choose a folder to keep their paths, or rename one.`);
          return;
        }
        names.add(key);
      }
      setStage('uploading');
      let created = null;
      try {
        created = await cloudApi.createJob('organizer');
        rememberJob(JOB_KEY, created.job_id);
        setJob(created);
        await uploadFiles(created.job_id, entries, { onProgress: (p) => mounted.current && setUploadProgress(p) });
        await cloudApi.analyze(created.job_id);
        await follow(created.job_id);
      } catch (err) {
        if (!mounted.current) return;
        if (created) cloudApi.deleteJob(created.job_id).catch(() => {});
        reset();
        setError(err.message);
      }
    },
    [follow, limits, reset],
  );

  const handleExport = useCallback(async () => {
    if (!job) return;
    setError(null);
    try {
      await cloudApi.exportZip(job.job_id, {
        approvedMoves: [...moves],
        approvedDuplicates: [...dups],
        approvedEmptyFiles: [...empties],
      });
      await follow(job.job_id);
    } catch (err) {
      if (mounted.current) {
        setError(err.message);
        setStage('ready');
      }
    }
  }, [dups, empties, follow, job, moves]);

  const active = TABS.find((t) => t.id === tab) || TABS[0];
  const zip = job?.status === 'COMPLETED' ? (job.outputs || [])[0] : null;
  const exportCounts = job?.result?.export;
  const groups = analysis?.duplicates?.groups || [];
  const entriesByPath = useMemo(
    () => Object.fromEntries((analysis?.organization_plan?.entries || []).map((e) => [e.original_path, e])),
    [analysis],
  );

  return (
    <div className="max-w-5xl mx-auto px-6 py-8 space-y-5 animate-fade-in">
      <div className="flex flex-wrap items-center gap-3">
        <div className="w-9 h-9 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
          <active.icon size={18} />
        </div>
        <div className="flex-1 min-w-0">
          <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">{active.title}</h2>
          <p className="text-sm text-[#85858D]">
            Upload a batch, review the plan, and download an organized ZIP. Nothing on your computer is moved.
          </p>
        </div>
        <div className="flex gap-1 p-1 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.08]" role="tablist">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              onClick={() => setTab(t.id)}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold cursor-pointer ${
                tab === t.id ? 'bg-white text-[#191A1D] shadow-sm' : 'text-[#85858D] hover:text-[#191A1D]'
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {stage === 'idle' && (
        <CloudFilePicker
          onFiles={handleFiles}
          allowFolder
          limits={limits}
          title="Drag & drop files here, or choose a folder to organize"
        />
      )}

      {stage === 'uploading' && (
        <ProgressCard
          label="Uploading files..."
          pct={uploadProgress?.totalBytes ? (100 * uploadProgress.sentBytes) / uploadProgress.totalBytes : 0}
          detail={uploadDetail(uploadProgress)}
        />
      )}

      {stage === 'working' && <ProgressCard label={job?.phase_label || 'Working...'} pct={job?.progress_pct ?? null} />}

      {stage === 'ready' && analysis && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {[
              ['Files', analysis.summary?.total_files ?? job.file_count],
              ['Total size', analysis.summary?.total_size_formatted ?? formatBytes(job.total_bytes)],
              ['Duplicate copies', proposals.duplicates.length],
              ['Empty files', proposals.empties.length],
            ].map(([label, value]) => (
              <div key={label} className="desk-card rounded-2xl px-4 py-3">
                <div className="text-[11px] uppercase tracking-wide text-[#85858D]">{label}</div>
                <div className="text-lg font-bold text-[#191A1D] font-display">{value}</div>
              </div>
            ))}
          </div>

          <div className="desk-card rounded-2xl p-4 space-y-1 max-h-[420px] overflow-y-auto">
            {tab === 'preview' &&
              (proposals.moves.length === 0 ? (
                <p className="text-xs text-[#85858D] px-3 py-2">Nothing needs organizing in this batch.</p>
              ) : (
                proposals.moves.map((p) => (
                  <CheckRow
                    key={p}
                    checked={moves.has(p)}
                    onChange={() => setMoves((s) => toggle(s, p))}
                    title={p}
                    meta={`→ ${entriesByPath[p]?.destination_folder || ''}`}
                  />
                ))
              ))}
            {tab === 'duplicates' &&
              (groups.length === 0 ? (
                <p className="text-xs text-[#85858D] px-3 py-2">No duplicate files were found.</p>
              ) : (
                groups.map((g) => (
                  <div key={g.group_id} className="py-1">
                    <div className="px-3 text-[11px] text-[#85858D]">
                      {g.copy_count} copies · {g.file_size_formatted} each · keeping {g.suggested_retained_path}
                    </div>
                    {(g.files || [])
                      .filter((f) => proposals.duplicates.includes(f.path))
                      .map((f) => (
                        <CheckRow
                          key={f.path}
                          checked={dups.has(f.path)}
                          onChange={() => setDups((s) => toggle(s, f.path))}
                          title={f.path}
                          meta="→ Duplicates"
                        />
                      ))}
                  </div>
                ))
              ))}
            {tab === 'empty' &&
              (proposals.empties.length === 0 ? (
                <p className="text-xs text-[#85858D] px-3 py-2">No empty files were found.</p>
              ) : (
                proposals.empties.map((p) => (
                  <CheckRow
                    key={p}
                    checked={empties.has(p)}
                    onChange={() => setEmpties((s) => toggle(s, p))}
                    title={p}
                    meta="→ Empty Section"
                  />
                ))
              ))}
          </div>

          <div className="desk-card rounded-2xl p-5 flex flex-wrap items-center gap-3">
            <ShieldCheck size={18} className="text-[#7770E8]" />
            <p className="flex-1 min-w-[220px] text-xs text-[#85858D]">
              The ZIP contains every uploaded file once: {moves.size} into category folders, {dups.size} into{' '}
              <span className="font-mono">Duplicates/</span>, {empties.size} into{' '}
              <span className="font-mono">Empty Section/</span>; the rest keep their place.
            </p>
            <button
              type="button"
              onClick={handleExport}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] cursor-pointer"
            >
              <PackageCheck size={15} />
              {zip ? 'Rebuild organized ZIP' : 'Build organized ZIP'}
            </button>
          </div>

          {zip && (
            <div className="desk-card rounded-2xl p-5 flex flex-wrap items-center gap-3" data-testid="cloud-organizer-result">
              <p className="flex-1 min-w-[220px] text-xs text-[#191A1D]">
                Organized ZIP is ready
                {exportCounts &&
                  ` · ${exportCounts.organized} organized, ${exportCounts.duplicates} duplicates, ${exportCounts.empty_files} empty, ${exportCounts.unchanged} unchanged`}
                .
              </p>
              <DownloadLink jobId={job.job_id} file={zip} label="Download organized ZIP" />
            </div>
          )}

        </>
      )}

      {stage === 'ready' && <JobFooter job={job} onDeleted={reset} onNew={reset} />}
    </div>
  );
}
