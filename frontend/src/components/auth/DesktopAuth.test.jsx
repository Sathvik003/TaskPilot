import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AuthProvider } from '../../context/AuthContext';
import { useAuth } from '../../context/authStore';
import AuthGate from './AuthGate';
import AccountSection from '../workspace/AccountSection';
import { CAPABILITIES, installFakeBackend, makeUser, unauthenticated } from '../../test/fakeAuthBackend';

/**
 * A stand-in for window.electronAPI.auth (the Electron main process). Like the real one,
 * it returns { ok, data } replies and pushes status snapshots; it never has tokens to give.
 */
function installDesktopBridge(initial = { state: 'signed_out' }, overrides = {}) {
  const listeners = new Set();
  let status = { persistence: 'encrypted', ...initial };
  const ok = (data) => Promise.resolve({ ok: true, data });
  const push = (patch) => {
    status = { ...status, ...patch };
    listeners.forEach((fn) => fn(status));
  };
  const auth = {
    getStatus: vi.fn(() => ok(status)),
    capabilities: vi.fn(() => ok(CAPABILITIES)),
    startGoogleSignIn: vi.fn(() => {
      push({ signingIn: { method: 'google' } });
      return ok({ ok: true });
    }),
    cancelGoogleSignIn: vi.fn(() => {
      push({ signingIn: null, notice: { type: 'info', message: 'Google sign-in was cancelled.' } });
      return ok({ ok: true });
    }),
    requestLoginCode: vi.fn(() => ok({ message: 'If an account exists for this email, a verification code has been sent.' })),
    startRegistration: vi.fn(() => ok({ message: 'sent' })),
    verifyCode: vi.fn(({ otp }) => {
      if (otp !== '482913') {
        return Promise.resolve({ ok: false, error: { message: 'Invalid verification code.', status: 401 } });
      }
      push({ state: 'authenticated', mode: 'online', user: makeUser(), sessionId: 'session-1' });
      return ok({ ok: true });
    }),
    completeGoogleRegistration: vi.fn(() => {
      push({ state: 'authenticated', mode: 'online', user: makeUser({ full_name: 'Gina Google' }), welcome: { name: 'Gina Google', email: 'gina@example.com' } });
      return ok({ ok: true });
    }),
    cancelOnboarding: vi.fn(() => {
      push({ state: 'signed_out', notice: { type: 'info', message: 'Google sign-up was cancelled. No account was created.' } });
      return ok({ ok: true });
    }),
    logout: vi.fn(() => {
      push({ state: 'signed_out', user: null, sessionId: null, mode: null, notice: { type: 'success', message: 'You have been signed out.' } });
      return ok({ ok: true, revokedRemotely: true });
    }),
    logoutAll: vi.fn(() => ok({ ok: true })),
    switchAccount: vi.fn(() => {
      push({ state: 'signed_out', user: null, sessionId: null, notice: { type: 'info', message: 'Signed out. Sign in with the account you want to use.' } });
      return ok({ ok: true });
    }),
    listSessions: vi.fn(() =>
      ok([{ id: 'session-1', platform: 'desktop', device_label: 'TaskPilot Desktop · Windows', created_at: '2026-12-06T10:00:00Z', last_seen_at: '2026-12-06T10:00:00Z', is_active: true }]),
    ),
    revokeSession: vi.fn(() => ok({ ok: true })),
    retry: vi.fn(() => ok(status)),
    clearNotice: vi.fn(() => {
      push({ notice: null });
      return ok({ ok: true });
    }),
    dismissWelcome: vi.fn(() => {
      push({ welcome: null });
      return ok({ ok: true });
    }),
    onStatusChange: vi.fn((fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    }),
    ...overrides,
  };
  window.electronAPI = { openPath: vi.fn(), selectFiles: vi.fn(), getClipboardFiles: vi.fn(), saveFileAs: vi.fn(), auth };
  return { auth, push };
}

function renderApp(extra = null) {
  return render(
    <AuthProvider>
      <AuthGate>
        <div>WORKSPACE DASHBOARD</div>
        {extra}
      </AuthGate>
    </AuthProvider>,
  );
}

