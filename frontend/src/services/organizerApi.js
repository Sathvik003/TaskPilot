/**
 * API service for TaskPilot File Organizer
 * Communicates with the FastAPI backend at http://127.0.0.1:8000
 * Supports scanning, duplicate detection, organization preview,
 * approval-based execution, duplicate quarantine, and transaction rollback.
 */

const API_BASE_URL =
  (typeof import.meta !== 'undefined' && import.meta.env?.VITE_API_BASE_URL) ||
  'http://127.0.0.1:8000';

let cachedAuthToken = null;
let inFlightTokenPromise = null;

/**
 * Clears the cached in-memory authorization token (e.g., on 401 or backend restart).
 */
export function invalidateAuthToken() {
  cachedAuthToken = null;
}

/**
 * Retrieves the ephemeral local authorization token from backend.
 * Caches in memory for the active session, deduplicates concurrent fetches,
 * and supports forced refresh when the backend restarts or rotates tokens.
 * @param {boolean} [forceRefresh=false]
 * @returns {Promise<string>} Ephemeral authorization token
 */
export async function getAuthToken(forceRefresh = false) {
  if (forceRefresh) {
    cachedAuthToken = null;
  }
  if (cachedAuthToken) {
    return cachedAuthToken;
  }
  if (inFlightTokenPromise) {
    return inFlightTokenPromise;
  }

  inFlightTokenPromise = (async () => {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(`${API_BASE_URL}/organizer/auth-token`, {
        method: 'GET',
        cache: 'no-store',
        headers: {
          'Content-Type': 'application/json',
        },
        signal: controller.signal,
      });
      clearTimeout(timeoutId);
      if (!response.ok) {
        throw new Error(`Failed to retrieve authorization token (${response.status})`);
      }
      const data = await response.json();
      if (!data || typeof data.token !== 'string' || !data.token.trim()) {
        throw new Error('Backend returned an invalid authorization token payload.');
      }
      cachedAuthToken = data.token.trim();
      return cachedAuthToken;
    } catch (err) {
      clearTimeout(timeoutId);
      cachedAuthToken = null;
      console.error('Error fetching TaskPilot authorization token:', err);
      throw err;
    } finally {
      inFlightTokenPromise = null;
    }
  })();

  return inFlightTokenPromise;
}

/**
 * Centralized authenticated fetch wrapper shared by File Organizer and File Converter.
 * Automatically attaches `X-TaskPilot-Token` and handles stale/expired tokens cleanly
 * by invalidating the cache, fetching the active token once, and retrying on HTTP 401.
 */
export async function authorizedFetch(
  url,
  { method = 'POST', headers = {}, body = undefined, timeoutMs = 0 } = {}
) {
  const executeAttempt = async (token) => {
    const controller = timeoutMs > 0 ? new AbortController() : null;
    const timeoutId =
      controller !== null ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const response = await fetch(url, {
        method,
        headers: {
          'Content-Type': 'application/json',
          ...headers,
          'X-TaskPilot-Token': token,
        },
        body,
        signal: controller ? controller.signal : undefined,
      });
      if (timeoutId !== null) clearTimeout(timeoutId);
      return response;
    } catch (err) {
      if (timeoutId !== null) clearTimeout(timeoutId);
      throw err;
    }
  };

  const initialToken = await getAuthToken(false);
  let response = await executeAttempt(initialToken);

  if (response.status === 401) {
    invalidateAuthToken();
    const refreshedToken = await getAuthToken(true);
    response = await executeAttempt(refreshedToken);
  }

  return response;
}

/**
 * Triggers native Windows folder picker dialog on the backend
 * @returns {Promise<{ selected: boolean, folder_path: string | null, folder_name: string | null, message: string }>}
 */
export async function openFolderPicker() {
  // Desktop app: the OS folder dialog runs in Electron (the installed backend has no tkinter).
  const desktopPick = typeof window !== 'undefined' ? window.electronAPI?.selectFolder : null;
  if (typeof desktopPick === 'function') {
    const folderPath = await desktopPick('organize');
    if (!folderPath) return { selected: false, folder_path: null, folder_name: null, message: 'No folder selected.' };
    const folderName = folderPath.split(/[\\/]/).filter(Boolean).pop() || folderPath;
    return { selected: true, folder_path: folderPath, folder_name: folderName, message: 'Folder selected.' };
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 120000);

  try {
    const response = await fetch(`${API_BASE_URL}/organizer/select-folder`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      const errorData = await response.json().catch(() => null);
      const detail = errorData?.detail || `Failed to open folder picker (${response.status})`;
      throw new Error(detail);
    }

    return await response.json();
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      throw new Error('Folder picker timed out. You can enter or paste a folder path directly into the input field.');
    }
    if (err.message && err.message.includes('Failed to fetch')) {
      throw new Error(
        'Unable to connect to the TaskPilot backend. Please ensure the server is running on port 8000.'
      );
    }
    throw err;
  }
}

