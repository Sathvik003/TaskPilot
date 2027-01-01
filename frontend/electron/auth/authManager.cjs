'use strict';
/**
 * Desktop authentication session manager (Electron main process, Phase 1D-2).
 *
 * Holds every secret of the desktop session and never hands one to the renderer:
 * - access token: main-process memory only (never persisted, never sent over IPC)
 * - refresh token, offline lease, cached JWKS, last-seen times: encrypted with
 *   safeStorage (secureStore.cjs); memory-only when encryption is unavailable
 * - PKCE verifier, OAuth state, authorization codes, onboarding token: memory only, for
 *   the duration of one sign-in
 * The renderer only receives getStatus(): state, public profile, session id, offline
 * time remaining, persistence mode and user-facing notices.
 *
 * Session rules:
 * - Refreshes before the access token expires (single flight; the refresh token rotates
 *   on every refresh and the new one is persisted before anything else happens).
 * - 401/403 from the server: credentials are cleared immediately (revoked, expired or a
 *   replayed refresh token).
 * - Genuine network failure only (CloudNetworkError): offline grace per offlinePolicy.cjs.
 *   A temporary 503 from the API itself (CloudServiceUnavailableError) is handled the
 *   same way - never a sign-out - but its message is shown instead of "can't reach".
 *   Other server errors never grant offline access.
 * - The offline lease is never extended offline; a backwards clock jump pauses offline
 *   access until the next successful online refresh.
 * - Logout clears local credentials always, and revokes the cloud session when online.
 */
const os = require('node:os');
const { createPkcePair, createState } = require('./pkce.cjs');
const { startLoopbackCallback } = require('./loopbackServer.cjs');
const { CloudHttpError, CloudNetworkError, CloudServiceUnavailableError } = require('./cloudClient.cjs');
const { ISSUER, decodeJwtPayload, sanitizeJwks, verifyJwt } = require('./jwtVerify.cjs');
const { LEASE_AUDIENCE, LEASE_TOKEN_USE, detectClockRollback, evaluateOfflineGrace } = require('./offlinePolicy.cjs');

const REFRESH_MARGIN_MS = 60_000;
const MIN_REFRESH_DELAY_MS = 15_000;
const ACCESS_MIN_VALIDITY_MS = 30_000;
const RETRY_BASE_MS = 60_000;
const RETRY_MAX_MS = 5 * 60_000;
// The production API sleeps when idle (free hosting). While it starts, its gateway answers
// 502/503/504 without reaching TaskPilot; sign-in requests then wait for it to come up.
const WAKE_DEADLINE_MS = 90_000;
const WAKE_POLL_MS = 3_000;
const CLOCK_TICK_MS = 60_000;
const LAST_SEEN_PERSIST_MS = 5 * 60_000;
const ONBOARDING_TTL_MS = 14 * 60_000; // server onboarding token lives 15 minutes
const SESSION_ID_RE = /^[0-9a-fA-F-]{36}$/;

const USER_FIELDS = [
  'id', 'email', 'full_name', 'phone_number', 'avatar_url', 'bio', 'terms_version', 'privacy_version',
  'email_verified_at', 'terms_accepted_at', 'privacy_accepted_at',
];
const PREF_FIELDS = ['reduced_motion', 'default_nav', 'converter_shortcut', 'sync_summary_enabled'];
const SESSION_FIELDS = [
  'id', 'platform', 'device_label', 'created_at', 'last_seen_at', 'idle_expires_at', 'max_expires_at', 'revoked_at', 'is_active',
];
const CAPABILITY_FIELDS = [
  'runtime_mode', 'env', 'email_mode', 'email_delivery_ready', 'google_oauth_enabled', 'web_max_file_bytes',
  'web_max_batch_bytes', 'desktop_offline_grace_hours', 'current_terms_version', 'current_privacy_version',
];

