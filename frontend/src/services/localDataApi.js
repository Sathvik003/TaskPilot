/**
 * Phase 2A: legacy local history (records created before sign-in) — desktop only.
 *
 * Calls go to the local backend with the usual X-TaskPilot-Token. In the desktop app the
 * Electron main process attaches the signed-in user's credential to these requests; this
 * page never sees or sends a token itself.
 */
import { authorizedFetch } from './organizerApi';

const API_BASE_URL =
  (typeof import.meta !== 'undefined' && import.meta.env?.VITE_API_BASE_URL) || 'http://127.0.0.1:8000';

async function readError(response, fallback) {
  try {
    const data = await response.json();
    const detail = data?.detail;
    if (typeof detail === 'string') return { message: detail, data: null };
    if (detail && typeof detail.message === 'string') return { message: detail.message, data: detail };
  } catch {
    // fall through
  }
  return { message: fallback, data: null };
}

export async function getLegacySummary() {
  const response = await authorizedFetch(`${API_BASE_URL}/local-data/legacy`, { method: 'GET' });
  if (!response.ok) {
    const { message } = await readError(response, 'Could not load local history.');
    const err = new Error(message);
    err.status = response.status;
    throw err;
  }
  return response.json();
}

/** expected: the counts the user confirmed ({ sessions, execution_jobs, conversion_jobs, conversion_history }). */
export async function claimLegacyHistory(expected) {
  const response = await authorizedFetch(`${API_BASE_URL}/local-data/legacy/claim`, {
    method: 'POST',
    body: JSON.stringify({
      confirm: true,
      expected: {
        sessions: expected.sessions,
        execution_jobs: expected.execution_jobs,
        conversion_jobs: expected.conversion_jobs,
        conversion_history: expected.conversion_history,
      },
    }),
  });
  if (!response.ok) {
    const { message, data } = await readError(response, 'Could not claim local history.');
    const err = new Error(message);
    err.status = response.status;
    err.unclaimed = data?.unclaimed || null;
    err.code = data?.code || null;
    throw err;
  }
  return response.json();
}
