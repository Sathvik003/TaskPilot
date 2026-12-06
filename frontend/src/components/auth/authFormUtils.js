import { EMAIL_RE, OTP_RE, PHONE_RE } from '../../services/authApi';

export function inputClass(hasError) {
  return `w-full h-11 px-3.5 rounded-xl bg-[#F5F5F2] border text-sm text-[#191A1D] outline-none transition-colors focus:bg-white ${
    hasError ? 'border-rose-400 focus:border-rose-500' : 'border-[#191A1D]/[0.1] focus:border-[#7770E8]'
  }`;
}

/** Client-side checks mirror the backend Pydantic rules; the backend remains the authority. */
export function validateEmail(value) {
  const v = (value || '').trim();
  if (!v) return 'Email address is required.';
  if (v.length > 254 || !EMAIL_RE.test(v)) return 'Please enter a valid email address.';
  return null;
}

export function validateFullName(value) {
  const v = (value || '').trim();
  if (v.length < 2) return 'Full name must be at least 2 characters.';
  if (v.length > 120) return 'Full name must be 120 characters or fewer.';
  return null;
}

export function validatePhone(value) {
  const v = (value || '').trim();
  if (!v) return null; // optional
  if (!PHONE_RE.test(v)) return 'Use digits and + ( ) - . only (6–32 characters), or leave blank.';
  return null;
}

export function validateOtp(value) {
  return OTP_RE.test((value || '').trim()) ? null : 'Enter the 6-digit code from your email.';
}

export function validateConsent({ acceptedTerms, acceptedPrivacy }) {
  if (!acceptedTerms || !acceptedPrivacy) return 'Please accept the Terms of Service and Privacy Policy to continue.';
  return null;
}
