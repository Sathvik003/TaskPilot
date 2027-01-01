// @vitest-environment node
/**
 * Desktop auth error handling, end to end: the REAL cloud client and the REAL session
 * manager over a scripted fetch (no network, no real accounts, no files).
 *
 * Regression for: an API 503 with a meaningful message ("Email sign-in is unavailable
 * right now...") was shown as "Can't reach the TaskPilot sign-in service. Check your
 * internet connection" because every 502/503/504 was classified as a network failure.
 */
import { describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';
import { callDesktop } from '../../src/services/desktopAuthBridge.js';

const require = createRequire(import.meta.url);
const {
  CloudHttpError,
  CloudNetworkError,
  CloudServiceUnavailableError,
  createCloudClient,
} = require('../auth/cloudClient.cjs');
const { AuthManager, AuthUserError, MESSAGES } = require('../auth/authManager.cjs');
const { AUTH_CHANNELS, registerAuthIpc } = require('../auth/authIpc.cjs');
const {
  HOUR,
  allStrings,
  createFakeLoopback,
  createManualTimers,
  createMemoryStore,
  createSigner,
  sessionResponse,
} = require('./fixtures/authFixtures.cjs');

const ORIGIN = 'https://auth.example.test';
const T0 = Date.UTC(2026, 11, 26, 10, 0, 0);
const EMAIL_UNAVAILABLE = 'Email sign-in is unavailable right now. Please continue with Google, or try again later.';
const SEND_FAILED = "We couldn't send your verification email. Please try again in a few minutes.";
const OTP = '482913';

// ── scripted fetch ─────────────────────────────────────────────────────
const json = (status, body, headers = {}) =>
  new Response(body === undefined ? '' : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
const html = (status) => new Response('<html><body>Service Unavailable</body></html>', { status, headers: { 'Content-Type': 'text/html' } });
const empty = (status) => new Response(null, { status });

function dnsFailure() {
  const cause = Object.assign(new Error('getaddrinfo ENOTFOUND auth.example.test'), { code: 'ENOTFOUND' });
  throw new TypeError('fetch failed', { cause });
}

/** Never answers; rejects like real fetch once the client's timeout aborts it. */
function hangUntilAborted(_url, init) {
  return new Promise((_resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(new DOMException('This operation was aborted', 'AbortError')));
  });
}

function createFetch(routes) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    const { pathname } = new URL(url);
    const key = `${init.method} ${pathname.replace(/^\/api\/auth/, '')}`;
    calls.push({ key, init });
    const handler = routes[key];
    if (!handler) return json(404, { detail: `No route for ${key}` });
    return handler(url, init);
  };
  return { fetchImpl, calls, routes };
}

function client(fetchImpl, opts = {}) {
  return createCloudClient({ baseUrl: ORIGIN, fetchImpl, ...opts });
}

function setup({ timeoutMs = 2_000 } = {}) {
  const signer = createSigner();
  const clock = { now: T0 };
  const nowSeconds = () => Math.floor(clock.now / 1000);
  const net = createFetch({
    'GET /jwks': () => json(200, signer.jwks),
    'POST /otp/request': () => json(200, { message: 'If an account exists, a sign-in code is on its way.' }),
    'POST /desktop/otp/verify': (_u, init) =>
      json(200, sessionResponse(signer, { userId: JSON.parse(init.body).email.split('@')[0], nowSeconds: nowSeconds() })),
    'POST /desktop/refresh': () => json(200, sessionResponse(signer, { nowSeconds: nowSeconds() })),
    'POST /desktop/logout': () => json(200, { ok: true, message: 'Desktop session revoked.' }),
  });
  const store = createMemoryStore();
  const timers = createManualTimers();
  const logs = [];
  const manager = new AuthManager({
    cloud: client(net.fetchImpl, { timeoutMs }),
    store,
    openExternal: async () => {},
    startLoopback: createFakeLoopback().start,
    now: () => clock.now,
    timers,
    deviceLabel: 'TaskPilot Desktop · Test',
    log: (line) => logs.push(line),
  });
  const statuses = [];
  manager.subscribe((s) => statuses.push(s));
  return { signer, clock, net, store, timers, logs, manager, statuses };
}

