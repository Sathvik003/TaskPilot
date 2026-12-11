import { useEffect, useState } from 'react';
import {
  Settings,
  Server,
  ShieldCheck,
  Monitor,
  Sparkles,
  RefreshCw,
  CodeXml,
  ArrowRight,
  Keyboard,
  RotateCcw,
  FolderOpen,
} from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import { checkBackendHealth } from '../../services/organizerApi';
import { getConversionCapabilities, selectConversionDestination } from '../../services/conversionApi';
import { authApi } from '../../services/authApi';
import {
  DEFAULT_CONVERTER_SHORTCUT,
  formatShortcutDisplay,
  keyboardEventToShortcut,
  validateConverterShortcut,
} from '../../utils/conversionShortcuts';

export default function SettingsView() {
  const {
    backendOnline,
    setBackendOnline,
    reducedMotion,
    setReducedMotion,
    converterShortcut,
    isCapturingShortcut,
    setIsCapturingShortcut,
    updateConverterShortcut,
    resetConverterShortcut,
    converterDestination,
    setConverterDestination,
    resetConverterDestination,
    navigateToSection,
    cloudMode,
  } = useWorkspace();

  const [shortcutFeedback, setShortcutFeedback] = useState(null);
  const [defaultConvDest, setDefaultConvDest] = useState('');

  useEffect(() => {
    if (cloudMode) return; // cloud results are downloaded; there is no local destination folder
    getConversionCapabilities()
      .then((caps) => {
        if (caps?.default_destination) setDefaultConvDest(caps.default_destination);
      })
      .catch(() => {});
  }, [cloudMode]);

  useEffect(() => {
    if (!isCapturingShortcut) return undefined;

    const onKeyDown = (event) => {
      event.preventDefault();
      event.stopPropagation();

      if (event.key === 'Escape') {
        setIsCapturingShortcut(false);
        setShortcutFeedback(null);
        return;
      }

      const { shortcut, isModifierOnly } = keyboardEventToShortcut(event);
      if (isModifierOnly) return;

      const check = validateConverterShortcut(shortcut);
      if (!check.valid) {
        setShortcutFeedback({ type: 'error', text: check.reason });
        return;
      }

      const result = updateConverterShortcut(shortcut);
      setIsCapturingShortcut(false);
      if (result.valid) {
        setShortcutFeedback({
          type: 'success',
          text: `Saved shortcut: ${formatShortcutDisplay(shortcut)}`,
        });
      } else {
        setShortcutFeedback({ type: 'error', text: result.reason });
      }
    };

    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [isCapturingShortcut, setIsCapturingShortcut, updateConverterShortcut]);

  const hasElectron = typeof window !== 'undefined' && Boolean(window.electronAPI);

  const recheckBackend = async () => {
    const ok = cloudMode
      ? await authApi.capabilities().then(
          () => true,
          () => false,
        )
      : await checkBackendHealth();
    setBackendOnline(ok);
  };

  return (
    <div className="max-w-4xl mx-auto px-6 py-8 space-y-6 animate-fade-in">
      <div className="flex items-center gap-2.5">
        <div className="w-9 h-9 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
          <Settings size={18} />
        </div>
        <div>
          <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">
            Workspace Settings
          </h2>
          <p className="text-sm text-[#85858D]">
            Configure desktop motion preferences, backend diagnostics, and integrated tools.
          </p>
        </div>
      </div>

      {/* Motion & Accessibility */}
      <div className="desk-card rounded-2xl p-5 space-y-4">
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-start gap-3">
            <div className="p-2.5 rounded-xl bg-[#7770E8]/10 text-[#7770E8]">
              <Sparkles size={18} />
            </div>
            <div>
              <h3 className="text-sm font-bold text-[#191A1D] font-display">
                Reduced Motion Mode
              </h3>
              <p className="text-xs text-[#85858D] mt-0.5">
                Replaces 3D file-holder cover rotations and emergence slides with crisp fades and direct transitions (automatically honors OS <code className="font-mono">prefers-reduced-motion</code>).
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setReducedMotion((v) => !v)}
            className={`px-4 py-2 rounded-xl text-xs font-semibold border transition-colors cursor-pointer ${
              reducedMotion
                ? 'bg-[#7770E8] border-[#7770E8] text-white'
                : 'bg-[#F5F5F2] border-[#191A1D]/[0.1] text-[#191A1D]'
            }`}
          >
            {reducedMotion ? 'Enabled' : 'Disabled'}
          </button>
        </div>

        <div className="pt-3 border-t border-[#191A1D]/[0.06] flex items-center justify-between gap-4">
          <div>
            <h4 className="text-xs font-semibold text-[#191A1D]">
              Launch 3D Intro Walkthrough
            </h4>
            <p className="text-[11px] text-[#85858D] mt-0.5">
              Replay the full-screen scroll-driven 3D file-holder experience without affecting workspace state.
            </p>
          </div>
          <button
            type="button"
            onClick={() => window.dispatchEvent(new CustomEvent('taskpilot:replay-intro'))}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.09] text-xs font-semibold text-[#191A1D] transition-colors cursor-pointer shrink-0"
          >
            <span>Replay Intro</span>
            <ArrowRight size={13} />
          </button>
        </div>
      </div>

      {/* File Converter Shortcut */}
      <div className="desk-card rounded-2xl p-5 space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-start gap-3">
            <div className="p-2.5 rounded-xl bg-[#7770E8]/10 text-[#7770E8]">
              <Keyboard size={18} />
            </div>
            <div>
              <h3 className="text-sm font-bold text-[#191A1D] font-display">
                File Converter Shortcut
              </h3>
              <p className="text-xs text-[#85858D] mt-0.5">
                Opens the radial conversion wheel when supported files are selected. Default:{' '}
                <code className="font-mono text-[#191A1D]">
                  {formatShortcutDisplay(DEFAULT_CONVERTER_SHORTCUT)}
                </code>
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
            <span className="px-3 py-1.5 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.1] font-mono text-xs font-semibold text-[#191A1D]">
              {isCapturingShortcut
                ? 'Press key combo... (Esc cancels)'
                : formatShortcutDisplay(converterShortcut)}
            </span>
            <button
              type="button"
              onClick={() => {
                setShortcutFeedback(null);
                setIsCapturingShortcut((v) => !v);
              }}
              className={`px-3.5 py-2 rounded-xl text-xs font-semibold transition-colors cursor-pointer ${
                isCapturingShortcut
                  ? 'bg-[#7770E8] text-white'
                  : 'bg-[#191A1D] hover:bg-[#2E3036] text-white'
              }`}
            >
              {isCapturingShortcut ? 'Listening...' : 'Change Shortcut'}
            </button>
            {converterShortcut !== DEFAULT_CONVERTER_SHORTCUT && (
              <button
                type="button"
                onClick={() => {
                  setIsCapturingShortcut(false);
                  resetConverterShortcut();
                  setShortcutFeedback({
                    type: 'success',
                    text: `Restored default (${formatShortcutDisplay(DEFAULT_CONVERTER_SHORTCUT)})`,
                  });
                }}
                className="inline-flex items-center gap-1 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#5A5B63] cursor-pointer"
              >
                <RotateCcw size={12} />
                Restore Default
              </button>
            )}
          </div>
        </div>

        {shortcutFeedback && (
          <div
            className={`px-3.5 py-2 rounded-xl text-xs border ${
              shortcutFeedback.type === 'error'
                ? 'bg-rose-50 border-rose-200 text-rose-700'
                : 'bg-emerald-50 border-emerald-200 text-emerald-700'
            }`}
          >
            {shortcutFeedback.text}
          </div>
        )}
      </div>

      {/* File Converter Default Destination (desktop only) */}
      {!cloudMode && (
      <div className="desk-card rounded-2xl p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="flex items-start gap-3">
            <div className="p-2.5 rounded-xl bg-[#7770E8]/12 text-[#7770E8] flex-shrink-0">
              <FolderOpen size={18} />
            </div>
            <div>
              <h3 className="text-sm font-bold text-[#191A1D] font-display">
                Default File Converter Output Folder
              </h3>
              <p className="text-xs text-[#85858D] mt-0.5">
                Where converted files are saved automatically unless customized before conversion. Default:{' '}
                <code className="font-mono text-[#191A1D]">
                  {defaultConvDest || 'Desktop\\TaskPilot Converted'}
                </code>
              </p>
            </div>
          </div>

          {converterDestination && converterDestination !== defaultConvDest && (
            <button
              type="button"
              onClick={resetConverterDestination}
              className="inline-flex items-center gap-1 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#5A5B63] cursor-pointer self-start sm:self-auto"
            >
              <RotateCcw size={12} />
              Restore Default
            </button>
          )}
        </div>

        <div className="flex items-center gap-2">
          <input
            type="text"
            value={converterDestination}
            onChange={(e) => setConverterDestination(e.target.value)}
            placeholder={defaultConvDest || 'Desktop\\TaskPilot Converted'}
            className="flex-1 h-9 px-3 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-xs font-mono text-[#191A1D] outline-none focus:bg-white focus:border-[#7770E8]"
          />
          <button
            type="button"
            onClick={async () => {
              try {
                const res = await selectConversionDestination();
                if (res.selected && res.destination_path) {
                  setConverterDestination(res.destination_path);
                }
              } catch {
                // Ignore cancellation
              }
            }}
            className="inline-flex items-center gap-1.5 h-9 px-3.5 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.12] text-xs font-semibold text-[#191A1D] cursor-pointer flex-shrink-0"
          >
            <FolderOpen size={13} className="text-[#7770E8]" />
            Browse...
          </button>
        </div>
      </div>
      )}

      {/* Backend & Electron Diagnostics */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="desk-card rounded-2xl p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-bold text-[#191A1D] font-display">
              <Server size={16} className="text-[#7770E8]" />
              <span>{cloudMode ? 'TaskPilot Service' : 'FastAPI Backend'}</span>
            </div>
            <span
              className={`px-2.5 py-0.5 rounded-full text-[11px] font-semibold ${
                backendOnline === false
                  ? 'bg-rose-500/12 text-rose-700'
                  : 'bg-emerald-500/12 text-emerald-700'
              }`}
            >
              {backendOnline === false ? 'Offline' : 'Connected'}
            </span>
          </div>
          <p className="text-xs font-mono text-[#85858D]">{cloudMode ? 'Cloud processing (web)' : 'http://127.0.0.1:8000'}</p>
          <button
            type="button"
            onClick={recheckBackend}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#191A1D] cursor-pointer"
          >
            <RefreshCw size={12} />
            Test Connection
          </button>
        </div>

        <div className="desk-card rounded-2xl p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-bold text-[#191A1D] font-display">
              <Monitor size={16} className="text-[#6488B4]" />
              <span>Desktop Runtime</span>
            </div>
            <span className="px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-[#F5F5F2] text-[#191A1D]">
              {hasElectron ? 'Electron Shell' : 'Browser Mode'}
            </span>
          </div>
          <p className="text-xs text-[#85858D] leading-relaxed">
            {hasElectron
              ? 'Native Electron bridge detected: Open File actions launch system handlers directly.'
              : 'Compatible with Electron desktop wrapper. In browser preview, Open File safely copies paths to clipboard.'}
          </p>
        </div>
      </div>

      {/* Safety Invariants Summary */}
      <div className="desk-card rounded-2xl p-5 space-y-3">
        <div className="flex items-center gap-2 text-sm font-bold text-[#191A1D] font-display">
          <ShieldCheck size={16} className="text-emerald-600" />
          <span>Active File Safety Protections</span>
        </div>
        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs text-[#5A5B63]">
          <li>• Strict read-only scanning & scroll previews</li>
          <li>• Explicit user confirmation before any file move</li>
          <li>• SHA-256 verification before duplicates & rollback moves</li>
          <li>• Atomic non-overwriting moves with collision disambiguation</li>
          <li>• Installed apps, shortcuts & system directories excluded</li>
          <li>• Incremental SQLite WAL logging for crash resume</li>
        </ul>
      </div>

      {/* Legacy Code Optimizer Tool Access */}
      <div className="desk-card rounded-2xl p-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-[#202126] text-white">
            <CodeXml size={17} />
          </div>
          <div>
            <h3 className="text-sm font-bold text-[#191A1D] font-display">Code Optimizer</h3>
            <p className="text-xs text-[#85858D]">
              Access TaskPilot’s built-in source code analyzer & optimization tool.
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => navigateToSection('code-optimizer')}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#191A1D] hover:bg-[#2E3036] text-white text-xs font-semibold cursor-pointer"
        >
          <span>Open</span>
          <ArrowRight size={13} />
        </button>
      </div>
    </div>
  );
}
