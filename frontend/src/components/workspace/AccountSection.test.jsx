import { beforeEach, describe, expect, it } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AuthProvider } from '../../context/AuthContext';
import AuthGate from '../auth/AuthGate';
import AccountSection from './AccountSection';
import { setCsrfToken } from '../../services/authApi';
import { CAPABILITIES, installFakeBackend, makeUser, unauthenticated, webAuth } from '../../test/fakeAuthBackend';

const SESSIONS = [
  {
    id: 'session-1',
    platform: 'web',
    device_label: 'TaskPilot Web · Chrome on Windows',
    created_at: '2026-12-06T10:00:00Z',
    last_seen_at: '2026-12-06T11:00:00Z',
    idle_expires_at: '2026-12-13T11:00:00Z',
    max_expires_at: '2027-01-05T10:00:00Z',
    revoked_at: null,
    is_active: true,
  },
  {
    id: 'session-2',
    platform: 'web',
    device_label: 'TaskPilot Web · Firefox on Linux',
    created_at: '2026-12-05T10:00:00Z',
    last_seen_at: '2026-12-05T12:00:00Z',
    idle_expires_at: '2026-12-12T12:00:00Z',
    max_expires_at: '2027-01-04T10:00:00Z',
    revoked_at: null,
    is_active: true,
  },
];

function renderAccount() {
  return render(
    <AuthProvider>
      <AuthGate>
        <AccountSection />
      </AuthGate>
    </AuthProvider>,
  );
}

describe('AccountSection', () => {
  beforeEach(() => {
    setCsrfToken(null);
    window.history.replaceState(null, '', '/');
  });

  it('shows the verified account, consent versions and active sessions', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => ({ body: webAuth({ user: makeUser({ phone_number: '+91 98765 43210' }) }) }),
      'GET /api/auth/sessions': () => ({ body: { sessions: SESSIONS } }),
    });
    renderAccount();
    expect(await screen.findByText('alice@example.com')).toBeInTheDocument();
    expect(screen.getByText('+91 98765 43210')).toBeInTheDocument();
    // Terms and Privacy rows both show the accepted version
    expect(screen.getAllByText(/v2026-12-01 · accepted/)).toHaveLength(2);
    expect(await screen.findByText('TaskPilot Web · Firefox on Linux')).toBeInTheDocument();
    expect(screen.getByText('This device')).toBeInTheDocument();
  });

  it('revokes another session with the in-memory CSRF token', async () => {
    let sessions = SESSIONS;
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => ({ body: webAuth() }),
      'GET /api/auth/sessions': () => ({ body: { sessions } }),
      'POST /api/auth/sessions/session-2/revoke': () => {
        sessions = SESSIONS.slice(0, 1);
        return { body: { ok: true, message: 'Session revoked successfully.' } };
      },
    });
    const user = userEvent.setup();
    renderAccount();
    const other = (await screen.findByText('TaskPilot Web · Firefox on Linux')).closest('li');
    await user.click(within(other).getByRole('button', { name: 'Sign out' }));
    expect(await screen.findByText('Session signed out.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('TaskPilot Web · Firefox on Linux')).not.toBeInTheDocument());
    expect(backend.find('POST', '/api/auth/sessions/session-2/revoke')[0].headers['X-CSRF-Token']).toBe('csrf-token-abc');
  });

  it('sign out sends CSRF, clears the session and returns to the sign-in screen', async () => {
    let signedIn = true;
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => (signedIn ? { body: webAuth() } : unauthenticated()),
      'GET /api/auth/sessions': () => ({ body: { sessions: SESSIONS } }),
      'POST /api/auth/logout': () => {
        signedIn = false;
        return { body: { ok: true, message: 'Signed out successfully.' } };
      },
    });
    const user = userEvent.setup();
    renderAccount();
    await screen.findByText('alice@example.com');
    const actions = screen.getAllByRole('button', { name: 'Sign out' });
    await user.click(actions.at(-1)); // main "Sign out" action (not a per-session one)
    expect(await screen.findByText('You have been signed out.')).toBeInTheDocument();
    expect(screen.getByText('Sign in to TaskPilot')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/logout')[0].headers['X-CSRF-Token']).toBe('csrf-token-abc');
  });

  it('stale CSRF token: refreshes once via /me and retries logout', async () => {
    let csrfFresh = false;
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => {
        const resp = webAuth({ csrf_token: csrfFresh ? 'csrf-fresh' : 'csrf-stale' });
        csrfFresh = true;
        return { body: resp };
      },
      'GET /api/auth/sessions': () => ({ body: { sessions: SESSIONS } }),
      'POST /api/auth/logout': ({ headers }) =>
        headers['X-CSRF-Token'] === 'csrf-fresh'
          ? { body: { ok: true, message: 'Signed out successfully.' } }
          : { status: 403, body: { detail: 'CSRF protection: invalid or missing X-CSRF-Token.' } },
    });
    const user = userEvent.setup();
    renderAccount();
    await screen.findByText('alice@example.com');
    await user.click(screen.getAllByRole('button', { name: 'Sign out' }).at(-1));
    expect(await screen.findByText('You have been signed out.')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/logout').map((c) => c.headers['X-CSRF-Token'])).toEqual(['csrf-stale', 'csrf-fresh']);
  });

  it('does NOT pretend to sign out if the server cannot be reached', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => ({ body: webAuth() }),
      'GET /api/auth/sessions': () => ({ body: { sessions: SESSIONS } }),
      'POST /api/auth/logout': () => {
        throw new TypeError('Failed to fetch');
      },
    });
    const user = userEvent.setup();
    renderAccount();
    await screen.findByText('alice@example.com');
    await user.click(screen.getAllByRole('button', { name: 'Sign out' }).at(-1));
    expect(await screen.findByText(/Cannot reach the TaskPilot authentication service/)).toBeInTheDocument();
    expect(screen.getByText('alice@example.com')).toBeInTheDocument();
  });

  it('sign out of all devices requires confirmation', async () => {
    let signedIn = true;
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => (signedIn ? { body: webAuth() } : unauthenticated()),
      'GET /api/auth/sessions': () => ({ body: { sessions: SESSIONS } }),
      'POST /api/auth/logout-all': () => {
        signedIn = false;
        return { body: { ok: true, message: 'Revoked 2 active session(s).' } };
      },
    });
    const user = userEvent.setup();
    renderAccount();
    await user.click(await screen.findByRole('button', { name: 'Sign out of all devices' }));
    expect(backend.find('POST', '/api/auth/logout-all')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: 'Yes, sign out all' }));
    expect(await screen.findByText('You have been signed out on all devices.')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/logout-all')[0].headers['X-CSRF-Token']).toBe('csrf-token-abc');
  });
});
