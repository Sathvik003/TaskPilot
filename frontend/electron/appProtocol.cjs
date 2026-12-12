'use strict';
/**
 * app://taskpilot — serves the built interface (frontend/dist) in the installed app
 * (Phase 4 Step 6). Nothing is served over the network: no localhost, no dev server.
 *
 * - Read-only: GET and HEAD only.
 * - Only files inside the dist folder: the path is decoded once, normalised, and must stay
 *   below the dist folder (no "..", no drive letters, no backslashes, no NUL, no UNC).
 * - Every HTML document gets the production Content-Security-Policy as a response header.
 *   (webRequest.onHeadersReceived does not see custom-protocol responses, so the header is
 *   set here.)
 * - Paths without a file extension fall back to index.html (single-page app); a missing
 *   asset is a 404, never index.html.
 */
const fs = require('node:fs');
const path = require('node:path');
const { APP_HOST, APP_SCHEME } = require('./origins.cjs');

const CONTENT_TYPES = Object.freeze({
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.txt': 'text/plain; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.wasm': 'application/wasm',
});

/** Must run before app 'ready'. */
function registerAppScheme(protocol) {
  protocol.registerSchemesAsPrivileged([
    {
      scheme: APP_SCHEME,
      privileges: {
        standard: true, // real origin (app://taskpilot), relative URLs resolve normally
        secure: true, // treated like https (secure context)
        supportFetchAPI: true,
        codeCache: true,
        corsEnabled: false,
        allowServiceWorkers: false,
        bypassCSP: false,
        stream: false,
      },
    },
  ]);
}

/**
 * Maps a request URL to a file below distDir. Returns { file, contentType } or
 * { status } (400/404) when the request must not be served.
 */
function resolveAppAsset(distDir, requestUrl) {
  let url;
  try {
    url = new URL(requestUrl);
  } catch {
    return { status: 400 };
  }
  if (url.protocol !== `${APP_SCHEME}:` || url.hostname !== APP_HOST || url.port || url.username || url.password) {
    return { status: 404 };
  }
  let decoded;
  try {
    decoded = decodeURIComponent(url.pathname);
  } catch {
    return { status: 400 };
  }
  if (decoded.includes('\0') || decoded.includes('\\') || /(^|\/)\.\.(\/|$)/.test(decoded) || /^\/*[A-Za-z]:/.test(decoded)) {
    return { status: 400 };
  }
  let rel = path.posix.normalize(decoded).replace(/^\/+/, '');
  if (rel === '' || rel === '.') rel = 'index.html';
  if (!path.posix.extname(rel)) rel = 'index.html'; // client-side route
  const root = path.resolve(distDir);
  const file = path.resolve(root, ...rel.split('/'));
  const inside = path.relative(root, file);
  if (!inside || inside.startsWith('..') || path.isAbsolute(inside)) return { status: 400 };
  const contentType = CONTENT_TYPES[path.extname(file).toLowerCase()] || 'application/octet-stream';
  return { file, contentType };
}

function responseHeaders(contentType, csp) {
  const headers = {
    'Content-Type': contentType,
    'X-Content-Type-Options': 'nosniff',
    'Cache-Control': 'no-cache',
    'Referrer-Policy': 'no-referrer',
  };
  if (contentType.startsWith('text/html')) {
    headers['Content-Security-Policy'] = csp;
    headers['X-Frame-Options'] = 'DENY';
  }
  return headers;
}

function createAppProtocolHandler({ distDir, csp, readFile = fs.promises.readFile }) {
  if (!distDir || !csp) throw new Error('createAppProtocolHandler needs distDir and csp.');
  return async function handleAppRequest(request) {
    const method = String(request.method || 'GET').toUpperCase();
    if (method !== 'GET' && method !== 'HEAD') {
      return new Response('Method not allowed', { status: 405, headers: { Allow: 'GET, HEAD' } });
    }
    const resolved = resolveAppAsset(distDir, request.url);
    if (resolved.status) return new Response('Not found', { status: resolved.status === 400 ? 400 : 404 });
    let body;
    try {
      body = await readFile(resolved.file);
    } catch {
      return new Response('Not found', { status: 404 });
    }
    return new Response(method === 'HEAD' ? null : body, {
      status: 200,
      headers: responseHeaders(resolved.contentType, csp),
    });
  };
}

/** After app 'ready': serve app:// from distDir on the given session. */
function installAppProtocol(protocolApi, { distDir, csp }) {
  protocolApi.handle(APP_SCHEME, createAppProtocolHandler({ distDir, csp }));
}

module.exports = {
  CONTENT_TYPES,
  createAppProtocolHandler,
  installAppProtocol,
  registerAppScheme,
  resolveAppAsset,
};
