// @vitest-environment node
/** Desktop sign-in IPC: sender validation, argument validation, status-only replies and the preload bridge. */
import { describe, expect, it, vi } from 'vitest';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { AUTH_CHANNELS, AUTH_STATUS_EVENT, forwardAuthStatus, registerAuthIpc, validators } = require('../auth/authIpc.cjs');
const { AuthUserError } = require('../auth/authManager.cjs');
const here = path.dirname(fileURLToPath(import.meta.url));

function fakeManager(overrides = {}) {
  const listeners = new Set();
  return {
    listeners,
    getStatus: vi.fn(() => ({ state: 'signed_out' })),
    capabilities: vi.fn(async () => ({ google_oauth_enabled: true })),
    startGoogleSignIn: vi.fn(async () => ({ ok: true })),
    cancelGoogleSignIn: vi.fn(() => ({ ok: true })),
    requestLoginCode: vi.fn(async () => ({ message: 'sent' })),
    startRegistration: vi.fn(async () => ({ message: 'sent' })),
    verifyCode: vi.fn(async () => ({ ok: true })),
    completeGoogleRegistration: vi.fn(async () => ({ ok: true })),
    cancelOnboarding: vi.fn(() => ({ ok: true })),
    logout: vi.fn(async () => ({ ok: true })),
    logoutAll: vi.fn(async () => ({ ok: true })),
    switchAccount: vi.fn(async () => ({ ok: true })),
    listSessions: vi.fn(async () => []),
    revokeSession: vi.fn(async () => ({ ok: true })),
    retry: vi.fn(async () => ({ state: 'signed_out' })),
    clearNotice: vi.fn(() => ({ ok: true })),
    dismissWelcome: vi.fn(() => ({ ok: true })),
    subscribe: (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    ...overrides,
  };
}

function register({ trusted = true, manager = fakeManager() } = {}) {
  const handlers = new Map();
  const rejected = [];
  registerAuthIpc({
    ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) },
    isTrustedSender: () => trusted,
    manager,
    onRejected: (name) => rejected.push(name),
  });
  return { handlers, rejected, manager, call: (ch, ...args) => handlers.get(ch)({}, ...args) };
}

