'use strict';
/**
 * IPC for desktop authentication (Phase 1D-2), behind window.electronAPI.auth.
 *
 * - Every request must come from the main frame of the TaskPilot window at the app's own
 *   origin (the same sender check as the file helpers); anything else is rejected before
 *   the handler runs.
 * - Every argument is validated and copied field by field; nothing else reaches the
 *   session manager.
 * - Replies are { ok: true, data } or { ok: false, error: { message, status,
 *   retryAfterSeconds, isNetworkError, code } }. Messages are user-facing text only;
 *   code is one of a few known API error codes (e.g. email_unavailable) or null.
 * - The renderer never receives tokens, codes, the PKCE verifier, the onboarding token
 *   or lease contents: only AuthManager.getStatus() and public account/session data.
 */
const { hasOrigin } = require('../origins.cjs');
const { AuthUserError } = require('./authManager.cjs');

const AUTH_CHANNELS = Object.freeze({
  getStatus: 'taskpilot:auth:get-status',
  capabilities: 'taskpilot:auth:capabilities',
  startGoogle: 'taskpilot:auth:start-google',
  cancelGoogle: 'taskpilot:auth:cancel-google',
  requestOtp: 'taskpilot:auth:request-otp',
  startRegistration: 'taskpilot:auth:start-registration',
  verifyOtp: 'taskpilot:auth:verify-otp',
  completeGoogleRegistration: 'taskpilot:auth:complete-google-registration',
  cancelOnboarding: 'taskpilot:auth:cancel-onboarding',
  logout: 'taskpilot:auth:logout',
  logoutAll: 'taskpilot:auth:logout-all',
  switchAccount: 'taskpilot:auth:switch-account',
  listSessions: 'taskpilot:auth:list-sessions',
  revokeSession: 'taskpilot:auth:revoke-session',
  retry: 'taskpilot:auth:retry',
  clearNotice: 'taskpilot:auth:clear-notice',
  dismissWelcome: 'taskpilot:auth:dismiss-welcome',
});
const AUTH_STATUS_EVENT = 'taskpilot:auth:status';

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const OTP_RE = /^\d{6}$/;
const PHONE_RE = /^[+\d\s().-]{6,32}$/;
const VERSION_RE = /^[\w.-]{1,64}$/;
const SESSION_ID_RE = /^[0-9a-fA-F-]{36}$/;

function invalid(message) {
  return new AuthUserError(message, { status: 400 });
}

function asObject(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
}

function validEmail(value) {
  const email = typeof value === 'string' ? value.trim() : '';
  if (!email || email.length > 254 || !EMAIL_RE.test(email)) throw invalid('Enter a valid email address.');
  return email;
}

function optionalPhone(value) {
  if (value === undefined || value === null) return null;
  const phone = typeof value === 'string' ? value.trim() : '';
  if (!phone) return null;
  if (!PHONE_RE.test(phone)) throw invalid('Enter a valid phone number, or leave it empty.');
  return phone;
}

function optionalVersion(value) {
  if (value === undefined || value === null || value === '') return null;
  if (typeof value !== 'string' || !VERSION_RE.test(value)) throw invalid('Invalid policy version.');
  return value;
}

const validators = {
  email: (value) => validEmail(value),
  otp(value) {
    const v = asObject(value);
    const otp = typeof v.otp === 'string' ? v.otp.trim() : '';
    if (!OTP_RE.test(otp)) throw invalid('Enter the 6-digit code from your email.');
    if (v.purpose !== 'login' && v.purpose !== 'register') throw invalid('Invalid request.');
    return { email: validEmail(v.email), otp, purpose: v.purpose };
  },
  registration(value) {
    const v = asObject(value);
    const fullName = typeof v.fullName === 'string' ? v.fullName.trim() : '';
    if (!fullName || fullName.length > 120) throw invalid('Enter your full name.');
    return {
      fullName,
      email: validEmail(v.email),
      phoneNumber: optionalPhone(v.phoneNumber),
      acceptedTerms: v.acceptedTerms === true,
      acceptedPrivacy: v.acceptedPrivacy === true,
      termsVersion: optionalVersion(v.termsVersion),
      privacyVersion: optionalVersion(v.privacyVersion),
    };
  },
  consent(value) {
    const v = asObject(value);
    return {
      acceptedTerms: v.acceptedTerms === true,
      acceptedPrivacy: v.acceptedPrivacy === true,
      phoneNumber: optionalPhone(v.phoneNumber),
      termsVersion: optionalVersion(v.termsVersion),
      privacyVersion: optionalVersion(v.privacyVersion),
    };
  },
  sessionId(value) {
    if (typeof value !== 'string' || !SESSION_ID_RE.test(value)) throw invalid('Invalid session.');
    return value;
  },
};

