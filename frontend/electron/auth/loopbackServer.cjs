'use strict';
/**
 * Single-use loopback listener for the desktop Google sign-in (RFC 8252 §7.3).
 *
 * - Binds to 127.0.0.1 only, on a random free port chosen by the OS.
 * - Accepts exactly one valid callback: GET /callback with the expected Host header
 *   (127.0.0.1:<port>) and the state value this app generated. The first callback that
 *   carries a state decides the outcome; the listener then closes for good.
 * - A wrong state fails the sign-in (fail closed); requests with a wrong Host, method or
 *   path are answered with an error and ignored (e.g. a browser asking for /favicon.ico).
 * - Times out (default 180 s) and can be cancelled.
 * The authorization code or onboarding token never leaves the main process, and nothing
 * here is logged.
 */
const nodeHttp = require('node:http');
const { safeEqual } = require('./pkce.cjs');

const LOOPBACK_HOST = '127.0.0.1';
const DEFAULT_TIMEOUT_MS = 180_000;
const TOKEN_RE = /^[A-Za-z0-9_-]{16,512}$/;
const ALLOWED_PARAMS = new Set(['code', 'state', 'onboarding_token', 'error']);

class AuthFlowError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'AuthFlowError';
    this.code = code;
  }
}

const MESSAGES = Object.freeze({
  timeout: 'Google sign-in timed out. Please try again.',
  cancelled: 'Google sign-in was cancelled. You can try again or use an email code instead.',
  state_mismatch: 'Google sign-in could not be verified (security check failed). Please try again.',
  google_failed: "Google sign-in couldn't be completed. Please try again.",
  invalid_callback: "Google sign-in returned an incomplete response. Please try again.",
  listener_failed: 'TaskPilot could not prepare the Google sign-in. Please try again.',
});

