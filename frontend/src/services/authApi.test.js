import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthApiError, authApi, setCsrfToken } from './authApi';
import { CAPABILITIES, installFakeBackend, webAuth } from '../test/fakeAuthBackend';

describe('authApi', () => {
  beforeEach(() => {
    setCsrfToken(null);
    localStorage.clear();
    sessionStorage.clear();
  });

  it('always sends credentials (HttpOnly cookie) and never touches web storage', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'POST /api/auth/otp/verify': () => ({ body: webAuth() }),
    });

    await authApi.capabilities();
    await authApi.verifyOtp({ email: 'a@b.co', otp: '123456', purpose: 'login' });

    expect(backend.calls.every((c) => c.credentials === 'include')).toBe(true);
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it('sends X-CSRF-Token only on CSRF-protected calls, from memory', async () => {
    const backend = installFakeBackend({
      'GET /api/auth/sessions': () => ({ body: { sessions: [] } }),
      'POST /api/auth/logout': () => ({ body: { ok: true, message: 'Signed out successfully.' } }),
    });
    setCsrfToken('csrf-xyz');

    await authApi.listSessions();
    await authApi.logout();

    expect(backend.find('GET', '/api/auth/sessions')[0].headers['X-CSRF-Token']).toBeUndefined();
    expect(backend.find('POST', '/api/auth/logout')[0].headers['X-CSRF-Token']).toBe('csrf-xyz');
  });

  it('maps registration fields to the backend contract', async () => {
    const backend = installFakeBackend({
      'POST /api/auth/register/start': () => ({ body: { ok: true, message: 'If eligible, a verification code has been sent to your email.' } }),
    });
    await authApi.startRegistration({
      fullName: '  Alice Example ',
      email: ' alice@example.com ',
      phoneNumber: '   ',
      acceptedTerms: true,
      acceptedPrivacy: true,
      termsVersion: '2026-12-01',
      privacyVersion: '2026-12-01',
    });
    expect(backend.calls[0].body).toEqual({
      full_name: 'Alice Example',
      email: 'alice@example.com',
      phone_number: null,
      accepted_terms: true,
      accepted_privacy: true,
      terms_version: '2026-12-01',
      privacy_version: '2026-12-01',
    });
  });

  it('turns FastAPI validation errors, rate limits and network failures into readable errors', async () => {
    installFakeBackend({
      'POST /api/auth/register/start': () => ({
        status: 422,
        body: { detail: [{ loc: ['body', 'full_name'], msg: 'Value error, Full name must be at least 2 characters.' }] },
      }),
      'POST /api/auth/otp/request': () => ({
        status: 429,
        body: { detail: 'Please wait before requesting another verification code.' },
        headers: { 'Retry-After': '42' },
      }),
    });

    await expect(
      authApi.startRegistration({ fullName: 'A', email: 'a@b.co', acceptedTerms: true, acceptedPrivacy: true }),
    ).rejects.toMatchObject({ status: 422, message: 'Full name must be at least 2 characters.' });

    const rateErr = await authApi.requestLoginOtp({ email: 'a@b.co' }).catch((e) => e);
    expect(rateErr).toBeInstanceOf(AuthApiError);
    expect(rateErr.status).toBe(429);
    expect(rateErr.retryAfterSeconds).toBe(42);

    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new TypeError('Failed to fetch'))));
    const netErr = await authApi.me().catch((e) => e);
    expect(netErr.isNetworkError).toBe(true);
    expect(netErr.message).toMatch(/No connection to the TaskPilot server/);
    expect(netErr.message).not.toMatch(/backend is running/);
  });

  it('builds a same-origin Google start URL for the web platform', () => {
    expect(authApi.googleStartUrl()).toBe('/api/auth/google/start?platform=web');
  });
});
