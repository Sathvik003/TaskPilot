import { useEffect } from 'react';
import { Loader2, PartyPopper, WifiOff, X } from 'lucide-react';
import { AUTH_REQUIRED, useAuth } from '../../context/authStore';
import { AuthLayout, BrandMark, Notice, PrimaryButton } from './AuthUi';
import AuthScreen from './AuthScreen';
import GoogleConsentScreen from './GoogleConsentScreen';

function WelcomeToast({ welcome, onDismiss }) {
  useEffect(() => {
    const id = window.setTimeout(onDismiss, 9000);
    return () => window.clearTimeout(id);
  }, [onDismiss]);

  return (
    <div
      role="status"
      className="fixed bottom-5 right-5 z-[90] max-w-sm desk-card rounded-2xl p-4 flex items-start gap-3 animate-slide-up"
    >
      <span className="w-9 h-9 rounded-xl bg-[#7770E8]/12 text-[#7770E8] flex items-center justify-center flex-shrink-0">
        <PartyPopper size={16} />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-[#191A1D]">Welcome to TaskPilot, {welcome.name}!</p>
        <p className="text-xs text-[#5A5B63] mt-0.5">
          Your account is ready. A welcome email is on its way to <span className="break-all">{welcome.email}</span>.
        </p>
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss welcome message"
        className="text-[#85858D] hover:text-[#191A1D] cursor-pointer"
      >
        <X size={14} />
      </button>
    </div>
  );
}

function LoadingScreen() {
  return (
    <div className="min-h-screen intro-desk-backdrop flex flex-col items-center justify-center gap-5" role="status">
      <BrandMark size="lg" />
      <p className="flex items-center gap-2 text-xs text-[#85858D]">
        <Loader2 size={14} className="animate-spin text-[#7770E8]" />
        Checking your session…
      </p>
    </div>
  );
}

function UnavailableScreen({ reason, onRetry }) {
  return (
    <AuthLayout>
      <div className="space-y-5">
        <span className="w-10 h-10 rounded-xl bg-rose-50 text-rose-600 flex items-center justify-center">
          <WifiOff size={18} />
        </span>
        <div className="space-y-1.5">
          <h2 className="text-xl font-bold font-display tracking-tight">Can&apos;t reach TaskPilot</h2>
          <p className="text-sm text-[#5A5B63]">We couldn&apos;t check your sign-in status. Your local files are not affected.</p>
        </div>
        {reason && <Notice type="error">{reason}</Notice>}
        <PrimaryButton type="button" onClick={onRetry}>
          Try again
        </PrimaryButton>
      </div>
    </AuthLayout>
  );
}

export default function AuthGate({ children }) {
  const { status, unavailableReason, retry, welcome, dismissWelcome } = useAuth();

  if (!AUTH_REQUIRED) return children;
  if (status === 'loading') return <LoadingScreen />;
  if (status === 'unavailable') return <UnavailableScreen reason={unavailableReason} onRetry={retry} />;
  if (status === 'onboarding') return <GoogleConsentScreen />;
  if (status !== 'authenticated') return <AuthScreen />;

  return (
    <>
      {children}
      {welcome && <WelcomeToast welcome={welcome} onDismiss={dismissWelcome} />}
    </>
  );
}
