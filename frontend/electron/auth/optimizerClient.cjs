'use strict';
/**
 * Phase 4: the desktop Code Optimizer in production calls the TaskPilot cloud API
 * (POST /api/optimize) from the Electron MAIN process, with the desktop access token.
 * The renderer only sends the code and receives the result; it never sees a token, and
 * no AI provider key exists on the user's computer.
 *
 * Errors reuse the auth client's classes so AuthManager's refresh-and-retry rules apply:
 * - CloudNetworkError: no answer, timeout, or a gateway error (502/504);
 * - CloudHttpError: the API answered with an error (401 -> refresh and retry once;
 *   429 -> retryAfterSeconds; 503 -> the AI provider is unavailable; 4xx -> detail).
 * Redirects are never followed; nothing is logged; messages never contain tokens or code.
 */
const { CloudHttpError, CloudNetworkError, parseAuthBaseUrl } = require('./cloudClient.cjs');

// A sleeping free-tier API wakes in about a minute; the AI answer follows.
const DEFAULT_TIMEOUT_MS = 110_000;
const GATEWAY_STATUSES = new Set([502, 504]);
const LIMITS = Object.freeze({ code: 500_000, language: 64, context: 20_000 });
const MAX_LIST_ITEMS = 100;
const MAX_ITEM_CHARS = 2_000;

const MESSAGES = Object.freeze({
  unreachable: "Can't reach the TaskPilot service. Check your internet connection and try again.",
  timeout: 'The TaskPilot service took too long to respond. Please try again.',
  rateLimited: 'Too many optimization requests. Please wait a moment and try again.',
  unavailable: 'The code optimizer is temporarily unavailable. Please try again later.',
  badResponse: 'The TaskPilot service returned an unexpected response. Please try again.',
  tooLarge: 'This code is too large to optimize in one request.',
  generic: 'The code could not be optimized. Please try again.',
});

class OptimizerInputError extends Error {
  constructor(message) {
    super(message);
    this.name = 'OptimizerInputError';
  }
}

/** Validates and copies the renderer's request field by field. */
function validateOptimizeInput(value) {
  const v = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  const code = typeof v.code === 'string' ? v.code : '';
  if (!code.trim()) throw new OptimizerInputError('Code cannot be empty. Please paste or enter code to optimize.');
  if (code.length > LIMITS.code) throw new OptimizerInputError(MESSAGES.tooLarge);
  const language = typeof v.language === 'string' && v.language.trim() ? v.language.trim() : 'Auto Detect';
  if (language.length > LIMITS.language) throw new OptimizerInputError('Invalid language.');
  const context = typeof v.context === 'string' ? v.context : '';
  if (context.length > LIMITS.context) throw new OptimizerInputError('The context note is too long.');
  return { code, language, context };
}

const text = (value, max) => (typeof value === 'string' ? value.slice(0, max) : '');
const textList = (value) =>
  Array.isArray(value) ? value.filter((s) => typeof s === 'string').slice(0, MAX_LIST_ITEMS).map((s) => s.slice(0, MAX_ITEM_CHARS)) : [];

/** Keeps only the documented response fields (nothing else from the server reaches the page). */
function sanitizeResult(payload) {
  if (!payload || typeof payload !== 'object' || typeof payload.optimized_code !== 'string') return null;
  return {
    message: text(payload.message, 500),
    language: text(payload.language, LIMITS.language),
    original_code: text(payload.original_code, LIMITS.code),
    context: text(payload.context, LIMITS.context),
    optimized_code: text(payload.optimized_code, LIMITS.code * 2),
    changes: textList(payload.changes),
    warnings: textList(payload.warnings),
    summary: text(payload.summary, 5_000),
  };
}

function detailOf(payload, status) {
  const detail = payload && payload.detail;
  if (status === 429) return MESSAGES.rateLimited;
  if (status === 413) return MESSAGES.tooLarge;
  if (status === 503) return MESSAGES.unavailable;
  if (status >= 500) return MESSAGES.generic;
  if (typeof detail === 'string' && detail.trim()) return detail.trim().slice(0, 300);
  if (Array.isArray(detail) && detail[0] && typeof detail[0].msg === 'string') return detail[0].msg.slice(0, 300);
  return MESSAGES.generic;
}

function createOptimizerClient({ baseUrl, fetchImpl = globalThis.fetch, timeoutMs = DEFAULT_TIMEOUT_MS, userAgent = 'TaskPilot-Desktop' }) {
  const origin = parseAuthBaseUrl(baseUrl);
  if (typeof fetchImpl !== 'function') throw new Error('fetch is not available in this Electron build.');

  async function optimize(input, bearer) {
    const body = validateOptimizeInput(input);
    if (typeof bearer !== 'string' || !bearer || /[\r\n]/.test(bearer)) {
      throw new CloudHttpError('Your session has ended. Please sign in again.', { status: 401 });
    }
    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
    let response;
    try {
      response = await fetchImpl(`${origin}/api/optimize`, {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
          'User-Agent': userAgent,
          Authorization: `Bearer ${bearer}`,
        },
        body: JSON.stringify(body),
        redirect: 'error',
        cache: 'no-store',
        credentials: 'omit',
        signal: controller.signal,
      });
    } catch {
      throw new CloudNetworkError(timedOut ? MESSAGES.timeout : MESSAGES.unreachable);
    } finally {
      clearTimeout(timer);
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    if (GATEWAY_STATUSES.has(response.status)) throw new CloudNetworkError(MESSAGES.unreachable);
    if (!response.ok) {
      const retry = Number.parseInt(response.headers?.get?.('Retry-After') || '', 10);
      throw new CloudHttpError(detailOf(payload, response.status), {
        status: response.status,
        retryAfterSeconds: Number.isFinite(retry) && retry > 0 ? retry : null,
      });
    }
    const result = sanitizeResult(payload);
    if (!result) throw new CloudHttpError(MESSAGES.badResponse, { status: 502 });
    return result;
  }

  return Object.freeze({ origin, optimize });
}

module.exports = { LIMITS, MESSAGES, OptimizerInputError, createOptimizerClient, sanitizeResult, validateOptimizeInput };
