// @vitest-environment node
/**
 * Desktop session manager: sign-in flows, token handling, refresh rotation/replay,
 * revocation, offline grace, clock rollback, logout and account switching.
 * All cloud calls are faked; no network, no real accounts, no files.
 */
import { describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { AuthManager } = require('../auth/authManager.cjs');
const { s256Challenge } = require('../auth/pkce.cjs');
const {
  HOUR,
  SID_A,
  SID_B,
  allStrings,
  createFakeCloud,
  createFakeLoopback,
  createManualTimers,
  createMemoryStore,
  createSigner,
  httpError,
  makeUser,
  networkDown,
  sessionResponse,
} = require('./fixtures/authFixtures.cjs');

const T0 = Date.UTC(2026, 11, 6, 10, 0, 0);

function setup({ storeOptions, routes = {}, start = T0, issuer } = {}) {
  const signer = createSigner();
  const clock = { now: start };
  const nowSeconds = () => Math.floor(clock.now / 1000);
  const cloud = createFakeCloud({
    'GET /jwks': () => signer.jwks,
    'POST /desktop/otp/verify': ({ body }) => sessionResponse(signer, { userId: body.email.split('@')[0], nowSeconds: nowSeconds() }),
    'POST /desktop/refresh': () => sessionResponse(signer, { nowSeconds: nowSeconds() }),
    'POST /desktop/logout': () => ({ ok: true, message: 'Desktop session revoked.' }),
    ...routes,
  });
  const store = createMemoryStore(storeOptions);
  const loopback = createFakeLoopback();
  const timers = createManualTimers();
  const opened = [];
  const manager = new AuthManager({
    cloud,
    store,
    openExternal: async (url) => opened.push(url),
    startLoopback: loopback.start,
    now: () => clock.now,
    timers,
    deviceLabel: 'TaskPilot Desktop · Test',
    ...(issuer ? { issuer } : {}),
  });
  const statuses = [];
  manager.subscribe((s) => statuses.push(s));
  return { signer, clock, nowSeconds, cloud, store, loopback, timers, opened, manager, statuses };
}

async function signInWithOtp(ctx, email = 'user-1@example.test') {
  await ctx.manager.init();
  await ctx.manager.verifyCode({ email, otp: '123456', purpose: 'login' });
}

/** Every value the renderer could ever see must be free of secrets. */
function expectNoSecrets(statuses, ...secrets) {
  const strings = statuses.flatMap((s) => allStrings(s));
  for (const secret of secrets.filter(Boolean)) {
    for (const s of strings) expect(s.includes(secret)).toBe(false);
  }
}

describe('token issuer', () => {
  const PROD = 'https://taskpilot-api.onrender.com';
  const prodVerify = (signer, nowSeconds) => ({ body }) =>
    sessionResponse(signer, { userId: body.email.split('@')[0], nowSeconds: nowSeconds(), leaseIss: PROD });

  it('accepts offline leases from the configured issuer (production: the API origin)', async () => {
    const ctx = setup({ issuer: PROD });
    ctx.cloud.handlers['POST /desktop/otp/verify'] = prodVerify(ctx.signer, ctx.nowSeconds);
    await signInWithOtp(ctx);
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'online' });
    expect(ctx.store.record.lease).toBeTruthy(); // offline use is available
  });

  it('never keeps a lease from any other issuer (no offline use from it)', async () => {
    const ctx = setup();
    ctx.cloud.handlers['POST /desktop/otp/verify'] = prodVerify(ctx.signer, ctx.nowSeconds);
    await signInWithOtp(ctx);
    // The online session itself is the server's decision; the untrusted lease is dropped.
    expect(ctx.store.record.lease).toBeNull();
    expect(ctx.store.record.jwks).toBeNull();
  });
});

