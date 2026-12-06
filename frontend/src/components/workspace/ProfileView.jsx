import { useEffect, useRef, useState } from 'react';
import {
  User,
  Sparkles,
  FolderTree,
  CheckCircle2,
  RotateCcw,
  Settings,
  HardDrive,
  SlidersHorizontal,
  FolderOpen,
  History,
  FileSearch,
  AlertCircle,
  Palette,
  ArrowUpRight,
} from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import { accountInitials, useSignedInAccount } from '../../context/authStore';
import AccountSection from './AccountSection';

const USERNAME_RE = /^[a-zA-Z0-9._-]{2,32}$/;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const INITIALS_RE = /^[A-Za-z0-9]{1,2}$/;

function validateProfileDraft(draft) {
  const errors = {};
  const nameClean = draft.displayName.trim();
  const initialsClean = draft.initials.trim();
  const usernameClean = draft.username.trim();
  const emailClean = draft.email.trim();
  const descClean = draft.description.trim();

  if (!nameClean) {
    errors.displayName = 'Display name is required.';
  } else if (nameClean.length > 60) {
    errors.displayName = 'Display name must be 60 characters or fewer.';
  }

  if (initialsClean && !INITIALS_RE.test(initialsClean)) {
    errors.initials = 'Use 1–2 letters or digits for avatar initials.';
  }

  if (usernameClean && !USERNAME_RE.test(usernameClean)) {
    errors.username = 'Username must be 2–32 characters (letters, digits, ., _, or -).';
  }

  if (emailClean && !EMAIL_RE.test(emailClean)) {
    errors.email = 'Enter a valid email address or leave blank.';
  }

  if (descClean.length > 240) {
    errors.description = 'Description must be 240 characters or fewer.';
  }

  return errors;
}

/**
 * Polished Local Desktop Account & Profile Management page.
 * Preserves localStorage persistence under WorkspaceContext and strictly avoids
 * fabricating backend auth, login/logout controls, or workspace metrics.
 */
