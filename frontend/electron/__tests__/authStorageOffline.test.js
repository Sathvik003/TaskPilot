// @vitest-environment node
/** Desktop sign-in: safeStorage-only persistence, EdDSA lease verification and offline grace rules. */
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { createSecureStore } = require('../auth/secureStore.cjs');
const { sanitizeJwks, verifyJwt } = require('../auth/jwtVerify.cjs');
const { OFFLINE_GRACE_MS, evaluateOfflineGrace } = require('../auth/offlinePolicy.cjs');
const { createCloudClient, parseAuthBaseUrl, CloudHttpError, CloudNetworkError } = require('../auth/cloudClient.cjs');
const { HOUR, SID_A, SID_B, createSigner } = require('./fixtures/authFixtures.cjs');

let tmp;
beforeAll(() => {
  tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tp-1d2-store-'));
});
afterAll(() => fs.rmSync(tmp, { recursive: true, force: true }));

/** Stand-in for Electron safeStorage: a reversible transform plus a marker, never plaintext. */
function fakeSafeStorage({ available = true, backend = 'dpapi', throwOnEncrypt = false } = {}) {
  const key = 0x5a;
  return {
    isEncryptionAvailable: () => available,
    getSelectedStorageBackend: () => backend,
    encryptString: (text) => {
      if (throwOnEncrypt) throw new Error('encryption failed');
      return Buffer.concat([Buffer.from('ENC1'), Buffer.from(Buffer.from(text, 'utf8').map((b) => b ^ key))]);
    },
    decryptString: (buf) => {
      if (buf.subarray(0, 4).toString() !== 'ENC1') throw new Error('not encrypted');
      return Buffer.from(buf.subarray(4).map((b) => b ^ key)).toString('utf8');
    },
  };
}

const RECORD = { refreshToken: 'REFRESH-TOKEN-SECRET-VALUE', lease: 'LEASE-SECRET', sessionId: SID_A, user: { id: 'u1' } };

describe('secure store (safeStorage only)', () => {
  it('encrypts on save and decrypts on load; the file never holds plaintext', () => {
    const file = path.join(tmp, 'a', 'session.enc');
    const store = createSecureStore({ safeStorage: fakeSafeStorage(), filePath: file, platform: 'win32' });
    expect(store.isAvailable()).toBe(true);
    expect(store.save(RECORD)).toBe(true);
    const raw = fs.readFileSync(file);
    expect(raw.toString('latin1')).not.toContain('REFRESH-TOKEN-SECRET-VALUE');
    expect(raw.toString('latin1')).not.toContain('LEASE-SECRET');
    expect(store.load()).toMatchObject(RECORD);
    expect(fs.readdirSync(path.dirname(file))).toEqual(['session.enc']); // no temp files left
    store.clear();
    expect(fs.existsSync(file)).toBe(false);
    expect(store.load()).toBeNull();
  });

  it('writes nothing at all when encryption is unavailable (no plaintext fallback)', () => {
    const file = path.join(tmp, 'b', 'session.enc');
    for (const safeStorage of [fakeSafeStorage({ available: false }), undefined, fakeSafeStorage({ throwOnEncrypt: true })]) {
      const store = createSecureStore({ safeStorage, filePath: file, platform: 'win32' });
      expect(store.save(RECORD)).toBe(false);
      expect(fs.existsSync(file)).toBe(false);
    }
  });

  it("treats Linux 'basic_text' storage as unavailable", () => {
    const file = path.join(tmp, 'c', 'session.enc');
    const store = createSecureStore({ safeStorage: fakeSafeStorage({ backend: 'basic_text' }), filePath: file, platform: 'linux' });
    expect(store.isAvailable()).toBe(false);
    expect(store.save(RECORD)).toBe(false);
    expect(fs.existsSync(file)).toBe(false);
  });

  it('deletes a corrupt or tampered file instead of using it', () => {
    const file = path.join(tmp, 'd', 'session.enc');
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, 'plaintext {"refreshToken":"x"}');
    const store = createSecureStore({ safeStorage: fakeSafeStorage(), filePath: file, platform: 'win32' });
    expect(store.load()).toBeNull();
    expect(fs.existsSync(file)).toBe(false);
  });

  it('requires an absolute path', () => {
    expect(() => createSecureStore({ safeStorage: fakeSafeStorage(), filePath: 'relative/session.enc' })).toThrow();
  });
});

