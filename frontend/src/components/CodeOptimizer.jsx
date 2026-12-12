import { useState, useRef, useEffect } from 'react';
import {
  CodeXml,
  ChevronDown,
  Sparkles,
  Trash2,
  BookOpen,
  Info,
  ShieldCheck,
  AlertTriangle,
  Lightbulb,
  AlertCircle,
  X,
  Server,
  RefreshCw,
} from 'lucide-react';
import OptimizeResults from './OptimizeResults';
import { OptimizerServiceError, optimizeCode } from '../services/optimizerApi';
import { useCloudMode } from '../context/authStore';

const languages = [
  'Auto Detect',
  'JavaScript',
  'TypeScript',
  'Python',
  'Java',
  'C++',
  'PHP',
  'HTML',
  'CSS',
  'SQL',
  'Other',
];

const sampleCode = `import React, { useState, useEffect, useCallback, useMemo } from 'react';
import axios from 'axios';
import _ from 'lodash';
import moment from 'moment';

// TODO: refactor this later
const DEBUG = false;
const LEGACY_MODE = false;

function formatDate(date) {
  return moment(date).format('YYYY-MM-DD');
}

function unusedHelper() {
  console.log('This function is never called');
  return null;
}

// Duplicate utility
function formatDateAlt(d) {
  return moment(d).format('YYYY-MM-DD');
}

export default function UserDashboard({ userId }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [tempVar, setTempVar] = useState('');
  const [unusedState, setUnusedState] = useState([]);

  // Unused effect
  useEffect(() => {
    if (DEBUG) {
      console.log('Debug mode enabled');
    }
  }, []);

  useEffect(() => {
    const fetchData = async () => {
      try {
        setLoading(true);
        const response = await axios.get(\`/api/users/\${userId}\`);
        setData(response.data);
      } catch (err) {
        setError(err.message);
      } finally {
        setLoading(false);
      }
    };
    fetchData();
  }, [userId]);

  // Overly complex memoization for a simple value
  const userName = useMemo(() => {
    if (data && data.name) {
      return data.name;
    }
    return 'Unknown';
  }, [data]);

  const unusedCallback = useCallback(() => {
    console.log('never used');
  }, []);

  if (loading) return <div>Loading...</div>;
  if (error) return <div>Error: {error}</div>;

  return (
    <div className="dashboard">
      <h1>Welcome, {userName}</h1>
      <p>Joined: {formatDate(data.createdAt)}</p>
      <p>Last active: {data.lastActive}</p>
    </div>
  );
}`;

