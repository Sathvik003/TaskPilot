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
const { APP_ORIGIN } = require('./origins.cjs');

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

/**
 * Phase 4: how the desktop app authenticates and where the Code Optimizer runs.
 *
 * production (packaged app): fixed here, never from the environment. Sign-in and the
 *   optimizer use the TaskPilot cloud API; the local backend only verifies tokens with the
 *   cloud's public keys (verify_only) and has no signing key and no AI key.
 * development (npm run desktop:dev): as before, the local backend issues tokens and runs the
 *   optimizer. TASKPILOT_DESKTOP_AUTH_MODE=verify_only (with TASKPILOT_AUTH_API_BASE pointing
 *   at a separate TaskPilot API) exercises the production path locally; the optimizer then
 *   uses that API too.
 */
// The `iss` of tokens issued by a development backend (and by the packaging test API). A
// production build uses its API origin instead: the cloud API's TASKPILOT_TOKEN_ISSUER is
// that same origin (see frontend/deployment.config.json).
const TOKEN_ISSUER = 'https://api.taskpilot.com';
// Reserved names that can never be a real deployment (the committed placeholders use .invalid).
const NON_PUBLIC_SUFFIXES = ['.invalid', '.test', '.example', '.localhost', '.local', '.internal'];

/** The production TaskPilot API origin baked into a production build: public https only. */
function parseProductionApiOrigin(raw) {
  let url;
  try {
    url = new URL(String(raw));
  } catch {
    throw new Error('A production build needs the TaskPilot API origin (see frontend/deployment.config.json).');
  }
  const host = url.hostname.toLowerCase();
  if (
    url.protocol !== 'https:'
    || url.origin !== String(raw)
    || url.username
    || url.password
    || !host.includes('.')
    || host === 'localhost'
    || /^[\d.]+$/.test(host)
    || host.startsWith('[')
    || NON_PUBLIC_SUFFIXES.some((suffix) => host.endsWith(suffix))
  ) {
    throw new Error('A production build needs a public https TaskPilot API origin (see frontend/deployment.config.json).');
  }
  return url.origin;
}
const DESKTOP_AUTH_MODES = new Set(['local', 'verify_only']);

function parseDesktopAuthMode(raw) {
  const mode = raw === undefined || raw === null || String(raw).trim() === '' ? 'local' : String(raw).trim().toLowerCase();
  if (!DESKTOP_AUTH_MODES.has(mode)) throw new Error('TASKPILOT_DESKTOP_AUTH_MODE must be "local" or "verify_only".');
  return mode;
}

/**
 * Phase 4 Step 6: the installed app.
 *
 * Everything that decides what runs and where it talks to is fixed here for a packaged
 * build; no environment variable can change the renderer URL, the API origin, the backend
 * executable or the port:
 *   renderer  app://taskpilot (built files from the app package, see appProtocol.cjs)
 *   backend   <resources>/backend/taskpilot-backend/taskpilot-backend[.exe] (PyInstaller)
 *   port      8000 on 127.0.0.1
 *   API       the production API origin baked in at build time (from
 *             frontend/deployment.config.json), verify-only; it is also the token issuer
 *   data      <local data base>/TaskPilot/data (see localDataBase: %LOCALAPPDATA% on Windows,
 *             ~/Library/Application Support on macOS, ~/.local/share on Linux), outside the
 *             install folder, so updates and uninstall never touch it.
 *
 * Build profile (baked into the app package at build time, never read from the
 * environment): "production" (the default) or "test". A test build is a separate
 * installer for automated end-to-end checks only: it talks to a fake TaskPilot API on
 * this computer (an http loopback origin) instead of the production API, and keeps all
 * of its data below one test folder (TASKPILOT_TEST_ROOT, honoured only by test builds).
 */
const PACKAGED_BACKEND_DIRNAME = 'taskpilot-backend';
const PACKAGED_BACKEND_EXE = 'taskpilot-backend.exe';
const SUPPORTED_PLATFORMS = new Set(['win32', 'darwin', 'linux']);

