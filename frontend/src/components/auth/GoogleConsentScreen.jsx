import { useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { useAuth } from '../../context/authStore';
import { AuthLayout, Field, Notice, PrimaryButton, TextButton } from './AuthUi';
import ConsentFields from './ConsentFields';
import { inputClass, validateConsent, validatePhone } from './authFormUtils';

/**
 * Post-Google-OAuth onboarding: the Google identity is verified, but NO account
 * exists yet. The account is created only after explicit Terms & Privacy consent.
 */
export default function GoogleConsentScreen() {
  const { capabilities, capabilitiesError, reloadCapabilities, completeGoogleRegistration, cancelOnboarding } = useAuth();

  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [acceptedPrivacy, setAcceptedPrivacy] = useState(false);
  const [phoneNumber, setPhoneNumber] = useState('');
  const [errors, setErrors] = useState({});
  const [formError, setFormError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  const versionsReady = Boolean(capabilities?.current_terms_version && capabilities?.current_privacy_version);

  const handleSubmit = async (event) => {
    event.preventDefault();
    const next = {
      consent: validateConsent({ acceptedTerms, acceptedPrivacy }),
      phoneNumber: validatePhone(phoneNumber),
    };
    const clean = Object.fromEntries(Object.entries(next).filter(([, v]) => v));
    setErrors(clean);
    if (Object.keys(clean).length > 0 || !versionsReady) return;

    setSubmitting(true);
    setFormError(null);
    try {
      await completeGoogleRegistration({ acceptedTerms, acceptedPrivacy, phoneNumber });
      // AuthGate switches to the workspace on success.
    } catch (err) {
      setFormError(err?.message || 'Unable to finish creating your account.');
      setSubmitting(false);
    }
  };

  return (
    <AuthLayout>
      <form noValidate onSubmit={handleSubmit} className="space-y-6">
        <div className="space-y-2">
          <span className="w-10 h-10 rounded-xl bg-[#7770E8]/12 text-[#7770E8] flex items-center justify-center">
            <ShieldCheck size={18} />
          </span>
          <h2 className="text-xl font-bold font-display tracking-tight">Finish creating your account</h2>
          <p className="text-sm text-[#5A5B63]">
            Your Google account is verified. Review and accept the Terms and Privacy Policy to create your TaskPilot account.
            Nothing has been created yet.
          </p>
        </div>

        <ConsentFields
          acceptedTerms={acceptedTerms}
          acceptedPrivacy={acceptedPrivacy}
          onChange={(patch) => {
            if ('acceptedTerms' in patch) setAcceptedTerms(patch.acceptedTerms);
            if ('acceptedPrivacy' in patch) setAcceptedPrivacy(patch.acceptedPrivacy);
            setErrors((prev) => ({ ...prev, consent: undefined }));
          }}
          termsVersion={capabilities?.current_terms_version}
          privacyVersion={capabilities?.current_privacy_version}
          error={errors.consent}
          disabled={submitting}
        />

        <Field id="google-phone" label="Phone number" optional error={errors.phoneNumber}>
          <input
            id="google-phone"
            type="tel"
            autoComplete="tel"
            maxLength={32}
            value={phoneNumber}
            onChange={(e) => {
              setPhoneNumber(e.target.value);
              setErrors((prev) => ({ ...prev, phoneNumber: undefined }));
            }}
            className={inputClass(errors.phoneNumber)}
            placeholder="+91 98765 43210"
          />
        </Field>

        {!versionsReady && (
          <Notice type={capabilitiesError ? 'error' : 'info'}>
            {capabilitiesError ? (
              <>
                Couldn&apos;t load the current policy versions.{' '}
                <TextButton onClick={() => reloadCapabilities()}>Retry</TextButton>
              </>
            ) : (
              'Loading the current policy versions…'
            )}
          </Notice>
        )}
        {formError && <Notice type="error">{formError}</Notice>}

        <div className="space-y-3">
          <PrimaryButton type="submit" loading={submitting} loadingLabel="Creating account…" disabled={!versionsReady}>
            Accept &amp; create account
          </PrimaryButton>
          <button
            type="button"
            onClick={cancelOnboarding}
            disabled={submitting}
            className="w-full h-10 rounded-xl text-xs font-semibold text-[#5A5B63] hover:bg-[#191A1D]/[0.04] disabled:opacity-50 cursor-pointer"
          >
            Cancel — don&apos;t create an account
          </button>
        </div>
        <p className="text-[11px] text-[#85858D] text-center">This sign-up link expires 15 minutes after Google sign-in.</p>
      </form>
    </AuthLayout>
  );
}
