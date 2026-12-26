/**
 * Phase 3 — TaskPilot cloud processing API client (web, cloud runtime mode only).
 *
 * - Talks to the same origin/base as authentication (AUTH_API_BASE + /api/cloud), with the
 *   HttpOnly session cookie (credentials: 'include') and the in-memory CSRF token on every
 *   state-changing request. Never calls a backend on the user's computer.
 * - Uploads only files the user explicitly selected in the browser, one streamed request per
 *   file (raw body, no multipart). Limits are checked here for a fast message and enforced
 *   again by the server while the bytes arrive.
 * - Production web app (free *.vercel.app + *.onrender.com hosts): every request above is
 *   same-origin and the web host proxies /api/* to the API, so the session cookie stays
 *   first-party. Uploads are the exception: the web host's proxy limits request size, so
 *   file bytes go straight to the API host (UPLOAD_ORIGIN), authorized by a short-lived
 *   token that is valid for one job only. No cookie is sent on that cross-site request.
 */

import { AUTH_API_BASE, csrfHeaders } from './authApi';

const CLOUD_PREFIX = `${AUTH_API_BASE}/api/cloud`;

// Set at build time from frontend/deployment.config.json (vite.config.js); empty in
// development and tests, where uploads use the normal session request.
/* global __TASKPILOT_UPLOAD_ORIGIN__ */
export const UPLOAD_ORIGIN = String(
  typeof __TASKPILOT_UPLOAD_ORIGIN__ !== 'undefined' ? __TASKPILOT_UPLOAD_ORIGIN__ : '',
).replace(/\/+$/, '');
// Refresh the job's upload token when less than this much of its lifetime is left.
const UPLOAD_TOKEN_MARGIN_MS = 60 * 1000;

export const DEFAULT_CLOUD_LIMITS = Object.freeze({
  max_file_bytes: 100 * 1024 * 1024,
  max_batch_bytes: 250 * 1024 * 1024,
  max_files_per_job: 1000,
});

export const TERMINAL_STATUSES = new Set(['READY', 'COMPLETED', 'PARTIAL', 'FAILED', 'EXPIRED', 'DELETED']);

// What the cloud converter accepts (backend conversion_service.ALL_SUPPORTED_SOURCE_EXTS).
// The server also reports it in /limits (converter_extensions); this is the fallback.
export const CONVERTER_EXTENSIONS = Object.freeze([
  '.bmp', '.csv', '.docx', '.gif', '.htm', '.html', '.jpeg', '.jpg', '.json', '.log', '.md',
  '.pdf', '.png', '.ppt', '.pptx', '.svg', '.txt', '.webp', '.xlsm', '.xlsx', '.xml',
]);

export class CloudApiError extends Error {
  constructor(message, { status = 0, isNetworkError = false, isTimeout = false } = {}) {
    super(message);
    this.name = 'CloudApiError';
    this.status = status;
    this.isNetworkError = isNetworkError;
    this.isTimeout = isTimeout;
  }
}

/** A failure that may go away by itself: no connection, a timeout, a cold or busy server. */
export function isTransientCloudError(err) {
  if (!(err instanceof CloudApiError)) return false;
  return err.isNetworkError || err.isTimeout || [429, 500, 502, 503, 504].includes(err.status);
}

function errorMessage(payload, status) {
  const detail = payload?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail.trim();
  if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg).replace(/^Value error,\s*/i, '');
  if (status === 401) return 'Your session has ended. Please sign in again.';
  if (status === 404) return 'This job is no longer available.';
  if (status === 410) return 'This job expired and its files were deleted.';
  if (status === 413) return 'The upload is larger than the allowed limit.';
  if (status >= 500) return 'The TaskPilot service is temporarily unavailable. Please try again.';
  return 'Something went wrong. Please try again.';
}

async function request(path, { method = 'GET', body, rawBody, signal, uploadToken, uploadOrigin = UPLOAD_ORIGIN, timeoutMs = 0 } = {}) {
  if (!timeoutMs) return send(path, { method, body, rawBody, signal, uploadToken, uploadOrigin });
  // A hung request (e.g. while the server restarts) must not stall a status poll forever.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const relay = () => controller.abort();
  signal?.addEventListener('abort', relay, { once: true });
  try {
    return await send(path, { method, body, rawBody, signal: controller.signal, uploadToken, uploadOrigin });
  } catch (err) {
    if (err?.name === 'AbortError' && !signal?.aborted) {
      throw new CloudApiError('The TaskPilot cloud service did not answer in time.', { isTimeout: true });
    }
    throw err;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', relay);
  }
}

