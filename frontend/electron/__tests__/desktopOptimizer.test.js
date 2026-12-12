// @vitest-environment node
/**
 * Phase 4 (step 5): production desktop profile and the remote Code Optimizer.
 * - config: a packaged app always uses the production API and verify_only backend;
 * - supervisor: the backend's auth environment comes from the config only;
 * - optimizer client: request shape, response filtering, error classification;
 * - AuthManager.withAccessToken + IPC: token stays in the main process, refresh-and-retry
 *   on 401, offline and signed-out handling, sender checks;
 * - preload: the optimizer bridge sends only code/language/context.
 * All network calls are faked.
 */
import { describe, expect, it, vi } from 'vitest';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { TOKEN_ISSUER, resolveDesktopConfig } = require('../config.cjs');
const { createBackendSpec, createPythonBackendSpec } = require('../backendSupervisor.cjs');
const { AuthManager } = require('../auth/authManager.cjs');
const { CloudHttpError, CloudNetworkError } = require('../auth/cloudClient.cjs');
const { MESSAGES, createOptimizerClient, validateOptimizeInput } = require('../auth/optimizerClient.cjs');
const { OPTIMIZER_CHANNEL, registerOptimizerIpc } = require('../auth/optimizerIpc.cjs');
const {
  allStrings,
  createFakeCloud,
  createFakeLoopback,
  createManualTimers,
  createMemoryStore,
  createSigner,
  httpError,
  networkDown,
  sessionResponse,
} = require('./fixtures/authFixtures.cjs');

const here = path.dirname(fileURLToPath(import.meta.url));
const electronDir = path.resolve('C:\\repo\\frontend\\electron');
// Phase 4 Step 6: a packaged config also needs the install's resources folder.
// The production API origin is baked into the build (frontend/deployment.config.json).
const PROD_API = 'https://taskpilot-api.onrender.com';
const installed = {
  resourcesPath: 'C:\\Program Files\\TaskPilot\\resources',
  localAppData: 'C:\\Users\\u\\AppData\\Local',
  buildInfo: { profile: 'production', apiOrigin: PROD_API },
};
const T0 = Date.UTC(2026, 11, 12, 10, 0, 0);

