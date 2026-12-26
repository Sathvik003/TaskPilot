import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AuthContext } from './authStore';
import { AUTH_ERROR_MESSAGES, AuthApiError, authApi, onServerWarmup, setCsrfToken } from '../services/authApi';
import { getDesktopAuthBridge } from '../services/desktopAuthBridge';
import { DesktopAuthProvider } from './DesktopAuthContext';

const CONSENT_PATH = '/auth/consent';
const BROADCAST_CHANNEL = 'taskpilot-auth';
const REVALIDATE_MIN_INTERVAL_MS = 60 * 1000;

/** Pure URL reader (safe to call twice under React StrictMode). */
function readAuthParamsFromUrl() {
  if (typeof window === 'undefined') return { onboardingToken: null, authError: null, hasParams: false };
  const { pathname, search } = window.location;
  const params = new URLSearchParams(search);
  const onboardingToken = pathname === CONSENT_PATH ? params.get('onboarding_token') : null;
  const authError = params.get('auth_error');
  return {
    onboardingToken: onboardingToken && onboardingToken.length >= 16 ? onboardingToken : null,
    authError,
    hasParams: pathname === CONSENT_PATH || params.has('auth_error') || params.has('onboarding_token'),
  };
}

/** Removes one-time auth values (onboarding token, error code) from the address bar & history. */
function stripAuthParamsFromUrl() {
  if (typeof window === 'undefined' || !window.history?.replaceState) return;
  const url = new URL(window.location.href);
  url.searchParams.delete('onboarding_token');
  url.searchParams.delete('auth_error');
  const cleanPath = url.pathname === CONSENT_PATH ? '/' : url.pathname;
  const query = url.searchParams.toString();
  window.history.replaceState(window.history.state, '', `${cleanPath}${query ? `?${query}` : ''}${url.hash}`);
}

const SIGNED_OUT = { user: null, preferences: null, sessionId: null };

/**
 * Picks the authentication backend once, at mount:
 * - inside the TaskPilot desktop app (window.electronAPI.auth exists): the Electron
 *   main process holds the session; this page only sees status (DesktopAuthProvider)
 * - in a browser: the existing HttpOnly-cookie web session (WebAuthProvider, unchanged)
 */
export function AuthProvider({ children }) {
  const [bridge] = useState(() => getDesktopAuthBridge());
  if (bridge) return <DesktopAuthProvider bridge={bridge}>{children}</DesktopAuthProvider>;
  return <WebAuthProvider>{children}</WebAuthProvider>;
}

