import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AuthProvider } from '../../context/AuthContext';
import AuthGate from './AuthGate';
import { setCsrfToken } from '../../services/authApi';
import { CAPABILITIES, installFakeBackend, makeUser, unauthenticated, webAuth } from '../../test/fakeAuthBackend';

function renderApp() {
  return render(
    <AuthProvider>
      <AuthGate>
        <div>WORKSPACE DASHBOARD</div>
      </AuthGate>
    </AuthProvider>,
  );
}

const GENERIC_LOGIN_MSG = 'If an account exists for this email, a verification code has been sent.';

describe('Phase 1C authentication flows', () => {
  beforeEach(() => {
    setCsrfToken(null);
    localStorage.clear();
    sessionStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  it('shows the workspace directly when the HttpOnly session cookie is valid', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => ({ body: webAuth() }),
    });
    renderApp();
    expect(screen.getByText(/Checking your session/)).toBeInTheDocument();
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
  });

  it('shows a retry screen (not the workspace) when the auth service is unreachable', async () => {
    let up = false;
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => {
        if (!up) throw new TypeError('Failed to fetch');
        return { body: webAuth() };
      },
    });
    const user = userEvent.setup();
    renderApp();
    expect(await screen.findByText(/Can't reach TaskPilot/)).toBeInTheDocument();
    expect(screen.queryByText('WORKSPACE DASHBOARD')).not.toBeInTheDocument();
    up = true;
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
  });

  it('passwordless login: email -> generic message -> 6-digit code -> workspace, with no storage writes', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    let signedIn = false;
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => (signedIn ? { body: webAuth() } : unauthenticated()),
      'POST /api/auth/otp/request': () => ({ body: { ok: true, message: GENERIC_LOGIN_MSG } }),
      'POST /api/auth/otp/verify': ({ body }) => {
        if (body.otp !== '482913') return { status: 401, body: { detail: 'Invalid verification code.' } };
        signedIn = true;
        return { body: webAuth() };
      },
    });
    const user = userEvent.setup();
    renderApp();

    await user.type(await screen.findByLabelText('Email address'), 'alice@example.com');
    await user.click(screen.getByRole('button', { name: 'Send sign-in code' }));

    expect(await screen.findByText('Check your email')).toBeInTheDocument();
    expect(screen.getByText(GENERIC_LOGIN_MSG)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Resend in \d+s/ })).toBeDisabled();

    // Wrong code -> readable error, stays on the code screen
    await user.type(screen.getByLabelText('6-digit verification code'), '111111');
    expect(await screen.findByText('Invalid verification code.')).toBeInTheDocument();
    expect(screen.queryByText('WORKSPACE DASHBOARD')).not.toBeInTheDocument();

    // Correct code auto-submits on the 6th digit
    await user.type(screen.getByLabelText('6-digit verification code'), '482913');
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();

    const verify = backend.find('POST', '/api/auth/otp/verify').at(-1);
    expect(verify.body).toMatchObject({ email: 'alice@example.com', otp: '482913', purpose: 'login' });
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });

  it('never claims a code was sent when email delivery fails or is not configured', async () => {
    const SEND_FAILED = "We couldn't send your verification email. Please try again in a few minutes.";
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => unauthenticated(),
      'POST /api/auth/otp/request': () => ({ status: 503, body: { detail: SEND_FAILED } }),
    });
    const user = userEvent.setup();
    const first = renderApp();
    await user.type(await screen.findByLabelText('Email address'), 'alice@gmail.com');
    await user.click(screen.getByRole('button', { name: 'Send sign-in code' }));
    expect(await screen.findByText(SEND_FAILED)).toBeInTheDocument();
    expect(screen.queryByText('Check your email')).not.toBeInTheDocument();
    first.unmount();

    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: { ...CAPABILITIES, email_delivery_ready: false } }),
      'GET /api/auth/me': () => unauthenticated(),
    });
    renderApp();
    expect(await screen.findByText(/email delivery isn't configured on the server/)).toBeInTheDocument();
  });

  it('registration validates locally, requires both consents, sends policy versions, and shows the welcome message', async () => {
    let registered = false;
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => (registered ? { body: webAuth() } : unauthenticated()),
      'POST /api/auth/register/start': () => ({
        body: { ok: true, message: 'If eligible, a verification code has been sent to your email.' },
      }),
      'POST /api/auth/otp/verify': () => {
        registered = true;
        return { body: webAuth({ user: makeUser({ full_name: 'Bob Builder', email: 'bob@example.com' }) }) };
      },
    });
    const user = userEvent.setup();
    renderApp();

    await user.click(await screen.findByRole('tab', { name: 'Create account' }));
    await user.click(screen.getByRole('button', { name: 'Create account' }));

    // Nothing sent while the form is invalid
    expect(await screen.findByText('Full name must be at least 2 characters.')).toBeInTheDocument();
    expect(screen.getByText('Email address is required.')).toBeInTheDocument();
    expect(screen.getByText(/Please accept the Terms of Service and Privacy Policy/)).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/register/start')).toHaveLength(0);

    await user.type(screen.getByLabelText('Full name'), 'Bob Builder');
    await user.type(screen.getByLabelText('Email address'), 'bob@example.com');
    await user.type(screen.getByLabelText(/Phone number/), 'abc');
    await user.click(screen.getByRole('checkbox', { name: /Terms of Service/ }));
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByText(/Use digits and \+/)).toBeInTheDocument();
    expect(screen.getByText(/Please accept the Terms of Service and Privacy Policy/)).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/register/start')).toHaveLength(0);

    await user.clear(screen.getByLabelText(/Phone number/));
    await user.type(screen.getByLabelText(/Phone number/), '+91 98765 43210');
    await user.click(screen.getByRole('checkbox', { name: /Privacy Policy/ }));
    await user.click(screen.getByRole('button', { name: 'Create account' }));

    expect(await screen.findByText('Check your email')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/register/start')[0].body).toEqual({
      full_name: 'Bob Builder',
      email: 'bob@example.com',
      phone_number: '+91 98765 43210',
      accepted_terms: true,
      accepted_privacy: true,
      terms_version: '2026-12-01',
      privacy_version: '2026-12-01',
    });

    await user.type(screen.getByLabelText('6-digit verification code'), '654321');
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/otp/verify')[0].body.purpose).toBe('register');
    expect(screen.getByText('Welcome to TaskPilot, Bob Builder!')).toBeInTheDocument();
    expect(screen.getByText(/welcome email is on its way/)).toBeInTheDocument();
  });

  it('policy viewer shows the backend policy version', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
    });
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole('tab', { name: 'Create account' }));
    await user.click(screen.getByRole('button', { name: 'Terms of Service' }));
    const dialog = await screen.findByRole('dialog', { name: 'Terms of Service' });
    expect(dialog).toHaveTextContent('Version 2026-12-01');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('rate limiting: a 429 disables sending and shows the countdown', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/otp/request': () => ({
        status: 429,
        body: { detail: 'Please wait before requesting another verification code.' },
        headers: { 'Retry-After': '37' },
      }),
    });
    const user = userEvent.setup();
    renderApp();
    await user.type(await screen.findByLabelText('Email address'), 'alice@example.com');
    await user.click(screen.getByRole('button', { name: 'Send sign-in code' }));
    expect(await screen.findByText('Please wait before requesting another verification code.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Please wait 3\ds/ })).toBeDisabled();
  });

  it('Google button follows backend capability and starts server-side OAuth', async () => {
    const assign = vi.fn();
    vi.spyOn(window, 'location', 'get').mockReturnValue({ ...window.location, assign, pathname: '/', search: '' });
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
    });
    const user = userEvent.setup();
    renderApp();
    const button = await screen.findByRole('button', { name: 'Continue with Google' });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    expect(assign).toHaveBeenCalledWith('/api/auth/google/start?platform=web');
  });

  it('Google button is disabled with an explanation when Google OAuth is not configured', async () => {
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: { ...CAPABILITIES, google_oauth_enabled: false } }),
      'GET /api/auth/me': unauthenticated,
    });
    renderApp();
    expect(await screen.findByText(/Google sign-in isn't configured/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeDisabled();
  });

  it('post-Google consent: no account until both consents are accepted; token removed from the URL', async () => {
    const token = 'onboarding-token-0123456789abcdef';
    window.history.replaceState(null, '', `/auth/consent?onboarding_token=${token}`);
    const backend = installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/google/complete-registration': () => ({
        body: webAuth({ user: makeUser({ full_name: 'Gina Google', email: 'gina@example.com' }) }),
      }),
    });
    const user = userEvent.setup();
    renderApp();

    expect(await screen.findByText('Finish creating your account')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/');
    expect(window.location.search).toBe('');
    expect(backend.find('GET', '/api/auth/me')).toHaveLength(0); // consent screen does not need a session

    const submit = await screen.findByRole('button', { name: 'Accept & create account' });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);
    expect(await screen.findByText(/Please accept the Terms of Service/)).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/google/complete-registration')).toHaveLength(0);

    await user.click(screen.getByRole('checkbox', { name: /Terms of Service/ }));
    await user.click(screen.getByRole('checkbox', { name: /Privacy Policy/ }));
    await user.click(submit);

    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();
    expect(backend.find('POST', '/api/auth/google/complete-registration')[0].body).toMatchObject({
      onboarding_token: token,
      accepted_terms: true,
      accepted_privacy: true,
      terms_version: '2026-12-01',
      privacy_version: '2026-12-01',
      phone_number: null,
    });
    expect(screen.getByText('Welcome to TaskPilot, Gina Google!')).toBeInTheDocument();
  });

  it('expired Google onboarding token returns to sign-in with an explanation', async () => {
    window.history.replaceState(null, '', '/auth/consent?onboarding_token=expired-token-0123456789');
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
      'POST /api/auth/google/complete-registration': () => ({
        status: 401,
        body: { detail: 'Onboarding token is invalid or has expired.' },
      }),
    });
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole('checkbox', { name: /Terms of Service/ }));
    await user.click(screen.getByRole('checkbox', { name: /Privacy Policy/ }));
    const submit = screen.getByRole('button', { name: 'Accept & create account' });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);
    expect(await screen.findByText(/Onboarding token is invalid or has expired\. Please continue with Google again/)).toBeInTheDocument();
    expect(screen.getByText('Sign in to TaskPilot')).toBeInTheDocument();
  });

  it('cancelled Google sign-in shows a readable message and cleans the URL', async () => {
    window.history.replaceState(null, '', '/?auth_error=google_cancelled');
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': unauthenticated,
    });
    renderApp();
    expect(await screen.findByText(/Google sign-in was cancelled/)).toBeInTheDocument();
    expect(window.location.search).toBe('');
  });

  it('re-checks the session when the tab becomes visible and signs out if it was revoked', async () => {
    let revoked = false;
    installFakeBackend({
      'GET /api/auth/capabilities': () => ({ body: CAPABILITIES }),
      'GET /api/auth/me': () => (revoked ? unauthenticated() : { body: webAuth() }),
    });
    const now = vi.spyOn(Date, 'now');
    renderApp();
    expect(await screen.findByText('WORKSPACE DASHBOARD')).toBeInTheDocument();

    revoked = true;
    now.mockReturnValue(Date.now() + 5 * 60 * 1000);
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    // The re-check is a network round trip followed by sign-out; under full-suite load it can
    // take longer than findBy's 1 s default, so allow 4 s (the assertion itself is unchanged).
    expect(await screen.findByText('Your session has ended. Please sign in again.', {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByText('WORKSPACE DASHBOARD')).not.toBeInTheDocument();
  });
});
