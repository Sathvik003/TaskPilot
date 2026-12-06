import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { AuthContext, accountInitials } from '../../context/authStore';
import { WorkspaceContext } from '../../context/workspaceStore';
import AccountSection from './AccountSection';
import ProfileView from './ProfileView';
import TopBar from './TopBar';
import { makeUser } from '../../test/fakeAuthBackend';

const LOCAL_PROFILE = { displayName: 'Sathvik', initials: 'S', username: '', email: '', description: '' };

function fakeWorkspace(overrides = {}) {
  return {
    activeNav: 'profile',
    navigateToSection: vi.fn(),
    globalSearchQuery: '',
    setGlobalSearchQuery: vi.fn(),
    scanResult: null,
    scanning: false,
    scanProgress: null,
    backendOnline: true,
    activeExecJob: null,
    executionJobsList: [],
    dismissedRollbackIds: [],
    userProfile: LOCAL_PROFILE,
    updateUserProfile: vi.fn(),
    setInspectedFile: vi.fn(),
    error: null,
    setError: vi.fn(),
    reducedMotion: false,
    setReducedMotion: vi.fn(),
    includeSubfolders: true,
    setIncludeSubfolders: vi.fn(),
    selectedFolder: null,
    sessionsList: [],
    ...overrides,
  };
}

function fakeAuth(overrides = {}) {
  return {
    status: 'authenticated',
    user: makeUser(),
    sessionId: 'session-1',
    logout: vi.fn(),
    logoutAll: vi.fn(),
    listSessions: vi.fn(async () => []),
    revokeSession: vi.fn(),
    ...overrides,
  };
}

function renderWith(ui, { auth = fakeAuth(), workspace = fakeWorkspace() } = {}) {
  const wrap = (node) => (
    <AuthContext.Provider value={auth}>
      <WorkspaceContext.Provider value={workspace}>{node}</WorkspaceContext.Provider>
    </AuthContext.Provider>
  );
  const result = render(wrap(ui));
  return { ...result, rerenderWith: (nextAuth) => result.rerender(
    <AuthContext.Provider value={nextAuth}>
      <WorkspaceContext.Provider value={workspace}>{ui}</WorkspaceContext.Provider>
    </AuthContext.Provider>,
  ) };
}

describe('Profile identity (signed-in account vs local desktop profile)', () => {
  it('shows the signed-in account in the Profile header, not the local profile', async () => {
    renderWith(<ProfileView />);
    const header = screen.getByTestId('profile-identity-account');
    expect(within(header).getByText('Alice Example')).toBeInTheDocument();
    expect(within(header).getByText('alice@example.com')).toBeInTheDocument();
    expect(within(header).getByText(/Signed in · TaskPilot Account/)).toBeInTheDocument();
    expect(within(header).getByText('Local desktop profile on this device: Sathvik')).toBeInTheDocument();
    expect(screen.queryByText('No email address set')).not.toBeInTheDocument();
    expect(screen.queryByTestId('profile-identity-local')).not.toBeInTheDocument();
    // The local profile stays editable but is clearly labelled as device-only
    expect(screen.getByText('Local Desktop Profile (this device)')).toBeInTheDocument();
    await screen.findByText('TaskPilot Account');
  });

  it('switching accounts updates the header to the new identity', async () => {
    const { rerenderWith } = renderWith(<ProfileView />);
    expect(screen.getByTestId('profile-identity-account')).toHaveTextContent('alice@example.com');
    rerenderWith(fakeAuth({ user: makeUser({ id: 'user-2', email: 'bob@example.com', full_name: 'Bob Builder' }) }));
    const header = screen.getByTestId('profile-identity-account');
    expect(header).toHaveTextContent('Bob Builder');
    expect(header).toHaveTextContent('bob@example.com');
    expect(header).not.toHaveTextContent('alice@example.com');
    await screen.findByText('TaskPilot Account');
  });

  it('places the TaskPilot Account card above the local profile form', async () => {
    renderWith(<ProfileView />);
    const accountCard = await screen.findByText('TaskPilot Account');
    const localForm = screen.getByText('Local Desktop Profile (this device)');
    // DOCUMENT_POSITION_FOLLOWING (4): the local form comes after the account card
    expect(accountCard.compareDocumentPosition(localForm) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('falls back to the local desktop profile when nobody is signed in', () => {
    renderWith(<ProfileView />, { auth: fakeAuth({ status: 'unauthenticated', user: null }) });
    const header = screen.getByTestId('profile-identity-local');
    expect(within(header).getByText('Sathvik')).toBeInTheDocument();
    expect(within(header).getByText('Local Desktop Profile')).toBeInTheDocument();
    expect(within(header).getByText('No email address set')).toBeInTheDocument();
    expect(screen.queryByTestId('profile-identity-account')).not.toBeInTheDocument();
  });

  it('TopBar avatar shows the signed-in account, or the local profile when signed out', () => {
    const { unmount } = renderWith(<TopBar />);
    const avatar = screen.getByRole('button', { name: 'Open User Profile' });
    expect(avatar).toHaveTextContent('AE');
    expect(avatar).toHaveAttribute('title', 'Alice Example (alice@example.com) — Open Profile');
    unmount();

    renderWith(<TopBar />, { auth: fakeAuth({ status: 'unauthenticated', user: null }) });
    const localAvatar = screen.getByRole('button', { name: 'Open User Profile' });
    expect(localAvatar).toHaveTextContent('S');
    expect(localAvatar).toHaveAttribute('title', 'Sathvik — Open Profile');
  });

  it('accountInitials uses first and last name, then the email', () => {
    expect(accountInitials({ full_name: 'Alice Mary Example' })).toBe('AE');
    expect(accountInitials({ full_name: 'cher' })).toBe('C');
    expect(accountInitials({ full_name: '', email: 'zed@example.com' })).toBe('Z');
    expect(accountInitials(null)).toBe('T');
  });
});

describe('AccountSection signed-out messaging', () => {
  const signedOut = fakeAuth({ status: 'unauthenticated', user: null });

  it('does not blame VITE_AUTH_REQUIRED when sign-in is required', () => {
    renderWith(<AccountSection authRequired />, { auth: signedOut });
    expect(screen.getByText(/You are not signed in to a TaskPilot account/)).toBeInTheDocument();
    expect(screen.queryByText(/VITE_AUTH_REQUIRED/)).not.toBeInTheDocument();
  });

  it('mentions VITE_AUTH_REQUIRED=false only when sign-in is really disabled', () => {
    renderWith(<AccountSection authRequired={false} />, { auth: signedOut });
    expect(screen.getByText(/Sign-in is disabled in this local build \(VITE_AUTH_REQUIRED=false\)/)).toBeInTheDocument();
  });

  it('explains an unreachable sign-in service and a pending check', () => {
    const { unmount } = renderWith(<AccountSection authRequired />, {
      auth: fakeAuth({ status: 'unavailable', user: null }),
    });
    expect(screen.getByText(/Can't reach the TaskPilot sign-in service/)).toBeInTheDocument();
    expect(screen.queryByText(/VITE_AUTH_REQUIRED/)).not.toBeInTheDocument();
    unmount();
    renderWith(<AccountSection authRequired />, { auth: fakeAuth({ status: 'loading', user: null }) });
    expect(screen.getByText('Checking your sign-in status…')).toBeInTheDocument();
  });
});
