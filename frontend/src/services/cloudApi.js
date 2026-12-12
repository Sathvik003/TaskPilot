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

export class CloudApiError extends Error {
  constructor(message, { status = 0, isNetworkError = false } = {}) {
    super(message);
    this.name = 'CloudApiError';
    this.status = status;
    this.isNetworkError = isNetworkError;
  }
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

async function request(path, { method = 'GET', body, rawBody, signal, uploadToken, uploadOrigin = UPLOAD_ORIGIN } = {}) {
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

export function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export const cloudApi = {
  limits: () => request('/limits'),
  listJobs: (kind) => request(`/jobs${kind ? `?kind=${enc(kind)}` : ''}`),
  createJob: (kind) => request('/jobs', { method: 'POST', body: { kind } }),
  getJob: (jobId) => request(`/jobs/${enc(jobId)}`),
  deleteJob: (jobId) => request(`/jobs/${enc(jobId)}`, { method: 'DELETE' }),
  uploadToken: (jobId, { signal } = {}) => request(`/jobs/${enc(jobId)}/upload-token`, { method: 'POST', signal }),
  uploadFile: (jobId, file, name, { signal, uploadToken, uploadOrigin } = {}) =>
    request(`/jobs/${enc(jobId)}/files?name=${enc(name)}`, { method: 'PUT', rawBody: file, signal, uploadToken, uploadOrigin }),
  analyze: (jobId) => request(`/jobs/${enc(jobId)}/analyze`, { method: 'POST' }),
  exportZip: (jobId, { approvedMoves = [], approvedDuplicates = [], approvedEmptyFiles = [] } = {}) =>
    request(`/jobs/${enc(jobId)}/export`, {
      method: 'POST',
      body: {
        approved_moves: approvedMoves,
        approved_duplicates: approvedDuplicates,
        approved_empty_files: approvedEmptyFiles,
      },
    }),
  inspect: (jobId) => request(`/jobs/${enc(jobId)}/inspect`),
  convert: (jobId, targetFormat, conversionMode = null) =>
    request(`/jobs/${enc(jobId)}/convert`, {
      method: 'POST',
      body: { target_format: targetFormat, conversion_mode: conversionMode },
    }),
  preview: (jobId, fileId) => request(`/jobs/${enc(jobId)}/files/${enc(fileId)}/preview`),
  downloadUrl: (jobId, fileId) => `${CLOUD_PREFIX}/jobs/${enc(jobId)}/files/${enc(fileId)}/download`,
  contentUrl: (jobId, fileId) => `${CLOUD_PREFIX}/jobs/${enc(jobId)}/files/${enc(fileId)}/content`,
  pdfPageUrl: (jobId, fileId, page = 0) =>
    `${CLOUD_PREFIX}/jobs/${enc(jobId)}/files/${enc(fileId)}/pdf-page?page=${Number(page) || 0}`,
};

/**
 * Uploads files one at a time into a job. Stops at the first refusal (limits, names, types)
 * and reports it; files uploaded before that stay in the job.
 */
export async function uploadFiles(jobId, entries, { onProgress, signal, uploadOrigin = UPLOAD_ORIGIN } = {}) {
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
    uploaded.push(await cloudApi.uploadFile(jobId, entry.file, entry.name, { signal, uploadToken, uploadOrigin }));
    sent += entry.file.size;
  }
  onProgress?.({ index: entries.length, count: entries.length, sentBytes: sent, totalBytes: total, name: null });
  return uploaded;
}

/** Polls a job until it reaches a resting status. */
export async function pollJob(jobId, { onUpdate, intervalMs = 800, signal, isDone } = {}) {
  const done = isDone || ((job) => TERMINAL_STATUSES.has(job.status));
  for (;;) {
    if (signal?.aborted) throw new DOMException('Polling stopped', 'AbortError');
    const job = await cloudApi.getJob(jobId);
    onUpdate?.(job);
    if (done(job)) return job;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}
