'use strict';
/**
 * TaskPilot desktop backend supervisor (Phase 1D-1).
 *
 * Starts the existing FastAPI backend (through electron/python/run_backend.py) on
 * 127.0.0.1, waits for it to be healthy, answers "is a job running?" and stops it
 * gracefully. It never terminates a process it did not start: a port conflict is
 * reported, never "fixed" by killing whatever owns the port.
 */
const { EventEmitter } = require('node:events');
const childProcess = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const readline = require('node:readline');

const CONTROL_PREFIX = '@@TASKPILOT_CONTROL@@';
const TASKPILOT_IDENTITY = 'TaskPilot backend is running!';
const LOG_TAIL_LINES = 40;

class BackendError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.name = 'BackendError';
    this.code = code;
    Object.assign(this, details);
  }
}

/** Command used to launch the real backend. The port travels in the environment. */
/**
 * Phase 4 Step 6: the installed app's backend (PyInstaller one-folder build) gets a clean
 * environment, not the user's: only the Windows variables it needs to find the user's own
 * folders and system paths. Nothing inherited (PYTHON*, TASKPILOT_*, proxy, key or
 * database variables) can reconfigure it; every TaskPilot setting is fixed below.
 */
const PACKAGED_ENV_ALLOWLIST = Object.freeze([
  'SystemRoot', 'SystemDrive', 'windir', 'ComSpec', 'PATHEXT', 'OS',
  'TEMP', 'TMP', 'USERPROFILE', 'USERNAME', 'USERDOMAIN', 'COMPUTERNAME', 'HOMEDRIVE', 'HOMEPATH',
  'APPDATA', 'LOCALAPPDATA', 'PUBLIC', 'ProgramData', 'ALLUSERSPROFILE',
  'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432', 'CommonProgramFiles', 'CommonProgramFiles(x86)',
  'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE',
  'OneDrive', 'OneDriveConsumer', 'OneDriveCommercial',
]);

/** macOS and Linux equivalent: the user's home, locale and temporary folder only. */
const PACKAGED_POSIX_ENV_ALLOWLIST = Object.freeze([
  'HOME', 'USER', 'LOGNAME', 'SHELL', 'TMPDIR', 'LANG', 'LC_ALL', 'LC_CTYPE',
  'XDG_RUNTIME_DIR', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
]);
// Fixed search path for helper programs the converter may use (LibreOffice, Tesseract);
// never the user's PATH.
const PACKAGED_POSIX_PATH = '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:/snap/bin';

/**
 * The desktop backend is always the local one: local SQLite databases and this computer's
 * files. Applied last to every backend Electron starts (development and installed), so no
 * inherited variable and no backend/.env (python-dotenv never overrides a variable that is
 * already set) can switch it to the cloud service or a remote database.
 */
const DESKTOP_PINNED_ENV = Object.freeze({
  TASKPILOT_RUNTIME_MODE: 'desktop',
  DATABASE_URL: '',
  TASKPILOT_DB_MIGRATIONS: 'auto',
});

function packagedBaseEnv(baseEnv, platform = process.platform) {
  if (platform !== 'win32') return packagedPosixBaseEnv(baseEnv);
  const wanted = new Map(PACKAGED_ENV_ALLOWLIST.map((k) => [k.toUpperCase(), k]));
  const env = {};
  for (const [key, value] of Object.entries(baseEnv || {})) {
    const name = wanted.get(key.toUpperCase());
    if (name && typeof value === 'string' && value) env[name] = value;
  }
  const systemRoot = env.SystemRoot || env.windir || 'C:\\Windows';
  env.PATH = `${systemRoot}\\System32;${systemRoot}`; // never the user's PATH
  return env;
}

function packagedPosixBaseEnv(baseEnv) {
  const env = {};
  for (const key of PACKAGED_POSIX_ENV_ALLOWLIST) {
    const value = baseEnv ? baseEnv[key] : undefined;
    if (typeof value === 'string' && value) env[key] = value;
  }
  env.PATH = PACKAGED_POSIX_PATH;
  return env;
}

function createBackendSpec(config, baseEnv = process.env) {
  return config.backendKind === 'frozen' ? createFrozenBackendSpec(config, baseEnv) : createPythonBackendSpec(config, baseEnv);
}

