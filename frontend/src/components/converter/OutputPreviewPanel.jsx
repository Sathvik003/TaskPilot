import { useEffect, useRef, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  FileWarning,
  RefreshCw,
  FileText,
  Image as ImageIcon,
  Table as TableIcon,
  ShieldAlert,
  ZoomIn,
  ZoomOut,
  RotateCcw,
  X,
} from 'lucide-react';
import {
  getConversionFileUrl,
  getConversionPdfPageUrl,
  getConversionPreview,
} from '../../services/conversionApi';

/**
 * Embedded real-document previewer supporting:
 * - DOCX: faithful Word page layout rendered directly from generated .docx via docx-preview
 * - PDF: scrollable multi-page PyMuPDF page images with zoom controls
 * - Images: real image scaling + zoom on transparency grid
 * - Spreadsheets (CSV/XLSX): formatted table grid
 * - Text/Markup (TXT/MD/LOG/HTML/JSON/XML): non-executed escaped source text
 */
export default function OutputPreviewPanel({
  filePath,
  maxHeightClass = 'max-h-[560px]',
  onClosePreview = null,
}) {
  const [fetchState, setFetchState] = useState({
    path: null,
    preview: null,
    error: null,
  });
  const [docxRenderState, setDocxRenderState] = useState({
    path: null,
    status: 'idle', // idle | ready | error
    error: null,
  });
  const [zoomState, setZoomState] = useState({
    path: null,
    value: null,
  });
  const [activePdfPageState, setActivePdfPageState] = useState({
    path: null,
    page: 1,
  });

  const docxHostRef = useRef(null);
  const docxStyleRef = useRef(null);
  const pdfScrollRef = useRef(null);

  useEffect(() => {
    let active = true;
    if (!filePath) {
      return () => {
        active = false;
      };
    }

    getConversionPreview(filePath)
      .then((data) => {
        if (!active) return;
        setFetchState({ path: filePath, preview: data, error: null });
      })
      .catch((err) => {
        if (!active) return;
        setFetchState({
          path: filePath,
          preview: null,
          error: err?.message || 'Unable to load preview.',
        });
      });

    return () => {
      active = false;
    };
  }, [filePath]);

  const loading = Boolean(filePath) && fetchState.path !== filePath;
  const preview = fetchState.path === filePath ? fetchState.preview : null;
  const error = fetchState.path === filePath ? fetchState.error : null;

  // Render genuine DOCX layout using docx-preview whenever a valid DOCX preview loads
  useEffect(() => {
    let active = true;
    if (!preview || !preview.exists || preview.preview_type !== 'docx') {
      return () => {
        active = false;
      };
    }

    const targetPath = preview.file_path;
    fetch(getConversionFileUrl(targetPath), { cache: 'no-store' })
      .then((res) => {
        if (!res.ok) {
          throw new Error(`Could not load DOCX document (${res.status})`);
        }
        return res.arrayBuffer();
      })
      .then((buffer) => {
        if (!active || !docxHostRef.current) return null;
        docxHostRef.current.innerHTML = '';
        if (docxStyleRef.current) {
          docxStyleRef.current.innerHTML = '';
        }
        // docx-preview (and its jszip) is loaded only when a Word preview is opened, so it
        // stays out of the app's initial bundle.
        return import('docx-preview').then(({ renderAsync }) => {
          if (!active || !docxHostRef.current) return null;
          return renderAsync(buffer, docxHostRef.current, docxStyleRef.current || undefined, {
          className: 'tp-docx-sheet',
          inWrapper: true,
          hideWrapperOnPrint: true,
          ignoreWidth: false,
          ignoreHeight: false,
          ignoreFonts: false,
          breakPages: true,
          renderHeaders: true,
          renderFooters: true,
          renderFootnotes: true,
          renderEndnotes: true,
          useBase64URL: true,
          });
        });
      })
      .then(() => {
        if (!active) return;
        setDocxRenderState({ path: targetPath, status: 'ready', error: null });
      })
      .catch((err) => {
        if (!active) return;
        setDocxRenderState({
          path: targetPath,
          status: 'error',
          error: err?.message || 'Unable to render DOCX page layout.',
        });
      });

    return () => {
      active = false;
    };
  }, [preview]);

  if (!filePath) return null;

  const defaultZoom = preview?.preview_type === 'docx' ? 0.8 : 1.0;
  const zoom =
    zoomState.path === filePath && zoomState.value != null ? zoomState.value : defaultZoom;
  const setZoom = (nextVal) => {
    const clamped = Math.min(2.0, Math.max(0.45, Math.round(nextVal * 20) / 20));
    setZoomState({ path: filePath, value: clamped });
  };

  const activePdfPage =
    activePdfPageState.path === filePath ? activePdfPageState.page : 1;

  const jumpToPdfPage = (pageNum) => {
    const clamped = Math.max(1, Math.min(preview?.page_count || 1, pageNum));
    setActivePdfPageState({ path: filePath, page: clamped });
    const container = pdfScrollRef.current;
    if (!container) return;
    const target = container.querySelector(`[data-pdf-page="${clamped}"]`);
    if (target) {
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  const handlePdfScroll = () => {
    const container = pdfScrollRef.current;
    if (!container) return;
    const nodes = container.querySelectorAll('[data-pdf-page]');
    const containerTop = container.getBoundingClientRect().top;
    let closest = 1;
    let bestDist = Infinity;
    nodes.forEach((node) => {
      const dist = Math.abs(node.getBoundingClientRect().top - containerTop - 16);
      if (dist < bestDist) {
        bestDist = dist;
        closest = Number(node.getAttribute('data-pdf-page')) || 1;
      }
    });
    if (closest !== activePdfPage) {
      setActivePdfPageState({ path: filePath, page: closest });
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl border border-[#191A1D]/[0.08] bg-[#F5F5F2]/70 p-8 flex items-center justify-between gap-2.5 text-xs text-[#5A5B63]">
        <div className="flex items-center gap-2.5">
          <RefreshCw size={15} className="animate-spin text-[#7770E8]" />
          <span>Loading embedded document preview...</span>
        </div>
        {onClosePreview && (
          <button
            type="button"
            onClick={onClosePreview}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-[#191A1D]/[0.1] text-[#5A5B63] hover:text-[#191A1D] cursor-pointer"
          >
            <X size={13} />
            Close Preview
          </button>
        )}
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-2xl border border-rose-200 bg-rose-50/70 p-5 flex items-start justify-between gap-3 text-xs text-rose-800">
        <div className="flex items-start gap-3">
          <ShieldAlert size={16} className="flex-shrink-0 mt-0.5 text-rose-600" />
          <div>
            <div className="font-bold">Preview Unavailable</div>
            <div className="mt-0.5">{error}</div>
          </div>
        </div>
        {onClosePreview && (
          <button
            type="button"
            onClick={onClosePreview}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-rose-200 text-rose-700 cursor-pointer flex-shrink-0"
          >
            <X size={13} />
            Close Preview
          </button>
        )}
      </div>
    );
  }

  if (!preview) return null;

  if (!preview.exists || preview.preview_type === 'missing') {
    return (
      <div className="rounded-2xl border border-amber-200 bg-amber-50/70 p-6 flex items-start justify-between gap-3 text-xs text-amber-900">
        <div className="flex items-start gap-3 min-w-0">
          <FileWarning size={18} className="flex-shrink-0 mt-0.5 text-amber-600" />
          <div className="space-y-1 min-w-0">
            <div className="font-bold">Output File Not Found on Disk</div>
            <p className="text-amber-800">
              {preview.message || 'This converted output appears to have been moved, renamed, or deleted.'}
            </p>
            <p className="font-mono text-[11px] text-amber-700 truncate">{preview.file_path}</p>
          </div>
        </div>
        {onClosePreview && (
          <button
            type="button"
            onClick={onClosePreview}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-amber-200 text-amber-800 cursor-pointer flex-shrink-0"
          >
            <X size={13} />
            Close Preview
          </button>
        )}
      </div>
    );
  }

  const supportsZoom = ['docx', 'pdf', 'image'].includes(preview.preview_type);
  const docxLoading =
    preview.preview_type === 'docx' && docxRenderState.path !== preview.file_path;
  const docxRenderErr =
    preview.preview_type === 'docx' && docxRenderState.path === preview.file_path
      ? docxRenderState.error
      : null;

  return (
    <div className="rounded-2xl border border-[#191A1D]/[0.1] bg-white overflow-hidden">
      <style>{`
        .tp-docx-host .docx-wrapper {
          background: transparent !important;
          padding: 16px 12px !important;
          display: flex;
          flex-direction: column;
          align-items: center;
          gap: 16px;
        }
        .tp-docx-host .docx-wrapper > section.tp-docx-sheet {
          box-shadow: 0 6px 24px -4px rgba(15, 23, 42, 0.16), 0 0 0 1px rgba(15, 23, 42, 0.06) !important;
          background: #ffffff !important;
          margin-bottom: 0 !important;
        }
      `}</style>

      {/* Preview Toolbar Header */}
      <div className="px-4 py-2.5 bg-[#F5F5F2]/90 border-b border-[#191A1D]/[0.08] flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-2 min-w-0">
          {preview.preview_type === 'image' ? (
            <ImageIcon size={14} className="text-[#7770E8] flex-shrink-0" />
          ) : preview.preview_type === 'table' ? (
            <TableIcon size={14} className="text-[#7770E8] flex-shrink-0" />
          ) : (
            <FileText size={14} className="text-[#7770E8] flex-shrink-0" />
          )}
          <span className="font-semibold text-[#191A1D] truncate max-w-[240px]">
            {preview.filename}
          </span>
          <span className="px-2 py-0.5 rounded-full bg-white border border-[#191A1D]/[0.08] font-mono text-[10px] text-[#5A5B63]">
            {preview.size_formatted}
          </span>
          {preview.image_width && preview.image_height && (
            <span className="font-mono text-[10px] text-[#85858D]">
              {preview.image_width} × {preview.image_height}px
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {preview.preview_type === 'pdf' && (preview.page_count || 0) > 1 && (
            <div className="flex items-center gap-1 pr-2 border-r border-[#191A1D]/[0.1]">
              <button
                type="button"
                disabled={activePdfPage <= 1}
                onClick={() => jumpToPdfPage(activePdfPage - 1)}
                className="p-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 cursor-pointer"
                title="Previous page"
              >
                <ChevronLeft size={13} />
              </button>
              <span className="font-mono text-[11px] text-[#191A1D] px-1">
                Page {activePdfPage} / {preview.page_count}
              </span>
              <button
                type="button"
                disabled={activePdfPage >= preview.page_count}
                onClick={() => jumpToPdfPage(activePdfPage + 1)}
                className="p-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 cursor-pointer"
                title="Next page"
              >
                <ChevronRight size={13} />
              </button>
            </div>
          )}

          {supportsZoom && (
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setZoom(zoom - 0.15)}
                disabled={zoom <= 0.45}
                className="p-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 cursor-pointer"
                title="Zoom out"
              >
                <ZoomOut size={13} />
              </button>
              <span className="font-mono text-[11px] text-[#191A1D] min-w-[42px] text-center">
                {Math.round(zoom * 100)}%
              </span>
              <button
                type="button"
                onClick={() => setZoom(zoom + 0.15)}
                disabled={zoom >= 2.0}
                className="p-1 rounded-lg bg-white border border-[#191A1D]/[0.1] disabled:opacity-40 cursor-pointer"
                title="Zoom in"
              >
                <ZoomIn size={13} />
              </button>
              {Math.abs(zoom - defaultZoom) > 0.01 && (
                <button
                  type="button"
                  onClick={() => setZoom(defaultZoom)}
                  className="p-1 rounded-lg bg-white border border-[#191A1D]/[0.1] cursor-pointer text-[#5A5B63] hover:text-[#191A1D]"
                  title="Reset zoom"
                >
                  <RotateCcw size={12} />
                </button>
              )}
            </div>
          )}

          {onClosePreview && (
            <button
              type="button"
              onClick={onClosePreview}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white hover:bg-[#EAEAE4] border border-[#191A1D]/[0.12] text-[11px] font-semibold text-[#191A1D] cursor-pointer"
            >
              <X size={12} />
              Close Preview
            </button>
          )}
        </div>
      </div>

      {preview.message && (
        <div className="px-4 py-1.5 bg-[#7770E8]/[0.06] border-b border-[#191A1D]/[0.06] text-[11px] text-[#5A5B63]">
          {preview.message}
        </div>
      )}

      {/* Preview Body */}
      {preview.preview_type === 'image' && (
        <div
          className={`p-4 flex items-center justify-center overflow-auto ${maxHeightClass}`}
          style={{
            backgroundImage:
              'linear-gradient(45deg, #f3f4f6 25%, transparent 25%), linear-gradient(-45deg, #f3f4f6 25%, transparent 25%), linear-gradient(45deg, transparent 75%, #f3f4f6 75%), linear-gradient(-45deg, transparent 75%, #f3f4f6 75%)',
            backgroundSize: '18px 18px',
            backgroundPosition: '0 0, 0 9px, 9px -9px, -9px 0',
          }}
        >
          <img
            src={getConversionFileUrl(preview.file_path)}
            alt={preview.filename}
            style={{
              width: `${Math.round(zoom * 100)}%`,
              maxWidth: zoom <= 1 ? '100%' : 'none',
            }}
            className="object-contain rounded-lg shadow-sm bg-white/80"
          />
        </div>
      )}

      {preview.preview_type === 'pdf' && (
        <div
          ref={pdfScrollRef}
          onScroll={handlePdfScroll}
          className={`p-4 bg-[#E6E6E0] overflow-auto space-y-4 ${maxHeightClass}`}
        >
          {(preview.page_count || 0) > 0 ? (
            Array.from({ length: preview.page_count }).map((_, idx) => (
              <div
                key={`${preview.file_path}-p-${idx}`}
                data-pdf-page={idx + 1}
                className="flex flex-col items-center gap-1.5"
              >
                <img
                  src={getConversionPdfPageUrl(preview.file_path, idx)}
                  alt={`${preview.filename} page ${idx + 1}`}
                  loading={idx > 2 ? 'lazy' : 'eager'}
                  style={{
                    width: `${Math.round(zoom * 100)}%`,
                    maxWidth: zoom <= 1 ? '760px' : 'none',
                  }}
                  className="object-contain rounded-lg shadow-md border border-[#191A1D]/[0.1] bg-white"
                />
                {preview.page_count > 1 && (
                  <span className="text-[10px] font-mono text-[#5A5B63]">
                    Page {idx + 1} of {preview.page_count}
                  </span>
                )}
              </div>
            ))
          ) : (
            <div className="py-10 text-center text-xs text-[#85858D]">PDF contains 0 pages.</div>
          )}
        </div>
      )}

      {preview.preview_type === 'docx' && (
        <div className={`bg-[#E6E6E0] overflow-auto relative ${maxHeightClass}`}>
          <div ref={docxStyleRef} />
          {docxLoading && (
            <div className="p-8 flex items-center justify-center gap-2 text-xs text-[#5A5B63]">
              <RefreshCw size={14} className="animate-spin text-[#7770E8]" />
              <span>Rendering Word document pages...</span>
            </div>
          )}
          {docxRenderErr ? (
            <div className="p-6 text-xs text-rose-700 bg-rose-50 border border-rose-200 m-4 rounded-xl">
              Could not render Word page layout cleanly: {docxRenderErr}
            </div>
          ) : (
            <div
              ref={docxHostRef}
              className="tp-docx-host"
              style={{ zoom }}
            />
          )}
        </div>
      )}

      {preview.preview_type === 'text' && (
        <div className={`p-4 bg-[#FAFAFA] overflow-auto ${maxHeightClass}`}>
          <pre className="text-xs font-mono text-[#191A1D] whitespace-pre-wrap break-words leading-relaxed">
            <code>{preview.text_content || '(Empty text output)'}</code>
          </pre>
        </div>
      )}

      {preview.preview_type === 'table' && (
        <div className={`overflow-auto ${maxHeightClass}`}>
          {(preview.table_headers?.length || 0) === 0 && (preview.table_rows?.length || 0) === 0 ? (
            <div className="p-8 text-center text-xs text-[#85858D]">Table contains no rows.</div>
          ) : (
            <table className="w-full text-left border-collapse text-xs">
              <thead className="sticky top-0 bg-[#F5F5F2] border-b border-[#191A1D]/[0.1]">
                <tr>
                  <th className="px-2.5 py-2 font-mono text-[10px] text-[#85858D] border-r border-[#191A1D]/[0.06] w-10">
                    #
                  </th>
                  {(preview.table_headers || []).map((hdr, idx) => (
                    <th
                      key={`h-${idx}`}
                      className="px-3 py-2 font-semibold text-[#191A1D] border-r border-[#191A1D]/[0.06] whitespace-nowrap"
                    >
                      {hdr || `Col ${idx + 1}`}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-[#191A1D]/[0.06]">
                {(preview.table_rows || []).map((row, rIdx) => (
                  <tr key={`r-${rIdx}`} className="hover:bg-[#F5F5F2]/50">
                    <td className="px-2.5 py-1.5 font-mono text-[10px] text-[#85858D] border-r border-[#191A1D]/[0.05]">
                      {rIdx + 1}
                    </td>
                    {row.map((cell, cIdx) => (
                      <td
                        key={`c-${rIdx}-${cIdx}`}
                        className="px-3 py-1.5 font-mono text-[11px] text-[#32343A] border-r border-[#191A1D]/[0.05] max-w-[260px] truncate"
                        title={cell}
                      >
                        {cell}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {preview.preview_type === 'metadata' && (
        <div className="p-6 text-xs text-[#5A5B63] space-y-1.5">
          <div>
            <span className="font-semibold text-[#191A1D]">Format:</span>{' '}
            <span className="font-mono">{preview.extension || 'Binary'}</span>
          </div>
          <div>
            <span className="font-semibold text-[#191A1D]">MIME Type:</span>{' '}
            <span className="font-mono">{preview.mime_type}</span>
          </div>
        </div>
      )}
    </div>
  );
}
