import { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, CloudOff, Laptop, Loader2, LogOut, RefreshCw, Repeat, Shield, ShieldOff } from 'lucide-react';
import { AUTH_REQUIRED, useAuth } from '../../context/authStore';
import { formatRemaining } from '../../services/desktopAuthBridge';
import LegacyHistoryClaim from './LegacyHistoryClaim';

function formatDate(value) {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function formatDateTime(value) {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function InfoRow({ label, children }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-2 border-b border-[#191A1D]/[0.06] last:border-b-0">
      <span className="text-[11px] text-[#85858D] flex-shrink-0">{label}</span>
      <span className="text-xs text-[#191A1D] text-right min-w-0 break-all">{children}</span>
    </div>
  );
}

/**
 * Real Cloud Auth account panel (Phase 1C). Replaces the former
 * "Authentication not configured" card. The local desktop profile above it
 * remains a separate, device-only profile.
 */
/** Why there is no signed-in account right now (only mentions the dev flag when it is really set). */
function signedOutMessage(status, authRequired) {
  if (status === 'loading') return 'Checking your sign-in status…';
  if (status === 'unavailable') {
    return "Can't reach the TaskPilot sign-in service right now. Your local desktop profile and files are not affected.";
  }
  if (!authRequired) {
    return 'You are not signed in. Sign-in is disabled in this local build (VITE_AUTH_REQUIRED=false), so the workspace runs with its local desktop profile only.';
  }
  return 'You are not signed in to a TaskPilot account. Sign in to see your account details and active sessions.';
}

export default function AccountSection({ authRequired = AUTH_REQUIRED }) {
  const { status, user, sessionId, logout, logoutAll, listSessions, revokeSession, isDesktop, desktop, switchAccount } =
    useAuth();
  const offline = isDesktop && desktop?.mode === 'offline';

  const [sessions, setSessions] = useState([]);
  const [sessionsState, setSessionsState] = useState('loading'); // loading | error | ready
  const [busy, setBusy] = useState(null); // 'logout' | 'logout-all' | session id
  const [confirmAll, setConfirmAll] = useState(false);
  const [error, setError] = useState(null);
  const [message, setMessage] = useState(null);

  const loadSessions = useCallback(async () => {
    setSessionsState('loading');
    try {
      const list = await listSessions();
      setSessions(list.filter((s) => s.is_active));
      setSessionsState('ready');
    } catch {
      setSessionsState('error');
    }
  }, [listSessions]);

  // Initial load: state is only set when the request settles (and only while mounted).
  useEffect(() => {
    if (status !== 'authenticated') return undefined;
    let active = true;
    listSessions()
      .then((list) => {
        if (!active) return;
        setSessions(list.filter((s) => s.is_active));
        setSessionsState('ready');
      })
      .catch(() => {
        if (active) setSessionsState('error');
      });
    return () => {
      active = false;
    };
  }, [status, listSessions]);

  const run = async (key, fn) => {
    setBusy(key);
    setError(null);
    setMessage(null);
    try {
      await fn();
      return true;
    } catch (err) {
      setError(err?.message || 'Something went wrong. Please try again.');
      return false;
    } finally {
      setBusy(null);
    }
  };

  if (status !== 'authenticated' || !user) {
    return (
      <div className="desk-card rounded-2xl p-6 space-y-3">
        <div className="flex items-center gap-2">
          <ShieldOff size={15} className="text-[#85858D]" />
          <h3 className="text-sm font-bold text-[#191A1D] font-display">TaskPilot Account</h3>
        </div>
        <p className="text-xs text-[#5A5B63] leading-relaxed">{signedOutMessage(status, authRequired)}</p>
      </div>
    );
  }

  return (
    <>
    <div className="desk-card rounded-2xl p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Shield size={15} className="text-[#7770E8]" />
          <h3 className="text-sm font-bold text-[#191A1D] font-display">TaskPilot Account</h3>
        </div>
        {offline ? (
          <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-amber-50 border border-amber-200 text-[10px] font-semibold text-amber-800">
            <CloudOff size={11} /> Signed in · Offline ({formatRemaining(desktop.offline?.remainingSeconds)} left)
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-emerald-50 border border-emerald-200 text-[10px] font-semibold text-emerald-700">
            <CheckCircle2 size={11} /> Signed in · Email verified
          </span>
        )}
      </div>

      <div>
        <InfoRow label="Name">{user.full_name}</InfoRow>
        <InfoRow label="Email">{user.email}</InfoRow>
        <InfoRow label="Phone">{user.phone_number || 'Not provided'}</InfoRow>
        <InfoRow label="Member since">{formatDate(user.email_verified_at)}</InfoRow>
        <InfoRow label="Terms of Service">
          v{user.terms_version} · accepted {formatDate(user.terms_accepted_at)}
        </InfoRow>
        <InfoRow label="Privacy Policy">
          v{user.privacy_version} · accepted {formatDate(user.privacy_accepted_at)}
        </InfoRow>
      </div>

      <div className="space-y-2.5">
        <div className="flex items-center justify-between">
          <h4 className="text-xs font-semibold text-[#191A1D]">Active sessions</h4>
          <button
            type="button"
            onClick={loadSessions}
            disabled={sessionsState === 'loading'}
            className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#5E56D6] hover:text-[#4A43B8] disabled:text-[#85858D] cursor-pointer"
          >
            <RefreshCw size={11} className={sessionsState === 'loading' ? 'animate-spin' : ''} /> Refresh
          </button>
        </div>
        {sessionsState === 'loading' && sessions.length === 0 && (
          <p className="flex items-center gap-2 text-[11px] text-[#85858D]">
            <Loader2 size={12} className="animate-spin" /> Loading sessions…
          </p>
        )}
        {sessionsState === 'error' && <p className="text-[11px] text-rose-600">Couldn&apos;t load your sessions.</p>}
        {sessions.length > 0 && (
          <ul className="space-y-2">
            {sessions.map((s) => {
              const isCurrent = s.id === sessionId;
              return (
                <li
                  key={s.id}
                  className="flex items-center justify-between gap-3 p-3 rounded-xl bg-[#F5F5F2]/80 border border-[#191A1D]/[0.06]"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Laptop size={14} className="text-[#5A5B63] flex-shrink-0" />
                    <div className="min-w-0">
                      <p className="text-xs font-semibold text-[#191A1D] truncate">
                        {s.device_label || (s.platform === 'desktop' ? 'TaskPilot Desktop' : 'TaskPilot Web')}
                        {isCurrent && (
                          <span className="ml-2 px-1.5 py-0.5 rounded-md bg-[#7770E8]/12 text-[#5E56D6] text-[10px]">
                            This device
                          </span>
                        )}
                      </p>
                      <p className="text-[11px] text-[#85858D]">Last active {formatDateTime(s.last_seen_at)}</p>
                    </div>
                  </div>
                  {!isCurrent && (
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={async () => {
                        const ok = await run(s.id, () => revokeSession(s.id));
                        if (ok) {
                          setMessage('Session signed out.');
                          loadSessions();
                        }
                      }}
                      className="text-[11px] font-semibold text-rose-600 hover:text-rose-700 disabled:opacity-50 cursor-pointer flex-shrink-0"
                    >
                      {busy === s.id ? 'Signing out…' : 'Sign out'}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {error && (
        <p role="alert" className="text-[11px] text-rose-600">
          {error}
        </p>
      )}
      {message && (
        <p role="status" className="text-[11px] text-emerald-700">
          {message}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="button"
          disabled={busy !== null}
          onClick={() => run('logout', logout)}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#191A1D] hover:bg-[#2C2D33] disabled:opacity-55 text-xs font-semibold text-white cursor-pointer"
        >
          {busy === 'logout' ? <Loader2 size={13} className="animate-spin" /> : <LogOut size={13} />}
          Sign out
        </button>
        {isDesktop && switchAccount && (
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => run('switch', switchAccount)}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] hover:bg-[#F5F5F2] disabled:opacity-55 text-xs font-semibold text-[#191A1D] cursor-pointer"
          >
            {busy === 'switch' ? <Loader2 size={13} className="animate-spin" /> : <Repeat size={13} />}
            Switch account
          </button>
        )}
        {!confirmAll ? (
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => setConfirmAll(true)}
            className="px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] hover:bg-[#F5F5F2] disabled:opacity-55 text-xs font-semibold text-[#191A1D] cursor-pointer"
          >
            Sign out of all devices
          </button>
        ) : (
          <span className="inline-flex flex-wrap items-center gap-2 text-[11px] text-[#5A5B63]">
            Sign out everywhere, including this {isDesktop ? 'computer' : 'browser'}?
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => run('logout-all', logoutAll)}
              className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 disabled:opacity-55 text-white font-semibold cursor-pointer"
            >
              {busy === 'logout-all' ? 'Signing out…' : 'Yes, sign out all'}
            </button>
            <button
              type="button"
              onClick={() => setConfirmAll(false)}
              className="px-3 py-1.5 rounded-lg hover:bg-[#F5F5F2] font-semibold cursor-pointer"
            >
              Cancel
            </button>
          </span>
        )}
      </div>

      <p className="text-[11px] text-[#85858D] leading-relaxed">
        The Local Desktop Profile on this page (display name, initials, description) is separate from this account
        and stored only on this device (<span className="font-mono">taskpilot_user_profile</span>). Desktop file
        operations still run locally.
      </p>
      </div>
      {/* Phase 2A: explicit claim of pre-sign-in local history (desktop only, never automatic) */}
      {isDesktop && <LegacyHistoryClaim email={user?.email} />}
    </>
  );
}