function createFrozenBackendSpec(config, baseEnv = process.env) {
  if (!config.dataDir) throw new Error('The installed backend needs a data folder.');
  const env = packagedBaseEnv(baseEnv, config.platform || process.platform);
  if (config.localAppData) env.LOCALAPPDATA = config.localAppData; // test builds: below the test folder
  return {
    // Frozen interpreter: no command-line options, no script argument (the runner is built in).
    command: config.backendExecutable,
    args: [],
    cwd: config.backendDir,
    env: {
      ...env,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
      TASKPILOT_RUNTIME_MODE: 'desktop',
      TASKPILOT_ENV: 'production',
      TASKPILOT_BACKEND_PORT: String(config.port),
      TASKPILOT_LOCAL_AUTHZ: 'enforce',
      // The window's origin is the only browser origin the backend accepts; the Host header
      // must be this computer's loopback name.
      CORS_ALLOWED_ORIGINS: config.rendererOrigin,
      TRUSTED_HOSTS: '127.0.0.1,localhost',
      // Local data lives outside the install folder.
      TASKPILOT_DB_PATH: path.join(config.dataDir, 'taskpilot_history.db'),
      TASKPILOT_CONVERSION_DB_PATH: path.join(config.dataDir, 'taskpilot_conversions.db'),
      TASKPILOT_LOCAL_BACKUP_DIR: path.join(config.dataDir, 'backups'),
      ...desktopAuthEnv(config),
      ...DESKTOP_PINNED_ENV,
    },
    missingCode: 'BACKEND_MISSING',
  };
}

function createPythonBackendSpec(config, baseEnv = process.env) {
  return {
    command: config.python,
    // -I: isolated mode (ignores PYTHONPATH/user site); -u: unbuffered output.
    // No secrets and no --reload on the command line.
    args: ['-I', '-u', config.runnerScript],
    cwd: config.backendDir,
    env: {
      ...baseEnv,
      PYTHONIOENCODING: 'utf-8',
      TASKPILOT_BACKEND_PORT: String(config.port),
      // Phase 2B: the desktop backend always enforces per-user data isolation. Set after
      // the inherited environment, so nothing inherited can switch it off.
      TASKPILOT_LOCAL_AUTHZ: 'enforce',
      // Phase 4: how the local backend checks the signed-in user, from the desktop config
      // only (also set after the inherited environment).
      ...desktopAuthEnv(config),
      ...DESKTOP_PINNED_ENV,
    },
    missingCode: 'PYTHON_NOT_FOUND',
  };
}

/** verify_only: public issuer and JWKS address only (never a key); the local AI optimizer
 *  is not used, so no AI key is passed through either. */