function checkPlatform(platform) {
  if (!SUPPORTED_PLATFORMS.has(platform)) throw new Error(`TaskPilot does not support this operating system (${platform}).`);
  return platform;
}

/** Name of the PyInstaller backend executable for this operating system. */
function packagedBackendExecutable(platform = process.platform) {
  return checkPlatform(platform) === 'win32' ? PACKAGED_BACKEND_EXE : 'taskpilot-backend';
}

/** The development backend's interpreter inside backend/venv for this operating system. */
function venvPython(backendDir, platform = process.platform) {
  return platform === 'win32'
    ? path.join(backendDir, 'venv', 'Scripts', 'python.exe')
    : path.join(backendDir, 'venv', 'bin', 'python');
}

/**
 * Per-user folder for TaskPilot's local data (history, conversion records, backups, key
 * cache), from the operating system's own folders, never from TASKPILOT_* variables:
 *   Windows  %LOCALAPPDATA% (the Local sibling of Roaming AppData)
 *   macOS    ~/Library/Application Support
 *   Linux    $XDG_DATA_HOME (when absolute) or ~/.local/share
 * <base>/TaskPilot/data is always outside the installed program, so updates and uninstall
 * never touch it.
 */
function localDataBase(platform, { appData, home, env = {} }) {
  checkPlatform(platform);
  if (platform === 'win32') return path.win32.join(path.win32.dirname(appData), 'Local');
  if (platform === 'darwin') return appData;
  const xdg = String(env.XDG_DATA_HOME || '').trim();
  return xdg && path.posix.isAbsolute(xdg) ? xdg : path.posix.join(home, '.local', 'share');
}
const BUILD_PROFILES = new Set(['production', 'test']);

function parseBuildInfo(raw) {
  const info = raw && typeof raw === 'object' ? raw : {};
  const profile = info.profile === undefined ? 'production' : info.profile;
  if (!BUILD_PROFILES.has(profile)) throw new Error('Invalid TaskPilot build profile.');
  if (profile === 'production') {
    const apiOrigin = parseProductionApiOrigin(info.apiOrigin);
    return Object.freeze({ profile, apiOrigin, tokenIssuer: apiOrigin });
  }
  // Test builds: loopback http only, so a test installer can never point at a real server.
  let url;
  try {
    url = new URL(String(info.apiOrigin));
  } catch {
    throw new Error('A test build needs a loopback apiOrigin.');
  }
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || !url.port || url.pathname !== '/' || url.search || url.username) {
    throw new Error('A test build needs an apiOrigin of the form http://127.0.0.1:<port>.');
  }
  return Object.freeze({ profile, apiOrigin: url.origin, tokenIssuer: TOKEN_ISSUER });
}

function resolvePackagedConfig(env, { electronDir, resourcesPath, localAppData, buildInfo, platform }) {
  if (!resourcesPath || !path.isAbsolute(resourcesPath)) throw new Error('The installed app has no resources folder.');
  const build = parseBuildInfo(buildInfo);
  let testRoot = null;
  if (build.profile === 'test') {
    const raw = String(env.TASKPILOT_TEST_ROOT || '').trim();
    if (!raw || !path.isAbsolute(raw)) throw new Error('A TaskPilot test build needs TASKPILOT_TEST_ROOT (an absolute folder).');
    testRoot = path.resolve(raw);
  }
  const localBase = testRoot ? path.join(testRoot, 'LocalAppData') : localAppData;
  if (!localBase || !path.isAbsolute(localBase)) throw new Error('Cannot find the local application data folder.');
  const frontendDir = path.resolve(electronDir, '..');
  const backendDir = path.join(resourcesPath, 'backend', PACKAGED_BACKEND_DIRNAME);
  const port = DEFAULT_BACKEND_PORT;
  const backendOrigin = `http://${BACKEND_HOST}:${port}`;
  const authApiBase = build.apiOrigin;
  const dataDir = path.join(localBase, 'TaskPilot', 'data');
  return Object.freeze({
    profile: 'production',
    buildProfile: build.profile,
    platform,
    packaged: true,
    desktopAuthMode: 'verify_only',
    tokenIssuer: build.tokenIssuer,
    jwksUrl: `${authApiBase}/api/auth/jwks`,
    optimizerMode: 'remote',
    frontendDir,
    distDir: path.join(frontendDir, 'dist'),
    backendDir,
    backendKind: 'frozen',
    backendExecutable: path.join(backendDir, packagedBackendExecutable(platform)),
    python: null,
    runnerScript: null,
    preloadScript: path.join(electronDir, 'preload.cjs'),
    host: BACKEND_HOST,
    port,
    backendOrigin,
    authApiBase,
    rendererUrl: `${APP_ORIGIN}/index.html`,
    rendererOrigin: APP_ORIGIN,
    localAppData: localBase,
    dataDir,
    testRoot,
    userDataDir: testRoot ? path.join(testRoot, 'RoamingAppData', 'TaskPilot') : null,
  });
}

