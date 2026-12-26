import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AuthProvider } from '../../context/AuthContext';
import AuthGate from './AuthGate';
import { setCsrfToken } from '../../services/authApi';
import { CAPABILITIES, installFakeBackend, unauthenticated } from '../../test/fakeAuthBackend';

function renderApp() {
  return render(
    <AuthProvider>
      <AuthGate>
        <div>WORKSPACE DASHBOARD</div>
      </AuthGate>
    </AuthProvider>,
  );
}

async function requestSignInCode(user) {
  await user.click(await screen.findByLabelText('Email address'));
  await user.paste('person@example.com');
  await user.click(screen.getByRole('button', { name: 'Send sign-in code' }));
}

/**
 * The sign-in cooldown is driven by setInterval and Date.now only. Faking exactly those two
 * makes the countdown deterministic (no dependence on how long the test takes), while real
 * setTimeout, promises and fetch keep the fake backend, userEvent and Testing Library working.
 * Installed after the first render, before the request that starts the cooldown.
 */
function freezeCountdownClock() {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'], now: new Date('2026-12-26T10:00:00Z') });
}

/** Moves the countdown clock forward; React updates are flushed inside act(). */
function advanceSeconds(seconds) {
  act(() => {
    vi.advanceTimersByTime(seconds * 1000);
  });
}

// Rendering the whole auth gate is slow when the full suite runs in parallel.
describe('sign-in when email delivery fails or the server is slow', { timeout: 15_000 }, () => {
  beforeEach(() => {
    setCsrfToken(null);
    window.history.replaceState(null, '', '/');
  });

  afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
  });

  it('email delivery unavailable: points to Google, starts a cooldown, never claims a code was sent', async () => {
    const routes = {
      'GET /api/auth/capabilities': () => ({ body: { ...CAPABILITIES, google_oauth_enabled: true } }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/otp/request': () => ({
        status: 503,
        body: { detail: 'Email sign-in is unavailable right now. Please continue with Google, or try again later.' },
        // 90 s differs from the 120 s fallback, so this proves Retry-After is honoured
        headers: { 'Retry-After': '90', 'X-TaskPilot-Auth-Error': 'email_unavailable' },
      }),
    };
    const backend = installFakeBackend(routes);
    const user = userEvent.setup();
    renderApp();
    await screen.findByLabelText('Email address');
    freezeCountdownClock();
    await requestSignInCode(user);

    expect(await screen.findByText(/continue with Google above/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeEnabled();
    expect(screen.queryByText(/Check your email/)).not.toBeInTheDocument();

    // Initial value: exactly the server's Retry-After
    expect(screen.getByRole('button', { name: 'Please wait 90s' })).toBeDisabled();

    // The countdown updates as time passes, and the button stays disabled meanwhile
    advanceSeconds(1);
    expect(screen.getByRole('button', { name: 'Please wait 89s' })).toBeDisabled();
    advanceSeconds(29);
    expect(screen.getByRole('button', { name: 'Please wait 60s' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Please wait 60s' }));
    expect(backend.find('POST', '/api/auth/otp/request')).toHaveLength(1); // no request during the cooldown
    advanceSeconds(59);
    expect(screen.getByRole('button', { name: 'Please wait 1s' })).toBeDisabled();

    // It reaches zero: the send button comes back, enabled
    advanceSeconds(1);
    expect(screen.queryByRole('button', { name: /Please wait/ })).not.toBeInTheDocument();
    const send = screen.getByRole('button', { name: 'Send sign-in code' });
    expect(send).toBeEnabled();

    // The user can request another code once the cooldown has expired
    routes['POST /api/auth/otp/request'] = () => ({
      body: { ok: true, message: 'If an account exists for this email, a sign-in code has been sent.' },
    });
    await user.click(send);
    expect(await screen.findByText('Check your email')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/otp/request')).toHaveLength(2);
    expect(backend.find('POST', '/api/auth/otp/request')[1].body).toMatchObject({ email: 'person@example.com' });
    // ...which starts the normal resend cooldown from a full 60 s
    expect(screen.getByRole('button', { name: 'Resend in 60s' })).toBeDisabled();
  });

  it('without Google configured, does not tell the user to use Google', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: { ...CAPABILITIES, google_oauth_enabled: false } }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/otp/request': () => ({
        status: 503,
        body: { detail: 'Email sign-in is unavailable right now. Please continue with Google, or try again later.' },
        headers: { 'Retry-After': '120', 'X-TaskPilot-Auth-Error': 'email_unavailable' },
      }),
    });
    const user = userEvent.setup();
    renderApp();
    await requestSignInCode(user);
    expect(await screen.findByText('Email sign-in is unavailable right now. Please try again later.')).toBeInTheDocument();
  });

  it('temporary send failure: shows the server message and a short cooldown', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/otp/request': () => ({
        status: 503,
        body: { detail: "We couldn't send your verification email. Please try again in a few minutes." },
        headers: { 'Retry-After': '30', 'X-TaskPilot-Auth-Error': 'email_send_failed' },
      }),
    });
    const user = userEvent.setup();
    renderApp();
    await screen.findByLabelText('Email address');
    freezeCountdownClock();
    await requestSignInCode(user);
    expect(await screen.findByText(/couldn't send your verification email/)).toBeInTheDocument();
    // The short cooldown follows Retry-After (30 s), not the 60 s default
    expect(screen.getByRole('button', { name: 'Please wait 30s' })).toBeDisabled();
    advanceSeconds(29);
    expect(screen.getByRole('button', { name: 'Please wait 1s' })).toBeDisabled();
    advanceSeconds(1);
    expect(screen.getByRole('button', { name: 'Send sign-in code' })).toBeEnabled();
  });

  it('proxy timeout while sending: lets the user enter a code without claiming it was sent', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/otp/request': () => ({ status: 504, body: null }),
    });
    const user = userEvent.setup();
    renderApp();
    await requestSignInCode(user);
    expect(await screen.findByText(/Check your email/)).toBeInTheDocument();
    expect(screen.getByText(/can't confirm that a code was sent/)).toBeInTheDocument();
    expect(screen.queryByText(/a verification code has been sent/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Resend in/ })).toBeDisabled();
  });
});
