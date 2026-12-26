import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  checkSelection,
  cloudApi,
  declareAllFolders,
  DEFAULT_CLOUD_LIMITS,
  pollJob,
  uploadFiles,
} from '../../../services/cloudApi';
import {
  analysisCounts,
  BATCH_STORAGE_KEY,
  CloudOrganizerContext,
  LEGACY_JOB_STORAGE_KEY,
  requestForScope,
} from './cloudOrganizerStore';

const BUSY_STATUSES = ['UPLOADING', 'ANALYZING', 'EXPORTING'];
const EMPTY_SELECTIONS = Object.freeze({
  moves: new Set(),
  duplicates: new Set(),
  emptyFiles: new Set(),
  emptyFolders: new Set(),
});

function readStoredBatch() {
  try {
    const raw = window.sessionStorage.getItem(BATCH_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.jobId === 'string') return parsed;
    }
    const legacy = window.sessionStorage.getItem(LEGACY_JOB_STORAGE_KEY);
    if (legacy) return { jobId: legacy, foldersKnown: false, source: null, rootName: null, folderCount: 0 };
  } catch {
    // storage unavailable or unreadable: nothing to restore
  }
  return null;
}

function storeBatch(meta) {
  try {
    window.sessionStorage.removeItem(LEGACY_JOB_STORAGE_KEY);
    if (meta) window.sessionStorage.setItem(BATCH_STORAGE_KEY, JSON.stringify(meta));
    else window.sessionStorage.removeItem(BATCH_STORAGE_KEY);
  } catch {
    // storage unavailable: the batch is simply not restored after a reload
  }
}

function duplicateNameError(entries) {
  const seen = new Set();
  for (const e of entries) {
    const key = e.name.toLowerCase();
    if (seen.has(key)) {
      return `Two selected files are both named "${e.name}". Choose a folder to keep their paths, or rename one.`;
    }
    seen.add(key);
  }
  return null;
}

/**
 * Holds the web organizer batch for the three pages. `enabled` is true only in the cloud
 * runtime (web); otherwise it renders its children with a null context and makes no request.
 */