/**
 * Fetches available user quick-access folders (Downloads, Documents, Desktop, etc.)
 * @returns {Promise<Array<{ id: string, name: string, path: string, exists: boolean }>>}
 */
export async function getQuickFolders() {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 10000);

  try {
    const response = await fetch(`${API_BASE_URL}/organizer/quick-folders`, {
      method: 'GET',
      headers: {
        'Content-Type': 'application/json',
      },
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      const errorData = await response.json().catch(() => null);
      const detail = errorData?.detail || `Failed to load quick folders (${response.status})`;
      throw new Error(detail);
    }

    const data = await response.json();
    return data.folders || [];
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.message && err.message.includes('Failed to fetch')) {
      throw new Error('Unable to connect to backend server.');
    }
    throw err;
  }
}

/**
 * Scans an explicitly selected folder in safe read-only mode.
 * Automatically computes extension categories, duplicate detection, and organization preview.
 * @param {Object} params
 * @param {string} params.folderPath - Absolute path to folder
 * @param {boolean} [params.includeSubfolders=true] - Whether to scan recursively
 * @param {boolean} [params.detectDuplicates=true] - Whether to run SHA-256 duplicate analysis
 * @param {boolean} [params.generatePlan=true] - Whether to compute organization preview
 * @returns {Promise<Object>} Scan results with summary, categories, files, duplicates, and plan
 */
export async function scanFolder({
  folderPath,
  includeSubfolders = true,
  detectDuplicates = true,
  generatePlan = true,
}) {
  if (!folderPath || typeof folderPath !== 'string' || !folderPath.trim()) {
    throw new Error('Please select a folder to scan.');
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 180000);

  try {
    const response = await fetch(`${API_BASE_URL}/organizer/scan`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        folder_path: folderPath.trim(),
        include_subfolders: Boolean(includeSubfolders),
        detect_duplicates: Boolean(detectDuplicates),
        generate_plan: Boolean(generatePlan),
      }),
      signal: controller.signal,
    });

    clearTimeout(timeoutId);

    if (!response.ok) {
      let detail = `Scan failed with status ${response.status}`;
      try {
        const errorData = await response.json();
        if (errorData?.detail) {
          if (typeof errorData.detail === 'string') {
            detail = errorData.detail;
          } else if (Array.isArray(errorData.detail)) {
            detail = errorData.detail.map((e) => e.msg || JSON.stringify(e)).join('; ');
          }
        }
      } catch {
        if (response.statusText) {
          detail = `${response.status} ${response.statusText}`;
        }
      }
      throw new Error(detail);
    }

    return await response.json();
  } catch (err) {
    clearTimeout(timeoutId);

    if (err.name === 'AbortError') {
      throw new Error(
        'Scanning timed out after 3 minutes. The folder may contain an exceptionally large number of files. Consider unchecking "Include Subfolders" for faster scanning.'
      );
    }
    if (err.message && err.message.includes('Failed to fetch')) {
      throw new Error('Unable to connect to TaskPilot backend at http://127.0.0.1:8000.');
    }
    throw err;
  }
}

/**
 * Starts a non-blocking background folder scan job for huge directories.
 */
