/**
 * API client for TaskPilot File Converter (/conversion/*).
 * Kept cleanly separate from organizerApi execution/rollback endpoints while reusing getAuthToken().
 */

import { authorizedFetch } from './organizerApi.js';

const API_BASE_URL =
  (typeof import.meta !== 'undefined' && import.meta.env?.VITE_API_BASE_URL) ||
  'http://127.0.0.1:8000';

export async function getConversionCapabilities() {
  const res = await fetch(`${API_BASE_URL}/conversion/capabilities`);
  if (!res.ok) {
    throw new Error(`Failed to fetch conversion capabilities (${res.status})`);
  }
  return res.json();
}

export async function selectConversionFiles() {
  const res = await fetch(`${API_BASE_URL}/conversion/select-files`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to open file picker (${res.status})`);
  }
  return res.json();
}

export async function selectConversionDestination() {
  // Desktop app: the OS folder dialog runs in Electron (the installed backend has no tkinter).
  const desktopPick = typeof window !== 'undefined' ? window.electronAPI?.selectFolder : null;
  if (typeof desktopPick === 'function') {
    const folderPath = await desktopPick('destination');
    return folderPath
      ? { selected: true, destination_path: folderPath, message: 'Destination selected.' }
      : { selected: false, destination_path: null, message: 'No folder selected.' };
  }
  const res = await fetch(`${API_BASE_URL}/conversion/select-destination`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to open folder picker (${res.status})`);
  }
  return res.json();
}

export async function getClipboardConversionFiles() {
  const res = await fetch(`${API_BASE_URL}/conversion/clipboard-files`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    return { selected: false, files: [], message: 'Clipboard file inspection failed.' };
  }
  return res.json();
}

export async function inspectConversionFiles(filePaths = []) {
  const res = await fetch(`${API_BASE_URL}/conversion/inspect`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ file_paths: filePaths }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to inspect selected files (${res.status})`);
  }
  return res.json();
}

export async function startConversionJob({
  filePaths,
  targetFormat,
  destinationDir = null,
  conversionMode = null,
}) {
  const res = await authorizedFetch(`${API_BASE_URL}/conversion/jobs`, {
    method: 'POST',
    body: JSON.stringify({
      file_paths: filePaths,
      target_format: targetFormat,
      destination_dir: destinationDir || null,
      conversion_mode: conversionMode || null,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to start conversion job (${res.status})`);
  }
  return res.json();
}

export async function getConversionJobStatus(jobId) {
  const res = await fetch(`${API_BASE_URL}/conversion/jobs/${encodeURIComponent(jobId)}`);
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to fetch conversion progress (${res.status})`);
  }
  return res.json();
}

export async function pollConversionJobUntilDone({
  jobId,
  onProgress,
  intervalMs = 450,
}) {
  let latest = null;
  while (true) {
    latest = await getConversionJobStatus(jobId);
    onProgress?.(latest);
    if (!['QUEUED', 'PROCESSING'].includes(latest.status)) {
      return latest;
    }
    await new Promise((r) => setTimeout(r, intervalMs));
  }
}

export async function cancelConversionJob(jobId) {
  const res = await authorizedFetch(`${API_BASE_URL}/conversion/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to cancel conversion (${res.status})`);
  }
  return res.json();
}

export async function listConversionHistory(limit = 50) {
  const res = await fetch(`${API_BASE_URL}/conversion/history?limit=${limit}`);
  if (!res.ok) {
    throw new Error(`Failed to fetch conversion history (${res.status})`);
  }
  return res.json();
}

export async function openConversionOutputFolder(folderOrFilePath) {
  const res = await authorizedFetch(`${API_BASE_URL}/conversion/open-folder`, {
    method: 'POST',
    body: JSON.stringify({ folder_or_file_path: folderOrFilePath }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to open output folder (${res.status})`);
  }
  return res.json();
}

export async function getConversionPreview(filePath) {
  const params = new URLSearchParams({ path: filePath });
  const res = await fetch(`${API_BASE_URL}/conversion/preview?${params.toString()}`);
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Failed to load file preview (${res.status})`);
  }
  return res.json();
}

export function getConversionFileUrl(filePath, { download = false } = {}) {
  const params = new URLSearchParams({ path: filePath });
  if (download) {
    params.set('download', '1');
  }
  return `${API_BASE_URL}/conversion/file?${params.toString()}`;
}

export function getConversionPdfPageUrl(filePath, pageIndex = 0) {
  const params = new URLSearchParams({
    path: filePath,
    page: String(Math.max(0, pageIndex)),
  });
  return `${API_BASE_URL}/conversion/pdf-page?${params.toString()}`;
}

export async function saveConvertedFileAs({
  sourceOutputPath,
  destinationPath = null,
  confirmOverwrite = false,
}) {
  const res = await authorizedFetch(`${API_BASE_URL}/conversion/save-as`, {
    method: 'POST',
    body: JSON.stringify({
      source_output_path: sourceOutputPath,
      destination_path: destinationPath || null,
      confirm_overwrite: Boolean(confirmOverwrite),
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail || `Save As failed (${res.status})`);
  }
  return res.json();
}