describe('email one-time code sign-in', () => {
  it('signs in, keeps tokens out of the status, and persists only through the secure store', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    const status = ctx.manager.getStatus();
    expect(status).toMatchObject({ state: 'authenticated', mode: 'online', persistence: 'encrypted', sessionId: SID_A });
    expect(status.user.email).toBe('user-1@example.test');
    const verifyCall = ctx.cloud.find('POST', '/desktop/otp/verify')[0];
    expect(verifyCall.body).toEqual({ email: 'user-1@example.test', otp: '123456', purpose: 'login', device_label: 'TaskPilot Desktop · Test' });

    const stored = ctx.store.record;
    expect(stored.refreshToken).toMatch(/^rt1\./);
    expect(stored.lease).toBeTruthy();
    expect(stored.jwks.keys).toHaveLength(1);
    expect(JSON.stringify(stored)).not.toContain('access'); // the access token is never persisted
    expect(stored.lastOnline.serverMs).toBe(Math.floor(T0 / 1000) * 1000);

    expectNoSecrets([...ctx.statuses, status], stored.refreshToken, stored.lease, 'REFRESH-SECRET', 'eyJ');
    expect(Object.keys(status).sort()).toEqual(
      ['mode', 'notice', 'offline', 'onboarding', 'persistence', 'persistenceMessage', 'preferences', 'sessionId', 'signingIn', 'state', 'unavailableReason', 'user', 'welcome'].sort(),
    );
  });

  it('shows a welcome for new registrations and passes through server errors', async () => {
    const ctx = setup();
    await ctx.manager.init();
    await ctx.manager.verifyCode({ email: 'new@example.test', otp: '123456', purpose: 'register' });
    expect(ctx.manager.getStatus().welcome).toEqual({ name: 'Test User', email: 'new@example.test' });

    const bad = setup({ routes: { 'POST /desktop/otp/verify': httpError(401, 'Invalid or expired code.') } });
    await bad.manager.init();
    await expect(bad.manager.verifyCode({ email: 'a@example.test', otp: '000000', purpose: 'login' })).rejects.toMatchObject({
      message: 'Invalid or expired code.',
      status: 401,
    });
    expect(bad.manager.getStatus().state).toBe('signed_out');
  });
});

describe('safeStorage unavailable', () => {
  it('keeps the session in memory only, writes nothing, and explains it', async () => {
    const ctx = setup({ storeOptions: { available: false } });
    await signInWithOtp(ctx);
    const status = ctx.manager.getStatus();
    expect(status.state).toBe('authenticated');
    expect(status.persistence).toBe('memory_only');
    expect(status.persistenceMessage).toMatch(/sign in again after restarting/);
    expect(ctx.store.saves).toBe(0);
    expect(ctx.store.record).toBeNull();
  });

  it('switches to memory-only and removes the old file if an encrypted write fails', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    ctx.store.saveFails = true;
    await ctx.manager.refreshNow();
    expect(ctx.store.record).toBeNull(); // no stale (already rotated) refresh token left behind
    expect(ctx.manager.getStatus().persistence).toBe('memory_only');
    expect(ctx.manager.getStatus().state).toBe('authenticated');
  });
});

describe('refresh rotation, revocation and replay', () => {
  it('refreshes before the access token expires and persists the rotated refresh token', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    const first = ctx.store.record.refreshToken;
    const scheduled = ctx.timers.timeouts();
    expect(scheduled).toHaveLength(1);
    expect(scheduled[0].ms).toBe(900_000 - 60_000);
    ctx.clock.now += 14 * 60_000;
    await ctx.timers.runTimeouts();
    const refreshCall = ctx.cloud.find('POST', '/desktop/refresh')[0];
    expect(refreshCall.body).toEqual({ refresh_token: first });
    expect(ctx.store.record.refreshToken).not.toBe(first);
    expect(ctx.manager.getStatus().mode).toBe('online');
  });

  it('runs one refresh at a time (no accidental refresh-token reuse)', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    await Promise.all([ctx.manager.refreshNow(), ctx.manager.refreshNow(), ctx.manager.refreshNow()]);
    expect(ctx.cloud.find('POST', '/desktop/refresh')).toHaveLength(1);
  });

  it('clears credentials immediately when the server rejects the refresh (revoked or replayed)', async () => {
    for (const status of [401, 403]) {
      const ctx = setup();
      await signInWithOtp(ctx);
      ctx.cloud.handlers['POST /desktop/refresh'] = httpError(status, 'Session is revoked or invalid.');
      await ctx.manager.refreshNow();
      expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', user: null, sessionId: null });
      expect(ctx.manager.getStatus().notice.message).toMatch(/session has ended/i);
      expect(ctx.store.record).toBeNull();
      // Offline grace is NOT offered after a server rejection, even with a valid lease
      ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
      await ctx.manager.refreshNow();
      expect(ctx.manager.getStatus().state).toBe('signed_out');
    }
  });

  it('a 401 on an API call triggers one refresh; if that is rejected the session ends', async () => {
    const ctx = setup({
      routes: { 'GET /sessions': httpError(401, 'Unauthorized: invalid or expired bearer token.') },
    });
    await signInWithOtp(ctx);
    ctx.cloud.handlers['POST /desktop/refresh'] = httpError(401, 'Refresh token was already rotated or revoked.');
    await expect(ctx.manager.listSessions()).rejects.toMatchObject({ status: 401 });
    expect(ctx.manager.getStatus().state).toBe('signed_out');
  });
});