export async function startScanJob({
  folderPath,
  includeSubfolders = true,
  detectDuplicates = true,
  generatePlan = true,
}) {
  if (!folderPath || typeof folderPath !== 'string' || !folderPath.trim()) {
    throw new Error('Please select a folder to scan.');
  }

  const response = await fetch(`${API_BASE_URL}/organizer/scan-jobs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      folder_path: folderPath.trim(),
      include_subfolders: Boolean(includeSubfolders),
      detect_duplicates: Boolean(detectDuplicates),
      generate_plan: Boolean(generatePlan),
    }),
  });

  if (!response.ok) {
    const err = await response.json().catch(() => null);
    const error = new Error(err?.detail || `Failed to start background scan (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return await response.json();
}

/**
 * Fetches live progress & result for a background scan job.
 */
export async function getScanJobStatus(jobId) {
  const response = await fetch(`${API_BASE_URL}/organizer/scan-jobs/${encodeURIComponent(jobId)}`, {
    method: 'GET',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to poll scan progress (${response.status})`);
  }
  return await response.json();
}

/**
 * Scans folder using background job + live progress polling, falling back to sync /scan if unavailable.
 */
export async function scanFolderWithProgress({
  folderPath,
  includeSubfolders = true,
  detectDuplicates = true,
  generatePlan = true,
  onProgress = null,
}) {
  let jobStart;
  try {
    jobStart = await startScanJob({
      folderPath,
      includeSubfolders,
      detectDuplicates,
      generatePlan,
    });
  } catch (err) {
    if (err?.status === 404) {
      return await scanFolder({ folderPath, includeSubfolders, detectDuplicates, generatePlan });
    }
    if (err.message && err.message.includes('Failed to fetch')) {
      throw new Error('Unable to connect to TaskPilot backend at http://127.0.0.1:8000.');
    }
    throw err;
  }

  while (true) {
    await new Promise((resolve) => setTimeout(resolve, 350));
    const status = await getScanJobStatus(jobStart.job_id);
    if (onProgress) {
      onProgress(status);
    }
    if (status.status === 'COMPLETED' && status.result) {
      return status.result;
    }
    if (status.status === 'FAILED') {
      throw new Error(status.error || 'Background scan failed.');
    }
  }
}

/**
 * Background Execution Jobs: Starts Normal Organization job (category moves ONLY; never touches duplicates/quarantine).
 */
export async function startNormalOrganizationJob({
  folderPath,
  approvedMoves = [],
}) {
  const response = await authorizedFetch(`${API_BASE_URL}/organizer/execute-jobs/organization`, {
    method: 'POST',
    body: JSON.stringify({
      folder_path: folderPath.trim(),
      approved_moves: approvedMoves,
    }),
  });

  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to start organization job (${response.status})`);
  }
  return await response.json();
}

/**
 * Background Execution Jobs: Starts Duplicate Review job (moves duplicates to Desktop\Duplicates).
 */
export async function startDuplicateReviewJob({
  folderPath,
  approvedDuplicates = [],
  reviewFolderName = 'Duplicates',
}) {
  const response = await authorizedFetch(`${API_BASE_URL}/organizer/execute-jobs/duplicate-review`, {
    method: 'POST',
    body: JSON.stringify({
      folder_path: folderPath.trim(),
      review_folder_name: reviewFolderName.trim(),
      approved_duplicates: approvedDuplicates,
    }),
  });

  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to start duplicate review job (${response.status})`);
  }
  return await response.json();
}

/**
 * Polls live status and progress metrics for a persistent background execution job.
 */
export async function getExecutionJobStatus(jobId) {
  const response = await fetch(`${API_BASE_URL}/organizer/execute-jobs/${encodeURIComponent(jobId)}`, {
    method: 'GET',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!response.ok) {
    const err = await response.json().catch(() => null);
    const error = new Error(err?.detail || `Failed to fetch execution job status (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return await response.json();
}

/**
 * Lists recent persistent background execution jobs for refresh recovery and audit.
 */
export async function listExecutionJobs(limit = 20) {
  const response = await fetch(`${API_BASE_URL}/organizer/execute-jobs?limit=${limit}`, {
    method: 'GET',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to list execution jobs (${response.status})`);
  }
  return await response.json();
}

/**
 * Safely resumes an interrupted or partially completed execution job.
 */
export async function resumeExecutionJob(jobId) {
  const response = await authorizedFetch(`${API_BASE_URL}/organizer/execute-jobs/${encodeURIComponent(jobId)}/resume`, {
    method: 'POST',
  });
  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to resume execution job (${response.status})`);
  }
  return await response.json();
}

/**
 * Polls an active execution job until it reaches a terminal state (no HTTP timeout).
 */
export async function pollExecutionJobUntilDone({
  jobId,
  onProgress = null,
  intervalMs = 450,
}) {
  while (true) {
    const jobStatus = await getExecutionJobStatus(jobId);
    if (onProgress) {
      onProgress(jobStatus);
    }
    if (jobStatus.status !== 'RUNNING') {
      return jobStatus;
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

/**
 * Starts Normal Organization in the background and polls live progress without timeout.
 */
export async function executeNormalOrganizationWithProgress({
  folderPath,
  approvedMoves = [],
  onJobStarted = null,
  onProgress = null,
}) {
  const jobStart = await startNormalOrganizationJob({ folderPath, approvedMoves });
  if (onJobStarted) {
    onJobStarted(jobStart);
  }
  return await pollExecutionJobUntilDone({
    jobId: jobStart.job_id,
    onProgress,
  });
}

/**
 * Starts Duplicate Review in the background and polls live progress without timeout.
 */
export async function executeDuplicateReviewWithProgress({
  folderPath,
  approvedDuplicates = [],
  reviewFolderName = 'Duplicates',
  onJobStarted = null,
  onProgress = null,
}) {
  const jobStart = await startDuplicateReviewJob({
    folderPath,
    approvedDuplicates,
    reviewFolderName,
  });
  if (onJobStarted) {
    onJobStarted(jobStart);
  }
  return await pollExecutionJobUntilDone({
    jobId: jobStart.job_id,
    onProgress,
  });
}

/**
 * Read-only preview of safe recovery options for legacy .TaskPilot_Quarantine files.
 */
export async function previewQuarantineRecovery({ sessionId }) {
  const response = await fetch(`${API_BASE_URL}/organizer/quarantine-recovery/preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId.trim() }),
  });
  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to preview quarantine recovery (${response.status})`);
  }
  return await response.json();
}

/**
 * Phase 3 (Legacy Sync): Executes approved file moves
 * @param {Object} params
 * @param {string} params.folderPath - Organization root
 * @param {Array<Object>} params.approvedMoves - Approved category moves
 * @param {Array<Object>} params.approvedQuarantines - Approved duplicate quarantines
 * @param {string} [params.quarantineFolderName='.TaskPilot_Quarantine']
 * @returns {Promise<Object>} ExecuteResponse
 */
export async function executePlan({
  folderPath,
  approvedMoves = [],
  approvedQuarantines = [],
  quarantineFolderName = '.TaskPilot_Quarantine',
  quarantineAllOverrideConfirmation = null,
}) {
  try {
    const response = await authorizedFetch(`${API_BASE_URL}/organizer/execute`, {
      method: 'POST',
      timeoutMs: 120000,
      body: JSON.stringify({
        folder_path: folderPath.trim(),
        approved_moves: approvedMoves,
        approved_quarantines: approvedQuarantines,
        quarantine_folder_name: quarantineFolderName,
        quarantine_all_override_confirmation: quarantineAllOverrideConfirmation,
      }),
    });

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Execution failed (${response.status})`);
    }

    return await response.json();
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new Error('Plan execution timed out after 120 seconds.');
    }
    throw err;
  }
}

/**
 * Starts a persistent, resumable background rollback job for a session (no HTTP timeout).
 */
export async function startRollbackJob({ sessionId }) {
  const response = await authorizedFetch(`${API_BASE_URL}/organizer/rollback-jobs`, {
    method: 'POST',
    body: JSON.stringify({
      session_id: sessionId.trim(),
    }),
  });

  if (!response.ok) {
    const err = await response.json().catch(() => null);
    throw new Error(err?.detail || `Failed to start rollback job (${response.status})`);
  }
  return await response.json();
}

/**
 * Starts a background rollback job and polls live progress until finished.
 */
export async function rollbackSessionWithProgress({
  sessionId,
  onJobStarted = null,
  onProgress = null,
}) {
  const jobStart = await startRollbackJob({ sessionId });
  if (onJobStarted) {
    onJobStarted(jobStart);
  }
  return await pollExecutionJobUntilDone({
    jobId: jobStart.job_id,
    onProgress,
  });
}

/**
 * Phase 3 (Legacy Sync): Rolls back an executed organization session
 * @param {Object} params
 * @param {string} params.sessionId
 * @returns {Promise<Object>} RollbackResponse
 */
export async function rollbackSession({ sessionId }) {
  try {
    const response = await authorizedFetch(`${API_BASE_URL}/organizer/rollback`, {
      method: 'POST',
      timeoutMs: 120000,
      body: JSON.stringify({
        session_id: sessionId.trim(),
      }),
    });

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Rollback failed (${response.status})`);
    }

    return await response.json();
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new Error('Session rollback timed out after 120 seconds.');
    }
    throw err;
  }
}

/**
 * Phase 3: Retrieves past organization sessions
 * @param {number} [limit=20]
 * @returns {Promise<Array<Object>>}
 */
export async function getSessionHistory(limit = 20) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 15000);

  try {
    const response = await fetch(`${API_BASE_URL}/organizer/sessions?limit=${limit}`, {
      method: 'GET',
      headers: { 'Content-Type': 'application/json' },
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Failed to fetch session history (${response.status})`);
    }

    const data = await response.json();
    return data.sessions || [];
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      throw new Error('Loading session history timed out. Please check backend connection.');
    }
    if (err.message && err.message.includes('Failed to fetch')) {
      throw new Error('Unable to connect to TaskPilot backend at http://127.0.0.1:8000.');
    }
    throw err;
  }
}

/**
 * Previews duplicate file moves to the review folder
 * @param {Object} params
 * @param {string} params.folderPath
 * @param {Array<Object>} params.selectedDuplicates
 * @param {string} [params.reviewFolderName='Duplicates']
 * @returns {Promise<Object>} DuplicateReviewPreviewResponse
 */
export async function previewDuplicateReviewPlan({
  folderPath,
  selectedDuplicates = [],
  reviewFolderName = 'Duplicates',
}) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 120000);

  try {
    const response = await fetch(`${API_BASE_URL}/organizer/review-duplicates/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        folder_path: folderPath.trim(),
        review_folder_name: reviewFolderName.trim(),
        selected_duplicates: selectedDuplicates,
      }),
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Failed to preview duplicate review plan (${response.status})`);
    }

    return await response.json();
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      throw new Error('Duplicate review preview timed out after 120 seconds.');
    }
    throw err;
  }
}

/**
 * Executes moving approved duplicate copies to the review folder
 * @param {Object} params
 * @param {string} params.folderPath
 * @param {Array<Object>} params.approvedDuplicates
 * @param {string} [params.reviewFolderName='Duplicates']
 * @returns {Promise<Object>} ExecuteResponse
 */
export async function executeDuplicateReviewPlan({
  folderPath,
  approvedDuplicates = [],
  reviewFolderName = 'Duplicates',
}) {
  try {
    const response = await authorizedFetch(`${API_BASE_URL}/organizer/review-duplicates/execute`, {
      method: 'POST',
      timeoutMs: 120000,
      body: JSON.stringify({
        folder_path: folderPath.trim(),
        review_folder_name: reviewFolderName.trim(),
        approved_duplicates: approvedDuplicates,
      }),
    });

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Failed to move duplicates to review folder (${response.status})`);
    }

    return await response.json();
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new Error('Duplicate review execution timed out after 120 seconds.');
    }
    throw err;
  }
}

