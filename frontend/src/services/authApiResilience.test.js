import { afterEach, describe, expect, it, vi } from 'vitest';
import { AUTH_TIMEOUT_MS, AuthApiError, WARMUP_HINT_MS, authApi, configureAuthRetries, onServerWarmup, trackSlowRequest } from './authApi';
import { CAPABILITIES, installFakeBackend } from '../test/fakeAuthBackend';

describe('authApi: cold starts, timeouts and delivery errors', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('retries read requests while the server is waking up, then succeeds', async () => {
    configureAuthRetries({ budgetMs: 5_000, delaysMs: [1] });
    let calls = 0;
    installFakeBackend({
      'GET /api/auth/capabilities': () => {
        calls += 1;
        if (calls === 1) throw new TypeError('Failed to fetch');
        if (calls === 2) return { status: 502, body: null };
        if (calls === 3) return { status: 503, body: null };
        return { body: CAPABILITIES };
      },
    });
    await expect(authApi.capabilities()).resolves.toMatchObject({ runtime_mode: CAPABILITIES.runtime_mode });
    expect(calls).toBe(4);
  });

  it('never retries a state-changing request (a code is never sent twice)', async () => {
    configureAuthRetries({ budgetMs: 5_000, delaysMs: [1] });
    const backend = installFakeBackend({
      'POST /api/auth/otp/request': () => ({ status: 504, body: null }),
    });
    const err = await authApi.requestLoginOtp({ email: 'a@b.co' }).catch((e) => e);
    expect(err).toBeInstanceOf(AuthApiError);
    expect(err.outcomeUnknown).toBe(true);
    expect(backend.find('POST', '/api/auth/otp/request')).toHaveLength(1);
  });

  it('reads the delivery error code and does not retry a 503 that carries one', async () => {
    configureAuthRetries({ budgetMs: 5_000, delaysMs: [1] });
    const backend = installFakeBackend({
      'POST /api/auth/register/start': () => ({
        status: 503,
        body: { detail: 'Email sign-in is unavailable right now. Please continue with Google, or try again later.' },
        headers: { 'Retry-After': '120', 'X-TaskPilot-Auth-Error': 'email_unavailable' },
      }),
    });
    const err = await authApi
      .startRegistration({ fullName: 'Ada', email: 'a@b.co', acceptedTerms: true, acceptedPrivacy: true })
      .catch((e) => e);
    expect(err).toMatchObject({ status: 503, code: 'email_unavailable', retryAfterSeconds: 120 });
    expect(err.outcomeUnknown).toBe(false);
    expect(backend.find('POST', '/api/auth/register/start')).toHaveLength(1);
  });

  it('gives up after the timeout with a clear, non-technical message', async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url, init) =>
          new Promise((_resolve, reject) => {
            init.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
          }),
      ),
    );
    const pending = authApi.requestLoginOtp({ email: 'a@b.co' }).catch((e) => e);
    await vi.advanceTimersByTimeAsync(AUTH_TIMEOUT_MS + 10);
    const err = await pending;
    expect(err.isTimeout).toBe(true);
    expect(err.outcomeUnknown).toBe(true);
    expect(err.message).toMatch(/taking too long/);
  });

  it('signals "server waking" only while a request is slow', async () => {
    vi.useFakeTimers();
    let resolveFetch;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise((resolve) => {
            resolveFetch = () => resolve(new Response(JSON.stringify(CAPABILITIES), { status: 200 }));
          }),
      ),
    );
    const events = [];
    const unsubscribe = onServerWarmup((waking) => events.push(waking));
    const pending = authApi.capabilities();
    await vi.advanceTimersByTimeAsync(WARMUP_HINT_MS - 100);
    expect(events).toEqual([]);
    await vi.advanceTimersByTimeAsync(200);
    expect(events).toEqual([true]);
    resolveFetch();
    await pending;
    expect(events).toEqual([true, false]);
    unsubscribe();
  });

  it('shows the warm-up notice for a slow desktop request, and only while it is pending', async () => {
    vi.useFakeTimers();
    const events = [];
    const unsubscribe = onServerWarmup((waking) => events.push(waking));

    await expect(trackSlowRequest(Promise.resolve('fast'))).resolves.toBe('fast');
    await vi.advanceTimersByTimeAsync(WARMUP_HINT_MS * 2);
    expect(events).toEqual([]); // a fast answer never flashes the notice

    let reject;
    const slow = trackSlowRequest(new Promise((_r, rej) => { reject = rej; })).catch((e) => e);
    await vi.advanceTimersByTimeAsync(WARMUP_HINT_MS + 10);
    expect(events).toEqual([true]);
    reject(new Error('unavailable'));
    expect((await slow).message).toBe('unavailable'); // errors pass through unchanged
    expect(events).toEqual([true, false]);
    unsubscribe();
  });
});