describe('EdDSA JWT verification against the JWKS', () => {
  const signer = createSigner();
  const now = 1_800_000_000;
  const opts = { audience: 'taskpilot-desktop-offline', tokenUse: 'desktop_offline_lease', nowSeconds: now + 60 };

  it('accepts a valid lease and returns its claims', () => {
    const lease = signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: now });
    expect(verifyJwt(lease, signer.jwks, opts)).toMatchObject({ sub: 'u1', sid: SID_A });
  });

  it('rejects tampering, other keys, wrong audience/issuer/use, alg confusion and expiry', () => {
    const lease = signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: now });
    const [h, p, s] = lease.split('.');
    const forgedPayload = Buffer.from(JSON.stringify({ ...JSON.parse(Buffer.from(p, 'base64url')), sub: 'attacker' })).toString('base64url');
    expect(() => verifyJwt(`${h}.${forgedPayload}.${s}`, signer.jwks, opts)).toThrow(/bad_signature/);
    expect(() => verifyJwt(lease, createSigner().jwks, opts)).toThrow(/bad_signature/);
    expect(() => verifyJwt(lease, createSigner('other-kid').jwks, opts)).toThrow(/unknown_kid/);
    expect(() => verifyJwt(lease, signer.jwks, { ...opts, audience: 'taskpilot-api' })).toThrow(/bad_audience/);
    expect(() => verifyJwt(lease, signer.jwks, { ...opts, tokenUse: 'desktop_access' })).toThrow(/bad_token_use/);
    expect(() => verifyJwt(signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: now, iss: 'https://evil' }), signer.jwks, opts)).toThrow(/bad_issuer/);
    expect(() => verifyJwt(signer.sign({ sub: 'u1' }, { alg: 'none' }), signer.jwks, opts)).toThrow(/bad_alg/);
    expect(() => verifyJwt(lease, signer.jwks, { ...opts, nowSeconds: now + 72 * HOUR })).toThrow(/expired/);
    expect(() => verifyJwt('not.a.jwt', signer.jwks, opts)).toThrow();
  });

  it('keeps only public key fields from a JWKS', () => {
    const extra = { keys: [{ ...signer.jwks.keys[0], d: 'PRIVATE', extra: 1 }] };
    expect(sanitizeJwks(extra).keys[0]).not.toHaveProperty('d');
    expect(sanitizeJwks({ keys: [{ kty: 'RSA' }] })).toBeNull();
  });
});

describe('offline grace policy', () => {
  const signer = createSigner();
  const serverNow = 1_800_000_000; // seconds
  const localAtRefresh = serverNow * 1000; // clocks in sync unless a test says otherwise
  const record = (overrides = {}) => ({
    lease: signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: serverNow }),
    jwks: signer.jwks,
    user: { id: 'u1' },
    sessionId: SID_A,
    lastOnline: { serverMs: serverNow * 1000, localMs: localAtRefresh },
    lastSeenLocalMs: localAtRefresh,
    ...overrides,
  });

  it('allows offline use with a verified lease and reports the remaining time', () => {
    const ev = evaluateOfflineGrace({ record: record(), nowMs: localAtRefresh + 2 * HOUR * 1000 });
    expect(ev.allowed).toBe(true);
    expect(Math.round(ev.remainingMs / 3600_000)).toBe(70);
  });

  it('stops at 72 hours after the last online refresh even if the lease says longer', () => {
    const long = record({ lease: signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: serverNow, ttlSeconds: 200 * HOUR }) });
    expect(evaluateOfflineGrace({ record: long, nowMs: localAtRefresh + OFFLINE_GRACE_MS - 1000 }).allowed).toBe(true);
    expect(evaluateOfflineGrace({ record: long, nowMs: localAtRefresh + OFFLINE_GRACE_MS + 1000 })).toMatchObject({
      allowed: false,
      reason: 'lease_expired',
    });
  });

  it('checks the configured issuer (production: the API origin), not a fixed name', () => {
    const prodIssuer = 'https://taskpilot-api.onrender.com';
    const prodLease = record({ lease: signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: serverNow, iss: prodIssuer }) });
    const nowMs = localAtRefresh + HOUR * 1000;
    expect(evaluateOfflineGrace({ record: prodLease, nowMs, issuer: prodIssuer }).allowed).toBe(true);
    // The same lease is refused where another issuer is expected, and vice versa.
    expect(evaluateOfflineGrace({ record: prodLease, nowMs }).reason).toBe('lease_invalid');
    expect(evaluateOfflineGrace({ record: record(), nowMs, issuer: prodIssuer }).reason).toBe('lease_invalid');
  });

  it('stops when the lease itself expires', () => {
    const short = record({ lease: signer.lease({ sub: 'u1', sid: SID_A, iatSeconds: serverNow, ttlSeconds: HOUR }) });
    expect(evaluateOfflineGrace({ record: short, nowMs: localAtRefresh + 2 * HOUR * 1000 }).reason).toBe('lease_expired');
  });

  it('detects the clock being moved backwards and refuses offline grace', () => {
    const rec = record({ lastSeenLocalMs: localAtRefresh + 10 * HOUR * 1000 });
    const ev = evaluateOfflineGrace({ record: rec, nowMs: localAtRefresh + 9 * HOUR * 1000 });
    expect(ev).toMatchObject({ allowed: false, reason: 'clock_rollback' });
    // Small adjustments (under 5 minutes) are tolerated
    expect(evaluateOfflineGrace({ record: rec, nowMs: localAtRefresh + 10 * HOUR * 1000 - 60_000 }).allowed).toBe(true);
    // Moving the clock to before the last online refresh is also detected
    expect(evaluateOfflineGrace({ record: record(), nowMs: localAtRefresh - HOUR * 1000 }).reason).toBe('clock_rollback');
  });

  it('uses the server time offset measured online, so a slow local clock gains nothing', () => {
    // Local clock was 10 hours behind the server at the last refresh.
    const behind = record({ lastOnline: { serverMs: serverNow * 1000, localMs: localAtRefresh - 10 * HOUR * 1000 }, lastSeenLocalMs: localAtRefresh - 10 * HOUR * 1000 });
    const nowLocal = localAtRefresh - 10 * HOUR * 1000 + 73 * HOUR * 1000; // 73 real hours later
    expect(evaluateOfflineGrace({ record: behind, nowMs: nowLocal }).reason).toBe('lease_expired');
  });

  it('refuses leases for another user or session, unverifiable leases and missing data', () => {
    const now = localAtRefresh + HOUR * 1000;
    expect(evaluateOfflineGrace({ record: record({ user: { id: 'u2' } }), nowMs: now }).reason).toBe('lease_invalid');
    expect(evaluateOfflineGrace({ record: record({ sessionId: SID_B }), nowMs: now }).reason).toBe('lease_invalid');
    expect(evaluateOfflineGrace({ record: record({ jwks: createSigner().jwks }), nowMs: now }).reason).toBe('lease_invalid');
    expect(evaluateOfflineGrace({ record: record({ lease: null }), nowMs: now }).reason).toBe('no_lease');
    expect(evaluateOfflineGrace({ record: null, nowMs: now }).reason).toBe('no_lease');
  });
});

