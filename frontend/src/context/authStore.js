import { createContext, useContext } from 'react';

export const AuthContext = createContext(null);

/**
 * Auth status values:
 * - 'loading'         checking the HttpOnly session cookie via GET /api/auth/me
 * - 'unauthenticated' no valid session; show sign-in / registration
 * - 'onboarding'      new Google user must accept Terms & Privacy before account creation
 * - 'authenticated'   signed in
 * - 'unavailable'     authentication service unreachable
 */
export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider.');
  }
  return ctx;
}

/**
 * Local escape hatch for desktop development before the Phase 1D Electron bridge:
 * VITE_AUTH_REQUIRED=false shows the workspace without signing in. This is a UI
 * convenience only; it is NOT a security boundary (backend route enforcement is Phase 2B).
 */
export const AUTH_REQUIRED = String(import.meta.env.VITE_AUTH_REQUIRED ?? 'true').toLowerCase() !== 'false';

/**
 * The signed-in TaskPilot account, or null (signed out, still loading, or rendered
 * outside AuthProvider). Safe for workspace components that also work without sign-in.
 */
export function useSignedInAccount() {
  const ctx = useContext(AuthContext);
  return ctx?.status === 'authenticated' && ctx.user ? ctx.user : null;
}

/** Avatar initials for an account: first letters of the first and last name, else the email. */
export function accountInitials(user) {
  const words = String(user?.full_name || '').trim().split(/\s+/).filter(Boolean);
  if (words.length >= 2) return `${words[0][0]}${words[words.length - 1][0]}`.toUpperCase();
  if (words.length === 1) return words[0][0].toUpperCase();
  return (String(user?.email || '').trim()[0] || 'T').toUpperCase();
}

/**
 * Phase 3: true in the browser when the backend runs in cloud mode (capabilities report
 * runtime_mode 'cloud'). File work then goes through /api/cloud with explicitly selected
 * browser files, never to a backend on the user's computer. Electron is always local.
 */
export function useCloudMode() {
  const ctx = useContext(AuthContext);
  return isCloudRuntime(ctx);
}

export function isCloudRuntime(ctx) {
  return Boolean(ctx && !ctx.isDesktop && ctx.capabilities?.runtime_mode === 'cloud');
}
