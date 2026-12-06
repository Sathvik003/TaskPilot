import { useState } from 'react';
import {
  Copy,
  Check,
  RotateCcw,
  FileCode2,
  ArrowRight,
  AlertTriangle,
  Sparkles,
  Info,
  Minus,
  Plus,
  ShieldCheck,
  Server,
} from 'lucide-react';

export default function OptimizeResults({ results, onReset }) {
  const [copied, setCopied] = useState(false);
  const [activeTab, setActiveTab] = useState('optimized');

  // Safely extract real fields from backend response
  const originalCode = results?.original_code ?? results?.originalCode ?? '';
  const optimizedCode = results?.optimized_code ?? results?.optimizedCode ?? '';
  const language = results?.language || 'Auto Detect';
  const rawChanges = Array.isArray(results?.changes) ? results.changes : [];
  const rawWarnings = Array.isArray(results?.warnings) ? results.warnings : [];
  const backendMessage = results?.message || '';
  const summary = results?.summary || '';

  // Normalize changes into uniform { type, text } objects
  const changes = rawChanges.map((change) => {
    if (typeof change === 'string') {
      return { type: 'info', text: change };
    }
    return {
      type: change?.type || 'info',
      text: change?.text || JSON.stringify(change),
    };
  });

  // Normalize warnings into uniform { severity, text } objects
  const warnings = rawWarnings.map((warning) => {
    if (typeof warning === 'string') {
      return { severity: 'warning', text: warning };
    }
    return {
      severity: warning?.severity || 'warning',
      text: warning?.text || JSON.stringify(warning),
    };
  });

  const originalLines = originalCode ? originalCode.split('\n').length : 0;
  const optimizedLines = optimizedCode ? optimizedCode.split('\n').length : 0;
  const linesDifference = originalLines - optimizedLines;
  const linesRemoved = Math.max(0, linesDifference);
  const reductionPercent =
    originalLines > 0 && linesDifference > 0
      ? Math.round((linesDifference / originalLines) * 100)
      : 0;

  // Robust clipboard copy with fallback
  const handleCopy = async () => {
    let success = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(optimizedCode);
          success = true;
        } catch {
          success = false;
        }
      }
      if (!success) {
        // Fallback for non-https or unfocused browser contexts
        const textArea = document.createElement('textarea');
        textArea.value = optimizedCode;
        textArea.style.position = 'fixed';
        textArea.style.left = '-999999px';
        textArea.style.top = '-999999px';
        document.body.appendChild(textArea);
        textArea.focus();
        textArea.select();
        success = document.execCommand('copy');
        document.body.removeChild(textArea);
      }
    } catch {
      success = false;
    }

    if (success) {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  return (
    <div className="max-w-5xl mx-auto px-6 lg:px-10 py-8">
      {/* ── Header ───────────────────────────────────────── */}
      <div className="mb-6 animate-fade-in">
        <div className="flex items-center justify-between flex-wrap gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-xl bg-emerald-500/10">
              <Sparkles size={20} className="text-emerald-400" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-xl font-bold text-white tracking-tight">
                  Optimization Results
                </h2>
                <span className="text-[10px] font-semibold text-emerald-400 bg-emerald-500/10 border border-emerald-500/20 px-2 py-0.5 rounded-full flex items-center gap-1">
                  <Server size={10} />
                  Live API
                </span>
              </div>
              <p className="text-xs text-slate-500 mt-0.5">
                {language} · {originalLines} original lines → {optimizedLines} optimized lines
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleCopy}
              className={`flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold transition-all duration-200 cursor-pointer ${
                copied
                  ? 'bg-emerald-500/15 border border-emerald-500/30 text-emerald-400'
                  : 'bg-accent-500 text-white hover:bg-accent-400 shadow-lg shadow-accent-500/20 active:scale-[0.97]'
              }`}
            >
              {copied ? <><Check size={14} /> Copied!</> : <><Copy size={14} /> Copy Optimized Code</>}
            </button>
            <button
              type="button"
              onClick={onReset}
              className="flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold border border-dark-500/50 text-slate-400 hover:text-white hover:border-slate-500 transition-all duration-200 cursor-pointer active:scale-[0.97]"
            >
              <RotateCcw size={14} />
              New Analysis
            </button>
          </div>
        </div>
      </div>

      {/* ── Server Status Banner ──────────────────────────── */}
      <div className="mb-5 animate-slide-up">
        <div className="flex items-center gap-2.5 px-4 py-2.5 bg-dark-800/80 border border-dark-500/40 rounded-xl">
          <Info size={14} className="text-accent-400 flex-shrink-0" />
          <span className="text-[11.5px] text-slate-300">
            <span className="font-semibold text-white">Backend Response:</span>{' '}
            {backendMessage || 'Successfully received data from POST http://127.0.0.1:8000/optimize'}
          </span>
        </div>
      </div>

      {/* ── Summary Banner (if supported/present) ─────────── */}
      {summary && (
        <div className="mb-5 animate-slide-up">
          <div className="flex items-start gap-3 p-4 bg-dark-850 border border-dark-500/40 rounded-2xl">
            <Sparkles size={16} className="text-accent-400 mt-0.5 flex-shrink-0" />
            <div>
              <h4 className="text-xs font-semibold text-white">Optimization Summary</h4>
              <p className="text-[12.5px] text-slate-300 mt-0.5 leading-relaxed">{summary}</p>
            </div>
          </div>
        </div>
      )}

      {/* ── Stats summary ────────────────────────────────── */}
      <div className="grid grid-cols-3 gap-3 mb-5 animate-slide-up">
        <div className="bg-dark-850 border border-dark-500/40 rounded-2xl p-4 text-center">
          <div className="flex items-center justify-center gap-1.5 mb-1">
            <Minus size={14} className="text-slate-400" />
            <span className="text-lg font-bold text-white">{linesRemoved}</span>
          </div>
          <span className="text-[10.5px] text-slate-500 font-medium">Lines Removed</span>
        </div>
        <div className="bg-dark-850 border border-dark-500/40 rounded-2xl p-4 text-center">
          <div className="flex items-center justify-center gap-1.5 mb-1">
            <ArrowRight size={14} className="text-emerald-400" />
            <span className="text-lg font-bold text-white">{reductionPercent}%</span>
          </div>
          <span className="text-[10.5px] text-slate-500 font-medium">Size Reduction</span>
        </div>
        <div className="bg-dark-850 border border-dark-500/40 rounded-2xl p-4 text-center">
          <div className="flex items-center justify-center gap-1.5 mb-1">
            <ShieldCheck size={14} className="text-accent-400" />
            <span className="text-lg font-bold text-white">{changes.length}</span>
          </div>
          <span className="text-[10.5px] text-slate-500 font-medium">Changes Reported</span>
        </div>
      </div>

      {/* ── Code comparison ──────────────────────────────── */}
      <div className="bg-dark-850 border border-dark-500/40 rounded-2xl overflow-hidden mb-5 animate-slide-up">
        {/* Tab bar */}
        <div className="flex items-center border-b border-dark-600/50">
          <button
            type="button"
            onClick={() => setActiveTab('optimized')}
            className={`flex items-center gap-2 px-5 py-3 text-xs font-semibold transition-all duration-150 cursor-pointer border-b-2 ${
              activeTab === 'optimized'
                ? 'text-emerald-400 border-emerald-400 bg-emerald-500/5'
                : 'text-slate-500 border-transparent hover:text-slate-300'
            }`}
          >
            <Sparkles size={13} />
            Optimized Code
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('original')}
            className={`flex items-center gap-2 px-5 py-3 text-xs font-semibold transition-all duration-150 cursor-pointer border-b-2 ${
              activeTab === 'original'
                ? 'text-slate-300 border-slate-400 bg-dark-800/50'
                : 'text-slate-500 border-transparent hover:text-slate-300'
            }`}
          >
            <FileCode2 size={13} />
            Original Code
          </button>
          <div className="ml-auto pr-4">
            <span className="text-[10px] font-medium text-slate-600 font-mono">
              {activeTab === 'optimized' ? `${optimizedLines} lines` : `${originalLines} lines`}
            </span>
          </div>
        </div>

        {/* Code content */}
        <div className="relative">
          <pre className="p-5 overflow-x-auto text-[12.5px] leading-relaxed font-mono max-h-96 overflow-y-auto">
            <code className={activeTab === 'optimized' ? 'text-emerald-300/80' : 'text-slate-400'}>
              {activeTab === 'optimized'
                ? (optimizedCode || '/* No optimized code returned */')
                : (originalCode || '/* No original code provided */')}
            </code>
          </pre>
        </div>
      </div>

      {/* ── Changes made ─────────────────────────────────── */}
      <div className="bg-dark-850 border border-dark-500/40 rounded-2xl overflow-hidden mb-5 animate-slide-up">
        <div className="flex items-center gap-2.5 px-5 py-3.5 border-b border-dark-600/50">
          <Plus size={14} className="text-accent-400" />
          <h3 className="text-sm font-semibold text-white">Changes Made</h3>
          <span className="text-[10px] font-medium text-slate-500 bg-dark-600 px-2 py-0.5 rounded-full">
            {changes.length} {changes.length === 1 ? 'item' : 'items'}
          </span>
        </div>
        {changes.length === 0 ? (
          <div className="px-5 py-6 text-center text-xs text-slate-500">
            No specific changes were reported by the backend server for this run.
          </div>
        ) : (
          <ul className="divide-y divide-dark-600/30">
            {changes.map((change, i) => (
              <li key={i} className="flex items-start gap-3 px-5 py-3 hover:bg-dark-700/30 transition-colors duration-150">
                <span
                  className={`mt-0.5 flex-shrink-0 w-5 h-5 rounded-md flex items-center justify-center text-[10px] font-bold ${
                    change.type === 'removed'
                      ? 'bg-red-500/10 text-red-400'
                      : change.type === 'improved'
                      ? 'bg-blue-500/10 text-blue-400'
                      : 'bg-accent-500/10 text-accent-400'
                  }`}
                >
                  {change.type === 'removed' ? '−' : change.type === 'improved' ? '↑' : '•'}
                </span>
                <span className="text-[12.5px] text-slate-300">{change.text}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* ── Warnings ─────────────────────────────────────── */}
      <div className="bg-dark-850 border border-dark-500/40 rounded-2xl overflow-hidden mb-5 animate-slide-up">
        <div className="flex items-center gap-2.5 px-5 py-3.5 border-b border-dark-600/50">
          <AlertTriangle size={14} className="text-amber-400" />
          <h3 className="text-sm font-semibold text-white">Warnings & Suggestions</h3>
          <span className="text-[10px] font-medium text-slate-500 bg-dark-600 px-2 py-0.5 rounded-full">
            {warnings.length}
          </span>
        </div>
        {warnings.length === 0 ? (
          <div className="px-5 py-6 text-center text-xs text-slate-500">
            No warnings or suggestions returned by the backend.
          </div>
        ) : (
          <ul className="divide-y divide-dark-600/30">
            {warnings.map((warning, i) => (
              <li key={i} className="flex items-start gap-3 px-5 py-3.5 hover:bg-dark-700/30 transition-colors duration-150">
                <span
                  className={`mt-0.5 flex-shrink-0 p-1 rounded-md ${
                    warning.severity === 'suggestion'
                      ? 'bg-blue-500/10'
                      : 'bg-amber-500/10'
                  }`}
                >
                  {warning.severity === 'suggestion' ? (
                    <Info size={12} className="text-blue-400" />
                  ) : (
                    <AlertTriangle size={12} className="text-amber-400" />
                  )}
                </span>
                <span className="text-[12.5px] text-slate-400 leading-relaxed">{warning.text}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Bottom spacing */}
      <div className="h-10" />
    </div>
  );
}
