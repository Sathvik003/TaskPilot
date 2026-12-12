'use strict';
/**
 * Window and session hardening for the TaskPilot desktop app (Phase 1D-1).
 *
 * - Renderer: contextIsolation + sandbox, no Node.js integration, no <webview>.
 * - Navigation: only within the app's own origin. Everything else is blocked.
 * - New windows: always denied. Approved HTTPS destinations open in the system browser.
 * - Permissions: denied, except clipboard write from the app itself (copy path).
 * - Content-Security-Policy added to the app's documents.
 */

const { APP_ORIGIN, hasOrigin, urlOrigin } = require('./origins.cjs');

/** Explicitly approved external HTTPS destinations (exact origins). Empty in Phase 1D-1. */
const APPROVED_EXTERNAL_ORIGINS = Object.freeze([]);

/** Google sign-in needs the system-browser bridge from Phase 1D-2; until then it is blocked. */
const GOOGLE_SIGNIN_HOSTS = new Set(['accounts.google.com']);

const ALLOWED_PERMISSIONS = new Set(['clipboard-sanitized-write']);

function secureWebPreferences(preloadPath) {
  return {
    preload: preloadPath,
    contextIsolation: true,
    sandbox: true,
    nodeIntegration: false,
    nodeIntegrationInWorker: false,
    nodeIntegrationInSubFrames: false,
    webSecurity: true,
    allowRunningInsecureContent: false,
    webviewTag: false,
    experimentalFeatures: false,
    navigateOnDragDrop: false,
    spellcheck: false,
  };
}

function originOf(url) {
  return urlOrigin(url); // app://taskpilot aware (Node's URL gives "null" for app:)
}

/** 'allow' | 'google-signin' | 'deny' for a main-window navigation. */
function classifyNavigation(url, { rendererOrigin }) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return 'deny';
  }
  if (hasOrigin(url, rendererOrigin)) return 'allow';
  if (parsed.protocol === 'https:' && GOOGLE_SIGNIN_HOSTS.has(parsed.hostname)) return 'google-signin';
  return 'deny';
}

function isApprovedExternalUrl(url, approvedOrigins = APPROVED_EXTERNAL_ORIGINS) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
  return approvedOrigins.includes(parsed.origin);
}

function buildContentSecurityPolicy({ rendererOrigin, backendOrigin }) {
  if (rendererOrigin === APP_ORIGIN) return buildProductionContentSecurityPolicy({ backendOrigin });
  const hmr = rendererOrigin.replace(/^http/, 'ws'); // Vite hot reload (dev server)
  return [
    "default-src 'self'",
    // 'unsafe-inline' scripts: required by the Vite dev server's React refresh preamble.
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    `img-src 'self' data: blob: ${backendOrigin}`,
    `media-src 'self' blob: ${backendOrigin}`,
    `connect-src 'self' ${backendOrigin} ${hmr}`,
    `frame-src 'self' blob: ${backendOrigin}`,
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join('; ');
}

/**
 * Phase 4 Step 6: the installed app (app://taskpilot). No inline or eval'd script, no dev
 * server, no websocket. The page talks only to its own origin and the local backend (the
 * TaskPilot API is called by the main process, never by the page). Inline styles stay
 * allowed: React style attributes and the converter's document preview use them.
 */
function buildProductionContentSecurityPolicy({ backendOrigin }) {
  return [
    "default-src 'self'",
    "script-src 'self'",
    "script-src-attr 'none'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    `img-src 'self' data: blob: ${backendOrigin}`,
    `media-src 'self' blob: ${backendOrigin}`,
    `connect-src 'self' ${backendOrigin}`,
    `frame-src 'self' blob: ${backendOrigin}`,
    "worker-src 'self' blob:",
    "manifest-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join('; ');
}

function isPermissionAllowed(permission, requestingUrl, rendererOrigin) {
  return ALLOWED_PERMISSIONS.has(permission) && originOf(requestingUrl) === rendererOrigin;
}

/** Session-wide rules: permissions and CSP on the app's own documents. */
function applySessionSecurity(session, { rendererOrigin, backendOrigin }) {
  session.setPermissionRequestHandler((_wc, permission, callback, details) => {
    callback(isPermissionAllowed(permission, details && details.requestingUrl, rendererOrigin));
  });
  session.setPermissionCheckHandler((_wc, permission, requestingOrigin) =>
    isPermissionAllowed(permission, requestingOrigin, rendererOrigin),
  );
  const csp = buildContentSecurityPolicy({ rendererOrigin, backendOrigin });
  // app:// responses never reach webRequest: the protocol handler sets the CSP itself.
  if (rendererOrigin === APP_ORIGIN) return csp;
  session.webRequest.onHeadersReceived({ urls: [`${rendererOrigin}/*`] }, (details, callback) => {
    if (details.resourceType !== 'mainFrame' && details.resourceType !== 'subFrame') {
      callback({});
      return;
    }
    callback({ responseHeaders: { ...details.responseHeaders, 'Content-Security-Policy': [csp] } });
  });
  return csp;
}

/**
 * Per-webContents rules. `hooks.openExternal(url)` opens approved links in the system
 * browser; `hooks.onBlocked(kind, url)` reports a blocked navigation (no URL logging of
 * query strings is needed by callers).
 */
function hardenWebContents(contents, { rendererOrigin, approvedExternalOrigins = APPROVED_EXTERNAL_ORIGINS }, hooks = {}) {
  const block = (event, url) => {
    const kind = classifyNavigation(url, { rendererOrigin });
    if (kind === 'allow') return;
    event.preventDefault();
    if (hooks.onBlocked) hooks.onBlocked(kind, url);
  };
  contents.on('will-navigate', block);
  contents.on('will-redirect', block);
  contents.on('will-attach-webview', (event) => event.preventDefault());
  contents.setWindowOpenHandler(({ url }) => {
    if (isApprovedExternalUrl(url, approvedExternalOrigins) && hooks.openExternal) {
      hooks.openExternal(url);
    } else if (hooks.onBlocked) {
      hooks.onBlocked('new-window', url);
    }
    return { action: 'deny' };
  });
}

module.exports = {
  APPROVED_EXTERNAL_ORIGINS,
  applySessionSecurity,
  buildContentSecurityPolicy,
  buildProductionContentSecurityPolicy,
  classifyNavigation,
  hardenWebContents,
  isApprovedExternalUrl,
  isPermissionAllowed,
  secureWebPreferences,
};