function WebAuthProvider({ children }) {
  const [state, setState] = useState(() => {
    const url = readAuthParamsFromUrl();
    return {
      ...SIGNED_OUT,
      status: url.onboardingToken ? 'onboarding' : 'loading',
      onboardingToken: url.onboardingToken,
      notice: url.authError
        ? { type: 'error', message: AUTH_ERROR_MESSAGES[url.authError] || AUTH_ERROR_MESSAGES.google_failed }
        : url.hasParams && !url.onboardingToken && window.location.pathname === CONSENT_PATH
          ? { type: 'error', message: 'This sign-up link is invalid or incomplete. Please continue with Google again.' }
          : null,
      welcome: null,
      unavailableReason: null,
    };
  });
  const [capabilities, setCapabilities] = useState(null);
  const [capabilitiesError, setCapabilitiesError] = useState(null);
  // True while a request has gone unanswered for a few seconds (the hosted server is waking up).
  const [serverWaking, setServerWaking] = useState(false);
  useEffect(() => onServerWarmup(setServerWaking), []);

  const lastCheckRef = useRef(0);
  const channelRef = useRef(null);
  const statusRef = useRef(state.status);
  useEffect(() => {
    statusRef.current = state.status;
  }, [state.status]);

  // ── State transitions ────────────────────────────────────────────────
  const applyAuthenticated = useCallback((resp, extra = {}) => {
    setCsrfToken(resp.csrf_token);
    lastCheckRef.current = Date.now();
    setState((prev) => ({
      ...prev,
      status: 'authenticated',
      user: resp.user,
      preferences: resp.preferences,
      sessionId: resp.session_id,
      onboardingToken: null,
      notice: null,
      unavailableReason: null,
      ...extra,
    }));
  }, []);

  const signOutLocally = useCallback((notice = null) => {
    setCsrfToken(null);
    setState((prev) => ({
      ...prev,
      ...SIGNED_OUT,
      status: 'unauthenticated',
      onboardingToken: null,
      welcome: null,
      notice,
    }));
  }, []);

  const broadcast = useCallback((type) => {
    try {
      channelRef.current?.postMessage({ type });
    } catch {
      // BroadcastChannel unsupported or closed: single-tab behaviour only
    }
  }, []);

  // ── Session check (cookie -> /me) ────────────────────────────────────
  const checkSession = useCallback(async () => {
    try {
      const resp = await authApi.me();
      applyAuthenticated(resp);
      return true;
    } catch (err) {
      if (err instanceof AuthApiError && (err.status === 401 || err.status === 403)) {
        setCsrfToken(null);
        setState((prev) => ({ ...prev, ...SIGNED_OUT, status: 'unauthenticated' }));
      } else {
        setState((prev) => ({
          ...prev,
          status: 'unavailable',
          unavailableReason: err?.message || 'The authentication service is unavailable.',
        }));
      }
      return false;
    }
  }, [applyAuthenticated]);

  const loadCapabilities = useCallback(async () => {
    try {
      const caps = await authApi.capabilities();
      setCapabilities(caps);
      setCapabilitiesError(null);
      return caps;
    } catch (err) {
      setCapabilitiesError(err?.message || 'Unable to load sign-in options.');
      return null;
    }
  }, []);

  // Initial bootstrap: clean the URL, load policy versions/options, verify the cookie session.
  useEffect(() => {
    let active = true;
    if (readAuthParamsFromUrl().hasParams) stripAuthParamsFromUrl();
    authApi
      .capabilities()
      .then((caps) => {
        if (!active) return;
        setCapabilities(caps);
        setCapabilitiesError(null);
      })
      .catch((err) => {
        if (active) setCapabilitiesError(err?.message || 'Unable to load sign-in options.');
      });
    if (statusRef.current === 'loading') checkSession();
    return () => {
      active = false;
    };
  }, [checkSession]);

  // Cross-tab sync: signing out in one tab signs out the others.
  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') return undefined;
    const channel = new BroadcastChannel(BROADCAST_CHANNEL);
    channelRef.current = channel;
    channel.onmessage = (event) => {
      const type = event?.data?.type;
      if (type === 'signed_out' && statusRef.current === 'authenticated') {
        signOutLocally({ type: 'info', message: 'You were signed out in another tab.' });
      } else if (type === 'signed_in' && statusRef.current !== 'authenticated' && statusRef.current !== 'onboarding') {
        checkSession();
      }
    };
    return () => {
      channel.close();
      channelRef.current = null;
    };
  }, [checkSession, signOutLocally]);

  // Re-validate when the tab becomes visible again (catches expiry and remote revocation).
  useEffect(() => {
    const onVisible = async () => {
      if (document.visibilityState !== 'visible' || statusRef.current !== 'authenticated') return;
      if (Date.now() - lastCheckRef.current < REVALIDATE_MIN_INTERVAL_MS) return;
      lastCheckRef.current = Date.now();
      try {
        const resp = await authApi.me();
        applyAuthenticated(resp);
      } catch (err) {
        if (err instanceof AuthApiError && err.status === 401) {
          signOutLocally({ type: 'info', message: 'Your session has ended. Please sign in again.' });
        }
        // Network errors: stay signed in; the next successful check decides.
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [applyAuthenticated, signOutLocally]);

  // ── Public actions ───────────────────────────────────────────────────
  const requestLoginCode = useCallback((email) => authApi.requestLoginOtp({ email }), []);

  const startRegistration = useCallback((form) => authApi.startRegistration(form), []);

  const verifyCode = useCallback(
    async ({ email, otp, purpose }) => {
      const resp = await authApi.verifyOtp({ email, otp, purpose });
      applyAuthenticated(resp, {
        welcome: purpose === 'register' ? { name: resp.user.full_name, email: resp.user.email } : null,
      });
      broadcast('signed_in');
      return resp;
    },
    [applyAuthenticated, broadcast],
  );

  const completeGoogleRegistration = useCallback(
    async ({ acceptedTerms, acceptedPrivacy, phoneNumber }) => {
      const token = state.onboardingToken;
      if (!token) throw new AuthApiError('This sign-up link is no longer valid. Please continue with Google again.');
      try {
        const resp = await authApi.completeGoogleRegistration({
          onboardingToken: token,
          acceptedTerms,
          acceptedPrivacy,
          phoneNumber,
          termsVersion: capabilities?.current_terms_version,
          privacyVersion: capabilities?.current_privacy_version,
        });
        applyAuthenticated(resp, { welcome: { name: resp.user.full_name, email: resp.user.email } });
        broadcast('signed_in');
        return resp;
      } catch (err) {
        if (err instanceof AuthApiError && err.status === 401) {
          signOutLocally({
            type: 'error',
            message: `${err.message} Please continue with Google again to restart sign-up.`,
          });
        }
        throw err;
      }
    },
    [state.onboardingToken, capabilities, applyAuthenticated, broadcast, signOutLocally],
  );

  const cancelOnboarding = useCallback(() => {
    signOutLocally({ type: 'info', message: 'Google sign-up was cancelled. No account was created.' });
  }, [signOutLocally]);

  /** Runs a CSRF-protected call; if the in-memory token is stale, refresh it once via /me. */
  const withCsrfRetry = useCallback(
    async (fn) => {
      try {
        return await fn();
      } catch (err) {
        if (err instanceof AuthApiError && err.status === 403) {
          const resp = await authApi.me();
          applyAuthenticated(resp);
          return fn();
        }
        throw err;
      }
    },
    [applyAuthenticated],
  );

  const endSession = useCallback(
    async (call, message) => {
      try {
        await withCsrfRetry(call);
      } catch (err) {
        // 401 = session already ended on the server: safe to finish signing out locally.
        if (!(err instanceof AuthApiError && err.status === 401)) throw err;
      }
      signOutLocally({ type: 'success', message });
      broadcast('signed_out');
    },
    [withCsrfRetry, signOutLocally, broadcast],
  );

  const logout = useCallback(() => endSession(() => authApi.logout(), 'You have been signed out.'), [endSession]);

  const logoutAll = useCallback(
    () => endSession(() => authApi.logoutAll(), 'You have been signed out on all devices.'),
    [endSession],
  );

  const listSessions = useCallback(async () => {
    const resp = await authApi.listSessions();
    return Array.isArray(resp?.sessions) ? resp.sessions : [];
  }, []);

  const revokeSession = useCallback(
    async (sessionId) => {
      if (sessionId === state.sessionId) return logout();
      return withCsrfRetry(() => authApi.revokeSession(sessionId));
    },
    [state.sessionId, logout, withCsrfRetry],
  );

  const retry = useCallback(async () => {
    setState((prev) => ({ ...prev, status: 'loading', unavailableReason: null }));
    loadCapabilities();
    return checkSession();
  }, [checkSession, loadCapabilities]);

  const clearNotice = useCallback(() => setState((prev) => ({ ...prev, notice: null })), []);
  const dismissWelcome = useCallback(() => setState((prev) => ({ ...prev, welcome: null })), []);

  const value = useMemo(
    () => ({
      ...state,
      isDesktop: false,
      serverWaking,
      capabilities,
      capabilitiesError,
      reloadCapabilities: loadCapabilities,
      requestLoginCode,
      startRegistration,
      verifyCode,
      completeGoogleRegistration,
      cancelOnboarding,
      logout,
      logoutAll,
      listSessions,
      revokeSession,
      retry,
      clearNotice,
      dismissWelcome,
    }),
    [
      state,
      serverWaking,
      capabilities,
      capabilitiesError,
      loadCapabilities,
      requestLoginCode,
      startRegistration,
      verifyCode,
      completeGoogleRegistration,
      cancelOnboarding,
      logout,
      logoutAll,
      listSessions,
      revokeSession,
      retry,
      clearNotice,
      dismissWelcome,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