async function signIn(ctx) {
  await ctx.manager.init();
  await ctx.manager.verifyCode({ email: 'user-1@example.test', otp: OTP, purpose: 'login' });
  expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'online' });
}

const caught = (promise) => promise.then(() => { throw new Error('expected a rejection'); }, (e) => e);

/** Everything the renderer or a log could see must be free of these values. */
function expectNoSecrets(ctx, values, ...extra) {
  const visible = [...ctx.statuses.flatMap((s) => allStrings(s)), ...ctx.logs, ...extra.flatMap((e) => allStrings(e))];
  for (const secret of values.filter(Boolean)) {
    for (const text of visible) expect(text.includes(secret)).toBe(false);
  }
}

// ── 1. classification in the cloud client ──────────────────────────────
describe('cloud client: 503 from the API vs network and gateway failures', () => {
  it('503 with a TaskPilot error message is a temporary service error that keeps the message', async () => {
    const err = await caught(client(async () => json(503, { detail: EMAIL_UNAVAILABLE }, { 'X-TaskPilot-Auth-Error': 'email_unavailable' })).post('/otp/request', {}));
    expect(err).toBeInstanceOf(CloudServiceUnavailableError);
    expect(err).toBeInstanceOf(CloudNetworkError); // session logic: temporary, never a sign-out
    expect(err).toMatchObject({ kind: 'service_unavailable', status: 503, serverMessage: EMAIL_UNAVAILABLE, code: 'email_unavailable' });

    const sendFailed = await caught(client(async () => json(503, { detail: SEND_FAILED }, { 'X-TaskPilot-Auth-Error': 'email_send_failed' })).post('/otp/request', {}));
    expect(sendFailed).toMatchObject({ serverMessage: SEND_FAILED, code: 'email_send_failed' });

    // The deployed API sends no header yet: the message alone is enough
    const noHeader = await caught(client(async () => json(503, { detail: EMAIL_UNAVAILABLE })).post('/otp/request', {}));
    expect(noHeader).toMatchObject({ serverMessage: EMAIL_UNAVAILABLE, code: null });
    // Unknown header values are dropped
    const oddHeader = await caught(client(async () => json(503, { detail: EMAIL_UNAVAILABLE }, { 'X-TaskPilot-Auth-Error': '<script>' })).post('/otp/request', {}));
    expect(oddHeader.code).toBeNull();
  });

  it('503 without a TaskPilot error body is a gateway failure (Render proxy, sleeping service)', async () => {
    for (const response of [() => empty(503), () => html(503), () => json(503, {}), () => json(503, ['x']), () => json(503, 'busy')]) {
      const err = await caught(client(async () => response()).post('/otp/request', {}));
      expect(err).toBeInstanceOf(CloudNetworkError);
      expect(err).not.toBeInstanceOf(CloudServiceUnavailableError);
      expect(err.kind).toBe('gateway');
    }
  });

  it('502 and 504 stay gateway failures, even with a body', async () => {
    for (const status of [502, 504]) {
      for (const response of [() => empty(status), () => html(status), () => json(status, { detail: 'Bad gateway' })]) {
        const err = await caught(client(async () => response()).get('/me'));
        expect(err).toBeInstanceOf(CloudNetworkError);
        expect(err).not.toBeInstanceOf(CloudServiceUnavailableError);
        expect(err.kind).toBe('gateway');
      }
    }
  });

  it('401 and 403 are auth rejections with the server message', async () => {
    for (const status of [401, 403]) {
      const err = await caught(client(async () => json(status, { detail: 'Session is revoked or invalid.' })).post('/desktop/refresh', {}));
      expect(err).toBeInstanceOf(CloudHttpError);
      expect(err).not.toBeInstanceOf(CloudNetworkError);
      expect(err.isAuthRejection).toBe(true);
      expect(err.message).toBe('Session is revoked or invalid.');
    }
  });

  it('DNS failure is a network error; a request that never answers is a timeout', async () => {
    const dns = await caught(client(async () => dnsFailure()).post('/otp/request', {}));
    expect(dns).toBeInstanceOf(CloudNetworkError);
    expect(dns.kind).toBe('network');
    expect(dns.message).not.toMatch(/ENOTFOUND|example\.test/);

    const started = Date.now();
    const slow = await caught(client(hangUntilAborted, { timeoutMs: 50 }).post('/otp/request', {}));
    expect(slow).toBeInstanceOf(CloudNetworkError);
    expect(slow.kind).toBe('timeout');
    expect(Date.now() - started).toBeLessThan(2_000);
  });

  it('never passes on a 503 message that could carry a secret', async () => {
    const unsafe = [
      `Your code is ${OTP}`,
      'Token eyJhbGciOiJFZERTQSJ9.eyJzdWIiOiJ1In0.c2ln rejected',
      'Authorization: Bearer abc rejected',
      'Provider key re_live_123 rejected',
      'Provider key xkeysib-abc rejected',
      'Provider key xsmtpsib-abc rejected',
      `Refresh rt1.${'a'.repeat(40)}.mac rejected`,
      'x'.repeat(301),
      '   ',
    ];
    for (const detail of unsafe) {
      const err = await caught(client(async () => json(503, { detail })).post('/otp/request', {}));
      expect(err).toBeInstanceOf(CloudServiceUnavailableError);
      expect(err.serverMessage).toBeNull();
    }
    // Control characters are flattened, never passed through
    const ctl = await caught(client(async () => json(503, { detail: 'Email is\r\nunavailable\u0007 now.' })).post('/otp/request', {}));
    expect(ctl.serverMessage).toBe('Email is unavailable now.');
  });
});