export default function ProfileView() {
  const {
    userProfile,
    updateUserProfile,
    reducedMotion,
    setReducedMotion,
    includeSubfolders,
    setIncludeSubfolders,
    selectedFolder,
    scanResult,
    scanning,
    backendOnline,
    sessionsList,
    navigateToSection,
  } = useWorkspace();
  // Signed in: the header shows the TaskPilot account. The local profile below stays a
  // separate, device-only profile (per-account local data separation is Phase 2B).
  const account = useSignedInAccount();

  const [displayName, setDisplayName] = useState(userProfile.displayName || '');
  const [initials, setInitials] = useState(userProfile.initials || '');
  const [username, setUsername] = useState(userProfile.username || '');
  const [email, setEmail] = useState(userProfile.email || '');
  const [description, setDescription] = useState(userProfile.description || '');
  const [fieldErrors, setFieldErrors] = useState({});
  const [feedback, setFeedback] = useState(null);
  const feedbackTimerRef = useRef(null);

  useEffect(() => {
    return () => {
      if (feedbackTimerRef.current) {
        window.clearTimeout(feedbackTimerRef.current);
      }
    };
  }, []);

  const showTransientFeedback = (type, message) => {
    if (feedbackTimerRef.current) {
      window.clearTimeout(feedbackTimerRef.current);
    }
    setFeedback({ type, message });
    feedbackTimerRef.current = window.setTimeout(() => {
      setFeedback(null);
      feedbackTimerRef.current = null;
    }, 3200);
  };

  const isDirty =
    displayName !== (userProfile.displayName || '') ||
    initials !== (userProfile.initials || '') ||
    username !== (userProfile.username || '') ||
    email !== (userProfile.email || '') ||
    description !== (userProfile.description || '');

  const handleSaveProfile = (event) => {
    event.preventDefault();
    const draft = { displayName, initials, username, email, description };
    const errors = validateProfileDraft(draft);
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      setFeedback({ type: 'error', message: 'Please fix the highlighted fields before saving.' });
      return;
    }

    const cleaned = {
      displayName: displayName.trim(),
      initials: initials.trim().slice(0, 2).toUpperCase(),
      username: username.trim(),
      email: email.trim(),
      description: description.trim(),
    };
    updateUserProfile(cleaned);
    setDisplayName(cleaned.displayName);
    setInitials(cleaned.initials || cleaned.displayName.charAt(0).toUpperCase());
    setUsername(cleaned.username);
    setEmail(cleaned.email);
    setDescription(cleaned.description);
    setFieldErrors({});
    showTransientFeedback('success', 'Profile saved to local desktop storage.');
  };

  const handleCancelChanges = () => {
    setDisplayName(userProfile.displayName || '');
    setInitials(userProfile.initials || '');
    setUsername(userProfile.username || '');
    setEmail(userProfile.email || '');
    setDescription(userProfile.description || '');
    setFieldErrors({});
    setFeedback(null);
  };

  const handleResetProfile = () => {
    const defaults = {
      displayName: 'Sathvik',
      initials: 'S',
      username: '',
      email: '',
      description: '',
    };
    setDisplayName(defaults.displayName);
    setInitials(defaults.initials);
    setUsername(defaults.username);
    setEmail(defaults.email);
    setDescription(defaults.description);
    setFieldErrors({});
    updateUserProfile(defaults);
    showTransientFeedback('success', 'Restored default local desktop profile.');
  };

  const previewInitials =
    initials.trim().slice(0, 2).toUpperCase() ||
    (displayName.trim() || 'T').charAt(0).toUpperCase();

  const workspaceStatus =
    backendOnline === false
      ? { label: 'Backend Offline', tone: 'bg-rose-50 border-rose-200 text-rose-700' }
      : scanning
        ? { label: 'Scanning Workspace', tone: 'bg-[#7770E8]/12 border-[#7770E8]/30 text-[#5E56D6]' }
        : scanResult
          ? { label: 'Active Scan Ready', tone: 'bg-emerald-50 border-emerald-200 text-emerald-700' }
          : { label: 'Idle — Ready to Scan', tone: 'bg-[#F5F5F2] border-[#191A1D]/[0.1] text-[#5A5B63]' };

  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-6 py-7 space-y-6 animate-fade-in">
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
            <User size={19} />
          </div>
          <div>
            <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">
              Account & Profile
            </h2>
            <p className="text-sm text-[#85858D]">
              Your TaskPilot account, local desktop profile, workspace summary, and default preferences.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => navigateToSection('settings')}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] hover:bg-[#F5F5F2] text-xs font-semibold text-[#191A1D] transition-colors cursor-pointer self-start sm:self-auto"
        >
          <Settings size={13} className="text-[#7770E8]" />
          Workspace Settings
        </button>
      </div>

      {/* ── A. Profile Header Card ────────────────────────────── */}
      <div className="desk-card rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-5">
        <div className="flex items-start sm:items-center gap-4 min-w-0">
          <div className="w-16 h-16 sm:w-[72px] sm:h-[72px] rounded-2xl bg-[#202126] text-white font-display font-bold text-2xl flex items-center justify-center shadow-md flex-shrink-0 select-none ring-4 ring-[#7770E8]/15">
            {account ? accountInitials(account) : previewInitials}
          </div>
          {account ? (
            <div className="min-w-0 space-y-1" data-testid="profile-identity-account">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-lg font-bold text-[#191A1D] font-display truncate max-w-[260px] sm:max-w-md">
                  {account.full_name || account.email}
                </h3>
                <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700 text-[10px] font-semibold">
                  <CheckCircle2 size={10} /> Signed in · TaskPilot Account
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-[#5A5B63]">
                <span className="truncate">{account.email}</span>
              </div>
              <p className="text-[11px] text-[#85858D] pt-0.5">
                Local desktop profile on this device: {displayName.trim() || 'TaskPilot User'}
              </p>
            </div>
          ) : (
            <div className="min-w-0 space-y-1" data-testid="profile-identity-local">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-lg font-bold text-[#191A1D] font-display truncate max-w-[260px] sm:max-w-md">
                  {displayName.trim() || 'TaskPilot User'}
                </h3>
                <span className="px-2.5 py-0.5 rounded-full bg-[#7770E8]/10 border border-[#7770E8]/25 text-[#5E56D6] text-[10px] font-semibold">
                  Local Desktop Profile
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-[#5A5B63]">
                {username.trim() && (
                  <span className="font-mono text-[#191A1D]">@{username.trim()}</span>
                )}
                <span className="truncate">
                  {email.trim() || 'No email address set'}
                </span>
              </div>
              {description.trim() && (
                <p className="text-xs text-[#85858D] line-clamp-2 max-w-xl pt-0.5">
                  {description.trim()}
                </p>
              )}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 flex-shrink-0">
          <span className={`px-3 py-1 rounded-full border text-[11px] font-semibold ${workspaceStatus.tone}`}>
            {workspaceStatus.label}
          </span>
        </div>
      </div>

      {/* ── TaskPilot Account (Phase 1C Cloud Auth), shown first ── */}
      <AccountSection />

      {/* ── Main Two-Column Account Layout ───────────────────── */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        {/* Left Column: Personal Information + Account & Privacy */}
        <div className="lg:col-span-7 space-y-6">
          {/* ── B. Personal Information ─────────────────────────── */}
          <form onSubmit={handleSaveProfile} noValidate className="desk-card rounded-2xl p-6 space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-bold text-[#191A1D] font-display">
                  {account ? 'Local Desktop Profile (this device)' : 'Personal Information'}
                </h3>
                <p className="text-xs text-[#85858D] mt-0.5">
                  {account
                    ? 'Stored only on this device and shared by everyone who uses it. It is separate from your TaskPilot account and is not synced.'
                    : 'Updates your local TaskPilot profile stored on this device.'}
                </p>
              </div>
              {feedback && (
                <span
                  className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full border text-[11px] font-semibold animate-fade-in ${
                    feedback.type === 'error'
                      ? 'bg-rose-50 border-rose-200 text-rose-700'
                      : 'bg-emerald-50 border-emerald-200 text-emerald-700'
                  }`}
                >
                  {feedback.type === 'error' ? (
                    <AlertCircle size={12} />
                  ) : (
                    <CheckCircle2 size={12} />
                  )}
                  {feedback.message}
                </span>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <label className="space-y-1.5 block">
                <span className="text-xs font-semibold text-[#191A1D]">
                  Display Name <span className="text-rose-500">*</span>
                </span>
                <input
                  type="text"
                  maxLength={60}
                  value={displayName}
                  onChange={(e) => {
                    setDisplayName(e.target.value);
                    if (fieldErrors.displayName) {
                      setFieldErrors((prev) => ({ ...prev, displayName: undefined }));
                    }
                  }}
                  placeholder="Enter display name..."
                  className={`w-full h-10 px-3.5 rounded-xl bg-[#F5F5F2] border text-xs text-[#191A1D] outline-none focus:bg-white ${
                    fieldErrors.displayName
                      ? 'border-rose-400 focus:border-rose-500'
                      : 'border-[#191A1D]/[0.1] focus:border-[#7770E8]'
                  }`}
                />
                {fieldErrors.displayName && (
                  <p className="text-[11px] text-rose-600">{fieldErrors.displayName}</p>
                )}
              </label>

              <label className="space-y-1.5 block">
                <span className="text-xs font-semibold text-[#191A1D]">
                  Avatar Initials <span className="text-[#85858D] font-normal">(1–2 chars)</span>
                </span>
                <input
                  type="text"
                  maxLength={2}
                  value={initials}
                  onChange={(e) => {
                    setInitials(e.target.value.toUpperCase());
                    if (fieldErrors.initials) {
                      setFieldErrors((prev) => ({ ...prev, initials: undefined }));
                    }
                  }}
                  placeholder="e.g. S"
                  className={`w-full h-10 px-3.5 rounded-xl bg-[#F5F5F2] border text-xs font-mono text-[#191A1D] uppercase outline-none focus:bg-white ${
                    fieldErrors.initials
                      ? 'border-rose-400 focus:border-rose-500'
                      : 'border-[#191A1D]/[0.1] focus:border-[#7770E8]'
                  }`}
                />
                {fieldErrors.initials && (
                  <p className="text-[11px] text-rose-600">{fieldErrors.initials}</p>
                )}
              </label>

              <label className="space-y-1.5 block">
                <span className="text-xs font-semibold text-[#191A1D]">
                  Username <span className="text-[#85858D] font-normal">(optional)</span>
                </span>
                <input
                  type="text"
                  maxLength={32}
                  value={username}
                  onChange={(e) => {
                    setUsername(e.target.value);
                    if (fieldErrors.username) {
                      setFieldErrors((prev) => ({ ...prev, username: undefined }));
                    }
                  }}
                  placeholder="e.g. sathvik"
                  className={`w-full h-10 px-3.5 rounded-xl bg-[#F5F5F2] border text-xs font-mono text-[#191A1D] outline-none focus:bg-white ${
                    fieldErrors.username
                      ? 'border-rose-400 focus:border-rose-500'
                      : 'border-[#191A1D]/[0.1] focus:border-[#7770E8]'
                  }`}
                />
                {fieldErrors.username && (
                  <p className="text-[11px] text-rose-600">{fieldErrors.username}</p>
                )}
              </label>

              <label className="space-y-1.5 block">
                <span className="text-xs font-semibold text-[#191A1D]">
                  Email Address <span className="text-[#85858D] font-normal">(optional)</span>
                </span>
                <input
                  type="email"
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    if (fieldErrors.email) {
                      setFieldErrors((prev) => ({ ...prev, email: undefined }));
                    }
                  }}
                  placeholder="name@example.com"
                  className={`w-full h-10 px-3.5 rounded-xl bg-[#F5F5F2] border text-xs text-[#191A1D] outline-none focus:bg-white ${
                    fieldErrors.email
                      ? 'border-rose-400 focus:border-rose-500'
                      : 'border-[#191A1D]/[0.1] focus:border-[#7770E8]'
                  }`}
                />
                {fieldErrors.email && (
                  <p className="text-[11px] text-rose-600">{fieldErrors.email}</p>
                )}
              </label>
            </div>

            <label className="space-y-1.5 block">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-[#191A1D]">
                  Profile Description <span className="text-[#85858D] font-normal">(optional)</span>
                </span>
                <span className="text-[10px] font-mono text-[#85858D]">
                  {description.trim().length}/240
                </span>
              </div>
              <textarea
                rows={3}
                maxLength={240}
                value={description}
                onChange={(e) => {
                  setDescription(e.target.value);
                  if (fieldErrors.description) {
                    setFieldErrors((prev) => ({ ...prev, description: undefined }));
                  }
                }}
                placeholder="Optional note describing this local desktop workspace..."
                className={`w-full px-3.5 py-2.5 rounded-xl bg-[#F5F5F2] border text-xs text-[#191A1D] outline-none focus:bg-white resize-none ${
                  fieldErrors.description
                    ? 'border-rose-400 focus:border-rose-500'
                    : 'border-[#191A1D]/[0.1] focus:border-[#7770E8]'
                }`}
              />
              {fieldErrors.description && (
                <p className="text-[11px] text-rose-600">{fieldErrors.description}</p>
              )}
            </label>

            <div className="pt-3 flex flex-wrap items-center justify-between gap-3 border-t border-[#191A1D]/[0.06]">
              <button
                type="button"
                onClick={handleResetProfile}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#5A5B63] hover:text-[#191A1D] transition-colors cursor-pointer"
              >
                <RotateCcw size={12} />
                Reset Defaults
              </button>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleCancelChanges}
                  disabled={!isDirty}
                  className="px-3.5 py-2 rounded-xl bg-white hover:bg-[#F5F5F2] disabled:opacity-45 border border-[#191A1D]/[0.1] text-xs font-semibold text-[#5A5B63] transition-colors cursor-pointer disabled:cursor-not-allowed"
                >
                  Cancel Changes
                </button>
                <button
                  type="submit"
                  disabled={!isDirty}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-45 text-white text-xs font-semibold shadow-sm transition-colors cursor-pointer disabled:cursor-not-allowed"
                >
                  Save Changes
                </button>
              </div>
            </div>
          </form>
        </div>

        {/* Right Column: Workspace Information + Preferences */}
        <div className="lg:col-span-5 space-y-6">
          {/* ── C. Workspace Information ────────────────────────── */}
          <div className="desk-card rounded-2xl p-6 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <HardDrive size={15} className="text-[#7770E8]" />
                <h3 className="text-sm font-bold text-[#191A1D] font-display">
                  Workspace Information
                </h3>
              </div>
              <button
                type="button"
                onClick={() => navigateToSection('file-organizer', 'preview')}
                className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#7770E8] hover:text-[#5E56D6] cursor-pointer"
              >
                Open Organizer
                <ArrowUpRight size={12} />
              </button>
            </div>

            <div className="p-3.5 rounded-xl bg-[#F5F5F2]/90 border border-[#191A1D]/[0.07] space-y-1">
              <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[#85858D]">
                <FolderOpen size={11} className="text-[#7770E8]" />
                Active Workspace Root
              </div>
              {selectedFolder ? (
                <div className="text-xs font-mono text-[#191A1D] break-all">
                  {selectedFolder}
                </div>
              ) : (
                <div className="text-xs text-[#85858D]">
                  No workspace folder scanned yet
                </div>
              )}
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="p-3.5 rounded-xl bg-[#F5F5F2]/90 border border-[#191A1D]/[0.07]">
                <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[#85858D]">
                  <FileSearch size={11} className="text-[#7770E8]" />
                  Indexed Files
                </div>
                <div className="text-base font-bold font-display text-[#191A1D] mt-1">
                  {scanResult ? scanResult.summary.total_files.toLocaleString() : 'Not scanned'}
                </div>
              </div>

              <div className="p-3.5 rounded-xl bg-[#F5F5F2]/90 border border-[#191A1D]/[0.07]">
                <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[#85858D]">
                  <History size={11} className="text-[#7770E8]" />
                  Sessions Logged
                </div>
                <div className="text-base font-bold font-display text-[#191A1D] mt-1">
                  {sessionsList.length.toLocaleString()}
                </div>
              </div>
            </div>
          </div>

          {/* ── D. Preferences (Synced with WorkspaceContext) ───── */}
          <div className="desk-card rounded-2xl p-6 space-y-4">
            <div className="flex items-center gap-2">
              <SlidersHorizontal size={15} className="text-[#7770E8]" />
              <h3 className="text-sm font-bold text-[#191A1D] font-display">
                Preferences
              </h3>
            </div>

            <div className="divide-y divide-[#191A1D]/[0.06]">
              <div className="py-3 first:pt-0 flex items-center justify-between gap-3">
                <div className="flex items-start gap-2.5 min-w-0">
                  <div className="p-2 rounded-xl bg-[#7770E8]/10 text-[#7770E8] flex-shrink-0">
                    <Sparkles size={15} />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-[#191A1D]">Reduced Motion</div>
                    <p className="text-[11px] text-[#85858D] mt-0.5">
                      Simplifies 3D intro and workspace transitions.
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setReducedMotion((v) => !v)}
                  className={`px-3 py-1.5 rounded-xl text-[11px] font-semibold border transition-colors cursor-pointer flex-shrink-0 ${
                    reducedMotion
                      ? 'bg-[#7770E8] border-[#7770E8] text-white'
                      : 'bg-[#F5F5F2] border-[#191A1D]/[0.1] text-[#191A1D]'
                  }`}
                >
                  {reducedMotion ? 'Enabled' : 'Disabled'}
                </button>
              </div>

              <div className="py-3 flex items-center justify-between gap-3">
                <div className="flex items-start gap-2.5 min-w-0">
                  <div className="p-2 rounded-xl bg-[#F5F5F2] flex-shrink-0">
                    <FolderTree size={15} className="text-[#6488B4]" />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-[#191A1D]">
                      Include Subfolders by Default
                    </div>
                    <p className="text-[11px] text-[#85858D] mt-0.5">
                      Controls recursive traversal in File Organizer scans.
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setIncludeSubfolders((v) => !v)}
                  className={`px-3 py-1.5 rounded-xl text-[11px] font-semibold border transition-colors cursor-pointer flex-shrink-0 ${
                    includeSubfolders
                      ? 'bg-[#7770E8] border-[#7770E8] text-white'
                      : 'bg-[#F5F5F2] border-[#191A1D]/[0.1] text-[#191A1D]'
                  }`}
                >
                  {includeSubfolders ? 'Recursive' : 'Top-Level Only'}
                </button>
              </div>

              <div className="pt-3 flex items-center justify-between gap-3">
                <div className="flex items-start gap-2.5 min-w-0">
                  <div className="p-2 rounded-xl bg-[#F5F5F2] flex-shrink-0">
                    <Palette size={15} className="text-[#85858D]" />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-[#191A1D]">Theme</div>
                    <p className="text-[11px] text-[#85858D] mt-0.5">
                      Active desktop interface appearance.
                    </p>
                  </div>
                </div>
                <span className="px-3 py-1 rounded-full bg-[#F5F5F2] border border-[#191A1D]/[0.08] text-[11px] font-medium text-[#191A1D] flex-shrink-0">
                  Warm Desk Light
                </span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