function desktopAuthEnv(config) {
  if (config.desktopAuthMode !== 'verify_only') return { TASKPILOT_DESKTOP_AUTH_MODE: 'local' };
  return {
    TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only',
    TASKPILOT_AUTH_ISSUER: config.tokenIssuer,
    TASKPILOT_AUTH_JWKS_URL: config.jwksUrl,
    GEMINI_API_KEY: '',
  };
}

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class BackendSupervisor extends EventEmitter {
  constructor({
    spec,
    host = '127.0.0.1',
    port,
    healthTimeoutMs = 90_000,
    pollIntervalMs = 300,
    statusTimeoutMs = 3_000,
    logStream = null,
    spawnFn = childProcess.spawn,
    fetchFn = globalThis.fetch,
    killTreeFn = null,
  }) {
    super();
    if (host !== '127.0.0.1') throw new Error('The backend must bind to 127.0.0.1.');
    this.spec = spec;
    this.host = host;
    this.port = port;
    this.origin = `http://${host}:${port}`;
    this.healthTimeoutMs = healthTimeoutMs;
    this.pollIntervalMs = pollIntervalMs;
    this.statusTimeoutMs = statusTimeoutMs;
    this.logStream = logStream;
    this.spawnFn = spawnFn;
    this.fetchFn = fetchFn;
    this.killTreeFn = killTreeFn || defaultKillTree;
    this.child = null;
    this.mode = 'stopped'; // stopped | starting | running | external | stopping
    this.exitInfo = null;
    this.stopping = false;
    this.logTail = [];
    this.pending = new Map();
    this.requestSeq = 0;
    this.lastControl = null;
  }

  /** True when this supervisor started the backend process (and may stop it). */
  get owned() {
    return Boolean(this.child) && this.exitInfo === null;
  }

  get pid() {
    return this.child ? this.child.pid : null;
  }

  // ── Port check ───────────────────────────────────────────────────────
  /** 'free' | 'taskpilot' (a TaskPilot backend already listens) | 'occupied' (another program). */
  async checkPort() {
    const listening = await new Promise((resolve) => {
      const socket = net.connect({ host: this.host, port: this.port });
      const done = (result) => {
        socket.destroy();
        resolve(result);
      };
      socket.setTimeout(1500, () => done(true)); // something accepted then stalled
      socket.once('connect', () => done(true));
      socket.once('error', (err) => done(err && err.code !== 'ECONNREFUSED'));
    });
    if (!listening) return 'free';
    return (await this.identify()) ? 'taskpilot' : 'occupied';
  }

  async identify() {
    try {
      const body = await this.getJson('/', 2000);
      return Boolean(body) && body.message === TASKPILOT_IDENTITY;
    } catch {
      return false;
    }
  }

  async isHealthy(timeoutMs = 2000) {
    try {
      const health = await this.getJson('/health', timeoutMs);
      return Boolean(health) && health.status === 'healthy';
    } catch {
      return false;
    }
  }

  async getJson(path, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const resp = await this.fetchFn(`${this.origin}${path}`, { signal: controller.signal, cache: 'no-store' });
      if (!resp.ok) return null;
      return await resp.json();
    } finally {
      clearTimeout(timer);
    }
  }

  // ── Start ────────────────────────────────────────────────────────────
  async start() {
    if (this.mode !== 'stopped') throw new Error(`Backend is already ${this.mode}.`);
    const { command, args, cwd, env } = this.spec;
    const installed = this.spec.missingCode === 'BACKEND_MISSING';
    if (!fs.existsSync(cwd)) {
      throw new BackendError(
        installed ? 'BACKEND_MISSING' : 'BACKEND_DIR_NOT_FOUND',
        installed
          ? `This TaskPilot installation is incomplete: its backend folder is missing (${cwd}). Reinstall TaskPilot.`
          : `The TaskPilot backend folder was not found: ${cwd}`,
      );
    }
    if (!fs.existsSync(command)) {
      throw new BackendError(
        installed ? 'BACKEND_MISSING' : 'PYTHON_NOT_FOUND',
        installed
          ? `This TaskPilot installation is incomplete: the backend program is missing (${command}). Reinstall TaskPilot.`
          : `The backend Python environment was not found: ${command}. Create backend/venv first (see backend/requirements.txt).`,
      );
    }
    const port = await this.checkPort();
    if (port !== 'free') {
      throw new BackendError(
        'PORT_IN_USE',
        port === 'taskpilot'
          ? `A TaskPilot backend is already running on ${this.origin}.`
          : `Port ${this.port} on 127.0.0.1 is already used by another program.`,
        { portState: port },
      );
    }

    this.mode = 'starting';
    this.exitInfo = null;
    this.stopping = false;
    this.logTail = [];
    const child = this.spawnFn(command, args, {
      cwd,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      shell: false,
      // macOS/Linux: its own process group, so an emergency stop also ends any helper it
      // started (for example LibreOffice) and nothing else. Windows uses taskkill /T.
      detached: process.platform !== 'win32',
    });
    this.child = child;
    this.attachOutput(child);

    const exited = new Promise((resolve) => {
      child.once('exit', (code, signal) => {
        this.exitInfo = { code, signal };
        const wasRunning = this.mode === 'running';
        this.mode = 'stopped';
        for (const { reject, timer } of this.pending.values()) {
          clearTimeout(timer);
          reject(new BackendError('EXITED', 'The backend process exited.'));
        }
        this.pending.clear();
        this.emit('exit', { code, signal, expected: this.stopping });
        if (wasRunning && !this.stopping) this.emit('unexpected-exit', { code, signal, logTail: this.tail() });
        resolve();
      });
      child.once('error', (err) => {
        this.exitInfo = { code: null, signal: null, error: err };
        this.mode = 'stopped';
        resolve();
      });
    });

    const deadline = Date.now() + this.healthTimeoutMs;
    while (Date.now() < deadline) {
      if (this.exitInfo) {
        const tail = this.tail();
        const portClash = /10048|address already in use|error while attempting to bind/i.test(tail);
        throw new BackendError(
          portClash ? 'PORT_IN_USE' : 'EXITED',
          portClash
            ? `Port ${this.port} on 127.0.0.1 became busy while the backend was starting.`
            : `The backend stopped during startup (exit code ${this.exitInfo.code ?? 'unknown'}).`,
          { logTail: tail, portState: portClash ? 'occupied' : undefined },
        );
      }
      if ((await this.isHealthy(Math.min(2000, this.pollIntervalMs * 4))) && (await this.identify())) {
        this.mode = 'running';
        this.emit('healthy');
        return { origin: this.origin, pid: child.pid };
      }
      await Promise.race([delay(this.pollIntervalMs), exited]);
    }

    // Never became healthy: it is our own process and is not serving requests, so no
    // file operation can be running in it. Stop it so it does not linger.
    this.stopping = true;
    await this.killTreeFn(child.pid);
    await Promise.race([exited, delay(5000)]);
    throw new BackendError(
      'TIMEOUT',
      `The backend did not become healthy within ${Math.round(this.healthTimeoutMs / 1000)} seconds.`,
      { logTail: this.tail() },
    );
  }

  /** Use a TaskPilot backend that something else started. It is never stopped by us. */
  async attachExternal() {
    if (!(await this.isHealthy()) || !(await this.identify())) {
      throw new BackendError('NOT_TASKPILOT', `No healthy TaskPilot backend answered on ${this.origin}.`);
    }
    this.mode = 'external';
    return { origin: this.origin, external: true };
  }

  attachOutput(child) {
    const onLine = (line, source) => {
      if (source === 'stdout' && line.startsWith(CONTROL_PREFIX)) {
        this.handleControl(line.slice(CONTROL_PREFIX.length).trim());
        return;
      }
      this.logTail.push(line);
      if (this.logTail.length > LOG_TAIL_LINES) this.logTail.shift();
      if (this.logStream) this.logStream.write(`[${source}] ${line}\n`);
    };
    readline.createInterface({ input: child.stdout }).on('line', (l) => onLine(l, 'stdout'));
    readline.createInterface({ input: child.stderr }).on('line', (l) => onLine(l, 'stderr'));
    if (child.stdin) child.stdin.on('error', () => {}); // a closed pipe is reported via 'exit'
  }

  handleControl(raw) {
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch {
      return;
    }
    this.lastControl = msg;
    this.emit('control', msg);
    if (msg && msg.id && this.pending.has(msg.id)) {
      const { resolve, timer } = this.pending.get(msg.id);
      clearTimeout(timer);
      this.pending.delete(msg.id);
      resolve(msg);
    }
  }

  sendControl(command, timeoutMs) {
    if (!this.owned || !this.child.stdin || this.child.stdin.destroyed) {
      return Promise.reject(new BackendError('NOT_RUNNING', 'The backend is not running.'));
    }
    const id = `r${++this.requestSeq}`;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new BackendError('NO_REPLY', `The backend did not answer "${command}" in time.`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.child.stdin.write(`${command} ${id}\n`);
    });
  }

  // ── Activity & shutdown ──────────────────────────────────────────────
  /**
   * { confirmed, activeJobs, activeRequests, kinds, state, draining, running }.
   * activeRequests counts state-changing HTTP requests from ANY client that the backend
   * is still processing. confirmed=false means the backend could not tell us whether
   * anything is running: callers must then treat shutdown safety as unverified.
   */
  async getActivity() {
    if (!this.owned) {
      return { confirmed: true, activeJobs: 0, activeRequests: 0, kinds: [], state: 'stopped', draining: false, running: false };
    }
    try {
      const reply = await this.sendControl('status', this.statusTimeoutMs);
      return { confirmed: true, ...parseActivity(reply), running: true };
    } catch {
      return { confirmed: false, activeJobs: null, activeRequests: null, kinds: [], state: 'unknown', draining: null, running: this.owned };
    }
  }

  /**
   * Asks the backend to drain and stop. From the acknowledgement on, it refuses new
   * file-changing requests and exits only after every active request and job finished,
   * so this may take a while. It NEVER force-kills, and if the request is not
   * acknowledged nothing else is attempted (stdin stays open so status keeps working).
   * Returns { exited, acknowledged, code }.
   */
  async requestShutdown({ timeoutMs = 20_000 } = {}) {
    if (!this.owned) return { exited: true, acknowledged: true, code: this.exitInfo ? this.exitInfo.code : null };
    this.stopping = true;
    this.mode = 'stopping';
    const child = this.child;
    const exited = new Promise((resolve) => {
      if (this.exitInfo) resolve();
      else child.once('exit', () => resolve());
    });
    let acknowledged = false;
    try {
      const ack = await this.sendControl('shutdown', Math.min(timeoutMs, this.statusTimeoutMs));
      acknowledged = ack && ack.type === 'shutdown_ack';
    } catch {
      acknowledged = false;
    }
    if (acknowledged) await Promise.race([exited, delay(timeoutMs)]);
    return { exited: Boolean(this.exitInfo), acknowledged, code: this.exitInfo ? this.exitInfo.code : null };
  }

  /** Leaves the draining state (only possible before the HTTP server started stopping). */
  async cancelShutdown() {
    if (!this.owned) return false;
    try {
      const reply = await this.sendControl('cancel_shutdown', this.statusTimeoutMs);
      // ok: draining was cancelled; state 'running': it never started draining.
      if (reply && (reply.ok === true || reply.state === 'running')) {
        this.stopping = false;
        this.mode = 'running';
        return true;
      }
    } catch {
      /* not confirmed */
    }
    return false;
  }

  /** Waits for the backend process to exit (after requestShutdown). */
  async waitForExit(timeoutMs) {
    if (!this.child || this.exitInfo) return true;
    await Promise.race([new Promise((r) => this.child.once('exit', r)), delay(timeoutMs)]);
    return Boolean(this.exitInfo);
  }

  /**
   * Last resort, only after the user explicitly confirmed it: terminates the process
   * tree this supervisor started (by its own PID). Never touches other processes.
   */
  async forceKill() {
    if (!this.owned) return false;
    this.stopping = true;
    await this.killTreeFn(this.child.pid);
    return this.waitForExit(10_000);
  }

  tail() {
    return this.logTail.join('\n');
  }
}