describe('startup', () => {
  it('restores a saved session by refreshing online', async () => {
    const first = setup();
    await signInWithOtp(first);
    const ctx = setup();
    ctx.store.record = first.store.record;
    await ctx.manager.init();
    expect(ctx.cloud.find('POST', '/desktop/refresh')[0].body.refresh_token).toBe(first.store.record.refreshToken);
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'online' });
  });

  it('starts signed out with no saved session, and discards an invalid record', async () => {
    const ctx = setup();
    ctx.store.record = { v: 1, junk: true };
    await ctx.manager.init();
    expect(ctx.manager.getStatus().state).toBe('signed_out');
    expect(ctx.store.record).toBeNull();
  });
});

describe('offline grace', () => {
  async function savedSessionThenOffline({ hoursLater, clockShiftMs = 0, routes } = {}) {
    const first = setup();
    await signInWithOtp(first);
    const ctx = setup({ start: T0 + hoursLater * HOUR * 1000 + clockShiftMs, routes });
    ctx.store.record = first.store.record;
    ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
    ctx.cloud.handlers['GET /jwks'] = networkDown;
    await ctx.manager.init();
    return ctx;
  }

  it('allows offline use after a genuine network failure and shows the time left', async () => {
    const ctx = await savedSessionThenOffline({ hoursLater: 10 });
    const status = ctx.manager.getStatus();
    expect(status).toMatchObject({ state: 'authenticated', mode: 'offline' });
    expect(Math.round(status.offline.remainingSeconds / 3600)).toBe(62);
    expect(new Date(status.offline.expiresAt).getTime()).toBe(T0 + 72 * HOUR * 1000 - (T0 % 1000));
    // Keeps trying to get back online, without extending the lease
    expect(ctx.timers.timeouts()).toHaveLength(1);
    const leaseBefore = ctx.store.record.lease;
    ctx.clock.now += 60_000;
    await ctx.timers.runTimeouts();
    expect(ctx.store.record.lease).toBe(leaseBefore);
    expect(ctx.cloud.find('POST', '/desktop/refresh')).toHaveLength(2);
  });

  it('returns to online mode when the network comes back', async () => {
    const ctx = await savedSessionThenOffline({ hoursLater: 1 });
    ctx.cloud.handlers['POST /desktop/refresh'] = () => sessionResponse(ctx.signer, { nowSeconds: ctx.nowSeconds() });
    ctx.cloud.handlers['GET /jwks'] = () => ctx.signer.jwks;
    await ctx.manager.retry();
    expect(ctx.manager.getStatus()).toMatchObject({ mode: 'online', offline: null });
  });

  it('rejects access when the 72-hour lease has expired', async () => {
    const ctx = await savedSessionThenOffline({ hoursLater: 73 });
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'unavailable', user: expect.anything() });
    expect(ctx.manager.getStatus().unavailableReason).toMatch(/offline access has expired/i);
  });

  it('expires while running offline', async () => {
    const ctx = await savedSessionThenOffline({ hoursLater: 71 });
    expect(ctx.manager.getStatus().mode).toBe('offline');
    ctx.clock.now += 2 * HOUR * 1000;
    ctx.manager.tick();
    expect(ctx.manager.getStatus().state).toBe('unavailable');
  });

  it('refuses offline grace when the clock was moved backwards', async () => {
    const ctx = await savedSessionThenOffline({ hoursLater: 5 });
    expect(ctx.manager.getStatus().mode).toBe('offline');
    ctx.clock.now += 60_000;
    ctx.manager.tick(); // high-water mark advances
    ctx.clock.now -= 3 * HOUR * 1000; // user sets the clock back to win more offline time
    ctx.manager.tick();
    expect(ctx.manager.getStatus().state).toBe('unavailable');
    expect(ctx.manager.getStatus().unavailableReason).toMatch(/clock was moved backwards/i);
  });

  it('detects a clock rolled back while the app was closed', async () => {
    const first = setup();
    await signInWithOtp(first);
    first.clock.now += 20 * HOUR * 1000;
    first.manager.shutdown(); // persists the last-seen time
    const ctx = setup({ start: T0 + 2 * HOUR * 1000 });
    ctx.store.record = first.store.record;
    ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
    await ctx.manager.init();
    expect(ctx.manager.getStatus().state).toBe('unavailable');
  });

  it('does not grant offline grace for server errors that are not network failures', async () => {
    const first = setup();
    await signInWithOtp(first);
    const ctx = setup({ start: T0 + HOUR * 1000 });
    ctx.store.record = first.store.record;
    ctx.cloud.handlers['POST /desktop/refresh'] = httpError(500, 'Internal error');
    await ctx.manager.init();
    expect(ctx.manager.getStatus().state).toBe('unavailable');
    expect(ctx.store.record).not.toBeNull(); // credentials are kept for a later retry
  });

  it('never offers offline use without a verified lease', async () => {
    const ctx = setup({ routes: { 'GET /jwks': () => ({ keys: [] }) } });
    await signInWithOtp(ctx);
    expect(ctx.store.record.lease).toBeNull();
    ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
    ctx.clock.now += 15 * 60_000;
    await ctx.manager.refreshNow();
    expect(ctx.manager.getStatus().state).toBe('unavailable');
  });
});

