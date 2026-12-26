// @vitest-environment node
/**
 * Backend supervisor: startup, health checks, port conflicts and shutdown behaviour.
 * Uses a fake Node backend (fixtures/fakeBackend.cjs) on random loopback ports. No real
 * TaskPilot backend, database or user file is involved.
 */
import { afterEach, describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';
import http from 'node:http';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { BackendSupervisor, createPythonBackendSpec } = require('../backendSupervisor.cjs');

const here = path.dirname(fileURLToPath(import.meta.url));
const FAKE = path.join(here, 'fixtures', 'fakeBackend.cjs');

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};

const cleanups = [];
afterEach(async () => {
  while (cleanups.length) await cleanups.pop()();
});

async function makeSupervisor(env = {}, opts = {}) {
  const port = opts.port ?? (await freePort());
  const killed = [];
  const sup = new BackendSupervisor({
    spec: {
      command: process.execPath,
      args: [FAKE],
      cwd: here,
      env: { ...process.env, TASKPILOT_BACKEND_PORT: String(port), ...env },
    },
    port,
    healthTimeoutMs: opts.healthTimeoutMs ?? 8000,
    pollIntervalMs: 50,
    statusTimeoutMs: opts.statusTimeoutMs ?? 1000,
    killTreeFn: async (pid) => {
      killed.push(pid);
      try {
        process.kill(pid);
      } catch {
        /* gone */
      }
    },
  });
  cleanups.push(async () => {
    if (sup.owned) {
      try {
        process.kill(sup.pid);
      } catch {
        /* gone */
      }
      await sup.waitForExit(3000);
    }
  });
  return { sup, port, killed };
}

function startHttpServer(port, body) {
  return new Promise((resolve) => {
    const srv = http.createServer((_req, res) => {
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify(body));
    });
    srv.listen(port, '127.0.0.1', () => resolve(srv));
    cleanups.push(() => new Promise((r) => srv.close(() => r())));
  });
}

describe('createPythonBackendSpec', () => {
  it('runs the runner in isolated, unbuffered mode with the port in the environment', () => {
    const spec = createPythonBackendSpec(
      { python: 'C:\\b\\venv\\Scripts\\python.exe', runnerScript: 'C:\\f\\run_backend.py', backendDir: 'C:\\b', port: 8123 },
      { PATH: 'x' },
    );
    expect(spec.command).toBe('C:\\b\\venv\\Scripts\\python.exe');
    expect(spec.args).toEqual(['-I', '-u', 'C:\\f\\run_backend.py']);
    expect(spec.args.join(' ')).not.toMatch(/reload|token|secret|--host|--port/i);
    expect(spec.cwd).toBe('C:\\b');
    expect(spec.env).toMatchObject({ PATH: 'x', TASKPILOT_BACKEND_PORT: '8123', PYTHONIOENCODING: 'utf-8' });
  });

  it('always launches the backend with per-user isolation enforced (Phase 2B)', () => {
    const config = { python: 'p', runnerScript: 'r', backendDir: 'b', port: 8123 };
    expect(createPythonBackendSpec(config, {}).env.TASKPILOT_LOCAL_AUTHZ).toBe('enforce');
    // An inherited value can never switch it off
    expect(createPythonBackendSpec(config, { TASKPILOT_LOCAL_AUTHZ: 'off' }).env.TASKPILOT_LOCAL_AUTHZ).toBe('enforce');
  });

  it('refuses any host other than 127.0.0.1', () => {
    expect(() => new BackendSupervisor({ spec: {}, host: '0.0.0.0', port: 8000 })).toThrow(/127\.0\.0\.1/);
  });
});