/**
 * Previews empty files & empty folders moves to Desktop\Empty Section
 * @param {Object} params
 * @param {string} params.folderPath
 * @param {Array<Object>} params.selectedEmptyFiles
 * @param {Array<Object>} params.selectedEmptyFolders
 * @returns {Promise<Object>} EmptyReviewPreviewResponse
 */
export async function previewEmptyReviewPlan({
  folderPath,
  selectedEmptyFiles = [],
  selectedEmptyFolders = [],
}) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 60000);

  try {
    const response = await fetch(`${API_BASE_URL}/organizer/review-empty/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        folder_path: folderPath.trim(),
        selected_empty_files: selectedEmptyFiles,
        selected_empty_folders: selectedEmptyFolders,
      }),
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Failed to preview Empty Section moves (${response.status})`);
    }

    return await response.json();
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      throw new Error('Empty Section preview timed out after 60 seconds.');
    }
    throw err;
  }
}

/**
 * Executes moving approved empty files and empty folders to Desktop\Empty Section
 * @param {Object} params
 * @param {string} params.folderPath
 * @param {Array<Object>} params.approvedEmptyFiles
 * @param {Array<Object>} params.approvedEmptyFolders
 * @returns {Promise<Object>} ExecuteResponse
 */
export async function executeEmptyReviewPlan({
  folderPath,
  approvedEmptyFiles = [],
  approvedEmptyFolders = [],
}) {
  try {
    const response = await authorizedFetch(`${API_BASE_URL}/organizer/review-empty/execute`, {
      method: 'POST',
      timeoutMs: 120000,
      body: JSON.stringify({
        folder_path: folderPath.trim(),
        approved_empty_files: approvedEmptyFiles,
        approved_empty_folders: approvedEmptyFolders,
      }),
    });

    if (!response.ok) {
      const err = await response.json().catch(() => null);
      throw new Error(err?.detail || `Failed to move empty items to Desktop (${response.status})`);
    }

    return await response.json();
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new Error('Empty Section move timed out after 120 seconds.');
    }
    throw err;
  }
}

/**
 * Checks whether the local TaskPilot FastAPI backend is reachable.
 * @returns {Promise<boolean>}
 */
export async function checkBackendHealth() {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 3500);
  try {
    const response = await fetch(`${API_BASE_URL}/health`, {
      method: 'GET',
      cache: 'no-store',
      signal: controller.signal,
    });
    clearTimeout(timeoutId);
    if (!response.ok) {
      invalidateAuthToken();
    }
    return response.ok;
  } catch {
    clearTimeout(timeoutId);
    invalidateAuthToken();
    return false;
  }
}
