import { AlertCircle, Check, CheckCircle2, Copy, FolderTree, Info, Layers, Loader2, RefreshCw, ShieldCheck } from 'lucide-react';
import DownloadForWindows from './DownloadForWindows';

export function BrandMark({ size = 'md' }) {
  const box = size === 'lg' ? 'w-11 h-11 rounded-2xl' : 'w-9 h-9 rounded-xl';
  return (
    <div className="flex items-center gap-3">
      <div
        className={`${box} bg-[#7770E8] text-white flex items-center justify-center shadow-[0_6px_18px_-4px_rgba(119,112,232,0.55)] flex-shrink-0`}
      >
        <Layers size={size === 'lg' ? 21 : 18} strokeWidth={2.1} />
      </div>
      <div className="min-w-0">
        <p className="text-[16px] font-bold tracking-tight text-[#191A1D] leading-none font-display">TaskPilot</p>
        <p className="text-[11px] text-[#85858D] mt-1 font-medium">Desktop File Workspace</p>
      </div>
    </div>
  );
}

const HIGHLIGHTS = [
  { icon: FolderTree, title: 'Organize with confidence', text: 'Preview every move before it happens.' },
  { icon: Copy, title: 'Review duplicates safely', text: 'Content-verified, with one-click rollback.' },
  { icon: RefreshCw, title: 'Convert files locally', text: 'Images, PDFs, documents and spreadsheets.' },
];

/** Full-screen shell shared by all authentication screens. */
export function AuthLayout({ children }) {
  return (
    <div className="min-h-screen intro-desk-backdrop text-[#191A1D] flex items-center justify-center px-4 py-10">
      <div className="w-full max-w-5xl grid grid-cols-1 lg:grid-cols-[1.05fr_1fr] gap-8 lg:gap-14 items-center">
        <aside className="hidden lg:flex flex-col gap-9 animate-fade-in">
          <BrandMark size="lg" />
          <div className="space-y-3">
            <h1 className="text-[34px] leading-[1.12] font-bold font-display tracking-tight">
              Your calm, careful
              <br />
              file workspace.
            </h1>
            <p className="text-sm text-[#5A5B63] max-w-sm leading-relaxed">
              Sign in to keep your TaskPilot account, preferences and future synced workspace in one place.
            </p>
          </div>
          <ul className="space-y-4">
            {HIGHLIGHTS.map(({ icon: Icon, title, text }) => (
              <li key={title} className="flex items-start gap-3">
                <span className="w-9 h-9 rounded-xl bg-white/80 border border-[#191A1D]/[0.08] text-[#7770E8] flex items-center justify-center flex-shrink-0">
                  <Icon size={16} />
                </span>
                <span>
                  <span className="block text-sm font-semibold">{title}</span>
                  <span className="block text-xs text-[#85858D] mt-0.5">{text}</span>
                </span>
              </li>
            ))}
          </ul>
          <p className="flex items-center gap-2 text-[11px] text-[#85858D]">
            <ShieldCheck size={13} className="text-[#7770E8]" />
            Passwordless sign-in. Your local files never leave this device.
          </p>
          <DownloadForWindows className="max-w-sm" />
        </aside>

        <main className="w-full max-w-md mx-auto lg:mx-0 animate-slide-up">
          <div className="lg:hidden mb-6 flex justify-center">
            <BrandMark />
          </div>
          <div className="frosted-panel rounded-3xl p-6 sm:p-8 shadow-[0_24px_60px_-28px_rgba(20,20,25,0.25)]">{children}</div>
          {/* The side panel is hidden below lg: offer the download under the sign-in card. */}
          <div className="lg:hidden mt-5">
            <DownloadForWindows />
          </div>
        </main>
      </div>
    </div>
  );
}

const NOTICE_TONES = {
  error: { cls: 'bg-rose-50 border-rose-200 text-rose-700', Icon: AlertCircle },
  success: { cls: 'bg-emerald-50 border-emerald-200 text-emerald-700', Icon: CheckCircle2 },
  info: { cls: 'bg-[#7770E8]/[0.08] border-[#7770E8]/25 text-[#4A43B8]', Icon: Info },
};

