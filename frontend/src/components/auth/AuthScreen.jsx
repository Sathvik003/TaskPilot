import { useCallback, useEffect, useState } from 'react';
import { ArrowLeft, Mail } from 'lucide-react';
import { useAuth } from '../../context/authStore';
import { AuthLayout, Field, LiveStatus, Notice, PrimaryButton, ServerWarmupNotice, TextButton } from './AuthUi';
import ConsentFields from './ConsentFields';
import GoogleButton from './GoogleButton';
import OtpCodeInput from './OtpCodeInput';
import {
  inputClass,
  validateConsent,
  validateEmail,
  validateFullName,
  validateOtp,
  validatePhone,
} from './authFormUtils';

const DEFAULT_COOLDOWN_SECONDS = 60;
const FAILED_SEND_COOLDOWN_SECONDS = 30;
const EMAIL_UNAVAILABLE_COOLDOWN_SECONDS = 120;

const EMAIL_UNAVAILABLE_WITH_GOOGLE =
  'Email sign-in is unavailable right now. Please continue with Google above, or try again later.';
const EMAIL_UNAVAILABLE_NO_GOOGLE = 'Email sign-in is unavailable right now. Please try again later.';
const OUTCOME_UNKNOWN_MESSAGE =
  "TaskPilot took too long to answer, so we can't confirm that a code was sent. If an email arrives, enter the code below. Otherwise, request a new code when the timer ends.";

function useCountdown() {
  const [until, setUntil] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (until <= Date.now()) return undefined;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [until]);

  const remaining = Math.max(0, Math.ceil((until - now) / 1000));
  const start = useCallback((seconds) => {
    setNow(Date.now());
    setUntil(Date.now() + seconds * 1000);
  }, []);
  return [remaining, start];
}

const EMPTY_FORM = { fullName: '', email: '', phoneNumber: '', acceptedTerms: false, acceptedPrivacy: false };