const MESSAGES = Object.freeze({
  sessionEnded: 'Your session has ended. Please sign in again.',
  signedOut: 'You have been signed out.',
  signedOutOffline:
    'You have been signed out on this computer. TaskPilot is offline, so the cloud session could not be ended now; you can end it from Account settings on another device.',
  signedOutAll: 'You have been signed out on all devices.',
  switchAccount: 'Signed out. Sign in with the account you want to use.',
  unreachable: "Can't reach the TaskPilot sign-in service. Check your internet connection and try again.",
  needOnline: 'You need to be online for this. Check your internet connection and try again.',
  onboardingExpired: 'This sign-up session is no longer valid. Please continue with Google again.',
  browserFailed: 'TaskPilot could not open your web browser for Google sign-in.',
  memoryOnly:
    "This computer doesn't offer secure storage for your sign-in, so TaskPilot keeps it in memory only. You'll need to sign in again after restarting TaskPilot.",
  badResponse: 'The TaskPilot sign-in service returned an unexpected response. Please try again.',
  serviceUnavailable: 'The TaskPilot sign-in service is temporarily unavailable. Please try again in a few minutes.',
  timedOut: 'The TaskPilot sign-in service took too long to respond. Please try again.',
});

/** An error whose message is safe to show to the user (never contains secrets). */
class AuthUserError extends Error {
  constructor(message, { status = 0, retryAfterSeconds = null, isNetworkError = false, code = null } = {}) {
    super(message);
    this.name = 'AuthUserError';
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
    this.isNetworkError = isNetworkError;
    this.code = code;
  }
}

function pick(obj, fields) {
  if (!obj || typeof obj !== 'object') return null;
  const out = {};
  for (const f of fields) if (obj[f] !== undefined) out[f] = obj[f];
  return out;
}

function toUserError(err, fallbackNetworkMessage = MESSAGES.unreachable) {
  if (err instanceof AuthUserError) return err;
  if (err instanceof CloudServiceUnavailableError) {
    // The API answered: show its own message (already checked for secrets), not "can't reach".
    return new AuthUserError(err.serverMessage || MESSAGES.serviceUnavailable, { status: 503, code: err.code });
  }
  if (err instanceof CloudNetworkError) {
    let message = fallbackNetworkMessage;
    if (fallbackNetworkMessage === MESSAGES.unreachable) {
      // A gateway answer means the internet works but the service is down or still starting.
      if (err.kind === 'timeout') message = MESSAGES.timedOut;
      else if (err.kind === 'gateway') message = MESSAGES.serviceUnavailable;
    }
    return new AuthUserError(message, { isNetworkError: true });
  }
  if (err instanceof CloudHttpError) {
    return new AuthUserError(err.message, { status: err.status, retryAfterSeconds: err.retryAfterSeconds });
  }
  return new AuthUserError('Something went wrong. Please try again.');
}

function defaultDeviceLabel() {
  const name = { win32: 'Windows', darwin: 'macOS', linux: 'Linux' }[os.platform()] || 'Desktop';
  return `TaskPilot Desktop · ${name}`;
}

function isValidSessionResponse(resp) {
  return (
    resp && typeof resp === 'object' &&
    typeof resp.access_jwt === 'string' && resp.access_jwt.length > 20 &&
    typeof resp.desktop_offline_lease === 'string' &&
    typeof resp.refresh_token === 'string' && resp.refresh_token.length >= 16 &&
    typeof resp.session_id === 'string' && SESSION_ID_RE.test(resp.session_id) &&
    resp.user && typeof resp.user.id === 'string' &&
    Number.isFinite(resp.access_expires_in_seconds) && resp.access_expires_in_seconds > 0
  );
}

function isValidRecord(rec) {
  return (
    rec && typeof rec === 'object' && typeof rec.refreshToken === 'string' && rec.refreshToken.length >= 16 &&
    typeof rec.sessionId === 'string' && rec.user && typeof rec.user.id === 'string'
  );
}

class AuthManager {
  #cloud;
  #store;
  #openExternal;
  #startLoopback;
  #deviceLabel;
  #now;
  #timers;
  #loopbackTimeoutMs;
  #log;
  #issuer;

  #record = null; // persisted part (refresh token, lease, jwks, profile, times)
  #access = null; // { token, expMs } — memory only
  #google = null; // { pkce, loopback, userCancelled }
  #onboarding = null; // { token, verifier, expiresAtMs }
  #generation = 0; // bumps whenever credentials are cleared or replaced
  #refreshing = null;
  #refreshTimer = null;
  #retryTimer = null;
  #retryDelayMs = RETRY_BASE_MS;
  #offlineReason = MESSAGES.unreachable; // shown when offline grace is not possible
  #clockTimer = null;
  #lastSeenPersistedMs = 0;
  #persistence = 'memory_only';
  #listeners = new Set();
  #status;

