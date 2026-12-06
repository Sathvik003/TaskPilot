import { useCallback, useState } from 'react';
import { getConversionFileUrl, saveConvertedFileAs } from '../../services/conversionApi';

/**
 * Shared Save As + explicit overwrite confirmation workflow for converted outputs.
 * Supports Electron native Save dialog (if present), FastAPI Tkinter native dialog,
 * explicit overwrite confirmation when targeting an existing file, and browser download fallback.
 */
export function useSaveAsAction() {
  const [savingAs, setSavingAs] = useState(false);
  const [saveFeedback, setSaveFeedback] = useState(null);
  const [pendingOverwrite, setPendingOverwrite] = useState(null);

  const clearSaveFeedback = useCallback(() => {
    setSaveFeedback(null);
    setPendingOverwrite(null);
  }, []);

  const triggerBrowserDownload = useCallback((filePath) => {
    if (!filePath || typeof document === 'undefined') return;
    const url = getConversionFileUrl(filePath, { download: true });
    const link = document.createElement('a');
    link.href = url;
    const base = filePath.split(/[/\\]/).pop() || 'converted_file';
    link.setAttribute('download', base);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  }, []);

  const executeSaveAs = useCallback(
    async (sourceOutputPath, destinationPath = null, confirmOverwrite = false) => {
      if (!sourceOutputPath) return null;
      setSavingAs(true);
      setSaveFeedback(null);
      try {
        let resolvedDest = destinationPath;
        let forceOverwrite = confirmOverwrite;

        if (!resolvedDest && typeof window !== 'undefined' && window.electronAPI?.saveFileAs) {
          const picked = await window.electronAPI.saveFileAs(sourceOutputPath);
          if (!picked) {
            setSaveFeedback({ type: 'info', text: 'Save As cancelled.' });
            return null;
          }
          resolvedDest = picked;
          forceOverwrite = true;
        }

        const res = await saveConvertedFileAs({
          sourceOutputPath,
          destinationPath: resolvedDest,
          confirmOverwrite: forceOverwrite,
        });

        if (res.cancelled) {
          setPendingOverwrite(null);
          setSaveFeedback({ type: 'info', text: res.message || 'Save As cancelled.' });
          return res;
        }

        if (res.needs_confirmation && res.destination_path) {
          setPendingOverwrite({
            sourceOutputPath,
            destinationPath: res.destination_path,
            message: res.message,
          });
          return res;
        }

        setPendingOverwrite(null);
        if (res.saved) {
          setSaveFeedback({
            type: 'success',
            text: `Saved copy to ${res.destination_path} (original output remains intact).`,
          });
        }
        return res;
      } catch (err) {
        const msg = err?.message || 'Save As dialog failed.';
        if (
          msg.toLowerCase().includes('tkinter') ||
          msg.toLowerCase().includes('display') ||
          msg.toLowerCase().includes('gui')
        ) {
          triggerBrowserDownload(sourceOutputPath);
          setSaveFeedback({
            type: 'info',
            text: 'Opened browser download fallback for converted file.',
          });
        } else {
          setSaveFeedback({ type: 'error', text: msg });
        }
        return null;
      } finally {
        setSavingAs(false);
      }
    },
    [triggerBrowserDownload],
  );

  const confirmPendingOverwrite = useCallback(async () => {
    if (!pendingOverwrite) return null;
    const { sourceOutputPath, destinationPath } = pendingOverwrite;
    return executeSaveAs(sourceOutputPath, destinationPath, true);
  }, [executeSaveAs, pendingOverwrite]);

  const cancelPendingOverwrite = useCallback(() => {
    setPendingOverwrite(null);
  }, []);

  return {
    savingAs,
    saveFeedback,
    pendingOverwrite,
    executeSaveAs,
    confirmPendingOverwrite,
    cancelPendingOverwrite,
    triggerBrowserDownload,
    clearSaveFeedback,
  };
}
