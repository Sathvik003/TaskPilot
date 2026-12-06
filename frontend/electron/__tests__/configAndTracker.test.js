// @vitest-environment node
/** Desktop config parsing and the in-flight request tracker. */
import { describe, expect, it, vi } from 'vitest';
import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { parsePort, parseRendererUrl, resolveDesktopConfig } = require('../config.cjs');
const { createRequestTracker } = require('../requestTracker.cjs');

describe('desktop config', () => {
  const electronDir = path.resolve('C:\\repo\\frontend\\electron');

  it('uses safe defaults: loopback backend on 8000 and the local Vite renderer', () => {
    const cfg = resolveDesktopConfig({}, { electronDir });
    expect(cfg.host).toBe('127.0.0.1');
    expect(cfg.port).toBe(8000);
    expect(cfg.backendOrigin).toBe('http://127.0.0.1:8000');
    expect(cfg.backendDir).toBe(path.resolve('C:\\repo\\backend'));
    expect(cfg.python).toBe(path.resolve('C:\\repo\\backend\\venv\\Scripts\\python.exe'));
    expect(cfg.runnerScript).toBe(path.join(electronDir, 'python', 'run_backend.py'));
    expect(cfg.rendererOrigin).toBe('http://localhost:5173');
    expect(Object.isFrozen(cfg)).toBe(true);
  });

  it('accepts overrides for tests and sandboxes', () => {
    const cfg = resolveDesktopConfig(
      { TASKPILOT_BACKEND_PORT: '8765', TASKPILOT_RENDERER_URL: 'http://localhost:5199', TASKPILOT_BACKEND_DIR: 'D:\\sandbox\\backend' },
      { electronDir },
    );
    expect(cfg.backendOrigin).toBe('http://127.0.0.1:8765');
    expect(cfg.rendererOrigin).toBe('http://localhost:5199');
    expect(cfg.backendDir).toBe(path.resolve('D:\\sandbox\\backend'));
  });

  it('validates ports', () => {
    expect(parsePort(undefined, 8000)).toBe(8000);
    expect(parsePort(' 9000 ', 8000)).toBe(9000);
    for (const bad of ['80', '70000', 'abc', '-1', '8000; rm']) expect(() => parsePort(bad, 8000)).toThrow();
  });

  it('refuses non-local or credentialed renderer URLs', () => {
    expect(parseRendererUrl('http://127.0.0.1:5173')).toBe('http://127.0.0.1:5173/');
    for (const bad of ['https://evil.example', 'file:///C:/index.html', 'http://user:pw@localhost:5173', 'nonsense', 'http://192.168.1.5:5173']) {
      expect(() => parseRendererUrl(bad)).toThrow();
    }
  });
});

describe('request tracker', () => {
  const backendOrigin = 'http://127.0.0.1:8000';

  it('counts unfinished state-changing requests to the backend only', () => {
    const t = createRequestTracker({ backendOrigin });
    t.onBeforeRequest({ id: 1, method: 'POST', url: `${backendOrigin}/organizer/execute` });
    t.onBeforeRequest({ id: 2, method: 'DELETE', url: `${backendOrigin}/x` });
    t.onBeforeRequest({ id: 3, method: 'GET', url: `${backendOrigin}/health` });
    t.onBeforeRequest({ id: 4, method: 'POST', url: 'http://127.0.0.1:9999/other' });
    t.onBeforeRequest({ id: 5, method: 'OPTIONS', url: `${backendOrigin}/x` });
    expect(t.count()).toBe(2);
    t.onFinished({ id: 1 });
    expect(t.count()).toBe(1);
    t.onFinished({ id: 2 });
    t.onFinished({ id: 99 });
    expect(t.count()).toBe(0);
  });

  it('attaches as a passive listener that never blocks requests', () => {
    const t = createRequestTracker({ backendOrigin });
    const hooks = {};
    const session = {
      webRequest: {
        onBeforeRequest: (filter, fn) => (hooks.before = { filter, fn }),
        onCompleted: (filter, fn) => (hooks.done = fn),
        onErrorOccurred: (filter, fn) => (hooks.error = fn),
      },
    };
    t.attach(session);
    expect(hooks.before.filter).toEqual({ urls: [`${backendOrigin}/*`] });
    const cb = vi.fn();
    hooks.before.fn({ id: 7, method: 'POST', url: `${backendOrigin}/conversion/convert` }, cb);
    expect(cb).toHaveBeenCalledWith({});
    expect(t.count()).toBe(1);
    hooks.error({ id: 7 });
    expect(t.count()).toBe(0);
  });
});