export default function CloudOrganizerProvider({ enabled, children }) {
  const [limits, setLimits] = useState(DEFAULT_CLOUD_LIMITS);
  const [meta, setMeta] = useState(null); // { jobId, source, rootName, foldersKnown, folderCount }
  const [job, setJob] = useState(null);
  // idle | restoring | uploading | folders | analyzing | ready | exporting | failed
  const [stage, setStage] = useState(() => (enabled && readStoredBatch() ? 'restoring' : 'idle'));
  const [uploadProgress, setUploadProgress] = useState(null);
  const [skipped, setSkipped] = useState([]);
  const [error, setError] = useState(null);
  const [exportingScope, setExportingScope] = useState(null);
  const [exportErrors, setExportErrors] = useState({});
  const [selections, setSelections] = useState(EMPTY_SELECTIONS);
  const selectionJob = useRef(null);
  const alive = useRef(true);
  const pollAbort = useRef(null);
  const busy = useRef(false);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      pollAbort.current?.abort();
    };
  }, []);

  const adopt = useCallback((next) => {
    if (!alive.current || !next) return;
    setJob(next);
    // A new analysis starts with nothing selected; the user chooses every action.
    const key = next.result?.analysis ? next.job_id : null;
    if (key && selectionJob.current !== key) {
      selectionJob.current = key;
      setSelections(EMPTY_SELECTIONS);
    }
  }, []);

  const follow = useCallback(
    async (jobId) => {
      pollAbort.current?.abort();
      const controller = new AbortController();
      pollAbort.current = controller;
      const finished = await pollJob(jobId, {
        signal: controller.signal,
        onUpdate: (j) => alive.current && setJob(j),
        isDone: (j) => !BUSY_STATUSES.includes(j.status),
      });
      adopt(finished);
      return finished;
    },
    [adopt],
  );

  const forget = useCallback(() => {
    pollAbort.current?.abort();
    storeBatch(null);
    selectionJob.current = null;
    setMeta(null);
    setJob(null);
    setStage('idle');
    setUploadProgress(null);
    setSkipped([]);
    setExportingScope(null);
    setExportErrors({});
    setSelections(EMPTY_SELECTIONS);
  }, []);

  // Limits and the batch of this browser tab (kept while moving between pages and reloads).
  useEffect(() => {
    if (!enabled) return undefined;
    let active = true;
    cloudApi
      .limits()
      .then((l) => active && l && setLimits(l))
      .catch(() => {});
    const saved = readStoredBatch();
    if (saved) {
      cloudApi
        .getJob(saved.jobId)
        .then(async (j) => {
          if (!active) return;
          if (!j || j.kind !== 'organizer' || !j.files_available || j.status === 'UPLOADING' || j.status === 'FAILED') {
            storeBatch(null);
            setStage('idle');
            return;
          }
          setMeta(saved);
          adopt(j);
          if (j.status === 'ANALYZING' || j.status === 'EXPORTING') {
            setStage(j.status === 'ANALYZING' ? 'analyzing' : 'exporting');
            const done = await follow(j.job_id);
            if (active) setStage(done.result?.analysis ? 'ready' : 'failed');
          } else {
            setStage('ready');
          }
        })
        .catch(() => {
          if (!active) return;
          storeBatch(null);
          setStage('idle');
        });
    }
    return () => {
      active = false;
    };
  }, [enabled, adopt, follow]);

  /** Uploads a batch from browserFolders (files, folder input, directory picker, drop). */
  const startBatch = useCallback(
    async (batch) => {
      if (busy.current) return;
      setError(null);
      const entries = batch?.entries || [];
      const emptyFolders = batch?.foldersKnown ? batch.emptyFolders || [] : [];
      if (entries.length === 0 && emptyFolders.length === 0) {
        setError(
          batch?.source === 'files' || !batch
            ? 'No files were selected.'
            : 'The chosen folder is empty: it has no files and no sub-folders to check.',
        );
        return;
      }
      const check = checkSelection(
        entries.map((e) => e.file),
        limits,
      );
      if (!check.ok) {
        setError(check.message);
        return;
      }
      const nameError = duplicateNameError(entries);
      if (nameError) {
        setError(nameError);
        return;
      }

      busy.current = true;
      pollAbort.current?.abort();
      const nextMeta = {
        jobId: null,
        source: batch.source || null,
        rootName: batch.rootName || null,
        foldersKnown: Boolean(batch.foldersKnown),
        folderCount: Number(batch.folderCount) || 0,
      };
      selectionJob.current = null;
      setSelections(EMPTY_SELECTIONS);
      setSkipped([]);
      setExportErrors({});
      setStage('uploading');
      setUploadProgress(null);
      let created = null;
      try {
        created = await cloudApi.createJob('organizer');
        nextMeta.jobId = created.job_id;
        storeBatch(nextMeta);
        setMeta(nextMeta);
        setJob(created);
        const rejected = [];
        const uploaded = await uploadFiles(created.job_id, entries, {
          onProgress: (p) => alive.current && setUploadProgress(p),
          continueOnReject: true,
          rejected,
        });
        if (alive.current) setSkipped(rejected);
        if (uploaded.length === 0 && emptyFolders.length === 0) {
          throw new Error('None of the selected files could be uploaded.');
        }
        if (emptyFolders.length > 0) {
          setStage('folders');
          await declareAllFolders(created.job_id, emptyFolders);
        }
        setStage('analyzing');
        await cloudApi.analyze(created.job_id);
        const done = await follow(created.job_id);
        if (!alive.current) return;
        if (!done.result?.analysis) {
          setError(done.error_message || 'The files could not be analyzed.');
          setStage('failed');
        } else {
          setStage('ready');
        }
      } catch (err) {
        if (!alive.current || err?.name === 'AbortError') return;
        if (created && !err?.pollFailed) cloudApi.deleteJob(created.job_id).catch(() => {});
        if (err?.pollFailed) {
          setStage('failed');
        } else {
          storeBatch(null);
          setMeta(null);
          setJob(null);
          setStage('idle');
        }
        setError(err.message);
      } finally {
        busy.current = false;
      }
    },
    [follow, limits],
  );

  /** Opens an earlier batch of this user (from the history list). */
  const openBatch = useCallback(
    async (jobId) => {
      if (busy.current) return;
      setError(null);
      try {
        const j = await cloudApi.getJob(jobId);
        if (!j || j.kind !== 'organizer' || !j.files_available || !j.result?.analysis) {
          setError('That batch can no longer be opened.');
          return;
        }
        pollAbort.current?.abort();
        // Folder information is not stored on the server: an empty-folder list is shown
        // only when the analysis found some.
        const folders = (j.result.analysis.empty_items?.empty_folders || []).length;
        const nextMeta = { jobId, source: null, rootName: null, foldersKnown: folders > 0, folderCount: 0 };
        storeBatch(nextMeta);
        setMeta(nextMeta);
        setSkipped([]);
        setExportErrors({});
        selectionJob.current = null;
        adopt(j);
        if (j.status === 'EXPORTING') {
          setStage('exporting');
          await follow(jobId);
        }
        if (alive.current) setStage('ready');
      } catch (err) {
        if (alive.current && err?.name !== 'AbortError') setError(err.message);
      }
    },
    [adopt, follow],
  );

  const deleteBatch = useCallback(async () => {
    if (!job) return;
    await cloudApi.deleteJob(job.job_id);
    forget();
  }, [forget, job]);

  const recheck = useCallback(async () => {
    if (!job) return;
    setError(null);
    try {
      const done = await follow(job.job_id);
      if (alive.current) setStage(done.result?.analysis ? 'ready' : 'failed');
    } catch (err) {
      if (alive.current && err?.name !== 'AbortError') setError(err.message);
    }
  }, [follow, job]);

  /** Server check of what this page's ZIP would contain (the request is kept for confirm). */
  const previewExport = useCallback(
    async (scope) => {
      if (!job) throw new Error('No batch is open.');
      const request = requestForScope(scope, selections);
      const preview = await cloudApi.exportPreview(job.job_id, request);
      return { preview, request };
    },
    [job, selections],
  );

  /** Builds this page's ZIP from exactly the request that was previewed and confirmed. */
  const runExport = useCallback(
    async (scope, request) => {
      if (!job || exportingScope) return null;
      setExportErrors((e) => ({ ...e, [scope]: null }));
      setExportingScope(scope);
      setStage('exporting');
      try {
        await cloudApi.exportZip(job.job_id, request);
        const done = await follow(job.job_id);
        if (!alive.current) return null;
        if (done.status !== 'COMPLETED' || done.error_message || !done.result?.exports?.[scope]) {
          setExportErrors((e) => ({ ...e, [scope]: done.error_message || 'The ZIP could not be built.' }));
        }
        return done;
      } catch (err) {
        if (alive.current && err?.name !== 'AbortError') setExportErrors((e) => ({ ...e, [scope]: err.message }));
        return null;
      } finally {
        if (alive.current) {
          setExportingScope(null);
          setStage('ready');
        }
      }
    },
    [exportingScope, follow, job],
  );

  const setSelection = useCallback((kind, update) => {
    setSelections((s) => ({ ...s, [kind]: typeof update === 'function' ? update(s[kind]) : new Set(update) }));
  }, []);

  const analysis = job?.result?.analysis || null;
  const counts = useMemo(() => analysisCounts(analysis), [analysis]);

  const exportFor = useCallback(
    (scope) => {
      const summary = job?.result?.exports?.[scope];
      if (!summary) return null;
      const file = (job.outputs || []).find((o) => o.file_id === summary.file_id);
      return file ? { summary, file } : null;
    },
    [job],
  );

  const value = useMemo(
    () => ({
      limits,
      meta,
      job,
      analysis,
      stage,
      uploadProgress,
      skipped,
      error,
      setError,
      exportingScope,
      exportErrors,
      selections,
      setSelection,
      counts,
      startBatch,
      openBatch,
      closeBatch: forget,
      deleteBatch,
      recheck,
      previewExport,
      runExport,
      exportFor,
    }),
    [
      limits,
      meta,
      job,
      analysis,
      stage,
      uploadProgress,
      skipped,
      error,
      exportingScope,
      exportErrors,
      selections,
      setSelection,
      counts,
      startBatch,
      openBatch,
      forget,
      deleteBatch,
      recheck,
      previewExport,
      runExport,
      exportFor,
    ],
  );

  return <CloudOrganizerContext.Provider value={enabled ? value : null}>{children}</CloudOrganizerContext.Provider>;
}