describe('Google sign-in (system browser + loopback + PKCE)', () => {
  it('opens the auth API start URL in the browser and exchanges the code with the PKCE verifier', async () => {
    const ctx = setup({
      routes: { 'POST /desktop/exchange': () => sessionResponse(ctx.signer, { nowSeconds: ctx.nowSeconds() }) },
    });
    await ctx.manager.init();
    const pending = ctx.manager.startGoogleSignIn();
    await new Promise((r) => setImmediate(r));
    expect(ctx.manager.getStatus().signingIn).toEqual({ method: 'google' });
    const url = new URL(ctx.opened[0]);
    expect(url.origin + url.pathname).toBe('https://auth.example.test/api/auth/google/start');
    expect(url.searchParams.get('platform')).toBe('desktop');
    expect(url.searchParams.get('redirect_uri')).toBe('http://127.0.0.1:50123/callback');
    expect(url.searchParams.get('state')).toBe(ctx.loopback.current.expectedState);
    const challenge = url.searchParams.get('code_challenge');

    ctx.loopback.current.resolve({ type: 'code', code: 'DESKTOP-CODE-'.padEnd(43, 'x') });
    await expect(pending).resolves.toEqual({ ok: true });
    const ex = ctx.cloud.find('POST', '/desktop/exchange')[0].body;
    expect(ex.code).toBe('DESKTOP-CODE-'.padEnd(43, 'x'));
    expect(s256Challenge(ex.code_verifier)).toBe(challenge);
    expect(ctx.manager.getStatus().state).toBe('authenticated');
    expectNoSecrets(ctx.statuses, ex.code, ex.code_verifier, ctx.loopback.current.expectedState);
  });

  it('reports a state mismatch / cancellation / timeout without signing in', async () => {
    for (const code of ['state_mismatch', 'timeout', 'google_failed']) {
      const ctx = setup();
      await ctx.manager.init();
      const pending = ctx.manager.startGoogleSignIn();
      await new Promise((r) => setImmediate(r));
      const err = new Error(`flow failed: ${code}`);
      err.code = code;
      ctx.loopback.current.reject(err);
      await expect(pending).resolves.toEqual({ ok: false });
      expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', signingIn: null, notice: { type: 'error' } });
      expect(ctx.cloud.find('POST', '/desktop/exchange')).toHaveLength(0);
    }
  });

  it('a rejected exchange (e.g. PKCE mismatch) does not sign in', async () => {
    const ctx = setup({ routes: { 'POST /desktop/exchange': httpError(401, 'PKCE verification failed.') } });
    await ctx.manager.init();
    const pending = ctx.manager.startGoogleSignIn();
    await new Promise((r) => setImmediate(r));
    ctx.loopback.current.resolve({ type: 'code', code: 'C'.repeat(43) });
    await expect(pending).resolves.toEqual({ ok: false });
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', notice: { message: 'PKCE verification failed.' } });
  });

  it('can be cancelled by the user', async () => {
    const ctx = setup();
    await ctx.manager.init();
    const pending = ctx.manager.startGoogleSignIn();
    await new Promise((r) => setImmediate(r));
    ctx.manager.cancelGoogleSignIn();
    await expect(pending).resolves.toEqual({ ok: false });
    expect(ctx.manager.getStatus()).toMatchObject({ signingIn: null, notice: { type: 'info' } });
  });

  it('new Google users must accept Terms & Privacy before an account is created', async () => {
    const ctx = setup({
      routes: {
        'POST /google/complete-registration': () => ({ onboarding_required: false, platform: 'desktop', code: 'REG-CODE-'.padEnd(43, 'r') }),
        'POST /desktop/exchange': () => sessionResponse(ctx.signer, { userId: 'newbie', nowSeconds: ctx.nowSeconds(), user: makeUser('newbie', { full_name: 'New Bie' }) }),
      },
    });
    await ctx.manager.init();
    const pending = ctx.manager.startGoogleSignIn();
    await new Promise((r) => setImmediate(r));
    const challenge = new URL(ctx.opened[0]).searchParams.get('code_challenge');
    ctx.loopback.current.resolve({ type: 'onboarding', onboardingToken: 'ONBOARDING-TOKEN-'.padEnd(43, 'o') });
    await expect(pending).resolves.toEqual({ ok: true, onboarding: true });
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'onboarding', onboarding: {} });
    expect(ctx.cloud.find('POST', '/google/complete-registration')).toHaveLength(0);

    await ctx.manager.completeGoogleRegistration({ acceptedTerms: true, acceptedPrivacy: true, phoneNumber: null, termsVersion: '2026-12-01', privacyVersion: '2026-12-01' });
    const reg = ctx.cloud.find('POST', '/google/complete-registration')[0].body;
    expect(reg).toMatchObject({ onboarding_token: 'ONBOARDING-TOKEN-'.padEnd(43, 'o'), accepted_terms: true, accepted_privacy: true });
    const ex = ctx.cloud.find('POST', '/desktop/exchange')[0].body;
    expect(ex.code).toBe('REG-CODE-'.padEnd(43, 'r'));
    expect(s256Challenge(ex.code_verifier)).toBe(challenge);
    // M1: sign-up itself carries the same PKCE proof (the onboarding token alone is not enough)
    expect(reg.code_verifier).toBe(ex.code_verifier);
    expect(s256Challenge(reg.code_verifier)).toBe(challenge);
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', welcome: { name: 'New Bie' } });
    expectNoSecrets(ctx.statuses, 'ONBOARDING-TOKEN-', 'REG-CODE-', ex.code_verifier);
  });

  it('an expired onboarding token returns to sign-in; cancelling creates nothing', async () => {
    const ctx = setup({ routes: { 'POST /google/complete-registration': httpError(401, 'Onboarding token is invalid or has expired.') } });
    await ctx.manager.init();
    const pending = ctx.manager.startGoogleSignIn();
    await new Promise((r) => setImmediate(r));
    ctx.loopback.current.resolve({ type: 'onboarding', onboardingToken: 'O'.repeat(43) });
    await pending;
    await expect(ctx.manager.completeGoogleRegistration({ acceptedTerms: true, acceptedPrivacy: true })).rejects.toMatchObject({ status: 401 });
    expect(ctx.manager.getStatus().state).toBe('signed_out');
    await expect(ctx.manager.completeGoogleRegistration({ acceptedTerms: true, acceptedPrivacy: true })).rejects.toMatchObject({ status: 401 });

    const c2 = setup();
    await c2.manager.init();
    const p2 = c2.manager.startGoogleSignIn();
    await new Promise((r) => setImmediate(r));
    c2.loopback.current.resolve({ type: 'onboarding', onboardingToken: 'O'.repeat(43) });
    await p2;
    c2.manager.cancelOnboarding();
    expect(c2.manager.getStatus()).toMatchObject({ state: 'signed_out', notice: { message: expect.stringMatching(/No account was created/) } });
  });

  it('refuses to continue when the browser cannot be opened', async () => {
    const ctx = setup();
    const failing = new AuthManager({
      cloud: ctx.cloud, store: ctx.store, startLoopback: ctx.loopback.start, timers: ctx.timers,
      openExternal: async () => { throw new Error('no browser'); },
    });
    await failing.init();
    await expect(failing.startGoogleSignIn()).resolves.toEqual({ ok: false });
    expect(failing.getStatus().notice.message).toMatch(/could not open your web browser/);
  });
});