describe('Phase 1D-2 desktop authentication (renderer side)', () => {
  let fetchSpy;
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    window.history.replaceState(null, '', '/');
    // In desktop mode the page must never call the auth API itself.
    fetchSpy = vi.fn(() => Promise.reject(new Error('the renderer must not call the auth API in desktop mode')));
    vi.stubGlobal('fetch', fetchSpy);
  });
  afterEach(() => {
    delete window.electronAPI;
    vi.unstubAllGlobals();
  });

  it('email code sign-in goes through the main process; nothing is fetched or stored by the page', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    const { auth } = installDesktopBridge();
    const user = userEvent.setup();
    renderApp();

    await user.type(await screen.findByLabelText('Email address'), 'alice@example.com');
    await user.click(screen.getByRole('button', { name: 'Send sign-in code' }));
    expect(await screen.findByText('Check your email')).toBeInTheDocument();
    expect(auth.requestLoginCode).toHaveBeenCalledWith('alice@example.com');

    await user.type(screen.getByLabelText('6-digit verification code'), '111111');
    expect(await screen.findByText('Invalid verification code.')).toBeInTheDocument();
    await user.type(screen.getByLabelText('6-digit verification code'), '482913');
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
    expect(auth.verifyCode).toHaveBeenLastCalledWith({ email: 'alice@example.com', otp: '482913', purpose: 'login' });

    expect(fetchSpy).not.toHaveBeenCalled();
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length + sessionStorage.length).toBe(0);
    setItem.mockRestore();
  });

  it('Google sign-in asks the main process (system browser) instead of navigating this window', async () => {
    const { auth } = installDesktopBridge();
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, 'location', { configurable: true, value: { ...originalLocation, assign } });
    try {
      const user = userEvent.setup();
      renderApp();
      const button = await screen.findByRole('button', { name: /Continue with Google/ });
      await waitFor(() => expect(button).toBeEnabled());
      await user.click(button);
      expect(auth.startGoogleSignIn).toHaveBeenCalledTimes(1);
      expect(assign).not.toHaveBeenCalled();
      expect(await screen.findByText('Waiting for Google in your browser…')).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'Cancel' }));
      expect(auth.cancelGoogleSignIn).toHaveBeenCalled();
      expect(await screen.findByText('Google sign-in was cancelled.')).toBeInTheDocument();
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: originalLocation });
    }
  });

  it('new Google users accept Terms & Privacy; the onboarding token never reaches the page', async () => {
    const { auth } = installDesktopBridge({ state: 'onboarding', onboarding: {} });
    const user = userEvent.setup();
    renderApp();
    expect(await screen.findByText('Finish creating your account')).toBeInTheDocument();
    const submit = screen.getByRole('button', { name: 'Accept & create account' });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(screen.getByRole('checkbox', { name: /Terms of Service/ }));
    await user.click(screen.getByRole('checkbox', { name: /Privacy Policy/ }));
    await user.click(submit);
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
    expect(auth.completeGoogleRegistration).toHaveBeenCalledWith({
      acceptedTerms: true,
      acceptedPrivacy: true,
      phoneNumber: '',
      termsVersion: '2026-12-01',
      privacyVersion: '2026-12-01',
    });
    expect(screen.getByText('Welcome to TaskPilot, Gina Google!')).toBeInTheDocument();
  });

  it('shows the offline banner with the time left, and updates when the main process pushes a new status', async () => {
    const { push } = installDesktopBridge({
      state: 'authenticated',
      mode: 'offline',
      user: makeUser(),
      sessionId: 'session-1',
      offline: { remainingSeconds: 62 * 3600 + 5 * 60, expiresAt: '2026-12-09T10:00:00Z' },
    });
    renderApp();
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
    expect(screen.getByText(/You're offline\./)).toBeInTheDocument();
    expect(screen.getByText('62 h 5 min')).toBeInTheDocument();
    act(() => push({ offline: { remainingSeconds: 40 * 60, expiresAt: '2026-12-09T10:00:00Z' } }));
    expect(await screen.findByText('40 min')).toBeInTheDocument();
    act(() => push({ mode: 'online', offline: null }));
    await waitFor(() => expect(screen.queryByText(/You're offline\./)).not.toBeInTheDocument());
  });

  it('expired offline access or clock tampering blocks the workspace with an explanation and retry', async () => {
    const { auth } = installDesktopBridge({
      state: 'unavailable',
      user: makeUser(),
      unavailableReason: 'Your offline access has expired. Connect to the internet to continue.',
    });
    const user = userEvent.setup();
    renderApp();
    expect(await screen.findByText('Your offline access has expired. Connect to the internet to continue.')).toBeInTheDocument();
    expect(screen.queryByText('WORKSPACE DASHBOARD')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(auth.retry).toHaveBeenCalled();
  });

  it('explains memory-only sessions when secure storage is unavailable', async () => {
    installDesktopBridge({
      state: 'authenticated',
      mode: 'online',
      user: makeUser(),
      persistence: 'memory_only',
      persistenceMessage: "This computer doesn't offer secure storage for your sign-in, so TaskPilot keeps it in memory only. You'll need to sign in again after restarting TaskPilot.",
    });
    const user = userEvent.setup();
    renderApp();
    expect(await screen.findByText(/keeps it in memory only/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Dismiss storage notice' }));
    expect(screen.queryByText(/keeps it in memory only/)).not.toBeInTheDocument();
  });

  it('account panel: identity, offline badge, sign out and switch account through the main process', async () => {
    const { auth, push } = installDesktopBridge({
      state: 'authenticated',
      mode: 'online',
      user: makeUser(),
      sessionId: 'session-1',
    });
    const user = userEvent.setup();
    renderApp(<AccountSection />);
    expect(await screen.findByText('Alice Example')).toBeInTheDocument();
    expect(await screen.findByText('This device')).toBeInTheDocument();
    expect(screen.getByText(/Signed in · Email verified/)).toBeInTheDocument();
    act(() => push({ mode: 'offline', offline: { remainingSeconds: 3 * 3600, expiresAt: 'x' } }));
    expect(await screen.findByText(/Signed in · Offline \(3 h left\)/)).toBeInTheDocument();
    act(() => push({ mode: 'online', offline: null }));

    await user.click(await screen.findByRole('button', { name: 'Switch account' }));
    expect(auth.switchAccount).toHaveBeenCalled();
    expect(await screen.findByText('Signed out. Sign in with the account you want to use.')).toBeInTheDocument();
    expect(await screen.findByLabelText('Email address')).toBeInTheDocument();
  });

  it('sign out returns to the sign-in screen', async () => {
    const { auth } = installDesktopBridge({ state: 'authenticated', mode: 'online', user: makeUser(), sessionId: 'session-1' });
    const user = userEvent.setup();
    renderApp(<AccountSection />);
    await user.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(auth.logout).toHaveBeenCalled();
    expect(await screen.findByText('You have been signed out.')).toBeInTheDocument();
  });

  it('the context exposes only whitelisted status fields, even if a status carried extra data', async () => {
    installDesktopBridge({
      state: 'authenticated',
      mode: 'online',
      user: makeUser(),
      sessionId: 'session-1',
      refreshToken: 'rt1.SHOULD-NEVER-APPEAR',
      accessToken: 'eyJ.SHOULD-NEVER-APPEAR',
      lease: 'LEASE-SHOULD-NEVER-APPEAR',
    });
    let seen = null;
    function Probe() {
      seen = useAuth();
      return null;
    }
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );
    await waitFor(() => expect(seen.status).toBe('authenticated'));
    const json = JSON.stringify(seen);
    expect(json).not.toContain('SHOULD-NEVER-APPEAR');
    expect(seen.onboardingToken).toBeNull();
    expect(seen.isDesktop).toBe(true);
  });
});

describe('browser authentication is unchanged', () => {
  afterEach(() => {
    delete window.electronAPI;
    vi.unstubAllGlobals();
  });

  it('uses the cookie web client when there is no desktop auth bridge (also with the 1D-1 file helpers only)', async () => {
    window.electronAPI = { openPath: vi.fn(), selectFiles: vi.fn(), getClipboardFiles: vi.fn(), saveFileAs: vi.fn() };
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
    });
    let seen = null;
    function Probe() {
      seen = useAuth();
      return null;
    }
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );
    await waitFor(() => expect(seen.status).toBe('unauthenticated'));
    expect(seen.isDesktop).toBe(false);
    expect(backend.find('GET', '/api/auth/me')).toHaveLength(1);
    expect(backend.calls[0].credentials).toBe('include');
  });
});
