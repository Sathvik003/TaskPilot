'use strict';
/**
 * Test-only helpers for the desktop auth tests: an in-test Ed25519 "server" that signs
 * leases/JWTs, a scriptable fake cloud API, an in-memory secure store and a fake loopback.
 * No network, no files outside temp folders, no real accounts.
 */
const crypto = require('node:crypto');
const { CloudHttpError, CloudNetworkError } = require('../../auth/cloudClient.cjs');

const ISSUER = 'https://api.taskpilot.com';
const HOUR = 3600;

function createSigner(kid = 'tp-test-key') {
  const { privateKey, publicKey } = crypto.generateKeyPairSync('ed25519');
  const jwk = publicKey.export({ format: 'jwk' });
  const jwks = { keys: [{ kty: 'OKP', crv: 'Ed25519', x: jwk.x, kid, alg: 'EdDSA', use: 'sig' }] };
  function sign(claims, header = {}) {
    const h = Buffer.from(JSON.stringify({ alg: 'EdDSA', typ: 'JWT', kid, ...header })).toString('base64url');
    const p = Buffer.from(JSON.stringify(claims)).toString('base64url');
    const sig = crypto.sign(null, Buffer.from(`${h}.${p}`), privateKey).toString('base64url');
    return `${h}.${p}.${sig}`;
  }
  function lease({ sub, sid, iatSeconds, ttlSeconds = 72 * HOUR, ...extra }) {
    return sign({
      iss: ISSUER,
      aud: 'taskpilot-desktop-offline',
      sub,
      sid,
      email: 'user@example.test',
      token_use: 'desktop_offline_lease',
      scope: 'local_desktop_only',
      iat: iatSeconds,
      exp: iatSeconds + ttlSeconds,
      jti: crypto.randomBytes(8).toString('hex'),
      ...extra,
    });
  }
  function access({ sub, sid, iatSeconds, ttlSeconds = 900 }) {
    return sign({
      iss: ISSUER, aud: 'taskpilot-api', sub, sid, token_use: 'desktop_access', iat: iatSeconds, exp: iatSeconds + ttlSeconds,
    });
  }
  return { sign, lease, access, jwks, kid };
}

const SID_A = '11111111-1111-4111-8111-111111111111';
const SID_B = '22222222-2222-4222-8222-222222222222';

function makeUser(id = 'user-1', overrides = {}) {
  return {
    id,
    email: `${id}@example.test`,
    full_name: 'Test User',
    phone_number: null,
    avatar_url: null,
    bio: '',
    terms_version: '2026-12-01',
    privacy_version: '2026-12-01',
    email_verified_at: '2026-12-06T10:00:00Z',
    terms_accepted_at: '2026-12-06T10:00:00Z',
    privacy_accepted_at: '2026-12-06T10:00:00Z',
    ...overrides,
  };
}

let tokenCounter = 0;
/** A DesktopAuthResponse as the backend returns it, with unique token strings. */
function sessionResponse(signer, { userId = 'user-1', sid = SID_A, nowSeconds, user, leaseIss } = {}) {
  tokenCounter += 1;
  const n = tokenCounter;
  return {
    authenticated: true,
    user: user || makeUser(userId),
    preferences: { reduced_motion: false, default_nav: 'dashboard', converter_shortcut: 'Ctrl+Shift+Space', sync_summary_enabled: false },
    access_jwt: signer.access({ sub: userId, sid, iatSeconds: nowSeconds }) + `#access${n}`.replace('#', ''),
    desktop_offline_lease: signer.lease({ sub: userId, sid, iatSeconds: nowSeconds, ...(leaseIss ? { iss: leaseIss } : {}) }),
    refresh_token: `rt1.${sid}.REFRESH-SECRET-${n}-${'x'.repeat(20)}.mac`,
    token_type: 'Bearer',
    access_expires_in_seconds: 900,
    offline_lease_expires_in_seconds: 72 * HOUR,
    session_id: sid,
  };
}