const REPLY_ERROR_CODES = new Set(['email_unavailable', 'email_send_failed']);

function toReplyError(err) {
  if (err instanceof AuthUserError) {
    return {
      message: err.message,
      status: err.status || 0,
      retryAfterSeconds: err.retryAfterSeconds || null,
      isNetworkError: Boolean(err.isNetworkError),
      code: REPLY_ERROR_CODES.has(err.code) ? err.code : null,
    };
  }
  return { message: 'Something went wrong. Please try again.', status: 0, retryAfterSeconds: null, isNetworkError: false, code: null };
}

/** Registers the auth handlers; returns the channel list. */
function registerAuthIpc({ ipcMain, isTrustedSender, manager, onRejected }) {
  const handle = (channel, name, fn) => {
    ipcMain.handle(channel, async (event, ...args) => {
      if (!isTrustedSender(event)) {
        if (onRejected) onRejected(`auth.${name}`);
        return { ok: false, error: { message: 'Request rejected.', status: 403, retryAfterSeconds: null, isNetworkError: false } };
      }
      try {
        return { ok: true, data: await fn(...args) };
      } catch (err) {
        return { ok: false, error: toReplyError(err) };
      }
    });
  };

  handle(AUTH_CHANNELS.getStatus, 'getStatus', () => manager.getStatus());
  handle(AUTH_CHANNELS.capabilities, 'capabilities', () => manager.capabilities());
  handle(AUTH_CHANNELS.startGoogle, 'startGoogle', () => manager.startGoogleSignIn());
  handle(AUTH_CHANNELS.cancelGoogle, 'cancelGoogle', () => manager.cancelGoogleSignIn());
  handle(AUTH_CHANNELS.requestOtp, 'requestOtp', (email) => manager.requestLoginCode(validators.email(email)));
  handle(AUTH_CHANNELS.startRegistration, 'startRegistration', (form) =>
    manager.startRegistration(validators.registration(form)),
  );
  handle(AUTH_CHANNELS.verifyOtp, 'verifyOtp', (payload) => manager.verifyCode(validators.otp(payload)));
  handle(AUTH_CHANNELS.completeGoogleRegistration, 'completeGoogleRegistration', (payload) =>
    manager.completeGoogleRegistration(validators.consent(payload)),
  );
  handle(AUTH_CHANNELS.cancelOnboarding, 'cancelOnboarding', () => manager.cancelOnboarding());
  handle(AUTH_CHANNELS.logout, 'logout', () => manager.logout());
  handle(AUTH_CHANNELS.logoutAll, 'logoutAll', () => manager.logoutAll());
  handle(AUTH_CHANNELS.switchAccount, 'switchAccount', () => manager.switchAccount());
  handle(AUTH_CHANNELS.listSessions, 'listSessions', () => manager.listSessions());
  handle(AUTH_CHANNELS.revokeSession, 'revokeSession', (id) => manager.revokeSession(validators.sessionId(id)));
  handle(AUTH_CHANNELS.retry, 'retry', () => manager.retry());
  handle(AUTH_CHANNELS.clearNotice, 'clearNotice', () => manager.clearNotice());
  handle(AUTH_CHANNELS.dismissWelcome, 'dismissWelcome', () => manager.dismissWelcome());
  return Object.values(AUTH_CHANNELS);
}

/**
 * Pushes status snapshots to the TaskPilot window only (main frame at the app origin).
 * Returns the unsubscribe function.
 */
function forwardAuthStatus({ manager, getMainWindow, rendererOrigin }) {
  return manager.subscribe((status) => {
    const win = getMainWindow();
    if (!win || win.isDestroyed()) return;
    const contents = win.webContents;
    try {
      if (!hasOrigin(contents.getURL(), rendererOrigin)) return;
    } catch {
      return;
    }
    contents.send(AUTH_STATUS_EVENT, status);
  });
}

module.exports = { AUTH_CHANNELS, AUTH_STATUS_EVENT, forwardAuthStatus, registerAuthIpc, validators };