describe('BackendSupervisor startup and health', () => {
  it('starts the backend and reports healthy only after /health answers', async () => {
    const { sup } = await makeSupervisor({ FAKE_MODE: 'delay', FAKE_DELAY_MS: '400' });
    const events = [];
    sup.on('healthy', () => events.push('healthy'));
    const t0 = Date.now();
    const result = await sup.start();
    expect(Date.now() - t0).toBeGreaterThanOrEqual(350);
    expect(events).toEqual(['healthy']);
    expect(result.origin).toBe(sup.origin);
    expect(sup.mode).toBe('running');
    expect(sup.owned).toBe(true);
    expect(await sup.isHealthy()).toBe(true);
    expect(sup.tail()).toMatch(/fake backend booting/);
    expect(sup.tail()).not.toMatch(/@@TASKPILOT_CONTROL@@/);
  });

  it('reports a missing backend folder or Python', async () => {
    const port = await freePort();
    const missingDir = new BackendSupervisor({ spec: { command: process.execPath, args: [], cwd: path.join(here, 'nope'), env: {} }, port });
    await expect(missingDir.start()).rejects.toMatchObject({ code: 'BACKEND_DIR_NOT_FOUND' });
    const missingPy = new BackendSupervisor({ spec: { command: path.join(here, 'no-python.exe'), args: [], cwd: here, env: {} }, port });
    await expect(missingPy.start()).rejects.toMatchObject({ code: 'PYTHON_NOT_FOUND' });
  });

  it('reports an early exit with the log tail', async () => {
    const { sup } = await makeSupervisor({ FAKE_MODE: 'crash' });
    await expect(sup.start()).rejects.toMatchObject({ code: 'EXITED' });
    expect(sup.tail()).toMatch(/import failed/);
    expect(sup.mode).toBe('stopped');
  });

  it('maps a bind failure during startup to PORT_IN_USE', async () => {
    const { sup } = await makeSupervisor({ FAKE_MODE: 'bindfail' });
    await expect(sup.start()).rejects.toMatchObject({ code: 'PORT_IN_USE', portState: 'occupied' });
  });

  it('times out an unhealthy backend and stops only its own process', async () => {
    const { sup, killed } = await makeSupervisor({ FAKE_MODE: 'unhealthy' }, { healthTimeoutMs: 800 });
    const startPromise = sup.start();
    await expect(startPromise).rejects.toMatchObject({ code: 'TIMEOUT' });
    expect(killed).toHaveLength(1);
    expect(killed[0]).toBe(sup.pid);
  });

  it('emits unexpected-exit when a running backend dies', async () => {
    const { sup } = await makeSupervisor();
    await sup.start();
    const seen = new Promise((resolve) => sup.once('unexpected-exit', resolve));
    process.kill(sup.pid);
    await expect(seen).resolves.toBeTruthy();
    expect(sup.owned).toBe(false);
  });
});

describe('BackendSupervisor port conflicts', () => {
  it('detects another program on the port and never stops it', async () => {
    const port = await freePort();
    const other = await startHttpServer(port, { hello: 'not taskpilot' });
    const { sup, killed } = await makeSupervisor({}, { port });
    expect(await sup.checkPort()).toBe('occupied');
    await expect(sup.start()).rejects.toMatchObject({ code: 'PORT_IN_USE', portState: 'occupied' });
    expect(killed).toEqual([]);
    expect(sup.child).toBeNull(); // nothing was spawned
    expect(other.listening).toBe(true);
    await expect(sup.attachExternal()).rejects.toMatchObject({ code: 'NOT_TASKPILOT' });
  });

  it('recognises an already running TaskPilot backend and can attach without owning it', async () => {
    const port = await freePort();
    const srv = await new Promise((resolve) => {
      const s = http.createServer((req, res) => {
        res.setHeader('Content-Type', 'application/json');
        res.end(JSON.stringify(req.url === '/health' ? { status: 'healthy' } : { message: 'TaskPilot backend is running!' }));
      });
      s.listen(port, '127.0.0.1', () => resolve(s));
    });
    cleanups.push(() => new Promise((r) => srv.close(() => r())));
    const { sup, killed } = await makeSupervisor({}, { port });
    expect(await sup.checkPort()).toBe('taskpilot');
    await expect(sup.start()).rejects.toMatchObject({ code: 'PORT_IN_USE', portState: 'taskpilot' });
    await expect(sup.attachExternal()).resolves.toMatchObject({ external: true });
    expect(sup.owned).toBe(false);
    // Quitting never stops an external backend.
    expect(await sup.requestShutdown({ timeoutMs: 200 })).toMatchObject({ exited: true });
    expect(await sup.cancelShutdown()).toBe(false);
    expect(await sup.forceKill()).toBe(false);
    expect(killed).toEqual([]);
    expect(srv.listening).toBe(true);
  });

  it('reports a free port as free', async () => {
    const { sup } = await makeSupervisor();
    expect(await sup.checkPort()).toBe('free');
  });
});