/** Scriptable fake of cloudClient: routes "METHOD /path" to handlers. */
function createFakeCloud(routes = {}) {
  const calls = [];
  const handlers = { ...routes };
  async function call(method, path, body, opts = {}) {
    calls.push({ method, path, body, bearer: opts.bearer || null });
    const handler = handlers[`${method} ${path}`];
    if (!handler) throw new CloudHttpError(`No fake route for ${method} ${path}`, { status: 404 });
    return handler({ body, bearer: opts.bearer, calls });
  }
  return {
    origin: 'https://auth.example.test',
    calls,
    handlers,
    get: (path, opts) => call('GET', path, undefined, opts),
    post: (path, body, opts) => call('POST', path, body, opts),
    googleStartUrl: ({ redirectUri, codeChallenge, state }) =>
      `https://auth.example.test/api/auth/google/start?${new URLSearchParams({
        platform: 'desktop', redirect_uri: redirectUri, code_challenge: codeChallenge, state,
      })}`,
    find: (method, path) => calls.filter((c) => c.method === method && c.path === path),
  };
}

const networkDown = () => {
  throw new CloudNetworkError();
};
const httpError = (status, message = 'Rejected') => () => {
  throw new CloudHttpError(message, { status });
};

/** In-memory stand-in for secureStore (records what would have been written). */
function createMemoryStore({ available = true, saveFails = false } = {}) {
  const store = {
    available,
    saveFails,
    record: null,
    saves: 0,
    clears: 0,
    isAvailable: () => store.available,
    save(rec) {
      if (!store.available || store.saveFails) return false;
      store.saves += 1;
      store.record = JSON.parse(JSON.stringify(rec));
      return true;
    },
    load: () => (store.available && store.record ? JSON.parse(JSON.stringify(store.record)) : null),
    clear() {
      store.clears += 1;
      store.record = null;
    },
  };
  return store;
}

/** Fake loopback: the test decides what the "browser" sends back. */
function createFakeLoopback() {
  const fake = { started: [], current: null };
  fake.start = async ({ expectedState }) => {
    let resolve;
    let reject;
    const result = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    result.catch(() => {});
    const handle = {
      expectedState,
      redirectUri: 'http://127.0.0.1:50123/callback',
      port: 50123,
      result,
      resolve,
      reject,
      cancel: () => {
        const err = new Error('Google sign-in was cancelled.');
        err.code = 'cancelled';
        reject(err);
      },
    };
    fake.started.push(handle);
    fake.current = handle;
    return handle;
  };
  return fake;
}

/** Manual timers so tests control refresh/retry scheduling without waiting. */
function createManualTimers() {
  let id = 0;
  const pending = new Map();
  return {
    pending,
    setTimeout: (fn, ms) => {
      id += 1;
      pending.set(id, { fn, ms, kind: 'timeout' });
      return id;
    },
    clearTimeout: (t) => pending.delete(t),
    setInterval: (fn, ms) => {
      id += 1;
      pending.set(id, { fn, ms, kind: 'interval' });
      return id;
    },
    clearInterval: (t) => pending.delete(t),
    timeouts: () => [...pending.values()].filter((t) => t.kind === 'timeout'),
    async runTimeouts() {
      const due = [...pending.entries()].filter(([, t]) => t.kind === 'timeout');
      for (const [key, t] of due) {
        pending.delete(key);
        await t.fn();
      }
    },
  };
}

/** Recursively collects every string value of an object (to check nothing secret leaks). */
function allStrings(value, out = []) {
  if (typeof value === 'string') out.push(value);
  else if (Array.isArray(value)) value.forEach((v) => allStrings(v, out));
  else if (value && typeof value === 'object') Object.values(value).forEach((v) => allStrings(v, out));
  return out;
}

module.exports = {
  HOUR,
  ISSUER,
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
};
