// @vitest-environment node
/** Desktop sign-in: PKCE/state generation and the single-use loopback listener. */
import { describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';
import crypto from 'node:crypto';
import http from 'node:http';
import net from 'node:net';

const require = createRequire(import.meta.url);
const { createPkcePair, createState, s256Challenge, safeEqual } = require('../auth/pkce.cjs');
const { startLoopbackCallback } = require('../auth/loopbackServer.cjs');

/** Raw GET with full control of the Host header (only ever to 127.0.0.1). */
function get(port, path, { host = `127.0.0.1:${port}`, method = 'GET' } = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path, method, headers: { Host: host }, agent: false }, (res) => {
      let body = '';
      res.on('data', (c) => (body += c));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body }));
    });
    req.on('error', reject);
    req.end();
  });
}

const STATE = createState();

describe('PKCE and state', () => {
  it('creates RFC 7636 S256 pairs from strong randomness', () => {
    const { verifier, challenge, method } = createPkcePair();
    expect(method).toBe('S256');
    expect(verifier).toMatch(/^[A-Za-z0-9_-]{64}$/);
    expect(challenge).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(challenge).toBe(crypto.createHash('sha256').update(verifier).digest('base64url'));
    // RFC 7636 appendix B test vector
    expect(s256Challenge('dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk')).toBe('E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM');
    const many = new Set(Array.from({ length: 50 }, () => createPkcePair().verifier));
    expect(many.size).toBe(50);
  });

  it('creates unique states and compares them in constant time', () => {
    expect(STATE).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(createState()).not.toBe(createState());
    expect(safeEqual('abc', 'abc')).toBe(true);
    expect(safeEqual('abc', 'abd')).toBe(false);
    expect(safeEqual('abc', 'abcd')).toBe(false);
    expect(safeEqual(undefined, 'abc')).toBe(false);
  });
});

describe('loopback callback listener', () => {
  it('binds to 127.0.0.1 only, on a random port, with a /callback redirect URI', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    try {
      expect(lb.redirectUri).toBe(`http://127.0.0.1:${lb.port}/callback`);
      expect(lb.port).toBeGreaterThan(1023);
      // Not reachable through another local address of this machine (e.g. ::1)
      await expect(
        new Promise((resolve, reject) => {
          const s = net.connect({ host: '::1', port: lb.port }, () => {
            s.destroy();
            resolve('connected');
          });
          s.on('error', reject);
        }),
      ).rejects.toBeTruthy();
    } finally {
      lb.cancel();
    }
  });

  it('accepts the code once with the right state and Host, then closes (replay refused)', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    const code = 'A'.repeat(43);
    const first = await get(lb.port, `/callback?code=${code}&state=${STATE}`);
    expect(first.status).toBe(200);
    expect(first.headers['cache-control']).toBe('no-store');
    expect(first.headers['content-security-policy']).toContain("default-src 'none'");
    expect(first.body).not.toContain(code);
    await expect(lb.result).resolves.toEqual({ type: 'code', code });
    // The listener is closed: a replayed callback cannot even connect (or gets 410)
    const replay = await get(lb.port, `/callback?code=${code}&state=${STATE}`).catch((e) => e);
    if (replay instanceof Error) expect(replay.code).toMatch(/ECONNREFUSED|ECONNRESET/);
    else expect(replay.status).toBe(410);
  });

  it('rejects a callback with the wrong state (fail closed)', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    const res = await get(lb.port, `/callback?code=${'B'.repeat(43)}&state=${createState()}`);
    expect(res.status).toBe(400);
    await expect(lb.result).rejects.toMatchObject({ code: 'state_mismatch' });
  });

  it('ignores requests with a wrong Host header, method or path, and keeps waiting', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    expect((await get(lb.port, `/callback?code=${'C'.repeat(43)}&state=${STATE}`, { host: 'evil.example' })).status).toBe(400);
    expect((await get(lb.port, `/callback?code=${'C'.repeat(43)}&state=${STATE}`, { host: `localhost:${lb.port}` })).status).toBe(400);
    expect((await get(lb.port, `/callback?code=${'C'.repeat(43)}&state=${STATE}`, { method: 'POST' })).status).toBe(405);
    expect((await get(lb.port, '/favicon.ico')).status).toBe(404);
    expect((await get(lb.port, '/callback')).status).toBe(400); // no state: not a callback
    const ok = await get(lb.port, `/callback?code=${'C'.repeat(43)}&state=${STATE}`);
    expect(ok.status).toBe(200);
    await expect(lb.result).resolves.toEqual({ type: 'code', code: 'C'.repeat(43) });
  });

  it('returns the onboarding token for new Google users', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    await get(lb.port, `/callback?onboarding_token=${'D'.repeat(43)}&state=${STATE}`);
    await expect(lb.result).resolves.toEqual({ type: 'onboarding', onboardingToken: 'D'.repeat(43) });
  });

  it('reports cancellation and server errors sent back by the backend', async () => {
    const a = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    await get(a.port, `/callback?error=access_denied&state=${STATE}`);
    await expect(a.result).rejects.toMatchObject({ code: 'cancelled' });
    const b = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    await get(b.port, `/callback?error=server_error&state=${STATE}`);
    await expect(b.result).rejects.toMatchObject({ code: 'google_failed' });
  });

  it('rejects malformed callbacks: duplicate or unknown parameters, bad code, code + token', async () => {
    for (const query of [
      `code=${'E'.repeat(43)}&code=${'F'.repeat(43)}&state=${STATE}`,
      `code=${'E'.repeat(43)}&state=${STATE}&extra=1`,
      `code=short&state=${STATE}`,
      `code=${'E'.repeat(43)}&onboarding_token=${'G'.repeat(43)}&state=${STATE}`,
    ]) {
      const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
      expect((await get(lb.port, `/callback?${query}`)).status).toBe(400);
      await expect(lb.result).rejects.toMatchObject({ code: 'invalid_callback' });
    }
  });

  it('times out and closes', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 150 });
    await expect(lb.result).rejects.toMatchObject({ code: 'timeout' });
    expect(lb.isClosed()).toBe(true);
    const late = await get(lb.port, `/callback?code=${'H'.repeat(43)}&state=${STATE}`).catch((e) => e);
    if (!(late instanceof Error)) expect(late.status).toBe(410);
  });

  it('can be cancelled, and refuses to start without a strong expected state', async () => {
    const lb = await startLoopbackCallback({ expectedState: STATE, timeoutMs: 5000 });
    lb.cancel();
    await expect(lb.result).rejects.toMatchObject({ code: 'cancelled' });
    await expect(startLoopbackCallback({ expectedState: 'short' })).rejects.toMatchObject({ code: 'listener_failed' });
  });
});
