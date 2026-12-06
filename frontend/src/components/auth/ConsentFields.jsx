import { useEffect, useRef, useState } from 'react';
import { FileText, X } from 'lucide-react';

const POLICY_CONTENT = {
  terms: {
    title: 'Terms of Service',
    summary: [
      'TaskPilot provides file organization, duplicate review, empty-item review, rollback, file conversion and code optimization tools.',
      'Desktop file operations run on your own computer and are only performed after you review and approve them.',
      'You are responsible for the files you choose to process and for keeping your own backups.',
      'Accounts use passwordless sign-in (email verification code or Google). Keep access to your email account secure.',
    ],
  },
  privacy: {
    title: 'Privacy Policy',
    summary: [
      'Account data stored in the cloud: your full name, email address, optional phone number, sign-in sessions and the policy versions you accepted.',
      'Local desktop files are processed on your device and are not uploaded automatically.',
      'Session cookies are HttpOnly and are used only to keep you signed in securely.',
      'Verification codes and welcome messages are sent by email through our email delivery provider.',
    ],
  },
};

function PolicyModal({ kind, version, onClose }) {
  const content = POLICY_CONTENT[kind];
  const closeRef = useRef(null);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-[100] bg-[#191A1D]/35 backdrop-blur-[2px] flex items-center justify-center p-4 animate-fade-in"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="policy-title"
        className="desk-card rounded-2xl w-full max-w-lg p-6 space-y-4 animate-slide-up"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span className="w-8 h-8 rounded-lg bg-[#7770E8]/12 text-[#7770E8] flex items-center justify-center">
              <FileText size={15} />
            </span>
            <div>
              <h2 id="policy-title" className="text-base font-bold font-display">
                {content.title}
              </h2>
              <p className="text-[11px] font-mono text-[#85858D]">Version {version || 'unavailable'}</p>
            </div>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="w-8 h-8 rounded-lg hover:bg-[#F5F5F2] flex items-center justify-center text-[#5A5B63] cursor-pointer"
          >
            <X size={15} />
          </button>
        </div>
        <div className="px-3 py-2 rounded-lg bg-amber-50 border border-amber-200 text-[11px] text-amber-800">
          Summary only. The complete legal text for this version will be published here before public launch.
        </div>
        <ul className="space-y-2.5 text-xs text-[#5A5B63] leading-relaxed list-disc pl-4">
          {content.summary.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}

/** Two explicit, unticked-by-default consent checkboxes with policy viewers. */
export default function ConsentFields({ acceptedTerms, acceptedPrivacy, onChange, termsVersion, privacyVersion, error, disabled }) {
  const [openPolicy, setOpenPolicy] = useState(null);

  const row = (key, checked, label, kind) => (
    <label className="flex items-start gap-2.5 text-xs text-[#5A5B63] leading-relaxed cursor-pointer select-none">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange({ [key]: e.target.checked })}
        aria-invalid={Boolean(error && !checked) || undefined}
        className="mt-[2px] w-4 h-4 rounded accent-[#7770E8] cursor-pointer flex-shrink-0"
      />
      <span>
        I agree to the{' '}
        <button
          type="button"
          onClick={(e) => {
            e.preventDefault();
            setOpenPolicy(kind);
          }}
          className="font-semibold text-[#5E56D6] hover:text-[#4A43B8] underline-offset-2 hover:underline cursor-pointer"
        >
          {label}
        </button>
      </span>
    </label>
  );

  return (
    <fieldset className="space-y-2.5">
      <legend className="sr-only">Terms and Privacy consent</legend>
      {row('acceptedTerms', acceptedTerms, 'Terms of Service', 'terms')}
      {row('acceptedPrivacy', acceptedPrivacy, 'Privacy Policy', 'privacy')}
      {error && <p className="text-[11px] text-rose-600">{error}</p>}
      {openPolicy && (
        <PolicyModal
          kind={openPolicy}
          version={openPolicy === 'terms' ? termsVersion : privacyVersion}
          onClose={() => setOpenPolicy(null)}
        />
      )}
    </fieldset>
  );
}