describe('auth IPC', () => {
  it('registers exactly the auth channels', () => {
    const { handlers } = register();
    expect([...handlers.keys()].sort()).toEqual(Object.values(AUTH_CHANNELS).sort());
  });

  it('rejects every call from an untrusted sender before the manager runs', async () => {
    const { handlers, rejected, manager } = register({ trusted: false });
    for (const ch of handlers.keys()) {
      const reply = await handlers.get(ch)({}, 'a@b.co');
      expect(reply).toMatchObject({ ok: false, error: { status: 403 } });
    }
    expect(rejected).toHaveLength(Object.keys(AUTH_CHANNELS).length);
    expect(manager.verifyCode).not.toHaveBeenCalled();
    expect(manager.getStatus).not.toHaveBeenCalled();
  });

  it('validates and copies arguments field by field', async () => {
    const { call, manager } = register();
    await call(AUTH_CHANNELS.verifyOtp, { email: ' a@b.co ', otp: '123456', purpose: 'login', extra: 'ignored' });
    expect(manager.verifyCode).toHaveBeenCalledWith({ email: 'a@b.co', otp: '123456', purpose: 'login' });
    expect(await call(AUTH_CHANNELS.verifyOtp, { email: 'a@b.co', otp: '12345', purpose: 'login' })).toMatchObject({ ok: false, error: { status: 400 } });
    expect(await call(AUTH_CHANNELS.verifyOtp, { email: 'a@b.co', otp: '123456', purpose: 'admin' })).toMatchObject({ ok: false });
    expect(await call(AUTH_CHANNELS.requestOtp, 'not-an-email')).toMatchObject({ ok: false });
    expect(await call(AUTH_CHANNELS.revokeSession, '../../etc')).toMatchObject({ ok: false });
    await call(AUTH_CHANNELS.completeGoogleRegistration, { acceptedTerms: 'yes', acceptedPrivacy: true, onboardingToken: 'smuggled' });
    expect(manager.completeGoogleRegistration).toHaveBeenCalledWith({
      acceptedTerms: false, acceptedPrivacy: true, phoneNumber: null, termsVersion: null, privacyVersion: null,
    });
    expect(validators.registration({ fullName: ' Ann ', email: 'a@b.co', acceptedTerms: true, acceptedPrivacy: true })).toMatchObject({ fullName: 'Ann', phoneNumber: null });
    expect(() => validators.registration({ fullName: '', email: 'a@b.co' })).toThrow();
  });

  it('turns manager errors into user-facing replies and hides unexpected errors', async () => {
    const manager = fakeManager({
      verifyCode: vi.fn(async () => { throw new AuthUserError('Invalid or expired code.', { status: 401 }); }),
      logout: vi.fn(async () => { throw new Error('internal detail with rt1.secret'); }),
    });
    const { call } = register({ manager });
    expect(await call(AUTH_CHANNELS.verifyOtp, { email: 'a@b.co', otp: '123456', purpose: 'login' })).toEqual({
      ok: false, error: { message: 'Invalid or expired code.', status: 401, retryAfterSeconds: null, isNetworkError: false, code: null },
    });
    const hidden = await call(AUTH_CHANNELS.logout);
    expect(hidden.error.message).toBe('Something went wrong. Please try again.');
  });

  it('pushes status only to the TaskPilot window at the app origin', () => {
    const manager = fakeManager();
    const send = vi.fn();
    let url = 'http://localhost:5173/';
    const win = { isDestroyed: () => false, webContents: { getURL: () => url, send } };
    forwardAuthStatus({ manager, getMainWindow: () => win, rendererOrigin: 'http://localhost:5173' });
    const emit = (s) => [...manager.listeners].forEach((fn) => fn(s));
    emit({ state: 'authenticated' });
    expect(send).toHaveBeenCalledWith(AUTH_STATUS_EVENT, { state: 'authenticated' });
    url = 'https://evil.example/';
    emit({ state: 'signed_out' });
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe('preload auth bridge', () => {
  function loadPreload() {
    const exposed = {};
    const invoke = vi.fn(async () => ({ ok: true, data: null }));
    const on = vi.fn();
    const removeListener = vi.fn();
    const source = fs.readFileSync(path.join(here, '..', 'preload.cjs'), 'utf8');
    vm.runInNewContext(source, {
      require: (name) => {
        if (name !== 'electron') throw new Error(`preload must not require ${name}`);
        return { contextBridge: { exposeInMainWorld: (k, api) => (exposed[k] = api) }, ipcRenderer: { invoke, on, removeListener } };
      },
      String,
    });
    return { auth: exposed.electronAPI.auth, invoke, on, removeListener };
  }

  it('uses the same channel names as the main process', async () => {
    const { auth, invoke } = loadPreload();
    expect(Object.isFrozen(auth)).toBe(true);
    await auth.getStatus();
    await auth.capabilities();
    await auth.startGoogleSignIn();
    await auth.cancelGoogleSignIn();
    await auth.requestLoginCode('a@b.co');
    await auth.startRegistration({});
    await auth.verifyCode({});
    await auth.completeGoogleRegistration({});
    await auth.cancelOnboarding();
    await auth.logout();
    await auth.logoutAll();
    await auth.switchAccount();
    await auth.listSessions();
    await auth.revokeSession('x');
    await auth.retry();
    await auth.clearNotice();
    await auth.dismissWelcome();
    expect(new Set(invoke.mock.calls.map((c) => c[0]))).toEqual(new Set(Object.values(AUTH_CHANNELS)));
  });

  it('forwards only plain fields and never the IPC event', async () => {
    const { auth, invoke, on, removeListener } = loadPreload();
    await auth.verifyCode({ email: 'a@b.co', otp: '123456', purpose: 'login', evil: () => 1 });
    expect(invoke.mock.calls[0][1]).toEqual({ email: 'a@b.co', otp: '123456', purpose: 'login' });
    const cb = vi.fn();
    const off = auth.onStatusChange(cb);
    const [channel, listener] = on.mock.calls[0];
    expect(channel).toBe(AUTH_STATUS_EVENT);
    listener({ sender: 'event-object' }, { state: 'authenticated' });
    expect(cb).toHaveBeenCalledWith({ state: 'authenticated' });
    off();
    expect(removeListener).toHaveBeenCalledWith(AUTH_STATUS_EVENT, listener);
  });
});
