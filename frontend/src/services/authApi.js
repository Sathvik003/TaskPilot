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
  constructor(message, { status = 0, retryAfterSeconds = null, isNetworkError = false } = {}) {
    super(message);
    this.name = 'AuthApiError';
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
    this.isNetworkError = isNetworkError;
  }
}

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
  if (status >= 500) return 'The TaskPilot service is temporarily unavailable. Please try again.';
  return 'Something went wrong. Please try again.';
}

async function request(path, { method = 'GET', body, csrf = false } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (csrf && csrfToken) headers['X-CSRF-Token'] = csrfToken;

  let response;
  try {
    response = await fetch(`${AUTH_PREFIX}${path}`, {
      method,
      headers,
      credentials: 'include',
      cache: 'no-store',
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new AuthApiError('Cannot reach the TaskPilot authentication service. Check that the backend is running.', {
      isNetworkError: true,
    });
  }

  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const retryHeader = Number.parseInt(response.headers.get('Retry-After') || '', 10);
    throw new AuthApiError(extractErrorMessage(payload, response.status), {
      status: response.status,
      retryAfterSeconds: Number.isFinite(retryHeader) && retryHeader > 0 ? retryHeader : null,
    });
  }
  return payload;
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
