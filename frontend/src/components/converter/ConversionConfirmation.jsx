import { useRef } from 'react';
import { FolderOpen, Play, ShieldCheck, AlertTriangle, RefreshCw, FileEdit, Image as ImageIcon } from 'lucide-react';
import { useMagnetic } from '../motion/pointerEffects';

/**
 * Explicit pre-conversion confirmation panel showing target format, conversion mode options
 * (Editable Word Document vs Preserve Original Appearance for PDF -> DOCX), font/scan warnings,
 * safety guarantees, and destination folder selection (Desktop\TaskPilot Converted).
 */
export default function ConversionConfirmation({
  selectedTargetOption = null,
  validCount = 0,
  destinationDir = '',
  defaultDestination = '',
  conversionMode = null,
  onChangeConversionMode,
  documentWarnings = [],
  onChangeDestination,
  onPickDestination,
  onConfirm,
  onCancel,
  starting = false,
  error = null,
}) {
  const convertRef = useRef(null);
  useMagnetic(convertRef); // the primary action leans toward a nearby mouse pointer
  if (!selectedTargetOption || validCount === 0) return null;

  const modeOptions = selectedTargetOption.mode_options || [];
  const activeModeObj =
    modeOptions.find((m) => m.id === conversionMode) ||
    modeOptions.find((m) => m.default) ||
    modeOptions[0] ||
    null;

  return (
    <div className="desk-card rounded-2xl p-5 space-y-4 border-[#7770E8]/30 animate-fade-in">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="px-2.5 py-0.5 rounded-full bg-[#7770E8]/12 text-[#5E56D6] text-[10px] font-mono font-bold uppercase tracking-wider">
              Confirm Conversion
            </span>
          </div>
          <h4 className="text-base font-bold text-[#191A1D] font-display mt-1.5">
            Convert {validCount} {validCount === 1 ? 'file' : 'files'} → {selectedTargetOption.label}
          </h4>
        </div>
        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700 text-[10px] font-semibold flex-shrink-0">
          <ShieldCheck size={12} />
          Originals Safe
        </span>
      </div>

      {/* Two-Mode Selector when supported (e.g. PDF -> DOCX) */}
      {modeOptions.length > 0 && (
        <div className="space-y-2">
          <div className="text-[11px] font-semibold text-[#191A1D]">Conversion Mode</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {modeOptions.map((mode) => {
              const selected = activeModeObj?.id === mode.id;
              return (
                <button
                  key={mode.id}
                  type="button"
                  onClick={() => onChangeConversionMode?.(mode.id)}
                  className={`text-left p-3 rounded-xl border transition-all cursor-pointer space-y-1.5 ${
                    selected
                      ? 'bg-[#7770E8]/[0.08] border-[#7770E8] ring-1 ring-[#7770E8]/40'
                      : 'bg-[#F5F5F2]/60 border-[#191A1D]/[0.1] hover:bg-white'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-bold text-[#191A1D]">
                      {mode.editable ? (
                        <FileEdit size={13} className="text-[#7770E8]" />
                      ) : (
                        <ImageIcon size={13} className="text-[#7770E8]" />
                      )}
                      {mode.label}
                    </span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[9px] font-mono font-bold uppercase ${
                        mode.editable
                          ? 'bg-emerald-100 text-emerald-800'
                          : 'bg-amber-100 text-amber-800'
                      }`}
                    >
                      {mode.editable ? 'Editable' : 'Image-Based'}
                    </span>
                  </div>
                  <p className="text-[11px] text-[#5A5B63] leading-snug">{mode.description}</p>
                  {mode.limitation_note && (
                    <p className="text-[10px] text-amber-800 bg-amber-50/80 border border-amber-200/70 rounded-lg px-2 py-1 leading-snug">
                      {mode.limitation_note}
                    </p>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      )}

      {modeOptions.length === 0 && selectedTargetOption.limitation_note && (
        <div className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 flex items-start gap-2">
          <AlertTriangle size={14} className="text-amber-600 flex-shrink-0 mt-0.5" />
          <span>{selectedTargetOption.limitation_note}</span>
        </div>
      )}

      {selectedTargetOption.target_format === 'DOCX' &&
        documentWarnings.length > 0 &&
        activeModeObj?.editable !== false && (
          <div className="p-3 rounded-xl bg-amber-50/90 border border-amber-200 text-[11px] text-amber-900 space-y-1">
            <div className="font-bold flex items-center gap-1.5">
              <AlertTriangle size={13} className="text-amber-600 flex-shrink-0" />
              Font & Document Inspection Notices
            </div>
            <ul className="list-disc pl-4 space-y-0.5">
              {documentWarnings.map((w, idx) => (
                <li key={idx}>{w}</li>
              ))}
            </ul>
          </div>
        )}

      {/* Output Destination Selector */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-[11px]">
          <span className="font-semibold text-[#191A1D]">Output Destination Folder</span>
          {defaultDestination && destinationDir !== defaultDestination && (
            <button
              type="button"
              onClick={() => onChangeDestination?.(defaultDestination)}
              className="text-[#7770E8] hover:text-[#5E56D6] font-semibold cursor-pointer"
            >
              Use Desktop\TaskPilot Converted
            </button>
          )}
        </div>
        <div className="flex items-center gap-2">
          <input
            type="text"
            value={destinationDir}
            onChange={(e) => onChangeDestination?.(e.target.value)}
            placeholder={defaultDestination || 'Desktop\\TaskPilot Converted'}
            className="flex-1 h-9 px-3 rounded-xl bg-[#F5F5F2] border border-[#191A1D]/[0.1] text-xs font-mono text-[#191A1D] outline-none focus:bg-white focus:border-[#7770E8]"
          />
          <button
            type="button"
            onClick={onPickDestination}
            className="inline-flex items-center gap-1.5 h-9 px-3.5 rounded-xl bg-white hover:bg-[#F5F5F2] border border-[#191A1D]/[0.12] text-xs font-semibold text-[#191A1D] cursor-pointer flex-shrink-0"
          >
            <FolderOpen size={13} className="text-[#7770E8]" />
            Browse...
          </button>
        </div>
        <p className="text-[11px] text-[#85858D]">
          New files are staged safely and never overwrite existing files or touch originals.
        </p>
      </div>

      {error && (
        <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
          {error}
        </div>
      )}

      <div className="flex items-center justify-end gap-2 pt-1">
        {onCancel && (
          <button
            type="button"
            onClick={onCancel}
            disabled={starting}
            className="px-4 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] text-xs font-semibold text-[#5A5B63] cursor-pointer"
          >
            Cancel
          </button>
        )}
        <button
          ref={convertRef}
          type="button"
          onClick={onConfirm}
          disabled={starting}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white text-xs font-bold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.55)] transition-all cursor-pointer"
        >
          {starting ? (
            <>
              <RefreshCw size={14} className="animate-spin" />
              Starting Conversion...
            </>
          ) : (
            <>
              <Play size={14} />
              Convert {validCount} {validCount === 1 ? 'File' : 'Files'}
            </>
          )}
        </button>
      </div>
    </div>
  );
}