// ── 2. what the user sees when asking for a code ────────────────────────
describe('desktop sign-in: requesting an email code', () => {
  async function requestWith(handler, opts) {
    const ctx = setup(opts);
    await ctx.manager.init();
    ctx.net.routes['POST /otp/request'] = handler;
    const err = await caught(ctx.manager.requestLoginCode('user-1@example.test'));
    return { ctx, err };
  }

  it('503 with a meaningful API error shows that message, not "check your internet connection"', async () => {
    const { ctx, err } = await requestWith(() => json(503, { detail: EMAIL_UNAVAILABLE }, { 'X-TaskPilot-Auth-Error': 'email_unavailable' }));
    expect(err).toBeInstanceOf(AuthUserError);
    expect(err).toMatchObject({ message: EMAIL_UNAVAILABLE, status: 503, isNetworkError: false, code: 'email_unavailable' });
    expect(err.message).not.toBe(MESSAGES.unreachable);
    expect(ctx.manager.getStatus().state).toBe('signed_out');

    // ...across IPC and the renderer bridge, with the code the sign-in screen reacts to
    const handlers = new Map();
    registerAuthIpc({ ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) }, isTrustedSender: () => true, manager: ctx.manager, onRejected: () => {} });
    const reply = await handlers.get(AUTH_CHANNELS.requestOtp)({}, 'user-1@example.test');
    expect(reply).toEqual({
      ok: false,
      error: { message: EMAIL_UNAVAILABLE, status: 503, retryAfterSeconds: null, isNetworkError: false, code: 'email_unavailable' },
    });
    const uiErr = await caught(callDesktop(async () => reply));
    expect(uiErr).toMatchObject({ message: EMAIL_UNAVAILABLE, status: 503, isNetworkError: false, code: 'email_unavailable' });
  });

  it('503 with the temporary send failure keeps that message (no header from the deployed API)', async () => {
    const { err } = await requestWith(() => json(503, { detail: SEND_FAILED }));
    expect(err).toMatchObject({ message: SEND_FAILED, status: 503, isNetworkError: false, code: null });
  });

  it('503 from the API with an unusable message gets a generic "temporarily unavailable"', async () => {
    const { err } = await requestWith(() => json(503, { detail: `code ${OTP}` }));
    expect(err).toMatchObject({ message: MESSAGES.serviceUnavailable, status: 503, isNetworkError: false });
    expect(err.message).not.toContain(OTP);
  });

  it('503 without an error body, 502 and 504 say the service is unavailable, not "check your internet"', async () => {
    for (const handler of [() => empty(503), () => html(503), () => empty(502), () => json(502, { detail: 'x' }), () => html(504)]) {
      const { ctx, err } = await requestWith(handler);
      expect(err).toMatchObject({ message: MESSAGES.serviceUnavailable, isNetworkError: true, status: 0, code: null });
      // TaskPilot itself answered the wake check, so the request was retried exactly once
      expect(ctx.net.calls.filter((c) => c.key === 'POST /otp/request')).toHaveLength(2);
    }
  });

  it('DNS failure is "can\'t reach"; a timeout says the service took too long', async () => {
    const dns = await requestWith(dnsFailure);
    expect(dns.err).toMatchObject({ message: MESSAGES.unreachable, isNetworkError: true });
    const slow = await requestWith(hangUntilAborted, { timeoutMs: 50 });
    expect(slow.err).toMatchObject({ message: MESSAGES.timedOut, isNetworkError: true });
  });

  it('401 and 403 pass the server message through and change nothing else', async () => {
    for (const status of [401, 403]) {
      const { ctx, err } = await requestWith(() => json(status, { detail: 'Request rejected.' }));
      expect(err).toMatchObject({ message: 'Request rejected.', status, isNetworkError: false });
      expect(ctx.manager.getStatus().state).toBe('signed_out');
    }
  });
});

