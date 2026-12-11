/**
 * Test-only fake of the /api/cloud endpoints (used with vi.stubGlobal('fetch', ...)).
 * Records every request so tests can assert headers, bodies and that no other host is called.
 */
export function createFakeCloudServer({ limits, analysis, inspection } = {}) {
  const calls = [];
  const state = { jobs: {}, uploads: [], exportBody: null, convertBody: null, nextId: 1 };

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
      state.uploads.push({ jobId: job.job_id, name, body: init.body });
      job.file_count += 1;
      return json(200, { file_id: `in-${state.uploads.length}`, name, rel_path: name, size_bytes: init.body?.size ?? 0 });
    }
    if (rest === '/analyze' && method === 'POST') {
      Object.assign(job, { status: 'READY', result: { analysis } });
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
    if (rest === '' && method === 'GET') return json(200, publicJob(job));
    return json(404, { detail: 'not found' });
  }

  return { fetchImpl, calls, state };
}