  constructor({
    cloud,
    store,
    openExternal,
    startLoopback = startLoopbackCallback,
    deviceLabel = defaultDeviceLabel(),
    now = Date.now,
    timers = { setTimeout, clearTimeout, setInterval, clearInterval },
    loopbackTimeoutMs,
    log = () => {},
    issuer = ISSUER,
  }) {
    this.#cloud = cloud;
    this.#store = store;
    this.#openExternal = openExternal;
    this.#startLoopback = startLoopback;
    this.#deviceLabel = deviceLabel;
    this.#now = now;
    this.#timers = timers;
    this.#loopbackTimeoutMs = loopbackTimeoutMs;
    this.#log = log;
    this.#issuer = issuer;
    this.#status = {
      state: 'loading',
      mode: null,
      user: null,
      preferences: null,
      sessionId: null,
      offline: null,
      persistence: 'memory_only',
      signingIn: null,
      onboarding: null,
      notice: null,
      welcome: null,
      unavailableReason: null,
    };
  }

  // ── status ──────────────────────────────────────────────────────────
  /** The only view of the session the renderer ever gets. Contains no secrets. */
  getStatus() {
    const s = this.#status;
    return {
      state: s.state,
      mode: s.mode,
      user: s.user ? pick(s.user, USER_FIELDS) : null,
      preferences: s.preferences ? pick(s.preferences, PREF_FIELDS) : null,
      sessionId: s.sessionId,
      offline: s.offline ? { remainingSeconds: s.offline.remainingSeconds, expiresAt: s.offline.expiresAt } : null,
      persistence: this.#persistence,
      persistenceMessage: this.#persistence === 'memory_only' ? MESSAGES.memoryOnly : null,
      signingIn: s.signingIn ? { method: s.signingIn.method } : null,
      onboarding: s.onboarding ? {} : null,
      notice: s.notice ? { type: s.notice.type, message: s.notice.message } : null,
      welcome: s.welcome ? { name: s.welcome.name, email: s.welcome.email } : null,
      unavailableReason: s.unavailableReason,
    };
  }

  /**
   * Phase 2A: the credential the MAIN process attaches to the renderer's requests to the
   * local backend, so new local records are owned by the signed-in user. Never sent over
   * IPC and never part of getStatus(). Online: the in-memory access token while it is
   * still valid. Offline (verified grace only): the offline lease. Otherwise null.
   */
  localApiCredential() {
    if (!this.#record || this.#status.state !== 'authenticated') return null;
    if (this.#status.mode === 'online' && this.#access && this.#access.expMs - this.#now() > 5_000) {
      return this.#access.token;
    }
    if (this.#status.mode === 'offline' && this.#record.lease) {
      const ev = evaluateOfflineGrace({ record: this.#record, nowMs: this.#now(), issuer: this.#issuer });
      return ev.allowed ? this.#record.lease : null;
    }
    return null;
  }

  subscribe(fn) {
    this.#listeners.add(fn);
    return () => this.#listeners.delete(fn);
  }

  #setStatus(patch) {
    this.#status = { ...this.#status, ...patch };
    const snapshot = this.getStatus();
    for (const fn of this.#listeners) {
      try {
        fn(snapshot);
      } catch {
        // a listener failure must not break the session logic
      }
    }
  }

  // ── lifecycle ───────────────────────────────────────────────────────
  async init() {
    this.#persistence = this.#store && this.#store.isAvailable() ? 'encrypted' : 'memory_only';
    this.#startClock();
    const rec = this.#persistence === 'encrypted' ? this.#store.load() : null;
    if (!isValidRecord(rec)) {
      if (rec) this.#store.clear();
      this.#setStatus({ state: 'signed_out', mode: null });
      return this.getStatus();
    }
    this.#record = rec;
    this.#setStatus({ state: 'loading', user: rec.user, preferences: rec.preferences || null, sessionId: rec.sessionId });
    await this.refreshNow();
    return this.getStatus();
  }

  shutdown() {
    this.#cancelTimers();
    if (this.#clockTimer) this.#timers.clearInterval(this.#clockTimer);
    this.#clockTimer = null;
    if (this.#google) this.#google.loopback.cancel();
    if (this.#record && !detectClockRollback({ nowMs: this.#now(), lastSeenLocalMs: this.#record.lastSeenLocalMs })) {
      this.#record.lastSeenLocalMs = Math.max(this.#record.lastSeenLocalMs || 0, this.#now());
      this.#persist();
    }
  }

  // ── refresh / offline ───────────────────────────────────────────────
  /** Single-flight refresh. Resolves true when an online session is active afterwards. */
  refreshNow() {
    if (!this.#record) return Promise.resolve(false);
    if (!this.#refreshing) {
      this.#refreshing = this.#doRefresh().finally(() => {
        this.#refreshing = null;
      });
    }
    return this.#refreshing;
  }

  async #doRefresh() {
    const rec = this.#record;
    const gen = this.#generation;
    let resp;
    try {
      resp = await this.#cloud.post('/desktop/refresh', { refresh_token: rec.refreshToken });
    } catch (err) {
      if (gen !== this.#generation) return false;
      return this.#handleRefreshFailure(err);
    }
    if (gen !== this.#generation) return false; // signed out meanwhile
    if (!isValidSessionResponse(resp)) return this.#handleRefreshFailure(new CloudHttpError(MESSAGES.badResponse, { status: 500 }));
    await this.#applySession(resp, { gen });
    return gen + 1 === this.#generation;
  }

  #handleRefreshFailure(err) {
    if (err instanceof CloudHttpError && err.isAuthRejection) {
      this.#clearCredentials({ type: 'info', message: MESSAGES.sessionEnded });
      return false;
    }
    if (err instanceof CloudNetworkError) {
      this.#enterOffline(err);
      return false;
    }
    // The server answered with some other error: never a reason for offline grace.
    this.#scheduleRetry();
    if (this.#access && this.#access.expMs - this.#now() > ACCESS_MIN_VALIDITY_MS) return false;
    this.#access = null;
    this.#setStatus({
      state: 'unavailable',
      mode: null,
      offline: null,
      unavailableReason: (err && err.message) || MESSAGES.unreachable,
    });
    return false;
  }

  #enterOffline(err) {
    this.#offlineReason =
      err instanceof CloudServiceUnavailableError ? err.serverMessage || MESSAGES.serviceUnavailable : MESSAGES.unreachable;
    this.#access = null;
    this.#scheduleRetry();
    this.#evaluateOffline();
  }

  #evaluateOffline() {
    const ev = evaluateOfflineGrace({ record: this.#record, nowMs: this.#now(), issuer: this.#issuer });
    if (ev.allowed) {
      this.#setStatus({
        state: 'authenticated',
        mode: 'offline',
        user: this.#record.user,
        preferences: this.#record.preferences || null,
        sessionId: this.#record.sessionId,
        offline: { remainingSeconds: Math.floor(ev.remainingMs / 1000), expiresAt: new Date(ev.expiresAtLocalMs).toISOString() },
        unavailableReason: null,
      });
      this.#touchLastSeen();
      return;
    }
    this.#setStatus({
      state: 'unavailable',
      mode: null,
      offline: null,
      unavailableReason: ev.reason === 'no_lease' ? this.#offlineReason : ev.message,
    });
  }

  #scheduleRetry() {
    if (this.#retryTimer) this.#timers.clearTimeout(this.#retryTimer);
    const delay = this.#retryDelayMs;
    this.#retryDelayMs = Math.min(this.#retryDelayMs * 2, RETRY_MAX_MS);
    this.#retryTimer = this.#timers.setTimeout(() => {
      this.#retryTimer = null;
      this.refreshNow();
    }, delay);
  }

  #scheduleRefresh(ttlMs) {
    if (this.#refreshTimer) this.#timers.clearTimeout(this.#refreshTimer);
    const delay = Math.max(MIN_REFRESH_DELAY_MS, ttlMs - REFRESH_MARGIN_MS);
    this.#refreshTimer = this.#timers.setTimeout(() => {
      this.#refreshTimer = null;
      this.refreshNow();
    }, delay);
  }

  #cancelTimers() {
    for (const key of ['refresh', 'retry']) {
      const t = key === 'refresh' ? this.#refreshTimer : this.#retryTimer;
      if (t) this.#timers.clearTimeout(t);
    }
    this.#refreshTimer = null;
    this.#retryTimer = null;
    this.#retryDelayMs = RETRY_BASE_MS;
  }

  #startClock() {
    if (this.#clockTimer) return;
    this.#clockTimer = this.#timers.setInterval(() => this.tick(), CLOCK_TICK_MS);
    if (this.#clockTimer && typeof this.#clockTimer.unref === 'function') this.#clockTimer.unref();
  }

  /** Runs every minute: tracks the clock high-water mark and keeps offline time current. */
  tick() {
    const rec = this.#record;
    if (!rec) return;
    if (this.#status.mode === 'offline' || this.#status.state === 'unavailable') {
      if (this.#status.mode === 'offline') this.#evaluateOffline();
      return;
    }
    this.#touchLastSeen();
  }

  /** Raises the persisted last-seen local time (never lowers it). */
  #touchLastSeen() {
    const rec = this.#record;
    if (!rec) return;
    const nowMs = this.#now();
    if (detectClockRollback({ nowMs, lastSeenLocalMs: rec.lastSeenLocalMs })) return;
    rec.lastSeenLocalMs = Math.max(rec.lastSeenLocalMs || 0, nowMs);
    if (nowMs - this.#lastSeenPersistedMs >= LAST_SEEN_PERSIST_MS) this.#persist();
  }

  #persist() {
    if (!this.#record || this.#persistence !== 'encrypted') return false;
    const ok = this.#store.save(this.#record);
    if (ok) {
      this.#lastSeenPersistedMs = this.#now();
      return true;
    }
    // Never leave an older record (with an already-rotated refresh token) on disk.
    this.#store.clear();
    this.#persistence = 'memory_only';
    this.#log('secure storage write failed; the session is now kept in memory only');
    return false;
  }

  async #applySession(resp, { welcome = false, gen = this.#generation } = {}) {
    if (!isValidSessionResponse(resp)) throw new AuthUserError(MESSAGES.badResponse);
    const nowMs = this.#now();
    const prev = this.#record;

    let jwks = prev && prev.jwks ? prev.jwks : null;
    try {
      const fetched = sanitizeJwks(await this.#cloud.get('/jwks'));
      if (fetched) jwks = fetched;
    } catch {
      // keep the cached JWKS; the lease check below decides whether offline use is possible
    }
    if (gen !== this.#generation) return; // signed out while the JWKS was loading

    let lease = resp.desktop_offline_lease;
    let leaseClaims = null;
    try {
      const unverified = decodeJwtPayload(lease);
      leaseClaims = verifyJwt(lease, jwks, { audience: LEASE_AUDIENCE, tokenUse: LEASE_TOKEN_USE, nowSeconds: unverified.iat, issuer: this.#issuer });
      if (leaseClaims.sub !== resp.user.id || leaseClaims.sid !== resp.session_id) leaseClaims = null;
    } catch {
      leaseClaims = null;
    }
    if (!leaseClaims) {
      lease = null;
      this.#log('offline lease could not be verified; offline access is unavailable for this session');
    }

    if (prev && prev.sessionId !== resp.session_id && prev.refreshToken) {
      // A different session replaces the stored one (account switch): end the old one.
      this.#cloud.post('/desktop/logout', { refresh_token: prev.refreshToken }).catch(() => {});
    }

    this.#generation += 1;
    this.#record = {
      refreshToken: resp.refresh_token,
      lease,
      jwks: lease ? jwks : null,
      user: pick(resp.user, USER_FIELDS),
      preferences: pick(resp.preferences, PREF_FIELDS),
      sessionId: resp.session_id,
      lastOnline: { serverMs: leaseClaims ? leaseClaims.iat * 1000 : nowMs, localMs: nowMs },
      lastSeenLocalMs: nowMs,
    };
    this.#access = { token: resp.access_jwt, expMs: nowMs + resp.access_expires_in_seconds * 1000 };
    this.#onboarding = null;
    this.#persist(); // the rotated refresh token is saved before anything else happens

    if (this.#retryTimer) this.#timers.clearTimeout(this.#retryTimer);
    this.#retryTimer = null;
    this.#retryDelayMs = RETRY_BASE_MS;
    this.#scheduleRefresh(resp.access_expires_in_seconds * 1000);

    this.#setStatus({
      state: 'authenticated',
      mode: 'online',
      user: this.#record.user,
      preferences: this.#record.preferences,
      sessionId: this.#record.sessionId,
      offline: null,
      signingIn: null,
      onboarding: null,
      notice: null,
      unavailableReason: null,
      welcome: welcome ? { name: this.#record.user.full_name, email: this.#record.user.email } : this.#status.welcome,
    });
  }

  #clearCredentials(notice = null) {
    this.#generation += 1;
    this.#cancelTimers();
    if (this.#google) {
      this.#google.loopback.cancel();
      this.#google = null;
    }
    this.#access = null;
    this.#record = null;
    this.#onboarding = null;
    if (this.#store) this.#store.clear();
    this.#setStatus({
      state: 'signed_out',
      mode: null,
      user: null,
      preferences: null,
      sessionId: null,
      offline: null,
      signingIn: null,
      onboarding: null,
      welcome: null,
      unavailableReason: null,
      notice,
    });
  }

  async #withAccess(fn) {
    if (!this.#record) throw new AuthUserError('You are not signed in.', { status: 401 });
    if (!this.#access || this.#access.expMs - this.#now() < ACCESS_MIN_VALIDITY_MS) await this.refreshNow();
    if (!this.#access) {
      if (!this.#record) throw new AuthUserError(MESSAGES.sessionEnded, { status: 401 });
      throw new AuthUserError(MESSAGES.needOnline, { isNetworkError: true });
    }
    try {
      return await fn(this.#access.token);
    } catch (err) {
      if (err instanceof CloudHttpError && err.status === 401) {
        this.#access = null;
        await this.refreshNow();
        if (!this.#access) throw toUserError(err);
        try {
          return await fn(this.#access.token);
        } catch (retryErr) {
          throw toUserError(retryErr, MESSAGES.needOnline);
        }
      }
      throw toUserError(err, MESSAGES.needOnline);
    }
  }

  // ── sign-in: Google (system browser + loopback + PKCE) ──────────────
  async startGoogleSignIn() {
    if (this.#google) {
      this.#google.userCancelled = true;
      this.#google.loopback.cancel();
      this.#google = null;
    }
    const pkce = createPkcePair();
    const state = createState();
    let loopback;
    try {
      loopback = await this.#startLoopback({ expectedState: state, timeoutMs: this.#loopbackTimeoutMs });
    } catch (err) {
      this.#setStatus({ signingIn: null, notice: { type: 'error', message: err.message || MESSAGES.browserFailed } });
      return { ok: false };
    }
    const flow = { pkce, loopback, userCancelled: false };
    this.#google = flow;
    this.#setStatus({ signingIn: { method: 'google' }, notice: null });

    const url = this.#cloud.googleStartUrl({ redirectUri: loopback.redirectUri, codeChallenge: pkce.challenge, state });
    try {
      await this.#openExternal(url);
    } catch {
      loopback.cancel();
      if (this.#google === flow) this.#google = null;
      this.#setStatus({ signingIn: null, notice: { type: 'error', message: MESSAGES.browserFailed } });
      return { ok: false };
    }

    let outcome;
    try {
      outcome = await loopback.result;
    } catch (err) {
      if (this.#google !== flow) return { ok: false };
      this.#google = null;
      const notice = flow.userCancelled
        ? { type: 'info', message: 'Google sign-in was cancelled.' }
        : { type: err.code === 'cancelled' ? 'info' : 'error', message: err.message };
      this.#setStatus({ signingIn: null, notice });
      return { ok: false };
    }
    if (this.#google !== flow) return { ok: false };
    this.#google = null;

    if (outcome.type === 'onboarding') {
      this.#onboarding = { token: outcome.onboardingToken, verifier: pkce.verifier, expiresAtMs: this.#now() + ONBOARDING_TTL_MS };
      this.#setStatus({ state: 'onboarding', signingIn: null, onboarding: {}, notice: null });
      return { ok: true, onboarding: true };
    }
    try {
      const resp = await this.#cloud.post('/desktop/exchange', {
        code: outcome.code,
        code_verifier: pkce.verifier,
        device_label: this.#deviceLabel,
      });
      await this.#applySession(resp);
      return { ok: true };
    } catch (err) {
      this.#setStatus({ signingIn: null, notice: { type: 'error', message: toUserError(err).message } });
      return { ok: false };
    }
  }

  cancelGoogleSignIn() {
    if (this.#google) {
      this.#google.userCancelled = true;
      this.#google.loopback.cancel();
    }
    return { ok: true };
  }

  async completeGoogleRegistration({ acceptedTerms, acceptedPrivacy, phoneNumber, termsVersion, privacyVersion }) {
    const ob = this.#onboarding;
    if (!ob || ob.expiresAtMs <= this.#now()) {
      this.#onboarding = null;
      this.#setStatus({ state: 'signed_out', onboarding: null, notice: { type: 'error', message: MESSAGES.onboardingExpired } });
      throw new AuthUserError(MESSAGES.onboardingExpired, { status: 401 });
    }
    let codeResp;
    try {
      codeResp = await this.#cloud.post('/google/complete-registration', {
        onboarding_token: ob.token,
        // Proves this app started the sign-in: the onboarding token alone passed through
        // the browser, the verifier never left this process.
        code_verifier: ob.verifier,
        accepted_terms: acceptedTerms === true,
        accepted_privacy: acceptedPrivacy === true,
        terms_version: termsVersion || null,
        privacy_version: privacyVersion || null,
        phone_number: phoneNumber || null,
        device_label: this.#deviceLabel,
      });
    } catch (err) {
      if (err instanceof CloudHttpError && err.status === 401) {
        this.#onboarding = null;
        this.#setStatus({
          state: 'signed_out',
          onboarding: null,
          notice: { type: 'error', message: `${err.message} Please continue with Google again to restart sign-up.` },
        });
      }
      throw toUserError(err);
    }
    // The onboarding token is single use: it is gone whatever happens next.
    this.#onboarding = null;
    if (!codeResp || typeof codeResp.code !== 'string') throw new AuthUserError(MESSAGES.badResponse);
    try {
      const resp = await this.#cloud.post('/desktop/exchange', {
        code: codeResp.code,
        code_verifier: ob.verifier,
        device_label: this.#deviceLabel,
      });
      await this.#applySession(resp, { welcome: true });
      return { ok: true };
    } catch (err) {
      const userErr = toUserError(err);
      this.#setStatus({
        state: 'signed_out',
        onboarding: null,
        notice: { type: 'error', message: `Your account was created, but signing in failed: ${userErr.message} Please sign in again.` },
      });
      throw userErr;
    }
  }

  cancelOnboarding() {
    this.#onboarding = null;
    this.#setStatus({
      state: 'signed_out',
      onboarding: null,
      notice: { type: 'info', message: 'Google sign-up was cancelled. No account was created.' },
    });
    return { ok: true };
  }

  // ── waking a sleeping API ───────────────────────────────────────────
  /**
   * Waits until the API answers (any HTTP reply from TaskPilot itself), polling the harmless
   * capabilities endpoint while the hosting gateway reports the service as starting.
   * Resolves false on a timeout, a real network failure, or after WAKE_DEADLINE_MS.
   */
  async #wakeServer() {
    const deadline = this.#now() + WAKE_DEADLINE_MS;
    for (;;) {
      try {
        await this.#cloud.get('/capabilities');
        return true;
      } catch (err) {
        if (err instanceof CloudServiceUnavailableError || err instanceof CloudHttpError) return true; // TaskPilot answered
        if (!(err instanceof CloudNetworkError) || err.kind !== 'gateway') return false;
        if (this.#now() + WAKE_POLL_MS > deadline) return false;
        await new Promise((resolve) => this.#timers.setTimeout(resolve, WAKE_POLL_MS));
      }
    }
  }

  /**
   * Runs a sign-in request; when the hosting gateway answered instead of TaskPilot (the
   * request never reached the service, so nothing was sent or used up), waits for the
   * service to start and tries exactly once more.
   */
  async #withWake(send) {
    try {
      return await send();
    } catch (err) {
      const gateway = err instanceof CloudNetworkError && !(err instanceof CloudServiceUnavailableError) && err.kind === 'gateway';
      if (!gateway) throw err;
      this.#log('sign-in service is starting; waiting for it');
      if (!(await this.#wakeServer())) throw err;
      return send();
    }
  }

  // ── sign-in: email one-time code ───────────────────────────────────
  async requestLoginCode(email) {
    try {
      const resp = await this.#withWake(() => this.#cloud.post('/otp/request', { email }));
      return { message: resp && typeof resp.message === 'string' ? resp.message : null };
    } catch (err) {
      throw toUserError(err);
    }
  }

  async startRegistration(form) {
    try {
      const resp = await this.#withWake(() =>
        this.#cloud.post('/register/start', {
          full_name: form.fullName,
          email: form.email,
          phone_number: form.phoneNumber || null,
          accepted_terms: form.acceptedTerms === true,
          accepted_privacy: form.acceptedPrivacy === true,
          terms_version: form.termsVersion || null,
          privacy_version: form.privacyVersion || null,
        }),
      );
      return { message: resp && typeof resp.message === 'string' ? resp.message : null };
    } catch (err) {
      throw toUserError(err);
    }
  }

  async verifyCode({ email, otp, purpose }) {
    let resp;
    try {
      resp = await this.#withWake(() =>
        this.#cloud.post('/desktop/otp/verify', { email, otp, purpose, device_label: this.#deviceLabel }),
      );
    } catch (err) {
      throw toUserError(err);
    }
    await this.#applySession(resp, { welcome: purpose === 'register' });
    return { ok: true };
  }

  /**
   * Phase 4: runs `fn(accessToken)` for a TaskPilot API call made by the MAIN process (the
   * desktop Code Optimizer), with the same rules as account calls: a fresh online access
   * token (refreshed when about to expire), one refresh-and-retry after a 401, and
   * user-safe errors. Never uses the offline lease; the token never leaves this process.
   */
  withAccessToken(fn) {
    if (typeof fn !== 'function') return Promise.reject(new TypeError('fn must be a function'));
    return this.#withAccess(fn);
  }

  async capabilities() {
    try {
      return pick(await this.#cloud.get('/capabilities'), CAPABILITY_FIELDS);
    } catch (err) {
      throw toUserError(err, "Can't reach the TaskPilot sign-in service to load sign-in options.");
    }
  }

  // ── session management ─────────────────────────────────────────────
  async logout({ notice } = {}) {
    const rec = this.#record;
    let revokedRemotely = false;
    if (rec) {
      // Credentials are cleared locally first, so nothing can use them again.
      this.#clearCredentials(null);
      try {
        await this.#cloud.post('/desktop/logout', { refresh_token: rec.refreshToken });
        revokedRemotely = true;
      } catch (err) {
        // 401: the server already considers the session ended.
        revokedRemotely = err instanceof CloudHttpError && err.isAuthRejection;
      }
    } else {
      this.#clearCredentials(null);
    }
    const message = notice || (revokedRemotely || !rec ? MESSAGES.signedOut : MESSAGES.signedOutOffline);
    this.#setStatus({ notice: { type: revokedRemotely || !rec ? 'success' : 'info', message } });
    return { ok: true, revokedRemotely };
  }

  async logoutAll() {
    await this.#withAccess((token) => this.#cloud.post('/logout-all', undefined, { bearer: token }));
    this.#clearCredentials({ type: 'success', message: MESSAGES.signedOutAll });
    return { ok: true };
  }

  switchAccount() {
    return this.logout({ notice: MESSAGES.switchAccount });
  }

  async listSessions() {
    const resp = await this.#withAccess((token) => this.#cloud.get('/sessions', { bearer: token }));
    const list = Array.isArray(resp && resp.sessions) ? resp.sessions : [];
    return list.map((s) => pick(s, SESSION_FIELDS));
  }

  async revokeSession(sessionId) {
    if (typeof sessionId !== 'string' || !SESSION_ID_RE.test(sessionId)) throw new AuthUserError('Invalid session.');
    if (this.#record && sessionId === this.#record.sessionId) return this.logout();
    await this.#withAccess((token) =>
      this.#cloud.post(`/sessions/${sessionId}/revoke`, undefined, { bearer: token }),
    );
    return { ok: true };
  }

  async retry() {
    if (this.#record) {
      this.#retryDelayMs = RETRY_BASE_MS;
      await this.refreshNow();
    } else if (this.#status.state !== 'onboarding') {
      this.#setStatus({ state: 'signed_out', unavailableReason: null });
    }
    return this.getStatus();
  }

  clearNotice() {
    this.#setStatus({ notice: null });
    return { ok: true };
  }

  dismissWelcome() {
    this.#setStatus({ welcome: null });
    return { ok: true };
  }
}

module.exports = { AuthManager, AuthUserError, MESSAGES, defaultDeviceLabel };
