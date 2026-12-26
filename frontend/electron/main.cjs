'use strict';
/**
 * TaskPilot desktop shell — Electron main process (Phase 1D-1).
 *
 * Startup:  single-instance lock → security rules → port check → start the local backend
 *           (127.0.0.1, no reload) → wait for a healthy backend → open the window.
 * Quit:     every quit goes through runQuitFlow(): the backend is never stopped while a
 *           job or file-changing request is running, and the user is asked whenever that
 *           cannot be confirmed.
 * Sign-in:  (Phase 1D-2) electron/auth/ — the session manager lives in this process; the
 *           window only sees status through window.electronAPI.auth.
 * Installed app: (Phase 4 Step 6) the interface is served from the app package over
 *           app://taskpilot (appProtocol.cjs) and the backend is the bundled PyInstaller
 *           build; config.cjs fixes every address and path for a packaged build.
 */
const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, clipboard, dialog, ipcMain, protocol, safeStorage, session, shell } = require('electron');

const { localDataBase, resolveDesktopConfig } = require('./config.cjs');
const { BackendSupervisor, createBackendSpec } = require('./backendSupervisor.cjs');
const { installAppProtocol, registerAppScheme } = require('./appProtocol.cjs');
const { runQuitFlow } = require('./shutdownCoordinator.cjs');
const { createRequestTracker } = require('./requestTracker.cjs');
const {
  APPROVED_EXTERNAL_ORIGINS,
  applySessionSecurity,
  buildContentSecurityPolicy,
  hardenWebContents,
  isApprovedExternalUrl,
  secureWebPreferences,
} = require('./windowSecurity.cjs');
const { createIpcHandlers, createSenderValidator, registerIpcHandlers } = require('./ipcHandlers.cjs');
const { AuthManager } = require('./auth/authManager.cjs');
const { forwardAuthStatus, registerAuthIpc } = require('./auth/authIpc.cjs');
const { createCloudClient } = require('./auth/cloudClient.cjs');
const { createOptimizerClient } = require('./auth/optimizerClient.cjs');
const { registerOptimizerIpc } = require('./auth/optimizerIpc.cjs');
const { createSecureStore } = require('./auth/secureStore.cjs');
const { attachLocalApiIdentity } = require('./auth/localApiIdentity.cjs');

app.setName('TaskPilot');
app.enableSandbox();
// app:// must be registered as a privileged (standard, secure) scheme before 'ready'.
registerAppScheme(protocol);

/** Build profile baked into the installed app's package.json (never from the environment). */
function readBuildInfo() {
  if (!app.isPackaged) return null;
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'package.json'), 'utf8'));
    return pkg.taskpilotBuild || null;
  } catch {
    return null;
  }
}

// Resolved before anything else: a test build moves its user-data folder (and therefore the
// single-instance lock) below its test folder.
let config = null;
let configError = null;
try {
  config = resolveDesktopConfig(process.env, {
    packaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    // The per-user data folder from the operating system's own folders (Windows: the Local
    // sibling of Roaming AppData; macOS: Application Support; Linux: ~/.local/share).
    localAppData: localDataBase(process.platform, {
      appData: app.getPath('appData'),
      home: app.getPath('home'),
      env: process.env,
    }),
    buildInfo: readBuildInfo(),
  });
} catch (err) {
  configError = err;
}
if (config && config.userDataDir) app.setPath('userData', config.userDataDir);
if (config && config.packaged) {
  if (process.platform === 'win32') app.setAppUserModelId('com.taskpilot.desktop');
  if (config.buildProfile === 'production' && (app.commandLine.hasSwitch('remote-debugging-port') || app.commandLine.hasSwitch('remote-debugging-pipe'))) {
    // The installed app never runs with a debugging endpoint open.
    app.exit(1);
  }
}

if (!app.requestSingleInstanceLock()) {
  // Another TaskPilot window already owns the backend: never start a second one.
  app.quit();
  return;
}

let mainWindow = null;
let supervisor = null;
let requestTracker = null;
let authManager = null;
let quitState = 'idle'; // idle | running | done
let logStream = null;
const baseTitle = 'TaskPilot';

const log = (...args) => console.log('[taskpilot-desktop]', ...args);

function openBackendLog() {
  const dir = path.join(app.getPath('userData'), 'logs');
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, 'backend.log');
  if (fs.existsSync(file)) fs.renameSync(file, path.join(dir, 'backend.previous.log'));
  logStream = fs.createWriteStream(file, { flags: 'w' });
  return file;
}

function fatal(title, message, detail) {
  dialog.showErrorBox(title, detail ? `${message}\n\n${detail}` : message);
  quitState = 'done';
  app.exit(1);
}

