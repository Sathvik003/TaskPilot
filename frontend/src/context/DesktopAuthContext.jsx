import { useCallback, useEffect, useMemo, useState } from 'react';
import { AuthContext } from './authStore';
import { callDesktop } from '../services/desktopAuthBridge';
import { onServerWarmup, trackSlowRequest } from '../services/authApi';

/** Main-process session states -> the status values the UI already understands. */
const STATE_MAP = {
  loading: 'loading',
  signed_out: 'unauthenticated',
  onboarding: 'onboarding',
  authenticated: 'authenticated',
  unavailable: 'unavailable',
};

/**
 * AuthContext provider for the desktop app (Phase 1D-2). Same context shape as the web
 * provider, backed by window.electronAPI.auth. Holds no tokens: only the status snapshot
 * pushed by the Electron main process.
 */
export function DesktopAuthProvider({ bridge, children }) {
  const [main, setMain] = useState(null);
  const [capabilities, setCapabilities] = useState(null);
  const [capabilitiesError, setCapabilitiesError] = useState(null);

  useEffect(() => {
    let active = true;
    const off = bridge.onStatusChange((s) => {
      if (active && s && typeof s === 'object') setMain(s);
    });
    callDesktop(bridge.getStatus)
      .then((s) => {
        if (active) setMain((prev) => prev ?? s); // a pushed status is never older than this reply
      })
      .catch(() => {
        if (active) {
          setMain((prev) => prev ?? { state: 'unavailable', unavailableReason: 'TaskPilot could not read your sign-in status.' });
        }
      });
    return () => {
      active = false;
      off();
    };
  }, [bridge]);

  const loadCapabilities = useCallback(async () => {
    try {
      const caps = await callDesktop(bridge.capabilities);
      setCapabilities(caps);
      setCapabilitiesError(null);
      return caps;
    } catch (err) {
      setCapabilitiesError(err?.message || 'Unable to load sign-in options.');
      return null;
    }
  }, [bridge]);

  useEffect(() => {
    let active = true;
    callDesktop(bridge.capabilities)
      .then((caps) => {
        if (!active) return;
        setCapabilities(caps);
        setCapabilitiesError(null);
      })
      .catch((err) => {
        if (active) setCapabilitiesError(err?.message || 'Unable to load sign-in options.');
      });
    return () => {
      active = false;
    };
  }, [bridge]);

  // Email sign-in calls can wait for a sleeping server to start: after a few seconds the
  // sign-in screen shows the same "waking up" notice as the website.
  const [serverWaking, setServerWaking] = useState(false);
  useEffect(() => onServerWarmup(setServerWaking), []);
  const requestLoginCode = useCallback((email) => trackSlowRequest(callDesktop(bridge.requestLoginCode, email)), [bridge]);
  const startRegistration = useCallback((form) => trackSlowRequest(callDesktop(bridge.startRegistration, form)), [bridge]);
  const verifyCode = useCallback(
    ({ email, otp, purpose }) => trackSlowRequest(callDesktop(bridge.verifyCode, { email, otp, purpose })),
    [bridge],
  );
  const completeGoogleRegistration = useCallback(
    ({ acceptedTerms, acceptedPrivacy, phoneNumber }) =>
      callDesktop(bridge.completeGoogleRegistration, {
        acceptedTerms,
        acceptedPrivacy,
        phoneNumber,
        termsVersion: capabilities?.current_terms_version,
        privacyVersion: capabilities?.current_privacy_version,
      }),
    [bridge, capabilities],
  );
  const cancelOnboarding = useCallback(() => callDesktop(bridge.cancelOnboarding), [bridge]);
  const startGoogleSignIn = useCallback(() => callDesktop(bridge.startGoogleSignIn), [bridge]);
  const cancelGoogleSignIn = useCallback(() => callDesktop(bridge.cancelGoogleSignIn), [bridge]);
  const logout = useCallback(() => callDesktop(bridge.logout), [bridge]);
  const logoutAll = useCallback(() => callDesktop(bridge.logoutAll), [bridge]);
  const switchAccount = useCallback(() => callDesktop(bridge.switchAccount), [bridge]);
  const listSessions = useCallback(async () => {
    const list = await callDesktop(bridge.listSessions);
    return Array.isArray(list) ? list : [];
  }, [bridge]);
  const revokeSession = useCallback((sessionId) => callDesktop(bridge.revokeSession, sessionId), [bridge]);
  const retry = useCallback(async () => {
    loadCapabilities();
    return callDesktop(bridge.retry);
  }, [bridge, loadCapabilities]);
  const clearNotice = useCallback(() => {
    callDesktop(bridge.clearNotice).catch(() => {});
  }, [bridge]);
  const dismissWelcome = useCallback(() => {
    callDesktop(bridge.dismissWelcome).catch(() => {});
  }, [bridge]);

  const value = useMemo(
    () => ({
      status: STATE_MAP[main?.state] || 'loading',
      user: main?.user || null,
      preferences: main?.preferences || null,
      sessionId: main?.sessionId || null,
      onboardingToken: null, // held by the main process only
      notice: main?.notice || null,
      welcome: main?.welcome || null,
      unavailableReason: main?.unavailableReason || null,
      isDesktop: true,
      desktop: {
        mode: main?.mode || null,
        offline: main?.offline || null,
        persistence: main?.persistence || null,
        persistenceMessage: main?.persistenceMessage || null,
        signingIn: main?.signingIn || null,
      },
      capabilities,
      capabilitiesError,
      serverWaking,
      reloadCapabilities: loadCapabilities,
      requestLoginCode,
      startRegistration,
      verifyCode,
      completeGoogleRegistration,
      cancelOnboarding,
      startGoogleSignIn,
      cancelGoogleSignIn,
      logout,
      logoutAll,
      switchAccount,
      listSessions,
      revokeSession,
      retry,
      clearNotice,
      dismissWelcome,
    }),
    [
      main,
      capabilities,
      capabilitiesError,
      serverWaking,
      loadCapabilities,
      requestLoginCode,
      startRegistration,
      verifyCode,
      completeGoogleRegistration,
      cancelOnboarding,
      startGoogleSignIn,
      cancelGoogleSignIn,
      logout,
      logoutAll,
      switchAccount,
      listSessions,
      revokeSession,
      retry,
      clearNotice,
      dismissWelcome,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
