'use strict';
/**
 * TaskPilot desktop (Phase 1D-1) runtime configuration.
 *
 * Everything here is non-secret: paths, the loopback port, the renderer URL and the
 * auth API origin.
 * The backend always binds to 127.0.0.1; the host is not configurable.
 */
const path = require('node:path');
const { parseAuthBaseUrl } = require('./auth/cloudClient.cjs');

const BACKEND_HOST = '127.0.0.1';
const DEFAULT_BACKEND_PORT = 8000;
const DEFAULT_RENDERER_URL = 'http://localhost:5173';
const LOOPBACK_HOSTNAMES = new Set(['localhost', '127.0.0.1', '[::1]']);

function parsePort(raw, fallback) {
  if (raw === undefined || raw === null || String(raw).trim() === '') return fallback;
  const text = String(raw).trim();
  if (!/^\d{1,5}$/.test(text)) throw new Error(`Invalid port: ${text}`);
  const port = Number(text);
  if (port < 1024 || port > 65535) throw new Error(`Port must be between 1024 and 65535 (got ${port}).`);
  return port;
}

/**
 * Phase 1D-1 loads the renderer from the local Vite dev server only. Remote URLs are
 * refused so the privileged preload bridge is never attached to remote content.
 */
function parseRendererUrl(raw) {
  let url;
  try {
    url = new URL(String(raw));
  } catch {
    throw new Error('TASKPILOT_RENDERER_URL is not a valid URL.');
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new Error('TASKPILOT_RENDERER_URL must use http or https.');
  }
  if (!LOOPBACK_HOSTNAMES.has(url.hostname)) {
    throw new Error('TASKPILOT_RENDERER_URL must point to this computer (localhost or 127.0.0.1).');
  }
  if (url.username || url.password) throw new Error('TASKPILOT_RENDERER_URL must not contain credentials.');
  return url.toString();
}

function resolveDesktopConfig(env = process.env, { electronDir = __dirname } = {}) {
  const frontendDir = path.resolve(electronDir, '..');
  const backendDir = path.resolve(env.TASKPILOT_BACKEND_DIR || path.join(frontendDir, '..', 'backend'));
  const python = path.resolve(env.TASKPILOT_PYTHON || path.join(backendDir, 'venv', 'Scripts', 'python.exe'));
  const port = parsePort(env.TASKPILOT_BACKEND_PORT, DEFAULT_BACKEND_PORT);
  const rendererUrl = parseRendererUrl(env.TASKPILOT_RENDERER_URL || DEFAULT_RENDERER_URL);
  const backendOrigin = `http://${BACKEND_HOST}:${port}`;
  // Phase 1D-2: where the cloud auth API lives. Development default: the local backend
  // (it mounts /api/auth). https is required for anything not on this computer.
  const authApiBase = parseAuthBaseUrl(env.TASKPILOT_AUTH_API_BASE || backendOrigin);
  return Object.freeze({
    frontendDir,
    backendDir,
    python,
    runnerScript: path.join(electronDir, 'python', 'run_backend.py'),
    preloadScript: path.join(electronDir, 'preload.cjs'),
    host: BACKEND_HOST,
    port,
    backendOrigin,
    authApiBase,
    rendererUrl,
    rendererOrigin: new URL(rendererUrl).origin,
  });
}

module.exports = {
  BACKEND_HOST,
  DEFAULT_BACKEND_PORT,
  DEFAULT_RENDERER_URL,
  parsePort,
  parseRendererUrl,
  resolveDesktopConfig,
};
