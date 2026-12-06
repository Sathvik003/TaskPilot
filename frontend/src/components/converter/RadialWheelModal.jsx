import { useState } from 'react';
import { createPortal } from 'react-dom';
import { X, ArrowRight } from 'lucide-react';
import { useWorkspace } from '../../context/workspaceStore';
import {
  pollConversionJobUntilDone,
  selectConversionDestination,
  startConversionJob,
} from '../../services/conversionApi';
import RadialConversionWheel from './RadialConversionWheel';
import ConversionConfirmation from './ConversionConfirmation';

/**
 * Global viewport overlay hosting the dark circular RadialConversionWheel
 * when opened via shortcut (Ctrl+Shift+Space), right-click menu, or FileDetailsPanel.
 */
export default function RadialWheelModal() {
  const { wheelModalOpen, wheelModalKey } = useWorkspace();
  if (!wheelModalOpen || typeof document === 'undefined') return null;
  return <RadialWheelModalInner key={wheelModalKey} />;
}

function RadialWheelModalInner() {
  const {
    closeRadialWheelModal,
    wheelInspection,
    wheelLoading,
    wheelError,
    converterDestination,
    setConverterDestination,
    setActiveConversionJob,
    refreshConversionHistory,
    navigateToSection,
    reducedMotion,
  } = useWorkspace();

  const [selectedTarget, setSelectedTarget] = useState(null);
  const [conversionMode, setConversionMode] = useState(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState(null);

  const targets = wheelInspection?.compatible_targets || [];
  const validFiles = (wheelInspection?.files || []).filter((f) => f.valid);
  const defaultDest = wheelInspection?.default_destination || converterDestination || '';
  const effectiveDest = converterDestination || defaultDest;

  const handlePickDest = async () => {
    try {
      const res = await selectConversionDestination();
      if (res.selected && res.destination_path) {
        setConverterDestination(res.destination_path);
      }
    } catch (err) {
      setStartError(err.message || 'Could not open folder picker.');
    }
  };

  const handleConfirmConversion = async () => {
    if (!selectedTarget || validFiles.length === 0) return;
    setStarting(true);
    setStartError(null);
    try {
      const started = await startConversionJob({
        filePaths: validFiles.map((f) => f.original_path),
        targetFormat: selectedTarget.target_format,
        destinationDir: effectiveDest,
        conversionMode:
          selectedTarget.mode_options?.length > 0
            ? conversionMode ||
              selectedTarget.mode_options.find((m) => m.default)?.id ||
              selectedTarget.mode_options[0].id
            : null,
      });
      setActiveConversionJob(started);
      closeRadialWheelModal();
      navigateToSection('file-converter');

      pollConversionJobUntilDone({
        jobId: started.job_id,
        onProgress: (prog) => setActiveConversionJob(prog),
      })
        .then(() => refreshConversionHistory())
        .catch(() => {});
    } catch (err) {
      setStartError(err.message || 'Failed to start conversion job.');
    } finally {
      setStarting(false);
    }
  };

  return createPortal(
    <div
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          closeRadialWheelModal();
        }
      }}
      className="fixed inset-0 z-[75] bg-black/45 backdrop-blur-xs flex items-center justify-center p-4 overflow-y-auto"
    >
      <div className="relative w-full max-w-2xl rounded-3xl bg-[#F5F5F2]/95 border border-white/60 shadow-[0_32px_90px_-16px_rgba(12,14,18,0.65)] p-6 space-y-5 animate-fade-in">
        <div className="flex items-center justify-between gap-3">
          <div>
            <h3 className="text-base font-bold text-[#191A1D] font-display">
              Quick File Converter
            </h3>
            <p className="text-xs text-[#5A5B63]">
              Scroll mouse wheel or use Arrow/Tab keys to rotate, click a format to confirm, Esc to close.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                closeRadialWheelModal();
                navigateToSection('file-converter');
              }}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-white border border-[#191A1D]/[0.1] text-[11px] font-semibold text-[#191A1D] hover:bg-[#EAEAE4] cursor-pointer"
            >
              <span>Full Converter</span>
              <ArrowRight size={12} />
            </button>
            <button
              type="button"
              onClick={closeRadialWheelModal}
              aria-label="Close radial conversion wheel"
              className="w-8 h-8 rounded-xl bg-white border border-[#191A1D]/[0.1] flex items-center justify-center text-[#5A5B63] hover:text-[#191A1D] cursor-pointer"
            >
              <X size={15} />
            </button>
          </div>
        </div>

        {wheelLoading ? (
          <div className="py-14 text-center text-xs text-[#5A5B63]">
            Validating selected files & compatible formats...
          </div>
        ) : wheelError ? (
          <div className="p-4 rounded-2xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
            {wheelError}
          </div>
        ) : (
          <div className="flex flex-col items-center gap-5">
            <RadialConversionWheel
              targets={targets}
              selectedTarget={selectedTarget?.target_format || null}
              sourceCategory={wheelInspection?.source_category || 'Files'}
              sourceFormatLabel={wheelInspection?.source_format_label || ''}
              fileCount={validFiles.length}
              onSelectTarget={(opt) => {
                setSelectedTarget(opt);
                const defMode =
                  opt?.mode_options?.find((m) => m.default)?.id ||
                  opt?.mode_options?.[0]?.id ||
                  null;
                setConversionMode(defMode);
                setStartError(null);
              }}
              onClose={closeRadialWheelModal}
              reducedMotion={reducedMotion}
              compact
            />

            {selectedTarget && (
              <div className="w-full">
                <ConversionConfirmation
                  selectedTargetOption={selectedTarget}
                  validCount={validFiles.length}
                  destinationDir={effectiveDest}
                  defaultDestination={defaultDest}
                  conversionMode={conversionMode}
                  onChangeConversionMode={setConversionMode}
                  documentWarnings={wheelInspection?.document_warnings || []}
                  onChangeDestination={setConverterDestination}
                  onPickDestination={handlePickDest}
                  onConfirm={handleConfirmConversion}
                  onCancel={() => {
                    setSelectedTarget(null);
                    setConversionMode(null);
                  }}
                  starting={starting}
                  error={startError}
                />
              </div>
            )}
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