describe('cloud client', () => {
  it('accepts https, or http only on this computer', () => {
    expect(parseAuthBaseUrl('https://api.taskpilot.com')).toBe('https://api.taskpilot.com');
    expect(parseAuthBaseUrl('http://127.0.0.1:8000')).toBe('http://127.0.0.1:8000');
    expect(() => parseAuthBaseUrl('http://api.taskpilot.com')).toThrow();
    expect(() => parseAuthBaseUrl('https://user:pw@api.taskpilot.com')).toThrow();
    expect(() => parseAuthBaseUrl('https://api.taskpilot.com/some/path')).toThrow();
  });

  it('classifies failures: no answer or gateway errors = network; 401/403 = auth rejection', async () => {
    const respond = (status, body = {}) => async () => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    const make = (fetchImpl) => createCloudClient({ baseUrl: 'https://auth.example.test', fetchImpl });
    await expect(make(async () => { throw new TypeError('fetch failed'); }).get('/me')).rejects.toBeInstanceOf(CloudNetworkError);
    for (const status of [502, 503, 504]) {
      await expect(make(respond(status)).get('/me')).rejects.toBeInstanceOf(CloudNetworkError);
    }
    const unauthorized = await make(respond(401, { detail: 'Session is revoked or invalid.' })).get('/me').catch((e) => e);
    expect(unauthorized).toBeInstanceOf(CloudHttpError);
    expect(unauthorized.isAuthRejection).toBe(true);
    expect(unauthorized.message).toBe('Session is revoked or invalid.');
    const serverError = await make(respond(500)).get('/me').catch((e) => e);
    expect(serverError).toBeInstanceOf(CloudHttpError);
    expect(serverError.isAuthRejection).toBe(false);
  });

  it('sends bearer tokens only in the Authorization header and never follows redirects', async () => {
    const seen = [];
    const client = createCloudClient({
      baseUrl: 'https://auth.example.test',
      fetchImpl: async (url, init) => {
        seen.push({ url, init });
        return new Response('{"ok":true}', { status: 200 });
      },
    });
    await client.get('/sessions', { bearer: 'ACCESS-TOKEN' });
    expect(seen[0].url).toBe('https://auth.example.test/api/auth/sessions');
    expect(seen[0].init.headers.Authorization).toBe('Bearer ACCESS-TOKEN');
    expect(seen[0].init.redirect).toBe('error');
    expect(seen[0].url).not.toContain('ACCESS-TOKEN');
    await expect(client.get('/../evil')).rejects.toThrow();
    const url = new URL(client.googleStartUrl({ redirectUri: 'http://127.0.0.1:5/callback', codeChallenge: 'c'.repeat(43), state: 's'.repeat(43) }));
    expect(url.origin).toBe('https://auth.example.test');
    expect(url.pathname).toBe('/api/auth/google/start');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      platform: 'desktop', redirect_uri: 'http://127.0.0.1:5/callback', code_challenge: 'c'.repeat(43), state: 's'.repeat(43),
    });
  });
});
