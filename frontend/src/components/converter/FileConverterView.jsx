import { useCallback, useEffect, useRef, useState } from 'react';
import { RefreshCw, ShieldCheck, Info, Keyboard } from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import {
  cancelConversionJob,
  getClipboardConversionFiles,
  getConversionCapabilities,
  openConversionOutputFolder,
  pollConversionJobUntilDone,
  selectConversionDestination,
  selectConversionFiles,
  startConversionJob,
} from '../../services/conversionApi';
import { formatShortcutDisplay, isEditableTarget } from '../../utils/conversionShortcuts';
import ConversionDropZone from './ConversionDropZone';
import ConversionFileList from './ConversionFileList';
import RadialConversionWheel from './RadialConversionWheel';
import ConversionConfirmation from './ConversionConfirmation';
import ConversionProgress from './ConversionProgress';
import ConversionCompleteView from './ConversionCompleteView';
import ConversionHistory from './ConversionHistory';
import { useSaveAsAction } from './useSaveAsAction';
import ConnectedSteps from '../motion/ConnectedSteps';

const CONVERTER_STEPS = ['Add files', 'Choose format', 'Convert', 'Done'];

/** Where the converter workflow is, for the connected progress indicator. */
function converterStep({ job, hasFiles, hasTarget }) {
  if (job && ['QUEUED', 'PROCESSING'].includes(job.status)) {
    const total = (job.items || []).length || 1;
    const finished = (job.completed_count || 0) + (job.failed_count || 0);
    return { current: 2, fraction: finished / total, failed: false };
  }
  if (job) return { current: job.status === 'FAILED' ? 2 : 4, fraction: 0, failed: job.status === 'FAILED' };
  if (hasTarget) return { current: 2, fraction: 0, failed: false };
  if (hasFiles) return { current: 1, fraction: 0, failed: false };
  return { current: 0, fraction: 0, failed: false };
}

/**
 * Full TaskPilot File Converter workspace combining multi-source intake
 * (Choose Files, Drag & Drop, Ctrl+V Paste), the circular Radial Conversion Wheel,
 * explicit confirmation & destination control, background job tracking, and history.
 */