describe('logout and account switching', () => {
  it('logout revokes the cloud session when online and deletes local credentials', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    const refresh = ctx.store.record.refreshToken;
    const result = await ctx.manager.logout();
    expect(result).toEqual({ ok: true, revokedRemotely: true });
    expect(ctx.cloud.find('POST', '/desktop/logout')[0].body).toEqual({ refresh_token: refresh });
    expect(ctx.store.record).toBeNull();
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', user: null, notice: { type: 'success' } });
    expect(ctx.timers.timeouts()).toHaveLength(0);
    await expect(ctx.manager.listSessions()).rejects.toMatchObject({ status: 401 });
  });

  it('logout while offline still deletes local credentials and says the cloud session was not ended', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    ctx.cloud.handlers['POST /desktop/logout'] = networkDown;
    const result = await ctx.manager.logout();
    expect(result.revokedRemotely).toBe(false);
    expect(ctx.store.record).toBeNull();
    expect(ctx.manager.getStatus().notice.message).toMatch(/could not be ended now/);
  });

  it('a refresh finishing after logout cannot sign the user back in', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    let release;
    ctx.cloud.handlers['POST /desktop/refresh'] = () => new Promise((r) => (release = r));
    const refreshing = ctx.manager.refreshNow();
    await new Promise((r) => setImmediate(r));
    await ctx.manager.logout();
    release(sessionResponse(ctx.signer, { nowSeconds: ctx.nowSeconds() }));
    await refreshing;
    expect(ctx.manager.getStatus().state).toBe('signed_out');
    expect(ctx.store.record).toBeNull();
  });

  it('switching accounts signs out, then a different account fully replaces the old one', async () => {
    const ctx = setup();
    await signInWithOtp(ctx, 'alice@example.test');
    await ctx.manager.switchAccount();
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', notice: { message: expect.stringMatching(/Sign in with the account/) } });
    ctx.cloud.handlers['POST /desktop/otp/verify'] = () => sessionResponse(ctx.signer, { userId: 'bob', sid: SID_B, nowSeconds: ctx.nowSeconds() });
    await ctx.manager.verifyCode({ email: 'bob@example.test', otp: '654321', purpose: 'login' });
    expect(ctx.manager.getStatus()).toMatchObject({ sessionId: SID_B, user: { id: 'bob' } });
    expect(ctx.store.record.user.id).toBe('bob');
  });

  it('a new sign-in over an existing session revokes the replaced session', async () => {
    const ctx = setup();
    await signInWithOtp(ctx, 'alice@example.test');
    const oldRefresh = ctx.store.record.refreshToken;
    ctx.cloud.handlers['POST /desktop/otp/verify'] = () => sessionResponse(ctx.signer, { userId: 'bob', sid: SID_B, nowSeconds: ctx.nowSeconds() });
    await ctx.manager.verifyCode({ email: 'bob@example.test', otp: '654321', purpose: 'login' });
    expect(ctx.cloud.find('POST', '/desktop/logout').map((c) => c.body.refresh_token)).toContain(oldRefresh);
  });

  it('logout-all and session management use the bearer token in the main process only', async () => {
    const ctx = setup({
      routes: {
        'GET /sessions': ({ bearer }) => ({
          sessions: [{ id: SID_A, platform: 'desktop', device_label: 'x', created_at: 'c', last_seen_at: 'l', idle_expires_at: 'i', max_expires_at: 'm', revoked_at: null, is_active: true, token_hash: 'SHOULD-NOT-PASS', bearer }],
        }),
        [`POST /sessions/${SID_B}/revoke`]: () => ({ ok: true }),
        'POST /logout-all': () => ({ ok: true }),
      },
    });
    await signInWithOtp(ctx);
    const sessions = await ctx.manager.listSessions();
    expect(sessions[0]).not.toHaveProperty('token_hash');
    expect(sessions[0]).not.toHaveProperty('bearer');
    expect(ctx.cloud.find('GET', '/sessions')[0].bearer).toBeTruthy();
    await ctx.manager.revokeSession(SID_B);
    await expect(ctx.manager.revokeSession('not-a-session')).rejects.toThrow('Invalid session.');
    await ctx.manager.logoutAll();
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', notice: { message: expect.stringMatching(/all devices/) } });
    expect(ctx.store.record).toBeNull();
  });

  it('revoking the current session is a logout', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    await ctx.manager.revokeSession(SID_A);
    expect(ctx.manager.getStatus().state).toBe('signed_out');
  });
});