export default function AuthScreen() {
  const {
    capabilities,
    capabilitiesError,
    reloadCapabilities,
    notice,
    clearNotice,
    requestLoginCode,
    startRegistration,
    verifyCode,
    serverWaking,
  } = useAuth();

  const [mode, setMode] = useState('signin'); // 'signin' | 'register'
  const [step, setStep] = useState('details'); // 'details' | 'verify'
  const [form, setForm] = useState(EMPTY_FORM);
  const [fieldErrors, setFieldErrors] = useState({});
  const [formError, setFormError] = useState(null);
  const [info, setInfo] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [otp, setOtp] = useState('');
  const [otpError, setOtpError] = useState(null);
  const [cooldown, startCooldown] = useCountdown();
  // The server said email delivery cannot work right now (rejected sender, not configured...).
  const [emailUnavailable, setEmailUnavailable] = useState(false);
  // The send request timed out: the code may or may not have been sent.
  const [outcomeUnknown, setOutcomeUnknown] = useState(false);

  const purpose = mode === 'register' ? 'register' : 'login';
  const googleEnabled = Boolean(capabilities?.google_oauth_enabled);
  const versionsReady = Boolean(capabilities?.current_terms_version && capabilities?.current_privacy_version);

  const update = (patch) => {
    setForm((prev) => ({ ...prev, ...patch }));
    setFieldErrors((prev) => {
      const next = { ...prev };
      Object.keys(patch).forEach((k) => delete next[k]);
      if ('acceptedTerms' in patch || 'acceptedPrivacy' in patch) delete next.consent;
      return next;
    });
    setFormError(null);
  };

  const switchMode = (next) => {
    setMode(next);
    setStep('details');
    setFieldErrors({});
    setFormError(null);
    setInfo(null);
    setOtp('');
    setOtpError(null);
    setOutcomeUnknown(false);
    clearNotice();
  };

  /** Starts the right cooldown for a failed send and returns the message to show. */
  const handleSendError = (err) => {
    if (err?.code === 'email_unavailable') {
      setEmailUnavailable(true);
      startCooldown(err.retryAfterSeconds || EMAIL_UNAVAILABLE_COOLDOWN_SECONDS);
      return googleEnabled ? EMAIL_UNAVAILABLE_WITH_GOOGLE : EMAIL_UNAVAILABLE_NO_GOOGLE;
    }
    if (err?.status === 429) {
      startCooldown(err.retryAfterSeconds || DEFAULT_COOLDOWN_SECONDS);
    } else if (err?.status === 503) {
      startCooldown(err.retryAfterSeconds || FAILED_SEND_COOLDOWN_SECONDS);
    }
    return err?.message || 'Unable to send a verification code.';
  };

  /** The request may have reached the server (proxy timeout during a cold start): let the user enter a code. */
  const enterVerifyStepUnconfirmed = () => {
    setInfo(null);
    setOutcomeUnknown(true);
    setStep('verify');
    setOtp('');
    setOtpError(null);
    startCooldown(DEFAULT_COOLDOWN_SECONDS);
  };

  const sendCode = async () => {
    if (mode === 'register') {
      return startRegistration({
        fullName: form.fullName,
        email: form.email,
        phoneNumber: form.phoneNumber,
        acceptedTerms: form.acceptedTerms,
        acceptedPrivacy: form.acceptedPrivacy,
        termsVersion: capabilities?.current_terms_version,
        privacyVersion: capabilities?.current_privacy_version,
      });
    }
    return requestLoginCode(form.email);
  };

  const handleDetailsSubmit = async (event) => {
    event.preventDefault();
    clearNotice();
    const errors = { email: validateEmail(form.email) };
    if (mode === 'register') {
      errors.fullName = validateFullName(form.fullName);
      errors.phoneNumber = validatePhone(form.phoneNumber);
      errors.consent = validateConsent(form);
    }
    const clean = Object.fromEntries(Object.entries(errors).filter(([, v]) => v));
    setFieldErrors(clean);
    if (Object.keys(clean).length > 0) return;
    if (mode === 'register' && !versionsReady) {
      setFormError('Sign-up options are still loading. Please try again in a moment.');
      return;
    }

    setSubmitting(true);
    setFormError(null);
    try {
      const resp = await sendCode();
      setInfo(resp?.message || 'If the address can receive email, a verification code is on its way.');
      setOutcomeUnknown(false);
      setEmailUnavailable(false);
      setStep('verify');
      setOtp('');
      setOtpError(null);
      startCooldown(DEFAULT_COOLDOWN_SECONDS);
    } catch (err) {
      if (err?.outcomeUnknown) {
        enterVerifyStepUnconfirmed();
      } else {
        setFormError(handleSendError(err));
      }
    } finally {
      setSubmitting(false);
    }
  };

  const submitOtp = async (code) => {
    const value = code ?? otp;
    const err = validateOtp(value);
    if (err) {
      setOtpError(err);
      return;
    }
    setSubmitting(true);
    setOtpError(null);
    try {
      await verifyCode({ email: form.email, otp: value, purpose });
      // On success the AuthGate switches to the workspace automatically.
    } catch (e) {
      setOtpError(e?.message || 'Verification failed. Please try again.');
      setOtp('');
      setSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (cooldown > 0 || submitting) return;
    setSubmitting(true);
    setOtpError(null);
    try {
      const resp = await sendCode();
      setInfo(resp?.message || 'If the address can receive email, a new code is on its way.');
      setOutcomeUnknown(false);
      setEmailUnavailable(false);
      setOtp('');
      startCooldown(DEFAULT_COOLDOWN_SECONDS);
    } catch (err) {
      if (err?.outcomeUnknown) {
        setOutcomeUnknown(true);
        setInfo(null);
        startCooldown(DEFAULT_COOLDOWN_SECONDS);
      } else {
        // A failed resend never invalidates the code that was already sent: say so.
        setOtpError(`${handleSendError(err)} Any code you already received still works until it expires.`);
      }
    } finally {
      setSubmitting(false);
    }
  };

  // ── Verify step ──────────────────────────────────────────────────────
  if (step === 'verify') {
    return (
      <AuthLayout>
        <div className="space-y-6">
          <button
            type="button"
            onClick={() => {
              setStep('details');
              setOtp('');
              setOtpError(null);
              setInfo(null);
              setOutcomeUnknown(false);
            }}
            className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#5A5B63] hover:text-[#191A1D] cursor-pointer"
          >
            <ArrowLeft size={13} /> Use a different email
          </button>

          <div className="space-y-2">
            <span className="w-10 h-10 rounded-xl bg-[#7770E8]/12 text-[#7770E8] flex items-center justify-center">
              <Mail size={18} />
            </span>
            <h2 className="text-xl font-bold font-display tracking-tight">Check your email</h2>
            <p className="text-sm text-[#5A5B63]">
              Enter the 6-digit code from the email sent to{' '}
              <span className="font-semibold text-[#191A1D] break-all">{form.email.trim()}</span>. Codes expire after 10
              minutes.
            </p>
          </div>

          {info && <Notice type="info">{info}</Notice>}
          {outcomeUnknown && <Notice type="info">{OUTCOME_UNKNOWN_MESSAGE}</Notice>}
          {submitting && serverWaking && <ServerWarmupNotice />}

          <form
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              submitOtp();
            }}
            className="space-y-4"
          >
            <OtpCodeInput
              value={otp}
              onChange={(v) => {
                setOtp(v);
                if (otpError) setOtpError(null);
              }}
              onComplete={(v) => submitOtp(v)}
              disabled={submitting}
              hasError={Boolean(otpError)}
            />
            {otpError && (
              <p id="otp-code-error" role="alert" className="text-xs text-rose-600">
                {otpError}
              </p>
            )}
            <PrimaryButton type="submit" loading={submitting} loadingLabel="Verifying…" disabled={otp.length !== 6}>
              {mode === 'register' ? 'Verify & create account' : 'Verify & sign in'}
            </PrimaryButton>
          </form>

          <div className="flex items-center justify-between text-xs text-[#85858D]">
            <span>Didn&apos;t get a code? Check spam, or</span>
            <TextButton onClick={handleResend} disabled={cooldown > 0 || submitting}>
              {cooldown > 0 ? `Resend in ${cooldown}s` : 'Resend code'}
            </TextButton>
          </div>
          {mode === 'register' && (
            <p className="text-[11px] text-[#85858D]">
              Already have an account with this email? Then we sent a reminder instead of a code.{' '}
              <TextButton onClick={() => switchMode('signin')}>Sign in instead</TextButton>
            </p>
          )}
          {emailUnavailable && googleEnabled && (
            <GoogleButton enabled label={mode === 'register' ? 'Sign up with Google' : 'Continue with Google'} />
          )}
        </div>
      </AuthLayout>
    );
  }

  // ── Details step ─────────────────────────────────────────────────────
  return (
    <AuthLayout>
      <div className="space-y-6">
        <div className="space-y-1.5">
          <h2 className="text-xl font-bold font-display tracking-tight">
            {mode === 'register' ? 'Create your TaskPilot account' : 'Sign in to TaskPilot'}
          </h2>
          <p className="text-sm text-[#5A5B63]">
            {mode === 'register'
              ? 'No password needed. We will email you a verification code.'
              : 'Enter your email and we will send you a one-time sign-in code.'}
          </p>
        </div>

        <div role="tablist" aria-label="Authentication mode" className="grid grid-cols-2 p-1 rounded-xl bg-[#EDEDE8]">
          {[
            ['signin', 'Sign in'],
            ['register', 'Create account'],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={mode === key}
              onClick={() => switchMode(key)}
              className={`h-9 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
                mode === key ? 'bg-white text-[#191A1D] shadow-sm' : 'text-[#5A5B63] hover:text-[#191A1D]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {notice && (
          <Notice type={notice.type} onDismiss={clearNotice}>
            {notice.message}
          </Notice>
        )}

        {capabilities?.email_delivery_ready === false && (
          <Notice type="error">
            Email codes can't be sent right now because email delivery isn't configured on the server.
            {googleEnabled ? ' You can still continue with Google.' : ''}
          </Notice>
        )}

        <GoogleButton enabled={googleEnabled} label={mode === 'register' ? 'Sign up with Google' : 'Continue with Google'} />

        <div className="flex items-center gap-3 text-[11px] text-[#85858D]">
          <span className="h-px flex-1 bg-[#191A1D]/[0.1]" />
          or use your email
          <span className="h-px flex-1 bg-[#191A1D]/[0.1]" />
        </div>

        <form noValidate onSubmit={handleDetailsSubmit} className="space-y-4">
          {mode === 'register' && (
            <Field id="auth-full-name" label="Full name" error={fieldErrors.fullName}>
              <div className="relative">
                <input
                  id="auth-full-name"
                  type="text"
                  autoComplete="name"
                  maxLength={120}
                  value={form.fullName}
                  onChange={(e) => update({ fullName: e.target.value })}
                  aria-invalid={Boolean(fieldErrors.fullName) || undefined}
                  className={`${inputClass(fieldErrors.fullName)} pr-10`}
                  placeholder="Your full name"
                />
                <LiveStatus value={form.fullName} validate={validateFullName} label="Full name" />
              </div>
            </Field>
          )}

          <Field id="auth-email" label="Email address" error={fieldErrors.email}>
            <div className="relative">
              <input
                id="auth-email"
                type="email"
                autoComplete="email"
                maxLength={254}
                value={form.email}
                onChange={(e) => update({ email: e.target.value })}
                aria-invalid={Boolean(fieldErrors.email) || undefined}
                className={`${inputClass(fieldErrors.email)} pr-10`}
                placeholder="you@example.com"
              />
              <LiveStatus value={form.email} validate={validateEmail} label="Email address" />
            </div>
          </Field>

          {mode === 'register' && (
            <>
              <Field
                id="auth-phone"
                label="Phone number"
                optional
                error={fieldErrors.phoneNumber}
                hint="Stored with your account profile. Never required."
              >
                <div className="relative">
                  <input
                    id="auth-phone"
                    type="tel"
                    autoComplete="tel"
                    maxLength={32}
                    value={form.phoneNumber}
                    onChange={(e) => update({ phoneNumber: e.target.value })}
                    aria-invalid={Boolean(fieldErrors.phoneNumber) || undefined}
                    className={`${inputClass(fieldErrors.phoneNumber)} pr-10`}
                    placeholder="+91 98765 43210"
                  />
                  <LiveStatus value={form.phoneNumber} validate={validatePhone} label="Phone number" />
                </div>
              </Field>

              <ConsentFields
                acceptedTerms={form.acceptedTerms}
                acceptedPrivacy={form.acceptedPrivacy}
                onChange={update}
                termsVersion={capabilities?.current_terms_version}
                privacyVersion={capabilities?.current_privacy_version}
                error={fieldErrors.consent}
                disabled={submitting}
              />

              {!versionsReady && capabilitiesError && (
                <Notice type="error">
                  Couldn&apos;t load the current Terms and Privacy versions.{' '}
                  <TextButton onClick={() => reloadCapabilities()}>Retry</TextButton>
                </Notice>
              )}
            </>
          )}

          {formError && <Notice type="error">{formError}</Notice>}
          {submitting && serverWaking && <ServerWarmupNotice />}

          <PrimaryButton
            type="submit"
            loading={submitting}
            loadingLabel="Sending code…"
            disabled={cooldown > 0 || (mode === 'register' && !versionsReady)}
          >
            {cooldown > 0 ? `Please wait ${cooldown}s` : mode === 'register' ? 'Create account' : 'Send sign-in code'}
          </PrimaryButton>
        </form>

        <p className="text-center text-xs text-[#85858D]">
          {mode === 'register' ? 'Already have an account? ' : 'New to TaskPilot? '}
          <TextButton onClick={() => switchMode(mode === 'register' ? 'signin' : 'register')}>
            {mode === 'register' ? 'Sign in' : 'Create an account'}
          </TextButton>
        </p>
      </div>
    </AuthLayout>
  );
}