// ── 2b. a sleeping API (free hosting) is woken up, then the request is retried ──
describe('desktop sign-in: waking a sleeping sign-in service', () => {
  const settle = async () => { for (let i = 0; i < 30; i += 1) await new Promise((r) => setImmediate(r)); };
  const keys = (ctx) => ctx.net.calls.map((c) => c.key);
  /** Runs the wake loop's poll timers, moving the clock, until the request settles. */
  async function drive(ctx, promise) {
    let done = false;
    const result = promise.then((v) => { done = true; return v; }, (e) => { done = true; throw e; });
    result.catch(() => {}); // handled by the caller once the loop ends
    for (let i = 0; i < 100 && !done; i += 1) {
      await settle();
      const due = [...ctx.timers.pending.entries()].filter(([, t]) => t.kind === 'timeout' && t.ms === 3_000);
      for (const [key, t] of due) {
        ctx.timers.pending.delete(key);
        ctx.clock.now += t.ms;
        t.fn();
      }
    }
    return result;
  }
  function onceThen(first, then) {
    let n = 0;
    return (...args) => (n++ === 0 ? first(...args) : then(...args));
  }

  it('a gateway answer while the service starts: wakes it, retries once, and the code is sent', async () => {
    const ctx = setup();
    await ctx.manager.init();
    ctx.net.routes['POST /otp/request'] = onceThen(() => empty(503), () => json(200, { message: 'sent' }));
    ctx.net.routes['GET /capabilities'] = () => json(200, { email_mode: 'brevo' });
    await ctx.manager.requestLoginCode('user-1@example.test');
    expect(keys(ctx)).toEqual(['POST /otp/request', 'GET /capabilities', 'POST /otp/request']);
    expect(ctx.logs.some((l) => /starting/.test(l))).toBe(true);
  });

  it('keeps polling while the gateway is still starting, then signs in', async () => {
    const ctx = setup();
    await ctx.manager.init();
    ctx.net.routes['POST /desktop/otp/verify'] = onceThen(() => html(502), ctx.net.routes['POST /desktop/otp/verify']);
    let polls = 0;
    ctx.net.routes['GET /capabilities'] = () => (++polls < 3 ? empty(503) : json(200, {}));
    await drive(ctx, ctx.manager.verifyCode({ email: 'user-1@example.test', otp: OTP, purpose: 'login' }));
    expect(polls).toBe(3);
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'online' });
    expect(keys(ctx).filter((k) => k === 'POST /desktop/otp/verify')).toHaveLength(2);
    expectNoSecrets(ctx, [OTP]);
  });

  it('gives up after the wake deadline with "temporarily unavailable", never "check your internet"', async () => {
    const ctx = setup();
    await ctx.manager.init();
    ctx.net.routes['POST /otp/request'] = () => empty(504);
    let polls = 0;
    ctx.net.routes['GET /capabilities'] = () => { polls += 1; return empty(503); };
    const started = ctx.clock.now;
    const err = await caught(drive(ctx, ctx.manager.requestLoginCode('user-1@example.test')));
    expect(err).toMatchObject({ message: MESSAGES.serviceUnavailable, isNetworkError: true });
    expect(ctx.clock.now - started).toBeLessThanOrEqual(90_000);
    expect(polls).toBeGreaterThan(20);
    // the request itself is not retried when the service never came up
    expect(keys(ctx).filter((k) => k === 'POST /otp/request')).toHaveLength(1);
  });

  it('a real network failure or a timeout is not retried and does not poll', async () => {
    for (const [handler, message] of [[dnsFailure, MESSAGES.unreachable], [hangUntilAborted, MESSAGES.timedOut]]) {
      const ctx = setup({ timeoutMs: 50 });
      await ctx.manager.init();
      ctx.net.routes['POST /otp/request'] = handler;
      const err = await caught(ctx.manager.requestLoginCode('user-1@example.test'));
      expect(err).toMatchObject({ message, isNetworkError: true });
      expect(keys(ctx)).not.toContain('GET /capabilities');
    }
  });

  it('a 503 with a TaskPilot message (e.g. email unavailable) is shown as is, with no wake or retry', async () => {
    const ctx = setup();
    await ctx.manager.init();
    ctx.net.routes['POST /otp/request'] = () => json(503, { detail: EMAIL_UNAVAILABLE });
    const err = await caught(ctx.manager.requestLoginCode('user-1@example.test'));
    expect(err.message).toBe(EMAIL_UNAVAILABLE);
    expect(keys(ctx).filter((k) => k !== 'GET /jwks')).toEqual(['POST /otp/request']);
  });
});

