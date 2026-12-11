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
export async function optimizeCode({ code, language = 'Auto Detect', context = '', cloud = false }) {
  // Phase 3: in cloud mode the TaskPilot service runs the optimizer for the signed-in web
  // session (/api/optimize, cookie + CSRF); desktop keeps the local /optimize endpoint.
  const url = cloud ? `${AUTH_API_BASE}/api/optimize` : `${API_BASE_URL}/optimize`;
  const serviceName = cloud ? 'the TaskPilot service' : `TaskPilot backend at ${API_BASE_URL}`;
  // Client-side pre-validation
  if (typeof code !== 'string' || !code.trim()) {
    throw new Error('Code cannot be empty. Please paste or enter code to optimize.');
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 65000); // 65s timeout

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
