/**
 * TaskPilot Cloud Authentication API client (Phase 1C).
 *
 * Security model:
 * - The web session lives ONLY in the HttpOnly `tp_web_session` cookie set by the
 *   backend. JavaScript can never read it, and nothing auth-related is written to
 *   localStorage/sessionStorage.
 * - The CSRF token is kept in module memory only. After a page reload it is
 *   re-fetched from GET /api/auth/me (the cookie proves the session).
 * - All requests use `credentials: 'include'` so the browser attaches the cookie.
 *
 * Base URL:
 * - Development: '' (same-origin). Vite proxies /api/* to the FastAPI backend.
 * - Production: VITE_AUTH_API_BASE_URL, e.g. https://api.taskpilot.com
 *   (cookie Domain=.taskpilot.com, exact-origin credentialed CORS).
 */

export const AUTH_API_BASE = String(import.meta.env.VITE_AUTH_API_BASE_URL || '').replace(/\/+$/, '');
const AUTH_PREFIX = `${AUTH_API_BASE}/api/auth`;

export const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
export const PHONE_RE = /^[+\d\s().-]{6,32}$/;
export const OTP_RE = /^\d{6}$/;

export class AuthApiError extends Error {
  constructor(message, { status = 0, retryAfterSeconds = null, isNetworkError = false, isTimeout = false, code = null } = {}) {
    super(message);
    this.name = 'AuthApiError';
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
    this.isNetworkError = isNetworkError;
    this.isTimeout = isTimeout;
    /** Machine-readable reason from X-TaskPilot-Auth-Error ('email_unavailable' | 'email_send_failed'). */
    this.code = code;
  }

  /** True when the request may have reached the server but no answer came back (cold start, proxy timeout). */
  get outcomeUnknown() {
    return this.isTimeout || this.status === 502 || this.status === 504;
  }
}

// ── Timeouts, retries and the server warm-up signal ────────────────────
// The hosted API sleeps when idle and needs up to about a minute to wake. The web host's
// proxy gives up after 120 s, so one attempt may take up to 90 s. Read-only (GET) requests
// are retried on network errors, timeouts and 502/503/504 until RETRY_BUDGET_MS is used
// up; state-changing requests (sending a code, verifying, signing out) are never retried
// automatically, so nothing is ever sent twice.
export const AUTH_TIMEOUT_MS = 90_000;
const DEFAULT_RETRY_POLICY = Object.freeze({ budgetMs: 100_000, delaysMs: [2_000, 4_000, 8_000, 10_000] });
let retryPolicy = DEFAULT_RETRY_POLICY;

/** Test hook: override (or with no argument restore) the read-request retry policy. */
export function configureAuthRetries(policy) {
  retryPolicy = policy ? { ...DEFAULT_RETRY_POLICY, ...policy } : DEFAULT_RETRY_POLICY;
}
const RETRYABLE_STATUSES = new Set([502, 503, 504]);
/** After this long without an answer the UI says the server is starting. */
export const WARMUP_HINT_MS = 4_000;

const warmupListeners = new Set();
let slowRequests = 0;

/** Subscribes to "the server is slow to answer (probably waking up)". Returns an unsubscribe function. */
export function onServerWarmup(listener) {
  warmupListeners.add(listener);
  return () => {
    warmupListeners.delete(listener);
  };
}

function changeSlow(delta) {
  const before = slowRequests > 0;
  slowRequests = Math.max(0, slowRequests + delta);
  const after = slowRequests > 0;
  if (before !== after) warmupListeners.forEach((fn) => fn(after));
}

/**
 * Reports `promise` as a slow server request after WARMUP_HINT_MS, like the web requests
 * below. The desktop app uses it for sign-in calls made through the Electron main process.
 */
