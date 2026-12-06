import { useEffect, useRef, useState } from 'react';

/**
 * Six-box verification code input backed by ONE real <input>, so paste,
 * browser one-time-code autofill and screen readers all work naturally.
 */
export default function OtpCodeInput({ value, onChange, onComplete, disabled = false, hasError = false, autoFocus = true }) {
  const inputRef = useRef(null);
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (autoFocus && !disabled) inputRef.current?.focus();
  }, [autoFocus, disabled]);

  const handleChange = (event) => {
    const digits = event.target.value.replace(/\D/g, '').slice(0, 6);
    onChange(digits);
    if (digits.length === 6) onComplete?.(digits);
  };

  const activeIndex = Math.min(value.length, 5);

  return (
    <div className="relative" onClick={() => inputRef.current?.focus()}>
      <input
        ref={inputRef}
        id="otp-code"
        aria-label="6-digit verification code"
        aria-invalid={hasError || undefined}
        aria-describedby={hasError ? 'otp-code-error' : undefined}
        type="text"
        inputMode="numeric"
        autoComplete="one-time-code"
        pattern="[0-9]*"
        maxLength={6}
        value={value}
        onChange={handleChange}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        disabled={disabled}
        className="absolute inset-0 w-full h-full opacity-0 cursor-text disabled:cursor-not-allowed"
      />
      <div className="grid grid-cols-6 gap-2 pointer-events-none" aria-hidden="true">
        {Array.from({ length: 6 }, (_, i) => {
          const char = value[i] || '';
          const isActive = focused && i === activeIndex && !disabled;
          return (
            <div
              key={i}
              className={`h-12 sm:h-13 rounded-xl border flex items-center justify-center font-mono text-lg font-semibold transition-colors ${
                hasError
                  ? 'border-rose-400 bg-rose-50/60'
                  : isActive
                    ? 'border-[#7770E8] bg-white ring-4 ring-[#7770E8]/15'
                    : char
                      ? 'border-[#191A1D]/[0.18] bg-white'
                      : 'border-[#191A1D]/[0.1] bg-[#F5F5F2]'
              } ${disabled ? 'opacity-60' : ''}`}
            >
              {char}
            </div>
          );
        })}
      </div>
    </div>
  );
}