export default function FileConverterView() {
  const {
    converterPaths,
    converterInspection,
    converterInspecting,
    converterDestination,
    setConverterDestination,
    activeConversionJob,
    setActiveConversionJob,
    conversionHistory,
    loadingConversionHistory,
    refreshConversionHistory,
    addConverterFilePaths,
    removeConverterFilePath,
    reorderConverterFiles,
    restoreConverterFilePath,
    clearConverterFiles,
    converterShortcut,
    reducedMotion,
    navigateToSection,
  } = useWorkspace();

  const [capabilities, setCapabilities] = useState(null);
  const [pickingFiles, setPickingFiles] = useState(false);
  const [intakeNotice, setIntakeNotice] = useState(null);
  const [selectedTarget, setSelectedTarget] = useState(null);
  const [conversionMode, setConversionMode] = useState(null);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [actionError, setActionError] = useState(null);
  const resultSectionRef = useRef(null);
  const saveAsAction = useSaveAsAction();

  useEffect(() => {
    let mounted = true;
    getConversionCapabilities()
      .then((caps) => {
        if (!mounted) return;
        setCapabilities(caps);
      })
      .catch(() => {});
    refreshConversionHistory();
    return () => {
      mounted = false;
    };
  }, [refreshConversionHistory]);

  const handleBrowseFiles = useCallback(async () => {
    setPickingFiles(true);
    setIntakeNotice(null);
    setActionError(null);
    try {
      if (typeof window !== 'undefined' && window.electronAPI?.selectFiles) {
        const paths = await window.electronAPI.selectFiles();
        if (Array.isArray(paths) && paths.length > 0) {
          await addConverterFilePaths(paths);
          setSelectedTarget(null);
        }
        return;
      }
      const res = await selectConversionFiles();
      if (res.selected && Array.isArray(res.files) && res.files.length > 0) {
        await addConverterFilePaths(res.files.map((f) => f.original_path));
        setSelectedTarget(null);
      } else if (res.message && !res.selected) {
        setIntakeNotice(res.message);
      }
    } catch (err) {
      setActionError(err.message || 'Failed to open file selector.');
    } finally {
      setPickingFiles(false);
    }
  }, [addConverterFilePaths]);

  const handleDropFiles = useCallback(
    async (dataTransfer) => {
      setIntakeNotice(null);
      setActionError(null);
      if (!dataTransfer) return;

      const dropped = Array.from(dataTransfer.files || []);
      const directPaths = dropped
        .map((f) => (typeof f.path === 'string' ? f.path : ''))
        .filter(Boolean);

      if (directPaths.length > 0) {
        await addConverterFilePaths(directPaths);
        setSelectedTarget(null);
        return;
      }

      // Check uri-list or plain text fallback
      const rawText =
        dataTransfer.getData?.('text/uri-list') || dataTransfer.getData?.('text/plain') || '';
      const uriPaths = rawText
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter((line) => line && !line.startsWith('#'))
        .map((line) => {
          if (line.startsWith('file:///')) {
            return decodeURIComponent(line.replace(/^file:\/\/\//, '')).replace(/\//g, '\\');
          }
          if (/^[A-Za-z]:\\/.test(line)) return line;
          return '';
        })
        .filter(Boolean);

      if (uriPaths.length > 0) {
        await addConverterFilePaths(uriPaths);
        setSelectedTarget(null);
        return;
      }

      if (dropped.length > 0) {
        setIntakeNotice(
          'Browser drag-and-drop restricts local filesystem paths for security. Use Choose Files or copy files in File Explorer and press Ctrl+V to add local paths.',
        );
      } else {
        setIntakeNotice('Dropped content did not contain readable file paths.');
      }
    },
    [addConverterFilePaths],
  );

  const handlePasteAction = useCallback(
    async (clipboardData = null) => {
      setIntakeNotice(null);
      setActionError(null);

      // 1. Electron clipboard bridge if exposed
      if (typeof window !== 'undefined' && window.electronAPI?.getClipboardFiles) {
        try {
          const ePaths = await window.electronAPI.getClipboardFiles();
          if (Array.isArray(ePaths) && ePaths.length > 0) {
            await addConverterFilePaths(ePaths);
            setSelectedTarget(null);
            return;
          }
        } catch {
          // Fall through cleanly
        }
      }

      // 2. Direct ClipboardData files with OS paths (Electron) or pasted path lines
      if (clipboardData) {
        const directPaths = Array.from(clipboardData.files || [])
          .map((f) => (typeof f.path === 'string' ? f.path : ''))
          .filter(Boolean);
        if (directPaths.length > 0) {
          await addConverterFilePaths(directPaths);
          setSelectedTarget(null);
          return;
        }

        const pastedText = clipboardData.getData?.('text/plain') || '';
        const textPaths = pastedText
          .split(/\r?\n/)
          .map((l) => l.trim().replace(/^"(.*)"$/, '$1'))
          .filter((l) => /^[A-Za-z]:\\/.test(l) || l.startsWith('/'));
        if (textPaths.length > 0) {
          await addConverterFilePaths(textPaths);
          setSelectedTarget(null);
          return;
        }
      }

      // 3. Read Windows Explorer CF_HDROP clipboard safely via backend
      const clipRes = await getClipboardConversionFiles();
      if (clipRes.selected && Array.isArray(clipRes.files) && clipRes.files.length > 0) {
        await addConverterFilePaths(clipRes.files.map((f) => f.original_path));
        setSelectedTarget(null);
        return;
      }

      setIntakeNotice(
        clipRes.message ||
          'Clipboard does not contain supported copied files. Copy files in File Explorer (Ctrl+C) or click Choose Files.',
      );
    },
    [addConverterFilePaths],
  );

  // Page-focused Ctrl+V paste handler
  useEffect(() => {
    const onPaste = (event) => {
      if (isEditableTarget(event.target)) return;
      event.preventDefault();
      handlePasteAction(event.clipboardData);
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [handlePasteAction]);

  const handlePickDestination = async () => {
    try {
      const res = await selectConversionDestination();
      if (res.selected && res.destination_path) {
        setConverterDestination(res.destination_path);
      }
    } catch (err) {
      setActionError(err.message || 'Could not open destination folder picker.');
    }
  };

  const handleStartConversion = async () => {
    const validFiles = (converterInspection?.files || []).filter((f) => f.valid);
    if (!selectedTarget || validFiles.length === 0) return;
    setStarting(true);
    setActionError(null);
    try {
      const started = await startConversionJob({
        filePaths: validFiles.map((f) => f.original_path),
        targetFormat: selectedTarget.target_format,
        destinationDir: converterDestination || converterInspection?.default_destination || null,
        conversionMode:
          selectedTarget.mode_options?.length > 0
            ? conversionMode ||
              selectedTarget.mode_options.find((m) => m.default)?.id ||
              selectedTarget.mode_options[0].id
            : null,
      });
      saveAsAction.clearSaveFeedback();
      setActiveConversionJob(started);
      setSelectedTarget(null);

      pollConversionJobUntilDone({
        jobId: started.job_id,
        onProgress: (prog) => setActiveConversionJob(prog),
      })
        .then(() => {
          refreshConversionHistory();
          setTimeout(() => {
            resultSectionRef.current?.scrollIntoView({
              behavior: reducedMotion ? 'auto' : 'smooth',
              block: 'nearest',
            });
          }, 80);
        })
        .catch(() => {});
    } catch (err) {
      setActionError(err.message || 'Failed to start conversion job.');
    } finally {
      setStarting(false);
    }
  };

  const handleCancelJob = async (jobId) => {
    setCancelling(true);
    try {
      const updated = await cancelConversionJob(jobId);
      setActiveConversionJob(updated);
    } catch (err) {
      setActionError(err.message || 'Could not cancel conversion.');
    } finally {
      setCancelling(false);
    }
  };

  const handleOpenFolder = async (folderOrFilePath) => {
    try {
      await openConversionOutputFolder(folderOrFilePath);
    } catch (err) {
      setActionError(err.message || 'Unable to open output folder.');
    }
  };

  const inspectedFiles = converterInspection?.files || [];
  const validCount = converterInspection?.valid_count || 0;
  const targets = converterInspection?.compatible_targets || [];
  const defaultDest =
    capabilities?.default_destination || converterInspection?.default_destination || '';
  const hasLibreOffice = Boolean(capabilities?.optional_software?.libreoffice?.installed);

  const resolvedSelectedTarget =
    selectedTarget &&
    targets.find((t) => t.target_format === selectedTarget.target_format)
      ? selectedTarget
      : null;

  return (
    <div className="max-w-6xl mx-auto px-6 lg:px-8 py-7 space-y-6 animate-fade-in">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5 mb-1">
            <div className="w-9 h-9 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
              <RefreshCw size={18} />
            </div>
            <h2 className="text-2xl font-bold text-[#191A1D] tracking-tight font-display">
              File Converter
            </h2>
          </div>
          <p className="text-sm text-[#85858D]">
            Safely convert selected files using the radial wheel without modifying originals or overwriting destinations.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
          <button
            type="button"
            onClick={() => navigateToSection('settings')}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-white border border-[#191A1D]/[0.1] text-[11px] font-medium text-[#5A5B63] hover:text-[#191A1D] cursor-pointer"
            title="Configure converter shortcut in Settings"
          >
            <Keyboard size={12} className="text-[#7770E8]" />
            <span>{formatShortcutDisplay(converterShortcut)}</span>
          </button>
          <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/20 text-emerald-700 text-xs font-semibold">
            <ShieldCheck size={14} />
            Originals Preserved
          </span>
        </div>
      </div>

      {/* Connected progress through the workflow */}
      <div className="desk-card rounded-2xl px-5 py-3.5">
        <ConnectedSteps
          label="Conversion steps"
          steps={CONVERTER_STEPS}
          {...converterStep({
            job: activeConversionJob,
            hasFiles: converterPaths.length > 0,
            hasTarget: Boolean(resolvedSelectedTarget),
          })}
        />
      </div>

      {/* Optional Software Notice (strictly honest capability status) */}
      {capabilities && !hasLibreOffice && (
        <div className="px-4 py-2.5 rounded-2xl bg-white border border-[#191A1D]/[0.08] flex items-center gap-2.5 text-xs text-[#5A5B63]">
          <Info size={14} className="text-[#7770E8] flex-shrink-0" />
          <span>
            Built-in engines active (Images + SVG, PDF, DOCX, PPTX slides, XLSX↔CSV, TXT, MD, HTML, JSON, XML). Install{' '}
            <strong className="text-[#191A1D]">LibreOffice</strong> optionally on this computer for legacy{' '}
            <span className="font-mono">.ppt</span> files or exact Office theme print fidelity.
          </span>
        </div>
      )}

      {actionError && (
        <div className="p-3.5 rounded-2xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
          {actionError}
        </div>
      )}

      {/* Three-Way Intake Zone */}
      <ConversionDropZone
        onBrowseFiles={handleBrowseFiles}
        onDropFiles={handleDropFiles}
        onPasteFiles={handlePasteAction}
        pickingFiles={pickingFiles}
        inspecting={converterInspecting}
        shortcut={converterShortcut}
        intakeNotice={intakeNotice}
      />

      {/* Selected Files List (stays mounted so "Undo" works after the last file is removed) */}
      <ConversionFileList
        files={converterPaths.length > 0 ? inspectedFiles : []}
        onRemoveFile={(p) => {
          removeConverterFilePath(p);
          setSelectedTarget(null);
        }}
        onRestoreFile={(p, index) => {
          restoreConverterFilePath(p, index);
          setSelectedTarget(null);
        }}
        onReorder={(from, to) => reorderConverterFiles(from, to)}
        onClearAll={() => {
          clearConverterFiles();
          setSelectedTarget(null);
        }}
      />

      {/* Circular Radial Conversion Wheel + Explicit Confirmation */}
      {converterPaths.length > 0 && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-center">
          <div className="lg:col-span-6 flex flex-col items-center justify-center py-2">
            <RadialConversionWheel
              targets={targets}
              selectedTarget={resolvedSelectedTarget?.target_format || null}
              sourceCategory={converterInspection?.source_category || 'Files'}
              sourceFormatLabel={converterInspection?.source_format_label || ''}
              fileCount={validCount}
              onSelectTarget={(opt) => {
                setSelectedTarget(opt);
                const defMode =
                  opt?.mode_options?.find((m) => m.default)?.id ||
                  opt?.mode_options?.[0]?.id ||
                  null;
                setConversionMode(defMode);
                setActionError(null);
              }}
              reducedMotion={reducedMotion}
            />
            <p className="mt-3 text-[11px] text-[#85858D]">
              Scroll mouse wheel or use Arrow / Tab keys to rotate · Click a format wedge to configure output
            </p>
          </div>

          <div className="lg:col-span-6 space-y-4">
            {resolvedSelectedTarget ? (
              <ConversionConfirmation
                selectedTargetOption={resolvedSelectedTarget}
                validCount={validCount}
                destinationDir={converterDestination || defaultDest}
                defaultDestination={defaultDest}
                conversionMode={conversionMode}
                onChangeConversionMode={setConversionMode}
                documentWarnings={converterInspection?.document_warnings || []}
                onChangeDestination={setConverterDestination}
                onPickDestination={handlePickDestination}
                onConfirm={handleStartConversion}
                onCancel={() => {
                  setSelectedTarget(null);
                  setConversionMode(null);
                }}
                starting={starting}
                error={actionError}
              />
            ) : (
              <div className="desk-card rounded-2xl p-6 space-y-3">
                <h4 className="text-sm font-bold text-[#191A1D] font-display">
                  Choose a Target Format on the Wheel
                </h4>
                <p className="text-xs text-[#5A5B63] leading-relaxed">
                  Only formats verified compatible across all {validCount} selected valid file(s) are shown on the wheel.
                  Output files default cleanly to{' '}
                  <code className="font-mono text-[#191A1D]">Desktop\TaskPilot Converted</code> without modifying originals or overwriting existing files.
                </p>
                {targets.some((t) => t.limitation_note) && (
                  <p className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded-xl px-3 py-2">
                    Note: PDF → DOCX uses text/structure extraction so complex layouts may simplify.
                  </p>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Live Conversion Progress & Automatic Completion + Preview View */}
      <div ref={resultSectionRef}>
        {activeConversionJob && ['QUEUED', 'PROCESSING'].includes(activeConversionJob.status) ? (
          <ConversionProgress
            job={activeConversionJob}
            onCancelJob={handleCancelJob}
            onOpenOutputFolder={handleOpenFolder}
            cancelling={cancelling}
          />
        ) : activeConversionJob ? (
          <ConversionCompleteView
            job={activeConversionJob}
            onOpenOutputFolder={handleOpenFolder}
            onResetForNew={() => setActiveConversionJob(null)}
            saveAsAction={saveAsAction}
          />
        ) : null}
      </div>

      {/* Isolated Conversion History */}
      <ConversionHistory
        history={conversionHistory}
        loading={loadingConversionHistory}
        onRefresh={refreshConversionHistory}
        onOpenFolder={handleOpenFolder}
      />
    </div>
  );
}
