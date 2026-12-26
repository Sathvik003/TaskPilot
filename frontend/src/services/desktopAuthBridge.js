/**
 * Desktop (Electron) authentication bridge (Phase 1D-2).
 *
 * In the desktop app, sign-in runs in the Electron main process: the access token,
 * refresh token, authorization codes, PKCE verifier, onboarding token and offline lease
 * never reach this page. The page only sends requests through window.electronAPI.auth
 * and receives status snapshots (state, public profile, offline time left).
 *
 * In a normal browser window.electronAPI does not exist and the web (cookie) client in
 * authApi.js is used unchanged.
 */
import { AuthApiError } from './authApi';

/** The preload's auth API when running inside the TaskPilot desktop app, else null. */
export function getDesktopAuthBridge() {
  if (typeof window === 'undefined') return null;
  const auth = window.electronAPI?.auth;
  return auth && typeof auth.getStatus === 'function' && typeof auth.onStatusChange === 'function' ? auth : null;
}

/** Calls a bridge method and unwraps its { ok, data } / { ok: false, error } reply. */
export async function callDesktop(fn, ...args) {
  let reply;
  try {
    reply = await fn(...args);
  } catch {
    throw new AuthApiError('TaskPilot could not complete this sign-in request. Please try again.');
  }
  if (reply && reply.ok === true) return reply.data;
  const e = (reply && reply.error) || {};
  throw new AuthApiError(typeof e.message === 'string' && e.message ? e.message : 'Something went wrong. Please try again.', {
    status: Number.isFinite(e.status) ? e.status : 0,
    retryAfterSeconds: Number.isFinite(e.retryAfterSeconds) ? e.retryAfterSeconds : null,
    isNetworkError: Boolean(e.isNetworkError),
    code: e.code === 'email_unavailable' || e.code === 'email_send_failed' ? e.code : null,
  });
}

/** "2 h 15 min", "45 min", "less than a minute". */
export function formatRemaining(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return m > 0 ? `${h} h ${m} min` : `${h} h`;
  if (m > 0) return `${m} min`;
  return 'less than a minute';
}