function resolveDesktopConfig(
  env = process.env,
  { electronDir = __dirname, packaged = false, resourcesPath = null, localAppData = null, buildInfo = null, platform = process.platform } = {},
) {
  checkPlatform(platform);
  if (packaged === true) return resolvePackagedConfig(env, { electronDir, resourcesPath, localAppData, buildInfo, platform });
  const frontendDir = path.resolve(electronDir, '..');
  const backendDir = path.resolve(env.TASKPILOT_BACKEND_DIR || path.join(frontendDir, '..', 'backend'));
  const python = path.resolve(env.TASKPILOT_PYTHON || venvPython(backendDir, platform));
  const port = parsePort(env.TASKPILOT_BACKEND_PORT, DEFAULT_BACKEND_PORT);
  const rendererUrl = parseRendererUrl(env.TASKPILOT_RENDERER_URL || DEFAULT_RENDERER_URL);
  const backendOrigin = `http://${BACKEND_HOST}:${port}`;
  // Phase 1D-2: where the cloud auth API lives. Development default: the local backend
  // (it mounts /api/auth). https is required for anything not on this computer.
  const authApiBase = parseAuthBaseUrl(env.TASKPILOT_AUTH_API_BASE || backendOrigin);
  const desktopAuthMode = parseDesktopAuthMode(env.TASKPILOT_DESKTOP_AUTH_MODE);
  if (desktopAuthMode === 'verify_only' && authApiBase === backendOrigin) {
    throw new Error('verify_only needs TASKPILOT_AUTH_API_BASE to point at a TaskPilot API other than the local backend.');
  }
  return Object.freeze({
    profile: 'development',
    buildProfile: 'development',
    platform,
    packaged: false,
    desktopAuthMode,
    tokenIssuer: TOKEN_ISSUER,
    jwksUrl: `${authApiBase}/api/auth/jwks`,
    // Where the Code Optimizer runs: the cloud API (main process, desktop access token) in
    // verify_only mode, the local backend's /optimize otherwise.
    optimizerMode: desktopAuthMode === 'verify_only' ? 'remote' : 'local',
    frontendDir,
    distDir: null,
    backendDir,
    backendKind: 'python',
    backendExecutable: null,
    python,
    runnerScript: path.join(electronDir, 'python', 'run_backend.py'),
    preloadScript: path.join(electronDir, 'preload.cjs'),
    host: BACKEND_HOST,
    port,
    backendOrigin,
    authApiBase,
    rendererUrl,
    rendererOrigin: new URL(rendererUrl).origin,
    localAppData: null,
    dataDir: null, // development keeps the existing backend-folder databases
    testRoot: null,
    userDataDir: null,
  });
}

module.exports = {
  BACKEND_HOST,
  DEFAULT_BACKEND_PORT,
  DEFAULT_RENDERER_URL,
  PACKAGED_BACKEND_EXE,
  SUPPORTED_PLATFORMS,
  localDataBase,
  packagedBackendExecutable,
  venvPython,
  parseBuildInfo,
  parseProductionApiOrigin,
  TOKEN_ISSUER,
  parseDesktopAuthMode,
  parsePort,
  parseRendererUrl,
  resolveDesktopConfig,
};
