/**
 * Test-only fake of the /api/cloud endpoints (used with vi.stubGlobal('fetch', ...)).
 * Records every request so tests can assert headers, bodies and that no other host is called.
 */
/*
 * Optional hooks (converter reliability tests):
 *   uploadReject(name)        -> { status, detail } to refuse that one upload, or null
 *   onConvert(job)            -> fields assigned to the job when a conversion starts
 *   convertError()            -> a Response-like object (or a thrown error) for POST /convert
 *   jobGet(job, n)            -> override for the n-th GET of a job (a response, or throw), or null
 */
/*
 * Web organizer (scoped exports):
 *   analysis may be a function (job, state) -> analysis, to depend on what was uploaded
 *   exportFail(body)          -> true to end that export like the server does on failure
 *                                (status READY with an error message, no new ZIP)
 */
const SCOPE_LISTS = {
  organize: ['approved_moves'],
  duplicates: ['approved_duplicates'],
  empty: ['approved_empty_files', 'approved_empty_folders'],
};
const ZIP_NAMES = { organize: 'TaskPilot-organized.zip', duplicates: 'TaskPilot-duplicates.zip', empty: 'TaskPilot-empty-items.zip' };
const LIST_ACTION = {
  approved_moves: 'organize',
  approved_duplicates: 'duplicate',
  approved_empty_files: 'empty_file',
  approved_empty_folders: 'empty_folder',
};