async function send(path, { method, body, rawBody, signal, uploadToken, uploadOrigin }) {
  const headers = { Accept: 'application/json' };
  const mutating = method !== 'GET';
  // A direct upload carries its job-scoped token instead of the cookie + CSRF token.
  if (uploadToken) headers.Authorization = `Bearer ${uploadToken}`;
  else if (mutating) Object.assign(headers, csrfHeaders());
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (rawBody !== undefined) headers['Content-Type'] = 'application/octet-stream';
  const base = uploadToken ? `${String(uploadOrigin).replace(/\/+$/, '')}/api/cloud` : CLOUD_PREFIX;

  let response;
  try {
    response = await fetch(`${base}${path}`, {
      method,
      headers,
      credentials: uploadToken ? 'omit' : 'include',
      cache: 'no-store',
      signal,
      body: rawBody !== undefined ? rawBody : body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
    throw new CloudApiError('Cannot reach the TaskPilot cloud service. Check your connection and try again.', {
      isNetworkError: true,
    });
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) throw new CloudApiError(errorMessage(payload, response.status), { status: response.status });
  return payload;
}

const enc = encodeURIComponent;

/** Path to send for an uploaded browser file: its folder-relative path when a folder was picked. */
export function uploadNameFor(file, { stripTopFolder = false } = {}) {
  const rel = typeof file?.webkitRelativePath === 'string' && file.webkitRelativePath ? file.webkitRelativePath : file?.name || '';
  if (!stripTopFolder) return rel;
  const parts = rel.split('/');
  return parts.length > 1 ? parts.slice(1).join('/') : rel;
}

/** Client-side pre-check of a selection against the limits (the server enforces them again). */
export function checkSelection(files, limits = DEFAULT_CLOUD_LIMITS, alreadyUploadedBytes = 0) {
  const tooBig = files.filter((f) => f.size > limits.max_file_bytes);
  if (tooBig.length > 0) {
    return {
      ok: false,
      message: `${tooBig.length === 1 ? `"${tooBig[0].name}" is` : `${tooBig.length} files are`} larger than ${formatBytes(limits.max_file_bytes)}.`,
    };
  }
  const total = files.reduce((sum, f) => sum + f.size, alreadyUploadedBytes);
  if (total > limits.max_batch_bytes) {
    return { ok: false, message: `The selection is ${formatBytes(total)}; one batch can be at most ${formatBytes(limits.max_batch_bytes)}.` };
  }
  if (files.length > (limits.max_files_per_job || Infinity)) {
    return { ok: false, message: `Select at most ${limits.max_files_per_job} files per batch.` };
  }
  return { ok: true, message: null };
}

/**
 * Converter intake: splits a selection into files that can be uploaded and files that
 * cannot, each with a reason (type not convertible, empty, too large, duplicate name).
 * The batch-size limit applies to the accepted files together and is reported as `batchError`.
 */
export function selectConvertibleFiles(files, limits = DEFAULT_CLOUD_LIMITS, extensions = CONVERTER_EXTENSIONS) {
  const allowed = new Set((extensions || CONVERTER_EXTENSIONS).map((e) => String(e).toLowerCase()));
  const accepted = [];
  const rejected = [];
  const names = new Set();
  for (const f of files) {
    const name = String(f?.name || '');
    const dot = name.lastIndexOf('.');
    const ext = dot > 0 ? name.slice(dot).toLowerCase() : '';
    let reason = null;
    if (!ext || !allowed.has(ext)) reason = ext ? `${ext} files can't be converted.` : "Files without an extension can't be converted.";
    else if (f.size === 0) reason = 'The file is empty.';
    else if (f.size > limits.max_file_bytes) reason = `Larger than ${formatBytes(limits.max_file_bytes)}.`;
    else if (names.has(name.toLowerCase())) reason = 'Another selected file has the same name.';
    if (reason) {
      rejected.push({ name, reason });
      continue;
    }
    names.add(name.toLowerCase());
    accepted.push(f);
  }
  let batchError = null;
  const total = accepted.reduce((sum, f) => sum + f.size, 0);
  if (total > limits.max_batch_bytes) {
    batchError = `The convertible files add up to ${formatBytes(total)}; one batch can be at most ${formatBytes(limits.max_batch_bytes)}. Choose fewer files.`;
  } else if (accepted.length > (limits.max_files_per_job || Infinity)) {
    batchError = `Select at most ${limits.max_files_per_job} files per batch.`;
  }
  return { accepted, rejected, batchError };
}

export function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function exportBody({ approvedMoves, approvedDuplicates, approvedEmptyFiles, approvedEmptyFolders, scope }) {
  const body = {
    approved_moves: approvedMoves,
    approved_duplicates: approvedDuplicates,
    approved_empty_files: approvedEmptyFiles,
  };
  if (approvedEmptyFolders !== undefined) body.approved_empty_folders = approvedEmptyFolders;
  if (scope) body.scope = scope;
  return body;
}

/** The server accepts this many folder paths per request; larger folders are sent in parts. */
export const FOLDERS_PER_REQUEST = 5000;

export const cloudApi = {
  limits: () => request('/limits'),
  listJobs: (kind) => request(`/jobs${kind ? `?kind=${enc(kind)}` : ''}`),
  createJob: (kind) => request('/jobs', { method: 'POST', body: { kind } }),
  getJob: (jobId, { signal, timeoutMs = 0 } = {}) => request(`/jobs/${enc(jobId)}`, { signal, timeoutMs }),
  deleteJob: (jobId) => request(`/jobs/${enc(jobId)}`, { method: 'DELETE' }),
  uploadToken: (jobId, { signal } = {}) => request(`/jobs/${enc(jobId)}/upload-token`, { method: 'POST', signal }),
  uploadFile: (jobId, file, name, { signal, uploadToken, uploadOrigin } = {}) =>
    request(`/jobs/${enc(jobId)}/files?name=${enc(name)}`, { method: 'PUT', rawBody: file, signal, uploadToken, uploadOrigin }),
  analyze: (jobId) => request(`/jobs/${enc(jobId)}/analyze`, { method: 'POST' }),
  // Without `scope`, the original combined export (every uploaded file, the approved ones
  // placed). With a scope (organize | duplicates | empty), a page's own ZIP holding only its
  // approved items; the server refuses another workflow's approvals for that scope.
  exportZip: (jobId, { approvedMoves = [], approvedDuplicates = [], approvedEmptyFiles = [], approvedEmptyFolders, scope } = {}) =>
    request(`/jobs/${enc(jobId)}/export`, {
      method: 'POST',
      body: exportBody({ approvedMoves, approvedDuplicates, approvedEmptyFiles, approvedEmptyFolders, scope }),
    }),
  /** What a scoped export would put in its ZIP (checked like the export; nothing is built). */
  exportPreview: (jobId, { approvedMoves = [], approvedDuplicates = [], approvedEmptyFiles = [], approvedEmptyFolders = [], scope } = {}) =>
    request(`/jobs/${enc(jobId)}/export-preview`, {
      method: 'POST',
      body: exportBody({ approvedMoves, approvedDuplicates, approvedEmptyFiles, approvedEmptyFolders, scope }),
    }),
  /** Reports the folders of a picked directory (before analysis) so empty ones can be found. */
  declareFolders: (jobId, paths) => request(`/jobs/${enc(jobId)}/folders`, { method: 'POST', body: { paths } }),
  inspect: (jobId) => request(`/jobs/${enc(jobId)}/inspect`),
  convert: (jobId, targetFormat, conversionMode = null) =>
    request(`/jobs/${enc(jobId)}/convert`, {
      method: 'POST',
      body: { target_format: targetFormat, conversion_mode: conversionMode },
    }),
  preview: (jobId, fileId) => request(`/jobs/${enc(jobId)}/files/${enc(fileId)}/preview`),
  downloadUrl: (jobId, fileId) => `${CLOUD_PREFIX}/jobs/${enc(jobId)}/files/${enc(fileId)}/download`,
  downloadAllUrl: (jobId) => `${CLOUD_PREFIX}/jobs/${enc(jobId)}/outputs.zip`,
  contentUrl: (jobId, fileId) => `${CLOUD_PREFIX}/jobs/${enc(jobId)}/files/${enc(fileId)}/content`,
  pdfPageUrl: (jobId, fileId, page = 0) =>
    `${CLOUD_PREFIX}/jobs/${enc(jobId)}/files/${enc(fileId)}/pdf-page?page=${Number(page) || 0}`,
};

/**
 * Uploads files one at a time into a job. By default stops at the first refusal (limits,
 * names, types) and reports it; files uploaded before that stay in the job.
 *
 * With `continueOnReject`, a refusal that concerns only that file (type, size, name: HTTP
 * 400/409/413/415) is recorded in `rejected` and the next file is uploaded; anything else
 * (session ended, job gone, quota reached, server or connection trouble) still stops the
 * batch. Returns the uploaded records; `rejected` is filled with { name, reason }.
 */
export async function uploadFiles(jobId, entries, { onProgress, signal, uploadOrigin = UPLOAD_ORIGIN, continueOnReject = false, rejected = [] } = {}) {
  const total = entries.reduce((sum, e) => sum + e.file.size, 0);
  let sent = 0;
  const uploaded = [];
  let token = null;
  let tokenExpiresAt = 0;
  for (const [index, entry] of entries.entries()) {
    onProgress?.({ index, count: entries.length, sentBytes: sent, totalBytes: total, name: entry.name });
    let uploadToken;
    if (uploadOrigin) {
      if (!token || Date.now() > tokenExpiresAt - UPLOAD_TOKEN_MARGIN_MS) {
        const issued = await cloudApi.uploadToken(jobId, { signal });
        token = issued?.upload_token;
        tokenExpiresAt = Date.now() + Number(issued?.expires_in || 0) * 1000;
        if (!token) throw new CloudApiError('The upload could not be authorized. Please try again.');
      }
      uploadToken = token;
    }
    try {
      uploaded.push(await cloudApi.uploadFile(jobId, entry.file, entry.name, { signal, uploadToken, uploadOrigin }));
    } catch (err) {
      if (!continueOnReject || !(err instanceof CloudApiError) || ![400, 409, 413, 415].includes(err.status)) throw err;
      rejected.push({ name: entry.name, reason: err.message });
    }
    sent += entry.file.size;
  }
  onProgress?.({ index: entries.length, count: entries.length, sentBytes: sent, totalBytes: total, name: null });
  return uploaded;
}

/** Sends every folder path, in parts the server accepts. Returns the summed counts. */
export async function declareAllFolders(jobId, paths, { chunkSize = FOLDERS_PER_REQUEST } = {}) {
  const total = { declared: 0, refused: 0 };
  for (let i = 0; i < paths.length; i += chunkSize) {
    const res = await cloudApi.declareFolders(jobId, paths.slice(i, i + chunkSize));
    total.declared += Number(res?.declared) || 0;
    total.refused += Number(res?.refused) || 0;
  }
  return total;
}

export const DEFAULT_POLL_POLICY = Object.freeze({
  intervalMs: 800, // first status checks: quick, short jobs finish fast
  maxIntervalMs: 4000, // long conversions: back off so the small server is not kept busy
  requestTimeoutMs: 30000, // one status request
  retryDelaysMs: [1000, 2000, 4000, 8000, 10000, 10000], // after failed status requests in a row
});
let pollDefaults = DEFAULT_POLL_POLICY;

/** Test hook: replace the default poll pacing (null restores it). */
export function configureCloudPolling(policy) {
  pollDefaults = policy ? { ...DEFAULT_POLL_POLICY, ...policy } : DEFAULT_POLL_POLICY;
}

function wait(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Polling stopped', 'AbortError'));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(new DOMException('Polling stopped', 'AbortError'));
    }
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

/**
 * Polls a job until it reaches a resting status.
 *
 * A status request that fails for a reason that may pass (no connection, timeout, server
 * starting or busy) is retried with growing delays; after `retryDelaysMs.length` failures
 * in a row the poll gives up with a CloudApiError whose `pollFailed` is true (the job
 * itself may still be running: the caller can offer to check again). Other errors (job
 * gone, session ended) end the poll at once. The interval grows while the job runs.
 */
export async function pollJob(jobId, { onUpdate, intervalMs, signal, isDone, policy = {} } = {}) {
  const p = { ...pollDefaults, ...(intervalMs ? { intervalMs } : {}), ...policy };
  const done = isDone || ((job) => TERMINAL_STATUSES.has(job.status));
  let delay = p.intervalMs;
  let failures = 0;
  let lastKey = null;
  for (;;) {
    if (signal?.aborted) throw new DOMException('Polling stopped', 'AbortError');
    let job;
    try {
      job = await cloudApi.getJob(jobId, { signal, timeoutMs: p.requestTimeoutMs });
    } catch (err) {
      if (err?.name === 'AbortError' || !isTransientCloudError(err)) throw err;
      if (failures >= p.retryDelaysMs.length) {
        const lost = new CloudApiError(
          "Lost contact with the TaskPilot cloud service, so the job's progress is unknown. It may still be running.",
          { status: err.status, isNetworkError: err.isNetworkError, isTimeout: err.isTimeout },
        );
        lost.pollFailed = true;
        throw lost;
      }
      await wait(p.retryDelaysMs[failures], signal);
      failures += 1;
      continue;
    }
    failures = 0;
    onUpdate?.(job);
    if (done(job)) return job;
    // Progress resets the pace; a job that is not moving is checked less and less often.
    const key = `${job.status}:${job.progress_pct}:${job.phase_label}`;
    delay = key === lastKey ? Math.min(p.maxIntervalMs, Math.round(delay * 1.5)) : p.intervalMs;
    lastKey = key;
    await wait(delay, signal);
  }
}