const BACKEND_STATES = new Set(['running', 'draining', 'stopping']);

/** Strictly validates a status/ack reply; throws when anything is missing or malformed. */
function parseActivity(reply) {
  const activeJobs = Number(reply && reply.active_jobs);
  const activeRequests = Number(reply && reply.active_requests);
  if (!Number.isInteger(activeJobs) || activeJobs < 0) throw new Error('bad status reply');
  if (!Number.isInteger(activeRequests) || activeRequests < 0) throw new Error('bad status reply');
  if (!BACKEND_STATES.has(reply.state)) throw new Error('bad status reply');
  return {
    activeJobs,
    activeRequests,
    kinds: Array.isArray(reply.kinds) ? reply.kinds.map(String) : [],
    state: reply.state,
    draining: reply.state !== 'running',
  };
}

/** Terminates exactly the given PID and its children (the venv python launcher spawns one). */
function defaultKillTree(pid) {
  return new Promise((resolve) => {
    if (!Number.isInteger(pid) || pid <= 0) return resolve(false);
    if (process.platform === 'win32') {
      childProcess.execFile('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true }, () => resolve(true));
    } else {
      // The backend leads its own process group (spawned detached): end that group. If it is
      // not a group leader, -pid names no group and only the process itself is ended.
      try {
        process.kill(-pid, 'SIGKILL');
      } catch {
        try {
          process.kill(pid, 'SIGKILL');
        } catch {
          /* already gone */
        }
      }
      resolve(true);
    }
  });
}

module.exports = {
  DESKTOP_PINNED_ENV,
  PACKAGED_ENV_ALLOWLIST,
  PACKAGED_POSIX_ENV_ALLOWLIST,
  PACKAGED_POSIX_PATH,
  createBackendSpec,
  createFrozenBackendSpec,
  packagedBaseEnv,
  BackendError,
  BackendSupervisor,
  CONTROL_PREFIX,
  TASKPILOT_IDENTITY,
  createPythonBackendSpec,
  parseActivity,
};