// ── config ────────────────────────────────────────────────────────────────
describe('desktop profile', () => {

  it('a packaged app always uses the production API and the verify-only backend', () => {
    const hostile = {
      TASKPILOT_AUTH_API_BASE: 'https://evil.example.com',
      TASKPILOT_DESKTOP_AUTH_MODE: 'local',
    };
    const cfg = resolveDesktopConfig(hostile, { electronDir, packaged: true, ...installed });
    expect(cfg.profile).toBe('production');
    expect(cfg.authApiBase).toBe(PROD_API);
    expect(cfg.desktopAuthMode).toBe('verify_only');
    expect(cfg.optimizerMode).toBe('remote');
    // Production tokens are issued by (and their keys published at) the API origin itself.
    expect(cfg.tokenIssuer).toBe(PROD_API);
    expect(cfg.tokenIssuer).not.toBe(TOKEN_ISSUER);
    expect(cfg.jwksUrl).toBe(`${PROD_API}/api/auth/jwks`);
    expect(Object.isFrozen(cfg)).toBe(true);
  });

  it('development keeps the local backend for sign-in and the optimizer by default', () => {
    const cfg = resolveDesktopConfig({}, { electronDir });
    expect(cfg.profile).toBe('development');
    expect(cfg.desktopAuthMode).toBe('local');
    expect(cfg.optimizerMode).toBe('local');
    expect(cfg.authApiBase).toBe('http://127.0.0.1:8000');
    // `packaged` must be exactly true (never a truthy env-derived string)
    expect(resolveDesktopConfig({}, { electronDir, packaged: 'true' }).profile).toBe('development');
  });

  it('development can exercise verify_only only against a separate API', () => {
    const cfg = resolveDesktopConfig(
      { TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only', TASKPILOT_AUTH_API_BASE: 'http://127.0.0.1:8100' },
      { electronDir },
    );
    expect(cfg).toMatchObject({ desktopAuthMode: 'verify_only', optimizerMode: 'remote', jwksUrl: 'http://127.0.0.1:8100/api/auth/jwks' });
    expect(() => resolveDesktopConfig({ TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only' }, { electronDir })).toThrow(/other than the local backend/);
    expect(() => resolveDesktopConfig({ TASKPILOT_DESKTOP_AUTH_MODE: 'maybe' }, { electronDir })).toThrow();
    expect(() =>
      resolveDesktopConfig({ TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only', TASKPILOT_AUTH_API_BASE: 'http://evil.example.com' }, { electronDir }),
    ).toThrow(/https/);
  });
});

describe('backend launch environment', () => {
  const base = { python: 'p', runnerScript: 'r', backendDir: 'b', port: 8123 };

  it('verify_only: public issuer and JWKS address only, overriding anything inherited', () => {
    const cfg = resolveDesktopConfig({}, { electronDir, packaged: true, ...installed });
    const inherited = {
      TASKPILOT_DESKTOP_AUTH_MODE: 'local',
      TASKPILOT_AUTH_ISSUER: 'https://evil.example.com',
      TASKPILOT_AUTH_JWKS_URL: 'https://evil.example.com/jwks',
      GEMINI_API_KEY: 'inherited-ai-key',
    };
    // Phase 4 Step 6: the installed app starts the bundled (frozen) backend.
    const env = createBackendSpec(cfg, inherited).env;
    expect(env).toMatchObject({
      TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only',
      TASKPILOT_AUTH_ISSUER: PROD_API,
      TASKPILOT_AUTH_JWKS_URL: `${PROD_API}/api/auth/jwks`,
      TASKPILOT_LOCAL_AUTHZ: 'enforce',
      GEMINI_API_KEY: '',
    });
    expect(Object.keys(env).filter((k) => /PRIVATE_KEY|PEM/i.test(k))).toEqual([]);
  });

  it('development: local mode, also when the inherited environment says otherwise', () => {
    const cfg = resolveDesktopConfig({}, { electronDir });
    const env = createPythonBackendSpec({ ...base, ...cfg }, { TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only' }).env;
    expect(env.TASKPILOT_DESKTOP_AUTH_MODE).toBe('local');
  });
});

// ── optimizer client ────────────────────────────────────────────────────────
function fakeFetch(responder) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    return responder(url, init);
  };
  fn.calls = calls;
  return fn;
}

function jsonResponse(status, body, headers = {}) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: { get: (name) => headers[name] ?? headers[name.toLowerCase()] ?? null },
    json: async () => {
      if (body === undefined) throw new Error('no json');
      return body;
    },
  };
}

const RESULT = {
  message: 'ok',
  language: 'Python',
  original_code: 'print(1)',
  context: '',
  optimized_code: 'print(1)\n',
  changes: ['a'],
  warnings: [],
  summary: 's',
  extra_server_field: 'not forwarded',
};

describe('optimizer client', () => {
  it('posts to /api/optimize with the bearer token, no cookies, no redirects', async () => {
    const fetchImpl = fakeFetch(() => jsonResponse(200, RESULT));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const out = await client.optimize({ code: 'print(1)', language: 'Python', context: '' }, 'ACCESS-TOKEN-1');
    const { url, init } = fetchImpl.calls[0];
    expect(url).toBe('https://api.taskpilot.com/api/optimize');
    expect(init).toMatchObject({ method: 'POST', redirect: 'error', credentials: 'omit', cache: 'no-store' });
    expect(init.headers.Authorization).toBe('Bearer ACCESS-TOKEN-1');
    expect(JSON.parse(init.body)).toEqual({ code: 'print(1)', language: 'Python', context: '' });
    expect(out.optimized_code).toBe('print(1)\n');
    expect(out).not.toHaveProperty('extra_server_field');
  });

  it('classifies failures without leaking the token', async () => {
    const cases = [
      [jsonResponse(401, { detail: 'Unauthorized: invalid or expired bearer token.' }), CloudHttpError, 401],
      [jsonResponse(429, { detail: 'x' }, { 'Retry-After': '17' }), CloudHttpError, 429],
      [jsonResponse(503, { detail: 'Gemini 503' }), CloudHttpError, 503],
      [jsonResponse(400, { detail: 'Code cannot be empty.' }), CloudHttpError, 400],
      [jsonResponse(500, { detail: 'internal' }), CloudHttpError, 500],
      [jsonResponse(502, undefined), CloudNetworkError, undefined],
      [jsonResponse(504, undefined), CloudNetworkError, undefined],
      [jsonResponse(200, { unexpected: true }), CloudHttpError, 502],
    ];
    for (const [response, cls, status] of cases) {
      const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl: fakeFetch(() => response) });
      const err = await client.optimize({ code: 'x' }, 'SECRET-BEARER').catch((e) => e);
      expect(err).toBeInstanceOf(cls);
      if (status !== undefined) expect(err.status).toBe(status);
      expect(String(err.message)).not.toContain('SECRET-BEARER');
      if (status === 429) {
        expect(err.retryAfterSeconds).toBe(17);
        expect(err.message).toBe(MESSAGES.rateLimited);
      }
      if (status === 503) expect(err.message).toBe(MESSAGES.unavailable);
      if (status === 400) expect(err.message).toBe('Code cannot be empty.');
    }
    const down = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl: async () => { throw new TypeError('fetch failed'); } });
    await expect(down.optimize({ code: 'x' }, 'T')).rejects.toBeInstanceOf(CloudNetworkError);
  });

  it('times out slow requests as a network error', async () => {
    const fetchImpl = (_url, init) =>
      new Promise((_resolve, reject) => init.signal.addEventListener('abort', () => reject(new Error('aborted'))));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl, timeoutMs: 20 });
    const err = await client.optimize({ code: 'x' }, 'T').catch((e) => e);
    expect(err).toBeInstanceOf(CloudNetworkError);
    expect(err.message).toBe(MESSAGES.timeout);
  });

  it('validates input and refuses an http API outside this computer', () => {
    expect(() => validateOptimizeInput({ code: '   ' })).toThrow(/empty/);
    expect(() => validateOptimizeInput({ code: 'x'.repeat(500_001) })).toThrow(/too large/);
    expect(() => validateOptimizeInput({ code: 'x', language: 'y'.repeat(65) })).toThrow();
    expect(validateOptimizeInput({ code: 'x', extra: 1 })).toEqual({ code: 'x', language: 'Auto Detect', context: '' });
    expect(() => createOptimizerClient({ baseUrl: 'http://api.taskpilot.com', fetchImpl: () => null })).toThrow();
  });
});