describe('local API credential (Phase 2A)', () => {
  function captureIssued(ctx) {
    const issued = [];
    for (const key of ['POST /desktop/otp/verify', 'POST /desktop/refresh']) {
      const original = ctx.cloud.handlers[key];
      ctx.cloud.handlers[key] = async (args) => {
        const res = await original(args);
        issued.push(res);
        return res;
      };
    }
    return issued;
  }

  it('is null when signed out', async () => {
    const ctx = setup();
    await ctx.manager.init();
    expect(ctx.manager.localApiCredential()).toBeNull();
  });

  it('is the in-memory access token while online, and never appears in status updates', async () => {
    const ctx = setup();
    const issued = captureIssued(ctx);
    await signInWithOtp(ctx);
    const credential = ctx.manager.localApiCredential();
    expect(credential).toBe(issued.at(-1).access_jwt);
    expectNoSecrets([...ctx.statuses, ctx.manager.getStatus()], credential, ctx.store.record.lease);
  });

  it('is withheld once the access token is about to expire', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    ctx.cloud.handlers['POST /desktop/refresh'] = httpError(500, 'Internal error');
    ctx.clock.now += 900 * 1000 - 1_000;
    expect(ctx.manager.localApiCredential()).toBeNull();
  });

  it('is the verified offline lease in offline mode, and null when grace is over', async () => {
    const first = setup();
    await signInWithOtp(first);
    const ctx = setup({ start: T0 + 10 * HOUR * 1000 });
    ctx.store.record = first.store.record;
    ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
    ctx.cloud.handlers['GET /jwks'] = networkDown;
    await ctx.manager.init();
    expect(ctx.manager.getStatus().mode).toBe('offline');
    expect(ctx.manager.localApiCredential()).toBe(first.store.record.lease);

    ctx.clock.now += 63 * HOUR * 1000; // past the 72-hour lease
    expect(ctx.manager.localApiCredential()).toBeNull();
  });

  it('is null in offline mode when the clock was moved backwards', async () => {
    const first = setup();
    await signInWithOtp(first);
    const ctx = setup({ start: T0 + 5 * HOUR * 1000 });
    ctx.store.record = first.store.record;
    ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
    ctx.cloud.handlers['GET /jwks'] = networkDown;
    await ctx.manager.init();
    ctx.clock.now += 60_000;
    ctx.manager.tick();
    ctx.clock.now -= 3 * HOUR * 1000;
    expect(ctx.manager.localApiCredential()).toBeNull();
  });

  it('is null after logout', async () => {
    const ctx = setup();
    await signInWithOtp(ctx);
    expect(ctx.manager.localApiCredential()).toEqual(expect.any(String));
    await ctx.manager.logout();
    expect(ctx.manager.localApiCredential()).toBeNull();
  });
});