function page(title, body) {
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>${esc(title)}</title>
<style>body{font-family:system-ui,sans-serif;background:#F5F5F2;color:#191A1D;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
main{max-width:420px;padding:32px;background:#fff;border-radius:16px;box-shadow:0 2px 12px rgba(0,0,0,.08)}h1{font-size:18px}p{font-size:14px;color:#5A5B63}</style>
</head><body><main><h1>${esc(title)}</h1><p>${esc(body)}</p></main></body></html>`;
}

function respond(res, status, title, body) {
  const html = page(title, body);
  res.writeHead(status, {
    'Content-Type': 'text/html; charset=utf-8',
    'Content-Length': Buffer.byteLength(html),
    'Cache-Control': 'no-store',
    'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    Connection: 'close',
  });
  res.end(html);
}

/**
 * Starts the listener. Resolves once it is listening with
 *   { port, redirectUri, result, cancel }
 * where `result` resolves to { type: 'code', code } or { type: 'onboarding', onboardingToken }
 * and rejects with an AuthFlowError (timeout, cancelled, state_mismatch, google_failed,
 * invalid_callback).
 */
function startLoopbackCallback({ expectedState, timeoutMs = DEFAULT_TIMEOUT_MS, http = nodeHttp } = {}) {
  if (typeof expectedState !== 'string' || expectedState.length < 32) {
    return Promise.reject(new AuthFlowError('listener_failed', MESSAGES.listener_failed));
  }
  return new Promise((resolveStart, rejectStart) => {
    const sockets = new Set();
    let settled = false;
    let port = null;
    let timer = null;
    let resolveResult;
    let rejectResult;
    const result = new Promise((res, rej) => {
      resolveResult = res;
      rejectResult = rej;
    });
    result.catch(() => {}); // callers attach their own handler; avoid unhandled rejections

    const server = http.createServer((req, res) => {
      if (settled) {
        respond(res, 410, 'Sign-in link already used', 'This sign-in link has already been used. Return to TaskPilot.');
        return;
      }
      if (req.headers.host !== `${LOOPBACK_HOST}:${port}`) {
        respond(res, 400, 'Invalid request', 'This address only accepts the TaskPilot sign-in callback.');
        return;
      }
      if (req.method !== 'GET') {
        respond(res, 405, 'Invalid request', 'This address only accepts the TaskPilot sign-in callback.');
        return;
      }
      let url;
      try {
        url = new URL(req.url, `http://${LOOPBACK_HOST}:${port}`);
      } catch {
        respond(res, 400, 'Invalid request', 'This address only accepts the TaskPilot sign-in callback.');
        return;
      }
      if (url.pathname !== '/callback') {
        respond(res, 404, 'Not found', 'Return to TaskPilot to continue.');
        return;
      }

      const keys = [...url.searchParams.keys()];
      const state = url.searchParams.get('state');
      if (!state) {
        respond(res, 400, 'Invalid request', 'This sign-in response is incomplete. Return to TaskPilot and try again.');
        return; // not a real callback: keep waiting
      }
      // From here on the callback carries a state, so it decides the outcome (single use).
      if (!safeEqual(state, expectedState)) {
        respond(res, 400, 'Sign-in could not be verified', 'Return to TaskPilot and try again.');
        finish(new AuthFlowError('state_mismatch', MESSAGES.state_mismatch));
        return;
      }
      const duplicated = keys.length !== new Set(keys).size;
      const unknown = keys.some((k) => !ALLOWED_PARAMS.has(k));
      const error = url.searchParams.get('error');
      const code = url.searchParams.get('code');
      const onboardingToken = url.searchParams.get('onboarding_token');
      if (duplicated || unknown) {
        respond(res, 400, 'Sign-in failed', 'Return to TaskPilot and try again.');
        finish(new AuthFlowError('invalid_callback', MESSAGES.invalid_callback));
      } else if (error) {
        const cancelled = error === 'access_denied';
        respond(res, 200, cancelled ? 'Sign-in cancelled' : 'Sign-in failed', 'You can close this tab and return to TaskPilot.');
        finish(new AuthFlowError(cancelled ? 'cancelled' : 'google_failed', cancelled ? MESSAGES.cancelled : MESSAGES.google_failed));
      } else if (code && !onboardingToken && TOKEN_RE.test(code)) {
        respond(res, 200, 'Signed in to TaskPilot', 'You can close this tab and return to TaskPilot.');
        finish(null, { type: 'code', code });
      } else if (onboardingToken && !code && TOKEN_RE.test(onboardingToken)) {
        respond(res, 200, 'Almost done', 'Return to TaskPilot to finish creating your account.');
        finish(null, { type: 'onboarding', onboardingToken });
      } else {
        respond(res, 400, 'Sign-in failed', 'Return to TaskPilot and try again.');
        finish(new AuthFlowError('invalid_callback', MESSAGES.invalid_callback));
      }
    });

    server.on('connection', (socket) => {
      sockets.add(socket);
      socket.on('close', () => sockets.delete(socket));
    });

    function close() {
      if (timer) clearTimeout(timer);
      timer = null;
      try {
        server.close();
      } catch {
        // already closed
      }
      // Let the response that settled the flow flush, then drop any other connection.
      setTimeout(() => {
        for (const s of sockets) s.destroy();
      }, 250).unref?.();
    }

    function finish(err, value) {
      if (settled) return;
      settled = true;
      close();
      if (err) rejectResult(err);
      else resolveResult(value);
    }

    server.on('error', () => {
      if (port === null) {
        rejectStart(new AuthFlowError('listener_failed', MESSAGES.listener_failed));
        return;
      }
      finish(new AuthFlowError('listener_failed', MESSAGES.listener_failed));
    });

    server.listen({ port: 0, host: LOOPBACK_HOST, exclusive: true }, () => {
      const addr = server.address();
      if (!addr || typeof addr !== 'object' || addr.address !== LOOPBACK_HOST) {
        settled = true;
        server.close();
        rejectStart(new AuthFlowError('listener_failed', MESSAGES.listener_failed));
        return;
      }
      port = addr.port;
      timer = setTimeout(() => finish(new AuthFlowError('timeout', MESSAGES.timeout)), timeoutMs);
      timer.unref?.();
      resolveStart({
        port,
        redirectUri: `http://${LOOPBACK_HOST}:${port}/callback`,
        result,
        cancel: () => finish(new AuthFlowError('cancelled', MESSAGES.cancelled)),
        isClosed: () => settled,
      });
    });
  });
}

module.exports = { AuthFlowError, DEFAULT_TIMEOUT_MS, LOOPBACK_HOST, MESSAGES, startLoopbackCallback };