// ── AuthManager + IPC ─────────────────────────────────────────────────────────
function setup() {
  const signer = createSigner();
  const clock = { now: T0 };
  const nowSeconds = () => Math.floor(clock.now / 1000);
  const cloud = createFakeCloud({
    'GET /jwks': () => signer.jwks,
    'POST /desktop/otp/verify': () => sessionResponse(signer, { nowSeconds: nowSeconds() }),
    'POST /desktop/refresh': () => sessionResponse(signer, { nowSeconds: nowSeconds() }),
  });
  const manager = new AuthManager({
    cloud,
    store: createMemoryStore(),
    openExternal: async () => {},
    startLoopback: createFakeLoopback().start,
    now: () => clock.now,
    timers: createManualTimers(),
    deviceLabel: 'TaskPilot Desktop · Test',
  });
  return { signer, clock, cloud, manager };
}

async function signIn(ctx) {
  await ctx.manager.init();
  await ctx.manager.verifyCode({ email: 'user-1@example.test', otp: '123456', purpose: 'login' });
}

function createIpcHarness({ mode, manager, client, trusted = true }) {
  const handlers = {};
  const rejected = [];
  registerOptimizerIpc({
    ipcMain: { handle: (channel, fn) => (handlers[channel] = fn) },
    isTrustedSender: () => trusted,
    mode,
    manager,
    client,
    onRejected: (name) => rejected.push(name),
  });
  return { call: (payload) => handlers[OPTIMIZER_CHANNEL]({ senderFrame: {} }, payload), rejected };
}