describe('BackendSupervisor activity and shutdown', () => {
  it('reports active jobs and active requests (from any client) through the control channel', async () => {
    const { sup } = await makeSupervisor({ FAKE_JOBS: '2', FAKE_REQUESTS: '3' });
    await sup.start();
    expect(await sup.getActivity()).toEqual({
      confirmed: true,
      activeJobs: 2,
      activeRequests: 3,
      kinds: ['execution'],
      state: 'running',
      draining: false,
      running: true,
    });
  });

  it('marks activity as unconfirmed when the backend does not answer', async () => {
    const { sup } = await makeSupervisor({ FAKE_MODE: 'noStatus' }, { statusTimeoutMs: 300 });
    await sup.start();
    expect(await sup.getActivity()).toMatchObject({ confirmed: false, activeJobs: null, activeRequests: null });
  });

  it('marks activity as unconfirmed when the status reply is incomplete', async () => {
    const { sup } = await makeSupervisor({ FAKE_MODE: 'badStatus' }, { statusTimeoutMs: 300 });
    await sup.start();
    expect(await sup.getActivity()).toMatchObject({ confirmed: false });
  });

  it('drains and shuts down gracefully, waiting for finishing work', async () => {
    const { sup, killed } = await makeSupervisor({ FAKE_JOBS: '1', FAKE_REQUESTS: '1', FAKE_JOB_MS: '600' });
    await sup.start();
    const pid = sup.pid;
    const t0 = Date.now();
    const result = await sup.requestShutdown({ timeoutMs: 5000 });
    expect(result).toEqual({ exited: true, acknowledged: true, code: 0 });
    expect(Date.now() - t0).toBeGreaterThanOrEqual(550);
    expect(killed).toEqual([]);
    expect(alive(pid)).toBe(false);
  });

  it('reports the draining state while work finishes, and can cancel the shutdown', async () => {
    const { sup } = await makeSupervisor({ FAKE_REQUESTS: '1', FAKE_JOB_MS: '5000' });
    await sup.start();
    const result = await sup.requestShutdown({ timeoutMs: 300 });
    expect(result).toMatchObject({ exited: false, acknowledged: true });
    expect(await sup.getActivity()).toMatchObject({ confirmed: true, state: 'draining', draining: true, activeRequests: 1 });
    expect(await sup.cancelShutdown()).toBe(true);
    expect(sup.mode).toBe('running');
    expect(sup.stopping).toBe(false);
    expect(await sup.getActivity()).toMatchObject({ state: 'running', draining: false });
    expect(alive(sup.pid)).toBe(true);
  });

  it('does nothing else when the shutdown is not acknowledged (stdin stays open, status still works)', async () => {
    const { sup, killed } = await makeSupervisor({ FAKE_MODE: 'noAck' }, { statusTimeoutMs: 300 });
    await sup.start();
    const result = await sup.requestShutdown({ timeoutMs: 1500 });
    expect(result).toEqual({ exited: false, acknowledged: false, code: null });
    expect(sup.child.stdin.writableEnded).toBe(false);
    expect(await sup.getActivity()).toMatchObject({ confirmed: true, state: 'running' });
    expect(killed).toEqual([]);
    expect(alive(sup.pid)).toBe(true);
  });

  it('closing stdin (Electron gone) still drains and exits gracefully', async () => {
    const { sup, killed } = await makeSupervisor({ FAKE_JOB_MS: '300' });
    await sup.start();
    sup.child.stdin.end();
    expect(await sup.waitForExit(5000)).toBe(true);
    expect(sup.exitInfo.code).toBe(0);
    expect(killed).toEqual([]);
  });

  it('never force-kills on its own when the backend does not exit', async () => {
    const { sup, killed } = await makeSupervisor({ FAKE_MODE: 'ignoreShutdown' });
    await sup.start();
    const result = await sup.requestShutdown({ timeoutMs: 400 });
    expect(result).toMatchObject({ exited: false, acknowledged: true });
    expect(killed).toEqual([]);
    expect(alive(sup.pid)).toBe(true);
    // Only an explicit forceKill (after user confirmation in the quit flow) stops it.
    expect(await sup.forceKill()).toBe(true);
    expect(killed).toEqual([sup.pid]);
  });
});

describe('Phase 4: duplicate backends and startup messages', () => {
  it('never starts a second backend: start() refuses while running, a second supervisor sees the port taken', async () => {
    const { sup, port } = await makeSupervisor();
    await sup.start();
    const firstPid = sup.pid;
    await expect(sup.start()).rejects.toThrow(/already running/);
    expect(sup.pid).toBe(firstPid);
    const second = new BackendSupervisor({ spec: { command: process.execPath, args: [FAKE], cwd: here, env: {} }, port });
    await expect(second.start()).rejects.toMatchObject({ code: 'PORT_IN_USE' });
    expect(second.owned).toBe(false);
  });

  it('explains a damaged installation instead of a Python error', async () => {
    const port = await freePort();
    const spec = { command: path.join(here, 'taskpilot-backend.exe'), args: [], cwd: here, env: {}, missingCode: 'BACKEND_MISSING' };
    const err = await new BackendSupervisor({ spec, port }).start().catch((e) => e);
    expect(err.code).toBe('BACKEND_MISSING');
    expect(err.message).toMatch(/installation is incomplete.*Reinstall TaskPilot/);
    const dirErr = await new BackendSupervisor({ spec: { ...spec, cwd: path.join(here, 'nope') }, port }).start().catch((e) => e);
    expect(dirErr.code).toBe('BACKEND_MISSING');
    const devErr = await new BackendSupervisor({ spec: { ...spec, missingCode: 'PYTHON_NOT_FOUND' }, port }).start().catch((e) => e);
    expect(devErr.code).toBe('PYTHON_NOT_FOUND');
    expect(devErr.message).toMatch(/Create backend\/venv/);
  });
});