export default function CodeOptimizer() {
  const cloudMode = useCloudMode();
  const [code, setCode] = useState('');
  const [language, setLanguage] = useState('Auto Detect');
  const [context, setContext] = useState('');
  const [showDropdown, setShowDropdown] = useState(false);
  const [results, setResults] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [error, setError] = useState(null);
  const [errorFromService, setErrorFromService] = useState(false); // Phase 4: desktop -> TaskPilot service

  const dropdownRef = useRef(null);

  // Close dropdown on outside click
  useEffect(() => {
    function handleClickOutside(event) {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target)) {
        setShowDropdown(false);
      }
    }
    if (showDropdown) {
      document.addEventListener('mousedown', handleClickOutside);
    }
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
    };
  }, [showDropdown]);

  const handleAnalyze = async () => {
    if (!code.trim() || analyzing) return;
    setAnalyzing(true);
    setError(null);

    try {
      // Real API request to POST http://127.0.0.1:8000/optimize
      const data = await optimizeCode({
        code,
        language,
        context,
        cloud: cloudMode,
      });

      setResults(data);
    } catch (err) {
      // Do not silently fall back to fake results
      setResults(null);
      setErrorFromService(err instanceof OptimizerServiceError);
      setError(err.message || 'An unexpected error occurred while communicating with the backend.');
    } finally {
      setAnalyzing(false);
    }
  };

  const handleLoadSample = () => {
    setCode(sampleCode);
    setLanguage('JavaScript');
    setContext('A React user dashboard component that fetches and displays user data from an API.');
    setResults(null);
    setError(null);
  };

  const handleClear = () => {
    setCode('');
    setContext('');
    setLanguage('Auto Detect');
    setResults(null);
    setError(null);
  };

  const handleReset = () => {
    setResults(null);
    setError(null);
  };

  if (results) {
    return <OptimizeResults results={results} onReset={handleReset} />;
  }

  return (
    <div className="max-w-4xl mx-auto px-6 lg:px-10 py-8">
      {/* ── Header ───────────────────────────────────────── */}
      <div className="mb-8 animate-fade-in">
        <div className="flex items-center gap-3 mb-2">
          <div className="p-2 rounded-xl bg-accent-500/10">
            <CodeXml size={20} className="text-accent-400" />
          </div>
          <h2 className="text-2xl font-bold text-white tracking-tight">
            Code Optimizer
          </h2>
          <span className="text-[10px] font-semibold uppercase tracking-wider text-accent-400 bg-accent-500/10 border border-accent-500/20 px-2.5 py-1 rounded-full flex items-center gap-1.5">
            <Server size={10} />
            FastAPI Connected
          </span>
        </div>
        <p className="text-sm text-slate-500 mt-2 max-w-2xl">
          Remove unnecessary code while preserving the functionality your project needs.
        </p>
      </div>

      {/* ── Error Banner (if backend request fails) ─────── */}
      {error && (
        <div className="mb-6 animate-slide-up">
          <div className="bg-red-500/10 border border-red-500/30 rounded-2xl p-4 flex items-start gap-3.5">
            <AlertCircle size={18} className="text-red-400 mt-0.5 flex-shrink-0" />
            <div className="flex-1 min-w-0">
              <h4 className="text-xs font-semibold text-red-300">
                Optimization Request Failed
              </h4>
              <p className="text-xs text-red-200/80 mt-1 leading-relaxed">
                {error}
              </p>
              <div className="mt-3 flex items-center gap-3 flex-wrap">
                <button
                  onClick={handleAnalyze}
                  disabled={!code.trim() || analyzing}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-red-500/20 hover:bg-red-500/30 text-red-200 text-xs font-medium transition-colors cursor-pointer"
                >
                  <RefreshCw size={12} className={analyzing ? 'animate-spin' : ''} />
                  Retry Request
                </button>
                <span className="text-[11px] text-red-400/80">
                  Target: <code className="bg-red-950/50 px-1.5 py-0.5 rounded text-[10.5px]">{cloudMode || errorFromService ? 'POST /api/optimize (TaskPilot service)' : 'POST http://127.0.0.1:8000/optimize'}</code>
                </span>
              </div>
            </div>
            <button
              onClick={() => setError(null)}
              className="text-red-400 hover:text-red-200 transition-colors p-1 cursor-pointer"
              title="Dismiss error"
            >
              <X size={14} />
            </button>
          </div>
        </div>
      )}

      {/* ── Safety principles ────────────────────────────── */}
      <div className="mb-6 animate-slide-up">
        <div className="bg-dark-850 border border-dark-500/30 rounded-2xl p-4">
          <div className="flex items-center gap-2 mb-3">
            <ShieldCheck size={14} className="text-emerald-400" />
            <span className="text-xs font-semibold text-slate-300">Safety-First Approach</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {[
              { icon: Sparkles, text: 'Removes unused imports, variables & redundant logic', color: 'text-accent-300' },
              { icon: ShieldCheck, text: 'Preserves entry points, exports & configurations', color: 'text-emerald-400' },
              { icon: AlertTriangle, text: 'Flags uncertain changes instead of silently removing', color: 'text-amber-400' },
              { icon: Lightbulb, text: 'Review all changes before applying them', color: 'text-blue-400' },
            ].map((item, i) => {
              const Icon = item.icon;
              return (
                <div key={i} className="flex items-start gap-2 py-1">
                  <Icon size={12} className={`${item.color} mt-0.5 flex-shrink-0`} />
                  <span className="text-[11.5px] text-slate-400">{item.text}</span>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* ── Code editor area ─────────────────────────────── */}
      <div className="space-y-4 animate-slide-up">
        {/* Language selector + actions bar */}
        <div className="flex items-center gap-3 flex-wrap">
          {/* Language dropdown */}
          <div className="relative" ref={dropdownRef}>
            <button
              type="button"
              onClick={() => setShowDropdown((prev) => !prev)}
              aria-haspopup="listbox"
              aria-expanded={showDropdown}
              className="flex items-center gap-2 px-3.5 py-2 bg-dark-800 border border-dark-500/50 rounded-xl text-[13px] text-slate-300 font-medium hover:border-dark-400 transition-all duration-150 cursor-pointer"
            >
              <CodeXml size={14} className="text-slate-500" />
              <span>{language}</span>
              <ChevronDown size={14} className={`text-slate-500 transition-transform duration-150 ${showDropdown ? 'rotate-180' : ''}`} />
            </button>
            {showDropdown && (
              <div
                role="listbox"
                className="absolute top-full left-0 mt-1.5 w-48 bg-dark-800 border border-dark-500/50 rounded-xl shadow-2xl shadow-black/40 py-1.5 z-50 animate-fade-in"
              >
                {languages.map((lang) => (
                  <button
                    key={lang}
                    type="button"
                    role="option"
                    aria-selected={language === lang}
                    // onMouseDown with preventDefault ensures reliable click without blur race conditions
                    onMouseDown={(e) => {
                      e.preventDefault();
                      setLanguage(lang);
                      setShowDropdown(false);
                      if (error) setError(null);
                    }}
                    className={`w-full text-left px-3.5 py-2 text-[12.5px] transition-colors duration-100 cursor-pointer ${
                      language === lang
                        ? 'text-accent-300 bg-accent-500/10 font-medium'
                        : 'text-slate-400 hover:text-slate-200 hover:bg-dark-700'
                    }`}
                  >
                    {lang}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="flex items-center gap-2 ml-auto">
            <button
              type="button"
              onClick={handleLoadSample}
              className="flex items-center gap-1.5 px-3 py-2 bg-dark-800 border border-dark-500/50 rounded-xl text-[12px] text-slate-400 font-medium hover:text-slate-200 hover:border-dark-400 transition-all duration-150 cursor-pointer"
            >
              <BookOpen size={13} />
              Sample Code
            </button>
            <button
              type="button"
              onClick={handleClear}
              disabled={!code && !context}
              className={`flex items-center gap-1.5 px-3 py-2 bg-dark-800 border border-dark-500/50 rounded-xl text-[12px] font-medium transition-all duration-150 cursor-pointer ${
                code || context
                  ? 'text-slate-400 hover:text-red-400 hover:border-red-500/30'
                  : 'text-slate-600 cursor-not-allowed'
              }`}
            >
              <Trash2 size={13} />
              Clear
            </button>
          </div>
        </div>

        {/* Code textarea */}
        <div className="relative group">
          <div className="absolute -inset-0.5 bg-gradient-to-r from-accent-500/15 via-transparent to-accent-600/15 rounded-2xl blur-sm opacity-0 group-focus-within:opacity-100 transition-opacity duration-300" />
          <div className="relative">
            <textarea
              value={code}
              onChange={(e) => {
                setCode(e.target.value);
                if (error) setError(null);
              }}
              placeholder="Paste your code here..."
              spellCheck={false}
              className="w-full h-72 bg-dark-800 border border-dark-500/50 rounded-2xl px-5 py-4 text-[13px] text-slate-200 placeholder-slate-600 font-mono leading-relaxed outline-none resize-y focus:border-accent-500/40 transition-all duration-200"
            />
            {/* Line count indicator */}
            {code && (
              <div className="absolute bottom-3 right-4 text-[10px] text-slate-600 font-mono select-none">
                {code.split('\n').length} lines · {code.length} chars
              </div>
            )}
          </div>
        </div>

        {/* Project context */}
        <div>
          <label className="flex items-center gap-1.5 text-xs font-medium text-slate-500 mb-2">
            <Info size={12} />
            Project Context
            <span className="text-slate-600">(optional)</span>
          </label>
          <textarea
            value={context}
            onChange={(e) => {
              setContext(e.target.value);
              if (error) setError(null);
            }}
            placeholder="Describe what this code does or what your project needs to help the optimizer make better decisions..."
            rows={2}
            className="w-full bg-dark-800 border border-dark-500/50 rounded-xl px-4 py-3 text-[13px] text-slate-300 placeholder-slate-600 font-sans outline-none resize-none focus:border-accent-500/40 transition-all duration-200"
          />
        </div>

        {/* Analyze button */}
        <div className="flex items-center gap-3 pt-2">
          <button
            type="button"
            onClick={handleAnalyze}
            disabled={!code.trim() || analyzing}
            className={`flex items-center gap-2 px-6 py-3 rounded-xl text-sm font-semibold transition-all duration-200 cursor-pointer ${
              code.trim() && !analyzing
                ? 'bg-accent-500 text-white shadow-lg shadow-accent-500/25 hover:bg-accent-400 hover:shadow-accent-400/30 active:scale-[0.97]'
                : 'bg-dark-700 text-slate-600 cursor-not-allowed'
            }`}
          >
            {analyzing ? (
              <>
                <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                Connecting to backend...
              </>
            ) : (
              <>
                <Sparkles size={16} />
                Analyze & Optimize
              </>
            )}
          </button>
          {!code.trim() && (
            <span className="text-[11px] text-slate-600">
              Paste code or load a sample to get started
            </span>
          )}
        </div>
      </div>

      {/* Bottom spacing */}
      <div className="h-10" />
    </div>
  );
}