// ── 3. session refresh: offline behaviour and invalidation ─────────────
describe('desktop session refresh', () => {
  it('a temporary 503 from the API never signs out: offline grace, then back online', async () => {
    const ctx = setup();
    await signIn(ctx);
    const saved = ctx.store.record;
    ctx.net.routes['POST /desktop/refresh'] = () => json(503, { detail: 'The service is temporarily unavailable.' });
    await ctx.manager.refreshNow();
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'offline', user: expect.anything() });
    expect(ctx.store.record).toEqual(saved); // credentials kept untouched
    expect(ctx.store.clears).toBe(0);
    expect(ctx.manager.getStatus().notice).toBeFalsy();
    expect(ctx.timers.timeouts().length).toBeGreaterThan(0); // keeps trying to get back online

    ctx.net.routes['POST /desktop/refresh'] = () => json(200, sessionResponse(ctx.signer, { nowSeconds: Math.floor(ctx.clock.now / 1000) }));
    ctx.clock.now += 60_000;
    await ctx.manager.retry();
    expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'online', offline: null });
  });

  it('503 without a body, 502, 504, DNS failure and timeouts behave exactly like before: offline grace', async () => {
    for (const handler of [() => empty(503), () => html(502), () => empty(504), dnsFailure, hangUntilAborted]) {
      const ctx = setup({ timeoutMs: 50 });
      await signIn(ctx);
      ctx.net.routes['POST /desktop/refresh'] = handler;
      await ctx.manager.refreshNow();
      expect(ctx.manager.getStatus()).toMatchObject({ state: 'authenticated', mode: 'offline' });
      expect(ctx.store.record).not.toBeNull();
    }
  });

  it('refresh while offline: the lease limit still applies, with the right reason', async () => {
    // Network down past the 72-hour lease: unavailable, credentials kept, "can't reach"-type reason
    const ctx = setup();
    await signIn(ctx);
    ctx.clock.now += 73 * HOUR * 1000;
    ctx.net.routes['POST /desktop/refresh'] = dnsFailure;
    await ctx.manager.refreshNow();
    expect(ctx.manager.getStatus().state).toBe('unavailable');
    expect(ctx.manager.getStatus().unavailableReason).toMatch(/offline access has expired/i);
    expect(ctx.store.record).not.toBeNull();

    // No verified lease (JWKS unavailable at sign-in) while the API answers 503: the API's
    // reason is shown instead of "check your internet connection"; credentials are kept.
    const busy = () => json(503, { detail: 'The service is temporarily unavailable.' });
    const noLease = setup();
    noLease.net.routes['GET /jwks'] = busy;
    await signIn(noLease);
    expect(noLease.store.record.lease).toBeNull();
    noLease.net.routes['POST /desktop/refresh'] = busy;
    await noLease.manager.refreshNow();
    expect(noLease.manager.getStatus()).toMatchObject({ state: 'unavailable', unavailableReason: 'The service is temporarily unavailable.' });
    expect(noLease.store.record).not.toBeNull();
    // ...and a genuine network failure in the same situation still says "can't reach"
    noLease.net.routes['POST /desktop/refresh'] = dnsFailure;
    await noLease.manager.refreshNow();
    expect(noLease.manager.getStatus()).toMatchObject({ state: 'unavailable', unavailableReason: MESSAGES.unreachable });
    expect(noLease.store.record).not.toBeNull();
  });

  it('401 and 403 on refresh still end the session immediately', async () => {
    for (const status of [401, 403]) {
      const ctx = setup();
      await signIn(ctx);
      ctx.net.routes['POST /desktop/refresh'] = () => json(status, { detail: 'Session is revoked or invalid.' });
      await ctx.manager.refreshNow();
      expect(ctx.manager.getStatus()).toMatchObject({ state: 'signed_out', user: null, sessionId: null });
      expect(ctx.manager.getStatus().notice.message).toBe(MESSAGES.sessionEnded);
      expect(ctx.store.record).toBeNull();
    }
  });

  it('no code, token or key ever reaches status updates, logs or error messages', async () => {
    const ctx = setup();
    await signIn(ctx);
    const refreshToken = ctx.store.record.refreshToken;
    const accessToken = ctx.manager.localApiCredential();
    expect(typeof accessToken).toBe('string');
    const verifyBody = ctx.net.calls.find((c) => c.key === 'POST /desktop/otp/verify').init.body;
    expect(verifyBody).toContain(OTP); // sanity: the code was really sent to the API

    const leaky = [
      `Your code is ${OTP}`,
      `Refresh ${refreshToken} rejected`,
      'Provider key xkeysib-abc rejected',
    ];
    const errors = [];
    for (const detail of leaky) {
      ctx.net.routes['POST /otp/request'] = () => json(503, { detail });
      errors.push(await caught(ctx.manager.requestLoginCode('user-1@example.test')));
      ctx.net.routes['POST /desktop/refresh'] = () => json(503, { detail });
      await ctx.manager.refreshNow();
    }
    for (const err of errors) expect(err.message).toBe(MESSAGES.serviceUnavailable);
    expectNoSecrets(ctx, [OTP, refreshToken, accessToken, 'xkeysib-abc'], errors.map((e) => e.message));
  });
});