export function createFakeCloudServer({ limits, analysis, inspection, uploadReject, onConvert, convertError, jobGet, exportFail } = {}) {
  const calls = [];
  const state = {
    jobs: {},
    uploads: [],
    exportBody: null,
    exportBodies: [],
    previewBodies: [],
    folders: {},
    convertBody: null,
    nextId: 1,
    gets: {},
  };

  // Mirrors the server's checks of a scoped export: only this scope's lists, at least one item.
  function scopedPlan(body) {
    const allowed = SCOPE_LISTS[body.scope];
    if (!allowed) return { error: 'Unknown export type.' };
    for (const key of Object.keys(LIST_ACTION)) {
      if ((body[key] || []).length && !allowed.includes(key)) return { error: 'This export only includes other items.' };
    }
    const items = allowed.flatMap((key) => (body[key] || []).map((p) => ({ key, path: p })));
    if (!items.length) return { error: 'Select at least one item to export.' };
    const entries = items
      .filter((i) => i.key !== 'approved_empty_folders')
      .map((i) => ({ action: LIST_ACTION[i.key], original_path: i.path, zip_path: `${body.scope}/${i.path}`, size_bytes: 10, note: null }));
    const folders = items
      .filter((i) => i.key === 'approved_empty_folders')
      .map((i) => ({ action: 'empty_folder', original_path: i.path, zip_path: `Empty Section/Empty Folders/${i.path}/` }));
    return { entries, folders };
  }

  const json = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    json: async () => body,
  });

  const publicJob = (job) => ({ files_available: true, inputs: [], outputs: [], result: null, ...job });

  async function fetchImpl(input, init = {}) {
    const url = String(input);
    const method = (init.method || 'GET').toUpperCase();
    calls.push({ url, method, headers: init.headers || {}, body: init.body, credentials: init.credentials });
    const u = new URL(url, 'http://app.test');
    const path = u.pathname;

    if (!path.startsWith('/api/cloud')) return json(404, { detail: 'not a cloud path' });
    if (path === '/api/cloud/limits') {
      return json(200, limits || { max_file_bytes: 100 * 1024 * 1024, max_batch_bytes: 250 * 1024 * 1024, max_files_per_job: 1000 });
    }
    if (path === '/api/cloud/jobs' && method === 'POST') {
      const kind = JSON.parse(init.body).kind;
      const job = { job_id: `job-${state.nextId++}`, kind, status: 'UPLOADING', file_count: 0, total_bytes: 0, expires_at: '2026-12-12T12:00:00Z' };
      state.jobs[job.job_id] = job;
      return json(200, publicJob(job));
    }
    if (path === '/api/cloud/jobs' && method === 'GET') return json(200, Object.values(state.jobs).map(publicJob));

    const m = path.match(/^\/api\/cloud\/jobs\/([^/]+)(\/.*)?$/);
    const job = m && state.jobs[decodeURIComponent(m[1])];
    if (!job) return json(404, { detail: 'Job not found.' });
    const rest = m[2] || '';

    if (rest === '/files' && method === 'PUT') {
      const name = u.searchParams.get('name');
      const refusal = uploadReject?.(name);
      if (refusal) return json(refusal.status, { detail: refusal.detail });
      state.uploads.push({ jobId: job.job_id, name, body: init.body });
      job.file_count += 1;
      return json(200, { file_id: `in-${state.uploads.length}`, name, rel_path: name, size_bytes: init.body?.size ?? 0 });
    }
    if (rest === '/folders' && method === 'POST') {
      if (job.status !== 'UPLOADING') return json(409, { detail: 'This job no longer accepts folders.' });
      const { paths } = JSON.parse(init.body);
      state.folders[job.job_id] = [...(state.folders[job.job_id] || []), ...paths];
      return json(200, { declared: paths.length, refused: 0 });
    }
    if (rest === '/analyze' && method === 'POST') {
      if (!job.file_count && !(state.folders[job.job_id] || []).length) return json(400, { detail: 'Upload at least one file first.' });
      const data = typeof analysis === 'function' ? analysis(job, state) : analysis;
      Object.assign(job, { status: 'READY', result: { analysis: data } });
      return json(200, publicJob(job));
    }
    if (rest === '/export-preview' && method === 'POST') {
      const body = JSON.parse(init.body);
      state.previewBodies.push(body);
      if (!job.result?.analysis) return json(409, { detail: 'Analyze the batch before exporting.' });
      const plan = scopedPlan(body);
      if (plan.error) return json(400, { detail: plan.error });
      return json(200, {
        scope: body.scope,
        zip_name: ZIP_NAMES[body.scope],
        entries: plan.entries,
        folders: plan.folders,
        file_count: plan.entries.length,
        folder_count: plan.folders.length,
        total_bytes: plan.entries.length * 10,
        includes_unselected_files: false,
      });
    }
    if (rest === '/export' && method === 'POST' && JSON.parse(init.body).scope) {
      const body = JSON.parse(init.body);
      state.exportBody = body;
      state.exportBodies.push(body);
      const plan = scopedPlan(body);
      if (plan.error) return json(400, { detail: plan.error });
      if (exportFail?.(body)) {
        Object.assign(job, { status: 'READY', phase_label: 'Export failed.', error_message: 'The ZIP could not be built.' });
        return json(200, publicJob(job));
      }
      const fileId = `zip-${body.scope}`;
      const counts = { organized: 0, duplicates: 0, empty_files: 0, empty_folders: plan.folders.length, unchanged: 0 };
      for (const e of plan.entries) counts[{ organize: 'organized', duplicate: 'duplicates', empty_file: 'empty_files' }[e.action]] += 1;
      const exports = { ...(job.result?.exports || {}), [body.scope]: { ...counts, scope: body.scope, file_id: fileId } };
      Object.assign(job, {
        status: 'COMPLETED',
        error_message: null,
        result: { analysis: job.result.analysis, export: { ...counts, scope: body.scope }, exports },
        outputs: [
          ...(job.outputs || []).filter((o) => o.file_id !== fileId),
          { file_id: fileId, name: ZIP_NAMES[body.scope], size_bytes: 500 },
        ],
      });
      return json(200, publicJob(job));
    }
    if (rest === '/export' && method === 'POST') {
      state.exportBody = JSON.parse(init.body);
      Object.assign(job, {
        status: 'COMPLETED',
        result: { analysis, export: { organized: 1, duplicates: 1, empty_files: 1, unchanged: 0 } },
        outputs: [{ file_id: 'zip-1', name: 'TaskPilot-organized.zip', size_bytes: 1234 }],
      });
      return json(200, publicJob(job));
    }
    if (rest === '/inspect') return json(200, inspection);
    if (rest === '/convert' && method === 'POST') {
      state.convertBody = JSON.parse(init.body);
      if (onConvert) {
        Object.assign(job, onConvert(job));
        if (convertError) return convertError();
        return json(200, publicJob(job));
      }
      Object.assign(job, {
        status: 'COMPLETED',
        phase_label: '1 file(s) converted.',
        result: { items: [{ name: 'red.png', status: 'COMPLETED', output_file_id: 'out-1' }], completed_count: 1, failed_count: 0 },
        outputs: [{ file_id: 'out-1', name: 'red.jpg', size_bytes: 900 }],
      });
      return json(200, publicJob(job));
    }
    if (rest === '' && method === 'DELETE') {
      Object.assign(job, { status: 'DELETED', files_available: false });
      return json(200, publicJob(job));
    }
    if (rest === '' && method === 'GET') {
      state.gets[job.job_id] = (state.gets[job.job_id] || 0) + 1;
      const override = jobGet?.(job, state.gets[job.job_id], json);
      if (override) return override;
      return json(200, publicJob(job));
    }
    return json(404, { detail: 'not found' });
  }

  return { fetchImpl, calls, state };
}