describe('remote optimizer through the main process', () => {
  it('uses the current access token and never returns it to the page', async () => {
    const ctx = setup();
    await signIn(ctx);
    const fetchImpl = fakeFetch(() => jsonResponse(200, RESULT));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const ipc = createIpcHarness({ mode: 'remote', manager: ctx.manager, client });
    const reply = await ipc.call({ code: 'print(1)', language: 'Python', context: '' });
    expect(reply).toMatchObject({ ok: true, mode: 'remote', data: { optimized_code: 'print(1)\n' } });
    const bearer = fetchImpl.calls[0].init.headers.Authorization.slice('Bearer '.length);
    expect(bearer.length).toBeGreaterThan(20);
    for (const s of allStrings(reply)) expect(s.includes(bearer)).toBe(false);
    // The offline lease is never sent to the cloud
    expect(fetchImpl.calls.every((c) => !String(c.init.headers.Authorization).includes('lease'))).toBe(true);
  });

  it('refreshes and retries once after a 401, then succeeds with the new token', async () => {
    const ctx = setup();
    await signIn(ctx);
    let n = 0;
    const fetchImpl = fakeFetch(() => (++n === 1 ? jsonResponse(401, { detail: 'expired' }) : jsonResponse(200, RESULT)));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const reply = await createIpcHarness({ mode: 'remote', manager: ctx.manager, client }).call({ code: 'x' });
    expect(reply.ok).toBe(true);
    expect(ctx.cloud.find('POST', '/desktop/refresh')).toHaveLength(1);
    const [first, second] = fetchImpl.calls.map((c) => c.init.headers.Authorization);
    expect(first).not.toBe(second);
  });

  it('reports an ended session when the cloud rejects the refresh', async () => {
    const ctx = setup();
    await signIn(ctx);
    ctx.cloud.handlers['POST /desktop/refresh'] = httpError(401, 'Refresh token was already rotated or revoked.');
    const fetchImpl = fakeFetch(() => jsonResponse(401, { detail: 'expired' }));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const reply = await createIpcHarness({ mode: 'remote', manager: ctx.manager, client }).call({ code: 'x' });
    expect(reply).toMatchObject({ ok: false, mode: 'remote', error: { status: 401 } });
    expect(ctx.manager.getStatus().state).toBe('signed_out');
  });

  it('needs to be online: an expired access token with the cloud unreachable is a network error', async () => {
    const ctx = setup();
    await signIn(ctx);
    ctx.clock.now += 20 * 60 * 1000; // the 15-minute access token has expired
    ctx.cloud.handlers['POST /desktop/refresh'] = networkDown;
    const fetchImpl = fakeFetch(() => jsonResponse(200, RESULT));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const reply = await createIpcHarness({ mode: 'remote', manager: ctx.manager, client }).call({ code: 'x' });
    expect(reply).toMatchObject({ ok: false, error: { isNetworkError: true } });
    expect(fetchImpl.calls).toHaveLength(0); // nothing (and no lease) was sent
  });

  it('passes rate limits and service errors through with their status', async () => {
    const ctx = setup();
    await signIn(ctx);
    const fetchImpl = fakeFetch(() => jsonResponse(429, {}, { 'Retry-After': '30' }));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const reply = await createIpcHarness({ mode: 'remote', manager: ctx.manager, client }).call({ code: 'x' });
    expect(reply.error).toMatchObject({ status: 429, retryAfterSeconds: 30, message: MESSAGES.rateLimited });
  });

  it('signed out: 401 without any API call', async () => {
    const ctx = setup();
    await ctx.manager.init();
    const fetchImpl = fakeFetch(() => jsonResponse(200, RESULT));
    const client = createOptimizerClient({ baseUrl: 'https://api.taskpilot.com', fetchImpl });
    const reply = await createIpcHarness({ mode: 'remote', manager: ctx.manager, client }).call({ code: 'x' });
    expect(reply).toMatchObject({ ok: false, error: { status: 401 } });
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('rejects untrusted senders and invalid input before any call', async () => {
    const manager = { withAccessToken: vi.fn() };
    const client = { optimize: vi.fn() };
    const untrusted = createIpcHarness({ mode: 'remote', manager, client, trusted: false });
    expect(await untrusted.call({ code: 'x' })).toMatchObject({ ok: false, error: { status: 403 } });
    expect(untrusted.rejected).toEqual(['optimizer.run']);
    const trusted = createIpcHarness({ mode: 'remote', manager, client });
    expect(await trusted.call({ code: '  ' })).toMatchObject({ ok: false, error: { status: 400 } });
    expect(await trusted.call('not an object')).toMatchObject({ ok: false, error: { status: 400 } });
    expect(manager.withAccessToken).not.toHaveBeenCalled();
  });

  it('development (local mode) tells the page to use the local backend', async () => {
    const ipc = createIpcHarness({ mode: 'local' });
    expect(await ipc.call({ code: 'x' })).toEqual({ ok: true, mode: 'local' });
    expect(() => registerOptimizerIpc({ ipcMain: { handle() {} }, isTrustedSender: () => true, mode: 'remote' })).toThrow();
  });
});

describe('preload optimizer bridge', () => {
  it('sends only code, language and context on the main-process channel', async () => {
    const exposed = {};
    const invoke = vi.fn(async () => ({ ok: true, mode: 'local' }));
    const source = fs.readFileSync(path.join(here, '..', 'preload.cjs'), 'utf8');
    vm.runInNewContext(source, {
      require: (name) => {
        if (name !== 'electron') throw new Error(`preload must not require ${name}`);
        return {
          contextBridge: { exposeInMainWorld: (k, api) => (exposed[k] = api) },
          ipcRenderer: { invoke, on: vi.fn(), removeListener: vi.fn() },
        };
      },
      String,
    });
    const { optimizer } = exposed.electronAPI;
    expect(Object.isFrozen(optimizer)).toBe(true);
    await optimizer.run({ code: 'x', language: 'Python', context: 'c', token: 'should-not-pass', url: 'https://evil' });
    expect(invoke).toHaveBeenCalledWith(OPTIMIZER_CHANNEL, { code: 'x', language: 'Python', context: 'c' });
  });
});
