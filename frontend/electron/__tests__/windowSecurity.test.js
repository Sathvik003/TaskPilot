// @vitest-environment node
/** Window security: web preferences, navigation, new windows, permissions and CSP. */
import { describe, expect, it, vi } from 'vitest';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  APPROVED_EXTERNAL_ORIGINS,
  applySessionSecurity,
  buildContentSecurityPolicy,
  classifyNavigation,
  hardenWebContents,
  isApprovedExternalUrl,
  isPermissionAllowed,
  secureWebPreferences,
} = require('../windowSecurity.cjs');

const rendererOrigin = 'http://localhost:5173';
const backendOrigin = 'http://127.0.0.1:8000';

function fakeContents() {
  const listeners = {};
  let openHandler = null;
  return {
    on: (event, fn) => (listeners[event] = fn),
    setWindowOpenHandler: (fn) => (openHandler = fn),
    fire(event, url) {
      const evt = { preventDefault: vi.fn() };
      listeners[event](evt, url);
      return evt;
    },
    open: (url) => openHandler({ url }),
    listeners,
  };
}

describe('secureWebPreferences', () => {
  it('isolates and sandboxes the renderer without Node.js', () => {
    const prefs = secureWebPreferences('C:\\app\\preload.cjs');
    expect(prefs).toMatchObject({
      preload: 'C:\\app\\preload.cjs',
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      nodeIntegrationInWorker: false,
      nodeIntegrationInSubFrames: false,
      webSecurity: true,
      allowRunningInsecureContent: false,
      webviewTag: false,
    });
  });
});

describe('navigation', () => {
  it('classifies URLs', () => {
    expect(classifyNavigation('http://localhost:5173/settings', { rendererOrigin })).toBe('allow');
    expect(classifyNavigation('https://accounts.google.com/o/oauth2/v2/auth?x=1', { rendererOrigin })).toBe('google-signin');
    for (const url of [
      'http://localhost:5174/',
      'http://127.0.0.1:5173/', // same port, different origin
      'https://evil.example/',
      'http://accounts.google.com/',
      'file:///C:/Windows/system32',
      'javascript:alert(1)',
      'not a url',
    ]) {
      expect(classifyNavigation(url, { rendererOrigin })).toBe('deny');
    }
  });

  it('blocks will-navigate and will-redirect away from the app and blocks webviews', () => {
    const contents = fakeContents();
    const onBlocked = vi.fn();
    hardenWebContents(contents, { rendererOrigin }, { onBlocked });
    expect(contents.fire('will-navigate', `${rendererOrigin}/x`).preventDefault).not.toHaveBeenCalled();
    expect(contents.fire('will-navigate', 'https://evil.example/').preventDefault).toHaveBeenCalled();
    expect(contents.fire('will-redirect', 'https://evil.example/').preventDefault).toHaveBeenCalled();
    expect(contents.fire('will-navigate', 'https://accounts.google.com/').preventDefault).toHaveBeenCalled();
    expect(onBlocked).toHaveBeenCalledWith('google-signin', 'https://accounts.google.com/');
    expect(contents.fire('will-attach-webview').preventDefault).toHaveBeenCalled();
  });

  it('denies every new window; approved HTTPS links go to the system browser', () => {
    const contents = fakeContents();
    const openExternal = vi.fn();
    const onBlocked = vi.fn();
    hardenWebContents(contents, { rendererOrigin, approvedExternalOrigins: ['https://docs.example.com'] }, { openExternal, onBlocked });
    expect(contents.open('https://docs.example.com/help')).toEqual({ action: 'deny' });
    expect(openExternal).toHaveBeenCalledWith('https://docs.example.com/help');
    for (const url of ['http://docs.example.com/', 'https://evil.example/', `${rendererOrigin}/popup`, 'file:///C:/x']) {
      expect(contents.open(url)).toEqual({ action: 'deny' });
    }
    expect(openExternal).toHaveBeenCalledOnce();
    expect(onBlocked).toHaveBeenCalledTimes(4);
  });

  it('has no approved external destinations by default', () => {
    expect(APPROVED_EXTERNAL_ORIGINS).toEqual([]);
    expect(isApprovedExternalUrl('https://example.com/')).toBe(false);
    expect(isApprovedExternalUrl('https://user:pw@a.com/', ['https://a.com'])).toBe(false);
    expect(isApprovedExternalUrl('https://a.com/x', ['https://a.com'])).toBe(true);
    expect(isApprovedExternalUrl('https://a.com.evil.net/', ['https://a.com'])).toBe(false);
  });
});

describe('session security', () => {
  it('denies permissions except clipboard write from the app itself', () => {
    expect(isPermissionAllowed('clipboard-sanitized-write', `${rendererOrigin}/`, rendererOrigin)).toBe(true);
    expect(isPermissionAllowed('clipboard-sanitized-write', 'https://evil.example/', rendererOrigin)).toBe(false);
    for (const p of ['media', 'geolocation', 'notifications', 'clipboard-read', 'openExternal', 'fileSystem']) {
      expect(isPermissionAllowed(p, `${rendererOrigin}/`, rendererOrigin)).toBe(false);
    }
  });

  it('installs permission handlers and adds the CSP to app documents only', () => {
    let request;
    let check;
    let headers;
    let headerFilter;
    const session = {
      setPermissionRequestHandler: (fn) => (request = fn),
      setPermissionCheckHandler: (fn) => (check = fn),
      webRequest: { onHeadersReceived: (filter, fn) => ((headerFilter = filter), (headers = fn)) },
    };
    const csp = applySessionSecurity(session, { rendererOrigin, backendOrigin });

    const cb = vi.fn();
    request(null, 'media', cb, { requestingUrl: `${rendererOrigin}/` });
    expect(cb).toHaveBeenCalledWith(false);
    expect(check(null, 'clipboard-sanitized-write', rendererOrigin)).toBe(true);

    expect(headerFilter).toEqual({ urls: [`${rendererOrigin}/*`] });
    const docCb = vi.fn();
    headers({ resourceType: 'mainFrame', responseHeaders: { A: ['1'] } }, docCb);
    expect(docCb).toHaveBeenCalledWith({ responseHeaders: { A: ['1'], 'Content-Security-Policy': [csp] } });
    const scriptCb = vi.fn();
    headers({ resourceType: 'script', responseHeaders: {} }, scriptCb);
    expect(scriptCb).toHaveBeenCalledWith({});
  });

  it('builds a restrictive CSP that only allows the local backend', () => {
    const csp = buildContentSecurityPolicy({ rendererOrigin, backendOrigin });
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain(`connect-src 'self' ${backendOrigin} ws://localhost:5173`);
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).not.toMatch(/\*|unsafe-eval/);
  });
});