export async function trackSlowRequest(promise) {
  let marked = false;
  const timer = setTimeout(() => {
    marked = true;
    changeSlow(+1);
  }, WARMUP_HINT_MS);
  try {
    return await promise;
  } finally {
    clearTimeout(timer);
    if (marked) changeSlow(-1);
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const NETWORK_MESSAGE = "No connection to the TaskPilot server. Check your internet connection and try again.";
const TIMEOUT_MESSAGE = 'TaskPilot is taking too long to respond. The server may still be starting; please try again.';

// ── In-memory CSRF token (never persisted) ─────────────────────────────
let csrfToken = null;

export function setCsrfToken(token) {
  csrfToken = typeof token === 'string' && token ? token : null;
}

export function hasCsrfToken() {
  return Boolean(csrfToken);
}

/** Header object for state-changing requests to other /api services (Phase 3 cloud). */
export function csrfHeaders() {
  return csrfToken ? { 'X-CSRF-Token': csrfToken } : {};
}

// ── Helpers ────────────────────────────────────────────────────────────
function describeDevice() {
  if (typeof navigator === 'undefined') return 'TaskPilot Web';
  const ua = navigator.userAgent || '';
  const browser = /Edg\//.test(ua)
    ? 'Edge'
    : /Chrome\//.test(ua)
      ? 'Chrome'
      : /Firefox\//.test(ua)
        ? 'Firefox'
        : /Safari\//.test(ua)
          ? 'Safari'
          : 'Browser';
  const os = /Windows/.test(ua) ? 'Windows' : /Mac OS X/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : '';
  return `TaskPilot Web · ${browser}${os ? ` on ${os}` : ''}`;
}

function extractErrorMessage(payload, status) {
  const detail = payload && payload.detail;
  if (typeof detail === 'string' && detail.trim()) return detail.trim();
  if (Array.isArray(detail) && detail.length > 0) {
    // FastAPI/Pydantic validation errors: [{ msg: 'Value error, ...', loc: [...] }]
    const first = detail[0];
    const msg = typeof first?.msg === 'string' ? first.msg.replace(/^Value error,\s*/i, '') : '';
    if (msg) return msg;
  }
  if (status === 429) return 'Too many attempts. Please wait a moment and try again.';
  if (status === 502 || status === 504) {
    return 'TaskPilot did not respond in time. The server may still be starting; please try again.';
  }
  if (status >= 500) return 'The TaskPilot service is temporarily unavailable. Please try again.';
  return 'Something went wrong. Please try again.';
}

async function attempt(path, { method, body, csrf, timeoutMs }) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (csrf && csrfToken) headers['X-CSRF-Token'] = csrfToken;

  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  let timedOut = false;
  const timeoutTimer = controller
    ? setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, timeoutMs)
    : null;
  let markedSlow = false;
  const slowTimer = setTimeout(() => {
    markedSlow = true;
    changeSlow(+1);
  }, WARMUP_HINT_MS);

  let response;
  let payload = null;
  try {
    try {
      response = await fetch(`${AUTH_PREFIX}${path}`, {
        method,
        headers,
        credentials: 'include',
        cache: 'no-store',
        body: body !== undefined ? JSON.stringify(body) : undefined,
        signal: controller?.signal,
      });
    } catch {
      throw new AuthApiError(timedOut ? TIMEOUT_MESSAGE : NETWORK_MESSAGE, {
        isNetworkError: !timedOut,
        isTimeout: timedOut,
      });
    }
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
  } finally {
    if (timeoutTimer) clearTimeout(timeoutTimer);
    clearTimeout(slowTimer);
    if (markedSlow) changeSlow(-1);
  }

  if (!response.ok) {
    const retryHeader = Number.parseInt(response.headers.get('Retry-After') || '', 10);
    throw new AuthApiError(extractErrorMessage(payload, response.status), {
      status: response.status,
      retryAfterSeconds: Number.isFinite(retryHeader) && retryHeader > 0 ? retryHeader : null,
      code: response.headers.get('X-TaskPilot-Auth-Error') || null,
    });
  }
  return payload;
}

function isRetryable(err) {
  if (!(err instanceof AuthApiError)) return false;
  if (err.isNetworkError || err.isTimeout) return true;
  // A 503 that carries an application reason (e.g. email delivery) is an answer, not a cold start.
  return RETRYABLE_STATUSES.has(err.status) && !err.code;
}

async function request(path, { method = 'GET', body, csrf = false, timeoutMs = AUTH_TIMEOUT_MS } = {}) {
  const canRetry = method === 'GET';
  const started = Date.now();
  for (let i = 0; ; i += 1) {
    try {
      return await attempt(path, { method, body, csrf, timeoutMs });
    } catch (err) {
      const { budgetMs, delaysMs } = retryPolicy;
      const delay = delaysMs[Math.min(i, delaysMs.length - 1)];
      if (!canRetry || !isRetryable(err) || Date.now() - started + delay >= budgetMs) throw err;
      changeSlow(+1); // retrying: the server is most likely still waking up
      try {
        await sleep(delay);
      } finally {
        changeSlow(-1);
      }
    }
  }
}

function cleanPhone(phone) {
  const trimmed = typeof phone === 'string' ? phone.trim() : '';
  return trimmed ? trimmed : null;
}

// ── Public API ─────────────────────────────────────────────────────────
export const authApi = {
  capabilities: () => request('/capabilities'),

  me: () => request('/me'),

  startRegistration: ({ fullName, email, phoneNumber, acceptedTerms, acceptedPrivacy, termsVersion, privacyVersion }) =>
    request('/register/start', {
      method: 'POST',
      body: {
        full_name: fullName.trim(),
        email: email.trim(),
        phone_number: cleanPhone(phoneNumber),
        accepted_terms: acceptedTerms === true,
        accepted_privacy: acceptedPrivacy === true,
        terms_version: termsVersion || null,
        privacy_version: privacyVersion || null,
      },
    }),

  requestLoginOtp: ({ email }) => request('/otp/request', { method: 'POST', body: { email: email.trim() } }),

  verifyOtp: ({ email, otp, purpose }) =>
    request('/otp/verify', {
      method: 'POST',
      body: { email: email.trim(), otp: otp.trim(), purpose, device_label: describeDevice() },
    }),

  completeGoogleRegistration: ({ onboardingToken, acceptedTerms, acceptedPrivacy, termsVersion, privacyVersion, phoneNumber }) =>
    request('/google/complete-registration', {
      method: 'POST',
      body: {
        onboarding_token: onboardingToken,
        accepted_terms: acceptedTerms === true,
        accepted_privacy: acceptedPrivacy === true,
        terms_version: termsVersion || null,
        privacy_version: privacyVersion || null,
        phone_number: cleanPhone(phoneNumber),
        device_label: describeDevice(),
      },
    }),

  logout: () => request('/logout', { method: 'POST', csrf: true }),

  logoutAll: () => request('/logout-all', { method: 'POST', csrf: true }),

  listSessions: () => request('/sessions'),

  revokeSession: (sessionId) =>
    request(`/sessions/${encodeURIComponent(sessionId)}/revoke`, { method: 'POST', csrf: true }),

  /** Full-page navigation target that starts the server-side Google OAuth (state + nonce + PKCE). */
  googleStartUrl: () => `${AUTH_PREFIX}/google/start?platform=web`,
};

/** Short reason codes the backend may put in ?auth_error= after a failed Google redirect. */
export const AUTH_ERROR_MESSAGES = {
  google_cancelled: 'Google sign-in was cancelled. You can try again or use an email code instead.',
  google_failed: "Google sign-in couldn't be completed. Please try again.",
};
