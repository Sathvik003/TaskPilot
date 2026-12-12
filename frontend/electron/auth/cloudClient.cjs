'use strict';
/**
 * HTTP client for the TaskPilot cloud auth API, used only by the Electron main process.
 *
 * Errors are classified so the session logic can tell them apart:
 * - CloudNetworkError: no HTTP answer at all (DNS, connection refused/reset, offline,
 *   timeout), or a gateway answer that means the auth service itself could not be
 *   reached (502/503/504). Only these allow offline grace.
 * - CloudHttpError: the auth service answered with an error. 401/403 means the session
 *   is no longer valid and credentials must be cleared immediately.
 * Redirects are never followed. Nothing is logged; error messages never contain tokens.
 */
const LOOPBACK_HOSTNAMES = new Set(['127.0.0.1', 'localhost', '[::1]']);
// Long enough for a sleeping free-tier API to wake (Render Free: about one minute). A
// computer that is really offline fails at once (no connection), not after this wait.
const DEFAULT_TIMEOUT_MS = 75_000;
const UNREACHABLE_STATUSES = new Set([502, 503, 504]);

class CloudNetworkError extends Error {
  constructor(message = 'The TaskPilot sign-in service cannot be reached.') {
    super(message);
    this.name = 'CloudNetworkError';
    this.isNetworkError = true;
  }
}

class CloudHttpError extends Error {
  constructor(message, { status, retryAfterSeconds = null }) {
    super(message);
    this.name = 'CloudHttpError';
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
  }

  get isAuthRejection() {
    return this.status === 401 || this.status === 403;
  }
}

/** https anywhere, or http only on this computer (development). No credentials or paths. */
function parseAuthBaseUrl(raw) {
  let url;
  try {
    url = new URL(String(raw));
  } catch {
    throw new Error('The TaskPilot auth API address is not a valid URL.');
  }
  const loopback = LOOPBACK_HOSTNAMES.has(url.hostname);
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback)) {
    throw new Error('The TaskPilot auth API must use https (http is only allowed on this computer).');
  }
  if (url.username || url.password) throw new Error('The TaskPilot auth API address must not contain credentials.');
  if ((url.pathname && url.pathname !== '/') || url.search || url.hash) {
    throw new Error('The TaskPilot auth API address must be an origin only (no path or query).');
  }
  return url.origin;
}

function extractDetail(payload, status) {
  const detail = payload && payload.detail;
  if (typeof detail === 'string' && detail.trim()) return detail.trim().slice(0, 300);
  if (Array.isArray(detail) && detail[0] && typeof detail[0].msg === 'string') {
    return detail[0].msg.replace(/^Value error,\s*/i, '').slice(0, 300);
  }
  if (status === 429) return 'Too many attempts. Please wait a moment and try again.';
  if (status >= 500) return 'The TaskPilot service is temporarily unavailable. Please try again.';
  return 'Something went wrong. Please try again.';
}

function createCloudClient({ baseUrl, fetchImpl = globalThis.fetch, timeoutMs = DEFAULT_TIMEOUT_MS, userAgent = 'TaskPilot-Desktop' }) {
  const origin = parseAuthBaseUrl(baseUrl);
  if (typeof fetchImpl !== 'function') throw new Error('fetch is not available in this Electron build.');

  async function request(method, path, { body, bearer } = {}) {
    if (!/^\/[A-Za-z0-9/_-]*$/.test(path)) throw new Error('Invalid auth API path.');
    const headers = { Accept: 'application/json', 'User-Agent': userAgent };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (bearer) headers.Authorization = `Bearer ${bearer}`;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let response;
    try {
      response = await fetchImpl(`${origin}/api/auth${path}`, {
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        redirect: 'error',
        cache: 'no-store',
        credentials: 'omit',
        signal: controller.signal,
      });
    } catch {
      throw new CloudNetworkError();
    } finally {
      clearTimeout(timer);
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    if (UNREACHABLE_STATUSES.has(response.status)) throw new CloudNetworkError();
    if (!response.ok) {
      const retry = Number.parseInt(response.headers?.get?.('Retry-After') || '', 10);
      throw new CloudHttpError(extractDetail(payload, response.status), {
        status: response.status,
        retryAfterSeconds: Number.isFinite(retry) && retry > 0 ? retry : null,
      });
    }
    return payload;
  }

  return Object.freeze({
    origin,
    get: (path, opts) => request('GET', path, opts),
    post: (path, body, opts = {}) => request('POST', path, { ...opts, body }),
    /** The system-browser URL that starts the desktop Google sign-in. */
    googleStartUrl({ redirectUri, codeChallenge, state }) {
      const params = new URLSearchParams({
        platform: 'desktop',
        redirect_uri: redirectUri,
        code_challenge: codeChallenge,
        state,
      });
      return `${origin}/api/auth/google/start?${params.toString()}`;
    },
  });
}

module.exports = { CloudHttpError, CloudNetworkError, createCloudClient, parseAuthBaseUrl };