async function isRendererReachable(url, timeoutMs = 15_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(url, { cache: 'no-store' });
      if (resp.ok) return true;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  return false;
}

/** Message box attached to the window when there is one (the window may already be gone). */
function showMessage(options) {
  return mainWindow && !mainWindow.isDestroyed()
    ? dialog.showMessageBox(mainWindow, options)
    : dialog.showMessageBox(options);
}

// ── Native dialogs used by the quit flow ─────────────────────────────────
const quitUi = {
  async askActiveWork({ activeJobs, activeRequests, kinds, inflight }) {
    const what = describeWork({ activeJobs, activeRequests, kinds, inflight });
    const { response } = await showMessage({
      type: 'warning',
      title: 'TaskPilot is still working',
      message: 'A file operation is still running.',
      detail:
        `Running: ${what}.\n\nClosing now could interrupt it. ` +
        'TaskPilot can close automatically as soon as it finishes.',
      buttons: ['Close when finished', 'Keep TaskPilot open'],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
    });
    return response === 0 ? 'wait' : 'cancel';
  },
  async unverifiedBeforeShutdown() {
    const { response } = await showMessage({
      type: 'warning',
      title: 'Shutdown safety cannot be verified',
      message: 'TaskPilot cannot verify that it is safe to close.',
      detail:
        'The local backend did not answer the safety check, so TaskPilot cannot tell whether an organize, ' +
        'duplicate review, rollback or conversion is in progress. The backend has been left running.\n\n' +
        'Recommended: keep TaskPilot open and try again in a moment.',
      buttons: ['Keep TaskPilot open (recommended)', 'Check again', 'Emergency stop…'],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
    return ['keep-open', 'retry', 'emergency'][response] || 'keep-open';
  },
  async unverifiedDuringShutdown() {
    const { response } = await showMessage({
      type: 'warning',
      title: 'Shutdown safety cannot be verified',
      message: 'TaskPilot is closing, but cannot verify that no file operation is still running.',
      detail:
        'The backend stopped answering the safety check while it was finishing its work. It is still ' +
        'running and is NOT being stopped. New file changes are paused.\n\n' +
        'Recommended: keep waiting. TaskPilot closes by itself once the backend has finished.',
      buttons: ['Keep waiting (recommended)', 'Emergency stop…'],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
    return response === 1 ? 'emergency' : 'wait';
  },
  async confirmEmergencyStop() {
    const { response } = await showMessage({
      type: 'error',
      title: 'Emergency stop',
      message: 'Stop the TaskPilot backend immediately?',
      detail:
        'Use this only if the backend is frozen. TaskPilot cannot verify whether a file operation is running. ' +
        'If one is, stopping now can leave it half-finished: some files may already be moved or copied and ' +
        'others not.\n\nIf that happens, start TaskPilot again and use Scan History & Rollback or Quarantine / ' +
        'Recovery to review and undo the operation. Only the backend that TaskPilot started is stopped.',
      buttons: ['Cancel', 'Stop the backend now'],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
    return response === 1;
  },
  async confirmStopIdleBackend() {
    const { response } = await showMessage({
      type: 'question',
      title: 'Backend is slow to close',
      message: 'The TaskPilot backend has confirmed that nothing is running, but it has not exited yet.',
      detail:
        'No file operation, job or file-changing request is active, so stopping it now is safe. ' +
        'Only the backend that TaskPilot started is affected.',
      buttons: ['Keep waiting', 'Stop it now'],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
    return response === 1 ? 'stop' : 'wait';
  },
  async shutdownNotAccepted() {
    await showMessage({
      type: 'info',
      title: 'TaskPilot stays open',
      message: 'The backend did not accept the request to close, so TaskPilot stays open.',
      detail: 'It is running normally. Try closing TaskPilot again in a moment.',
      buttons: ['OK'],
      noLink: true,
    });
  },
  notifyWaiting(activity) {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.setTitle(activity ? `${baseTitle} — closing when ${describeWork(activity)} finishes…` : baseTitle);
    }
  },
};

function describeWork({ activeJobs = 0, activeRequests = 0, kinds = [], inflight = 0 }) {
  const parts = [];
  if (activeJobs) parts.push(`${activeJobs} background job(s)${kinds.length ? ` (${kinds.join(', ')})` : ''}`);
  const requests = Math.max(activeRequests || 0, inflight || 0);
  if (requests) parts.push(`${requests} file request(s) still being processed`);
  return parts.length ? parts.join(' and ') : 'the current operation';
}

// ── Startup ──────────────────────────────────────────────────────────────
async function startBackend() {
  const portState = await supervisor.checkPort();
  if (portState === 'free') {
    await supervisor.start();
    return;
  }
  if (portState === 'taskpilot' && config.packaged) {
    // The installed app only ever uses the backend it started itself: a backend started some
    // other way may run a different (e.g. development, token-issuing) configuration.
    const err = new Error(
      `Another TaskPilot backend is already running on ${supervisor.origin}, so the installed app cannot start its own. ` +
        'Close the other TaskPilot (or the manually started backend) and start TaskPilot again.',
    );
    err.code = 'PORT_IN_USE';
    throw err;
  }
  if (portState === 'taskpilot') {
    const { response } = await dialog.showMessageBox({
      type: 'question',
      title: 'TaskPilot backend already running',
      message: `A TaskPilot backend is already running on ${supervisor.origin}.`,
      detail:
        'It was probably started manually (for example with uvicorn). TaskPilot can use it, ' +
        'but will not stop it when you close the app. To let the app manage the backend, stop it and start TaskPilot again.',
      buttons: ['Use the running backend', 'Quit'],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
    });
    if (response !== 0) {
      quitState = 'done';
      app.exit(0);
      return;
    }
    await supervisor.attachExternal();
    return;
  }
  const err = new Error(
    `Port ${config.port} on 127.0.0.1 is already used by another program, so the TaskPilot backend cannot start. ` +
      'TaskPilot will not stop that program. Close it (or free the port) and start TaskPilot again.',
  );
  err.code = 'PORT_IN_USE';
  throw err;
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 680,
    show: false,
    title: baseTitle,
    backgroundColor: '#F5F5F2',
    autoHideMenuBar: true,
    webPreferences: { ...secureWebPreferences(config.preloadScript), devTools: config.buildProfile !== 'production' },
  });
  mainWindow.once('ready-to-show', () => mainWindow.show());
  mainWindow.on('page-title-updated', (event) => event.preventDefault());
  mainWindow.on('close', (event) => {
    if (quitState !== 'done') {
      event.preventDefault();
      app.quit(); // routed through the safe quit flow below
    }
  });
  mainWindow.on('closed', () => {
    mainWindow = null;
    // A window closed by the page itself (window.close()) is destroyed without a 'close'
    // event. Never leave a hidden app with a running backend: go through the safe quit flow.
    if (quitState === 'idle') app.quit();
  });
  mainWindow.loadURL(config.rendererUrl);
}

async function onBlockedNavigation(kind) {
  if (kind === 'google-signin' && mainWindow && !mainWindow.isDestroyed()) {
    // Google pages never load inside the TaskPilot window (RFC 8252: native apps use the
    // system browser). The sign-in button opens the browser through electron/auth/.
    await dialog.showMessageBox(mainWindow, {
      type: 'info',
      title: 'Google sign-in',
      message: 'Google sign-in opens in your web browser.',
      detail: 'Use the "Continue with Google" button on the sign-in screen; TaskPilot will open Google in your browser and finish signing you in here.',
      buttons: ['OK'],
      noLink: true,
    });
  } else {
    log(`blocked ${kind}`);
  }
}

async function main() {
  // Phase 4: a packaged app always runs the production profile (fixed API, verify-only backend).
  if (configError || !config) {
    fatal('TaskPilot cannot start', configError ? configError.message : 'Configuration missing.');
    return;
  }

  applySessionSecurity(session.defaultSession, config);
  if (config.packaged) {
    installAppProtocol(protocol, { distDir: config.distDir, csp: buildContentSecurityPolicy(config) });
  }
  app.on('web-contents-created', (_event, contents) => {
    hardenWebContents(
      contents,
      { rendererOrigin: config.rendererOrigin, approvedExternalOrigins: APPROVED_EXTERNAL_ORIGINS },
      {
        openExternal: (url) => {
          if (isApprovedExternalUrl(url, APPROVED_EXTERNAL_ORIGINS)) shell.openExternal(url);
        },
        onBlocked: (kind) => onBlockedNavigation(kind),
      },
    );
  });

  const logFile = openBackendLog();
  supervisor = new BackendSupervisor({
    spec: createBackendSpec(config),
    port: config.port,
    logStream,
  });
  supervisor.on('unexpected-exit', async ({ code }) => {
    if (quitState !== 'idle') return;
    const { response } = await dialog.showMessageBox({
      type: 'error',
      title: 'TaskPilot backend stopped',
      message: `The TaskPilot backend stopped unexpectedly (exit code ${code ?? 'unknown'}).`,
      detail: `Details are in ${logFile}.`,
      buttons: ['Restart TaskPilot', 'Quit'],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
    });
    quitState = 'done';
    if (response === 0) app.relaunch();
    app.exit(0);
  });

  try {
    await startBackend();
  } catch (err) {
    fatal('TaskPilot backend could not start', err.message, err.logTail ? `Last backend output:\n${err.logTail.slice(-1500)}` : `Log: ${logFile}`);
    return;
  }
  if (quitState === 'done') return;

  if (!config.packaged && !(await isRendererReachable(config.rendererUrl))) {
    // Nothing is running in the backend yet, so stopping it here is safe.
    await supervisor.requestShutdown({ timeoutMs: 10_000 });
    fatal(
      'TaskPilot window could not load',
      `The TaskPilot interface is not available at ${config.rendererUrl}.`,
      'Start the desktop app with "npm run desktop:dev" (it starts the interface automatically).',
    );
    return;
  }

  requestTracker = createRequestTracker({ backendOrigin: config.backendOrigin });
  requestTracker.attach(session.defaultSession);

  const isTrustedSender = createSenderValidator({ getMainWindow: () => mainWindow, rendererOrigin: config.rendererOrigin });
  registerIpcHandlers({
    ipcMain,
    isTrustedSender,
    handlers: createIpcHandlers({ dialog, shell, clipboard, fs, getMainWindow: () => mainWindow }),
    onRejected: (name) => log(`rejected IPC "${name}" from an untrusted sender`),
  });

  startAuth(isTrustedSender);

  createWindow();
  log(`ready (${config.buildProfile}): backend ${supervisor.mode} at ${config.backendOrigin}, window ${config.rendererOrigin}`);
}

/** Phase 1D-2: desktop sign-in. Secrets stay in this process (see electron/auth/). */
function startAuth(isTrustedSender) {
  const cloud = createCloudClient({ baseUrl: config.authApiBase, userAgent: `TaskPilot-Desktop/${app.getVersion()}` });
  const googleStartPrefix = `${cloud.origin}/api/auth/google/start?`;
  authManager = new AuthManager({
    cloud,
    store: createSecureStore({ safeStorage, filePath: path.join(app.getPath('userData'), 'auth', 'session.enc') }),
    openExternal: async (url) => {
      // Only the auth API's own Google start address is ever opened, in the system browser.
      if (typeof url !== 'string' || !url.startsWith(googleStartPrefix)) throw new Error('Refusing to open an unexpected URL.');
      await shell.openExternal(url);
    },
    log: (msg) => log(`auth: ${msg}`),
    // Offline leases must carry the configured issuer (production: the API origin).
    issuer: config.tokenIssuer,
  });
  registerAuthIpc({
    ipcMain,
    isTrustedSender,
    manager: authManager,
    onRejected: (name) => log(`rejected IPC "${name}" from an untrusted sender`),
  });
  forwardAuthStatus({ manager: authManager, getMainWindow: () => mainWindow, rendererOrigin: config.rendererOrigin });
  // Phase 4: the Code Optimizer. Remote (production): this process calls the TaskPilot API with
  // the desktop access token; the page never sees it. Local (development): the page keeps
  // using the local backend's /optimize.
  registerOptimizerIpc({
    ipcMain,
    isTrustedSender,
    mode: config.optimizerMode,
    manager: authManager,
    client:
      config.optimizerMode === 'remote'
        ? createOptimizerClient({ baseUrl: config.authApiBase, userAgent: `TaskPilot-Desktop/${app.getVersion()}` })
        : null,
    onRejected: (name) => log(`rejected IPC "${name}" from an untrusted sender`),
  });
  // Phase 2A: local records are owned by the signed-in user. The main process adds the
  // credential to the window's requests to the local backend; the page never sees it.
  attachLocalApiIdentity({
    session: session.defaultSession,
    backendOrigin: config.backendOrigin,
    getMainWebContentsId: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow.webContents.id : null),
    getCredential: () => authManager.localApiCredential(),
  });
  authManager.init().catch(() => log('auth: initialisation failed'));
}

app.on('second-instance', () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  }
});

app.on('before-quit', (event) => {
  if (quitState === 'done') return;
  event.preventDefault();
  if (quitState === 'running' || !supervisor) {
    if (!supervisor) {
      quitState = 'done';
      app.quit();
    }
    return;
  }
  quitState = 'running';
  runQuitFlow({ supervisor, requestTracker, ui: quitUi })
    .then((result) => {
      if (result === 'quit') {
        quitState = 'done';
        if (authManager) authManager.shutdown();
        if (logStream) logStream.end();
        app.quit();
      } else {
        quitState = 'idle';
        if (!mainWindow) createWindow(); // the user chose to keep TaskPilot open
      }
    })
    .catch((err) => {
      log('quit flow failed:', err && err.message);
      quitState = 'idle';
      if (!mainWindow) createWindow();
    });
});

app.on('window-all-closed', () => {
  // Quitting is handled by the window "close" handler and the safe quit flow.
});

app.whenReady().then(main);
