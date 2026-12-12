/**
 * API service for TaskPilot Code Optimizer
 * Communicates with the FastAPI backend at http://127.0.0.1:8000
 */

import { AUTH_API_BASE, csrfHeaders } from './authApi';

const API_BASE_URL =
  (typeof import.meta !== 'undefined' && import.meta.env?.VITE_API_BASE_URL) ||
  'http://127.0.0.1:8000';

/**
 * Sends code to the FastAPI /optimize endpoint
 * @param {Object} payload
 * @param {string} payload.code - Source code to optimize
 * @param {string} [payload.language] - Programming language (e.g., 'JavaScript', 'Python')
 * @param {string} [payload.context] - Optional user context
 * @returns {Promise<Object>} Backend response with optimized_code, changes, warnings, etc.
 */
/** Error from the desktop bridge, with the HTTP-like status and retry hint for the UI. */
export class OptimizerServiceError extends Error {
  constructor(message, { status = 0, retryAfterSeconds = null, isNetworkError = false } = {}) {
    super(message);
    this.name = 'OptimizerServiceError';
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
    this.isNetworkError = isNetworkError;
  }
}

/** Returns the result (remote mode), or null when the page should use the local backend. */
async function optimizeThroughDesktopBridge({ code, language, context }) {
  const bridge = typeof window !== 'undefined' ? window.electronAPI?.optimizer : null;
  if (!bridge || typeof bridge.run !== 'function') return null;
  let reply;
  try {
    reply = await bridge.run({ code, language: language || 'Auto Detect', context: context || '' });
  } catch {
    throw new OptimizerServiceError('TaskPilot could not start the optimization. Please try again.');
  }
  if (!reply || reply.mode !== 'remote') return null;
  if (reply.ok && reply.data && typeof reply.data.optimized_code === 'string') return reply.data;
  const err = reply.error || {};
  let message = typeof err.message === 'string' && err.message ? err.message : 'The code could not be optimized. Please try again.';
  if (err.status === 429 && err.retryAfterSeconds) message = `${message} (try again in ${err.retryAfterSeconds}s)`;
  throw new OptimizerServiceError(message, {
    status: Number(err.status) || 0,
    retryAfterSeconds: err.retryAfterSeconds || null,
    isNetworkError: Boolean(err.isNetworkError),
  });
}

export async function optimizeCode({ code, language = 'Auto Detect', context = '', cloud = false }) {
  // Phase 3: in cloud mode the TaskPilot service runs the optimizer for the signed-in web
  // session (/api/optimize, cookie + CSRF); desktop keeps the local /optimize endpoint.
  const url = cloud ? `${AUTH_API_BASE}/api/optimize` : `${API_BASE_URL}/optimize`;
  const serviceName = cloud ? 'the TaskPilot service' : `TaskPilot backend at ${API_BASE_URL}`;
  // Client-side pre-validation
  if (typeof code !== 'string' || !code.trim()) {
    throw new Error('Code cannot be empty. Please paste or enter code to optimize.');
  }

  // Phase 4: in the installed desktop app the Electron main process runs the request
  // against the TaskPilot service with the signed-in session (the page never holds a
  // token). In development the bridge answers mode 'local' and the local backend is used.
  if (!cloud) {
    const remote = await optimizeThroughDesktopBridge({ code, language, context });
    if (remote) return remote;
  }

  const controller = new AbortController();
  // 110 s: a sleeping free-tier API wakes in about a minute, and the web host's proxy
  // allows 120 s per request.
  const timeoutId = setTimeout(() => controller.abort(), 110000);

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(cloud ? csrfHeaders() : {}),
      },
      ...(cloud ? { credentials: 'include', cache: 'no-store' } : {}),
      body: JSON.stringify({
        code,
        language: language || 'Auto Detect',
        context: context || '',
      }),
      signal: controller.signal,
    });

    clearTimeout(timeoutId);

    if (!response.ok) {
      let detail = `Server error ${response.status} (${response.statusText})`;
      try {
        const errorData = await response.json();
        if (errorData?.detail) {
          if (typeof errorData.detail === 'string') {
            detail = errorData.detail;
          } else if (Array.isArray(errorData.detail)) {
            // Format FastAPI Pydantic validation errors nicely
            detail = errorData.detail
              .map((err) => {
                const field = err.loc ? err.loc.slice(1).join('.') : 'field';
                return `${field}: ${err.msg || 'invalid value'}`;
              })
              .join('; ');
          } else {
            detail = JSON.stringify(errorData.detail);
          }
        }
      } catch {
        // Response was not JSON
      }
      throw new Error(detail);
    }

    const data = await response.json();

    // Validate expected structure from the backend
    if (!data || typeof data !== 'object') {
      throw new Error('Invalid response received from the backend: expected JSON object.');
    }

    if (data.optimized_code === undefined && data.original_code === undefined) {
      throw new Error('Invalid backend response: missing optimized_code or original_code fields.');
    }

    return data;
  } catch (err) {
    clearTimeout(timeoutId);

    // Provide friendly, actionable errors based on failure type
    if (err.name === 'AbortError') {
      throw new Error(
        `Request timed out. ${cloud ? 'The TaskPilot service' : `The backend at ${API_BASE_URL}`} took longer than 65 seconds to respond.`
      );
    }

    // Network connection errors (e.g. backend offline, refused connection)
    if (
      err.name === 'TypeError' ||
      (err.message &&
        (err.message.includes('fetch') ||
          err.message.includes('NetworkError') ||
          err.message.includes('Failed to fetch') ||
          err.message.includes('Load failed')))
    ) {
      throw new Error(
        cloud
          ? `Unable to reach ${serviceName}. Check your connection and try again.`
          : `Backend Offline: Unable to reach ${serviceName}. ` +
              'Please verify that your FastAPI server is running (e.g., uvicorn main:app --reload).'
      );
    }

    throw err;
  }
}