export function Notice({ type = 'info', children, onDismiss }) {
  const tone = NOTICE_TONES[type] || NOTICE_TONES.info;
  const { Icon } = tone;
  return (
    <div
      role={type === 'error' ? 'alert' : 'status'}
      className={`flex items-start gap-2.5 px-3.5 py-3 rounded-xl border text-xs leading-relaxed animate-fade-in ${tone.cls}`}
    >
      <Icon size={14} className="mt-[1px] flex-shrink-0" />
      <div className="flex-1 min-w-0">{children}</div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          className="text-current opacity-60 hover:opacity-100 font-semibold cursor-pointer"
          aria-label="Dismiss message"
        >
          ×
        </button>
      )}
    </div>
  );
}

export function Field({ id, label, optional = false, error, hint, children }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="flex items-baseline justify-between text-xs font-semibold text-[#191A1D]">
        <span>{label}</span>
        {optional && <span className="text-[11px] font-normal text-[#85858D]">Optional</span>}
      </label>
      {children}
      {error ? (
        <p id={`${id}-error`} className="text-[11px] text-rose-600">
          {error}
        </p>
      ) : (
        hint && <p className="text-[11px] text-[#85858D]">{hint}</p>
      )}
    </div>
  );
}

/**
 * Real-time input feedback (interaction 17): while the user types, a check pops in inside
 * the field as soon as the value is acceptable, and a small amber marker shows it is not
 * there yet. Uses the same validators as submit; the full error text still appears only on
 * submit, so nobody is scolded mid-word. Screen readers hear "<label> looks valid" once.
 */
export function LiveStatus({ value, validate, label }) {
  const text = (value || '').trim();
  const state = !text ? 'idle' : validate(value) ? 'invalid' : 'valid';
  return (
    <>
      <span
        aria-hidden="true"
        data-testid={`live-status-${label.toLowerCase().replace(/\s+/g, '-')}`}
        data-state={state}
        className={`tp-live-status pointer-events-none absolute right-3 top-1/2 -mt-2.5 w-5 h-5 rounded-full flex items-center justify-center ${
          state === 'valid' ? 'bg-emerald-500 text-white' : 'bg-amber-400/25'
        }`}
      >
        {state === 'valid' ? <Check size={12} strokeWidth={3} /> : <span className="w-1.5 h-1.5 rounded-full bg-amber-500" />}
      </span>
      <span className="sr-only" aria-live="polite">
        {state === 'valid' ? `${label} looks valid` : ''}
      </span>
    </>
  );
}

export function PrimaryButton({ loading = false, loadingLabel, children, disabled, ...rest }) {
  return (
    <button
      {...rest}
      disabled={disabled || loading}
      className="w-full h-11 inline-flex items-center justify-center gap-2 rounded-xl bg-[#191A1D] hover:bg-[#2C2D33] disabled:opacity-55 disabled:cursor-not-allowed text-white text-sm font-semibold transition-colors cursor-pointer"
    >
      {loading && <Loader2 size={15} className="animate-spin" />}
      {loading ? loadingLabel || children : children}
    </button>
  );
}

export function TextButton({ children, ...rest }) {
  return (
    <button
      type="button"
      {...rest}
      className="text-xs font-semibold text-[#5E56D6] hover:text-[#4A43B8] disabled:text-[#85858D] disabled:cursor-not-allowed cursor-pointer"
    >
      {children}
    </button>
  );
}

/** Shown after a few seconds without an answer: the hosted server sleeps when idle. */
export function ServerWarmupNotice() {
  return (
    <p className="text-xs text-[#5A5B63] text-center max-w-xs mx-auto leading-relaxed">
      Starting the TaskPilot server. After a period of inactivity this can take up to a minute. Please keep this page
      open.
    </p>
  );
}
