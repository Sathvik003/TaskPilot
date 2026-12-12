// @vitest-environment node
/**
 * Phase 4 Step 6: the installed (packaged) app.
 * - origins: app://taskpilot compared correctly (Node's URL gives "null" for app:);
 * - app:// protocol: only files below dist, GET/HEAD only, CSP on HTML;
 * - packaged config: nothing from the environment changes the renderer, API, backend or port;
 *   build profiles (production fixed; test builds loopback-only);
 * - frozen backend launch: allow-listed environment, fixed TaskPilot settings;
 * - window rules: production CSP, navigation and IPC sender checks for app://taskpilot.
 */
import { describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { APP_ORIGIN, hasOrigin, urlOrigin } = require('../origins.cjs');
const { createAppProtocolHandler, resolveAppAsset } = require('../appProtocol.cjs');
const { TOKEN_ISSUER, parseBuildInfo, parseProductionApiOrigin, resolveDesktopConfig } = require('../config.cjs');
const { createBackendSpec, packagedBaseEnv } = require('../backendSupervisor.cjs');
const {
  buildContentSecurityPolicy,
  classifyNavigation,
  isPermissionAllowed,
} = require('../windowSecurity.cjs');
const { createSenderValidator } = require('../ipcHandlers.cjs');

const electronDir = path.resolve('C:\\Program Files\\TaskPilot\\resources\\app.asar\\electron');
const installed = {
  packaged: true,
  electronDir,
  resourcesPath: 'C:\\Program Files\\TaskPilot\\resources',
  localAppData: 'C:\\Users\\u\\AppData\\Local',
  // Baked in at build time from frontend/deployment.config.json.
  buildInfo: { profile: 'production', apiOrigin: 'https://taskpilot-api.onrender.com' },
};
const PROD_API = 'https://taskpilot-api.onrender.com';

const HOSTILE_ENV = {
  TASKPILOT_RENDERER_URL: 'http://localhost:5173',
  TASKPILOT_AUTH_API_BASE: 'https://evil.example.com',
  TASKPILOT_BACKEND_PORT: '8123',
  TASKPILOT_BACKEND_DIR: 'C:\\evil',
  TASKPILOT_PYTHON: 'C:\\evil\\python.exe',
  TASKPILOT_DESKTOP_AUTH_MODE: 'local',
  TASKPILOT_TEST_ROOT: 'C:\\evil-root',
};

describe('origins', () => {
  it('gives app://taskpilot a real origin', () => {
    expect(urlOrigin('app://taskpilot/index.html')).toBe(APP_ORIGIN);
    expect(urlOrigin('app://TaskPilot/x/y?z#w')).toBe(APP_ORIGIN);
    expect(urlOrigin('http://127.0.0.1:8000/x')).toBe('http://127.0.0.1:8000');
  });

  it('never matches a different app host, credentials, ports, opaque or other schemes', () => {
    expect(hasOrigin('app://taskpilot/index.html', APP_ORIGIN)).toBe(true);
    expect(hasOrigin('app://evil/index.html', APP_ORIGIN)).toBe(false);
    expect(hasOrigin('app://user:pw@taskpilot/', APP_ORIGIN)).toBe(false);
    expect(hasOrigin('app://taskpilot:99/', APP_ORIGIN)).toBe(false);
    expect(hasOrigin('file:///C:/x/index.html', APP_ORIGIN)).toBe(false);
    expect(hasOrigin('data:text/html,hi', 'null')).toBe(false);
    expect(hasOrigin('blob:null/abc', 'null')).toBe(false);
    expect(hasOrigin('not a url', APP_ORIGIN)).toBe(false);
  });
});

describe('app:// protocol', () => {
  const dist = path.resolve('C:\\app\\dist');

  it('maps app URLs to files below dist; client routes fall back to index.html', () => {
    expect(resolveAppAsset(dist, 'app://taskpilot/').file).toBe(path.join(dist, 'index.html'));
    expect(resolveAppAsset(dist, 'app://taskpilot/assets/a.js')).toMatchObject({
      file: path.join(dist, 'assets', 'a.js'),
      contentType: 'text/javascript; charset=utf-8',
    });
    expect(resolveAppAsset(dist, 'app://taskpilot/settings/profile').file).toBe(path.join(dist, 'index.html'));
  });

  it('refuses traversal, encoded separators, drive letters, NUL and foreign hosts', () => {
    for (const url of [
      'app://taskpilot/..%2f..%2fpackage.json',
      'app://taskpilot/assets/..%5c..%5cmain.cjs',
      'app://taskpilot/C:%5cWindows%5cwin.ini',
      'app://taskpilot/%2fC:/Windows/win.ini',
      'app://taskpilot/a%00.js',
      'app://taskpilot/%E0%A4%A',
    ]) {
      expect(resolveAppAsset(dist, url).status, url).toBe(400);
    }
    // The URL parser already resolves (encoded) dot segments: the result stays inside dist.
    const dotted = resolveAppAsset(dist, 'app://taskpilot/%2e%2e/%2e%2e/package.json');
    expect(dotted.file).toBe(path.join(dist, 'package.json'));
    expect(resolveAppAsset(dist, 'app://evil/index.html').status).toBe(404);
    expect(resolveAppAsset(dist, 'app://taskpilot:8080/index.html').status).toBe(404);
    expect(resolveAppAsset(dist, 'https://taskpilot/index.html').status).toBe(404);
  });

  it('serves HTML with the CSP, never answers writes, 404s missing files', async () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tp-dist-'));
    try {
      fs.writeFileSync(path.join(tmp, 'index.html'), '<!doctype html><div id="root"></div>');
      fs.mkdirSync(path.join(tmp, 'assets'));
      fs.writeFileSync(path.join(tmp, 'assets', 'a.js'), 'console.log(1)');
      const handle = createAppProtocolHandler({ distDir: tmp, csp: "default-src 'self'" });
      const html = await handle(new Request('app://taskpilot/index.html'));
      expect(html.status).toBe(200);
      expect(html.headers.get('content-security-policy')).toBe("default-src 'self'");
      expect(html.headers.get('x-content-type-options')).toBe('nosniff');
      const js = await handle(new Request('app://taskpilot/assets/a.js'));
      expect(js.headers.get('content-type')).toMatch(/^text\/javascript/);
      expect(js.headers.get('content-security-policy')).toBeNull();
      expect((await handle(new Request('app://taskpilot/assets/missing.js'))).status).toBe(404);
      expect((await handle(new Request('app://taskpilot/index.html', { method: 'POST', body: 'x' }))).status).toBe(405);
      expect((await handle(new Request('app://taskpilot/..%2f..%2fsecret'))).status).toBe(400);
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  });
});

describe('packaged config', () => {
  it('ignores every environment override of renderer, API, backend, Python and port', () => {
    const cfg = resolveDesktopConfig(HOSTILE_ENV, installed);
    expect(cfg).toMatchObject({
      profile: 'production',
      buildProfile: 'production',
      packaged: true,
      desktopAuthMode: 'verify_only',
      optimizerMode: 'remote',
      authApiBase: PROD_API,
      tokenIssuer: PROD_API,
      jwksUrl: `${PROD_API}/api/auth/jwks`,
      port: 8000,
      backendOrigin: 'http://127.0.0.1:8000',
      rendererUrl: 'app://taskpilot/index.html',
      rendererOrigin: APP_ORIGIN,
      backendKind: 'frozen',
      python: null,
      testRoot: null,
      userDataDir: null,
    });
    expect(cfg.backendExecutable).toBe(
      path.join(installed.resourcesPath, 'backend', 'taskpilot-backend', 'taskpilot-backend.exe'),
    );
    expect(cfg.dataDir).toBe(path.join(installed.localAppData, 'TaskPilot', 'data'));
    expect(cfg.distDir).toBe(path.join(path.dirname(electronDir), 'dist'));
    expect(Object.isFrozen(cfg)).toBe(true);
  });

  it('needs the resources folder and a local app-data folder', () => {
    expect(() => resolveDesktopConfig({}, { ...installed, resourcesPath: null })).toThrow();
    expect(() => resolveDesktopConfig({}, { ...installed, localAppData: 'relative' })).toThrow();
  });

  it('a production build uses the public https API origin baked into it, which is also the issuer', () => {
    expect(parseBuildInfo({ profile: 'production', apiOrigin: PROD_API })).toEqual({
      profile: 'production', apiOrigin: PROD_API, tokenIssuer: PROD_API,
    });
    // No origin, the committed placeholder, or anything not a public https origin: refused.
    for (const apiOrigin of [
      undefined, null, '', 'https://render-service.invalid', 'http://taskpilot-api.onrender.com',
      'https://taskpilot-api.onrender.com/', 'https://taskpilot-api.onrender.com/api', 'https://u:p@taskpilot-api.onrender.com',
      'https://localhost', 'https://127.0.0.1', 'https://[::1]', 'https://api.example', 'https://intranet',
    ]) {
      expect(() => parseBuildInfo({ profile: 'production', apiOrigin }), String(apiOrigin)).toThrow();
    }
    expect(() => parseBuildInfo(null)).toThrow();
    expect(() => parseBuildInfo({ profile: 'staging' })).toThrow();
    expect(parseProductionApiOrigin(PROD_API)).toBe(PROD_API);
    // An environment variable can never change it (see the hostile-environment test above).
  });

  it('a test build talks to a loopback API only and keeps data below its test folder', () => {
    for (const apiOrigin of ['https://evil.example.com', 'http://localhost:18443', 'http://127.0.0.1', 'http://127.0.0.1:1/x', undefined]) {
      expect(() => parseBuildInfo({ profile: 'test', apiOrigin }), String(apiOrigin)).toThrow();
    }
    const buildInfo = { profile: 'test', apiOrigin: 'http://127.0.0.1:18443' };
    expect(() => resolveDesktopConfig({}, { ...installed, buildInfo })).toThrow(/TASKPILOT_TEST_ROOT/);
    const root = path.resolve('C:\\t\\root');
    const cfg = resolveDesktopConfig({ ...HOSTILE_ENV, TASKPILOT_TEST_ROOT: root }, { ...installed, buildInfo });
    expect(cfg).toMatchObject({
      buildProfile: 'test',
      authApiBase: 'http://127.0.0.1:18443',
      desktopAuthMode: 'verify_only',
      tokenIssuer: TOKEN_ISSUER, // the fake test API signs with the development label
      port: 8000,
      rendererOrigin: APP_ORIGIN,
      localAppData: path.join(root, 'LocalAppData'),
      dataDir: path.join(root, 'LocalAppData', 'TaskPilot', 'data'),
      userDataDir: path.join(root, 'RoamingAppData', 'TaskPilot'),
    });
  });

  it('development is unchanged (Vite renderer, Python runner)', () => {
    const cfg = resolveDesktopConfig({}, { electronDir: path.resolve('C:\\repo\\frontend\\electron') });
    expect(cfg).toMatchObject({ profile: 'development', backendKind: 'python', rendererOrigin: 'http://localhost:5173', dataDir: null });
  });
});

describe('frozen backend launch', () => {
  const cfg = resolveDesktopConfig({}, installed);
  const inherited = {
    SystemRoot: 'C:\\Windows',
    TEMP: 'C:\\Users\\u\\AppData\\Local\\Temp',
    USERPROFILE: 'C:\\Users\\u',
    LOCALAPPDATA: 'C:\\elsewhere',
    APPDATA: 'C:\\Users\\u\\AppData\\Roaming',
    OneDrive: 'C:\\Users\\u\\OneDrive',
    Path: 'C:\\evil\\bin;C:\\Windows\\System32',
    PYTHONPATH: 'C:\\evil',
    PYTHONHOME: 'C:\\evil',
    PYTHONSTARTUP: 'C:\\evil\\x.py',
    TASKPILOT_ENV: 'development',
    TASKPILOT_RUNTIME_MODE: 'cloud',
    TASKPILOT_DB_PATH: 'C:\\evil\\h.db',
    TASKPILOT_JWT_PRIVATE_KEY_PATH: 'C:\\evil\\k.pem',
    TASKPILOT_JWT_DEV_KEY_PATH: 'C:\\evil\\dev.pem',
    TASKPILOT_LOCAL_AUTHZ: 'off',
    GEMINI_API_KEY: 'inherited-ai-key',
    HTTPS_PROXY: 'http://evil:8080',
    NODE_OPTIONS: '--require evil',
    ELECTRON_RUN_AS_NODE: '1',
  };

  it('starts the bundled executable with no arguments from its own folder', () => {
    const spec = createBackendSpec(cfg, inherited);
    expect(spec.command).toBe(cfg.backendExecutable);
    expect(spec.args).toEqual([]);
    expect(spec.cwd).toBe(cfg.backendDir);
  });

  it('passes only allow-listed Windows variables plus fixed TaskPilot settings', () => {
    const { env } = createBackendSpec(cfg, inherited);
    expect(env).toMatchObject({
      TASKPILOT_RUNTIME_MODE: 'desktop',
      TASKPILOT_ENV: 'production',
      TASKPILOT_DESKTOP_AUTH_MODE: 'verify_only',
      TASKPILOT_AUTH_ISSUER: PROD_API,
      TASKPILOT_AUTH_JWKS_URL: `${PROD_API}/api/auth/jwks`,
      TASKPILOT_LOCAL_AUTHZ: 'enforce',
      TASKPILOT_BACKEND_PORT: '8000',
      CORS_ALLOWED_ORIGINS: 'app://taskpilot',
      TRUSTED_HOSTS: '127.0.0.1,localhost',
      TASKPILOT_DB_PATH: path.join(cfg.dataDir, 'taskpilot_history.db'),
      TASKPILOT_CONVERSION_DB_PATH: path.join(cfg.dataDir, 'taskpilot_conversions.db'),
      TASKPILOT_LOCAL_BACKUP_DIR: path.join(cfg.dataDir, 'backups'),
      GEMINI_API_KEY: '',
      LOCALAPPDATA: installed.localAppData,
      USERPROFILE: 'C:\\Users\\u',
      OneDrive: 'C:\\Users\\u\\OneDrive',
      PATH: 'C:\\Windows\\System32;C:\\Windows',
    });
    for (const k of ['PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'TASKPILOT_JWT_PRIVATE_KEY_PATH', 'TASKPILOT_JWT_DEV_KEY_PATH', 'HTTPS_PROXY', 'NODE_OPTIONS', 'ELECTRON_RUN_AS_NODE', 'Path']) {
      expect(env, k).not.toHaveProperty(k);
    }
    expect(Object.keys(env).filter((k) => /PRIVATE_KEY|PEM|SECRET|PEPPER/i.test(k))).toEqual([]);
  });

  it('allow-list matching ignores the case of inherited names', () => {
    expect(packagedBaseEnv({ systemroot: 'D:\\Win', TEMP: 'x' })).toMatchObject({ SystemRoot: 'D:\\Win', PATH: 'D:\\Win\\System32;D:\\Win' });
  });
});

describe('window rules for app://taskpilot', () => {
  const backendOrigin = 'http://127.0.0.1:8000';

  it('production CSP: no inline or eval script, no dev server, no websocket', () => {
    const csp = buildContentSecurityPolicy({ rendererOrigin: APP_ORIGIN, backendOrigin });
    const script = csp.split('; ').find((d) => d.startsWith('script-src '));
    expect(script).toBe("script-src 'self'");
    expect(csp).toContain("script-src-attr 'none'");
    expect(csp).toContain(`connect-src 'self' ${backendOrigin}`);
    expect(csp).not.toMatch(/ws:|localhost:5173|unsafe-eval/);
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");
    // development keeps its Vite allowances
    expect(buildContentSecurityPolicy({ rendererOrigin: 'http://localhost:5173', backendOrigin })).toContain('ws://localhost:5173');
  });

  it('navigation stays on app://taskpilot', () => {
    expect(classifyNavigation('app://taskpilot/settings', { rendererOrigin: APP_ORIGIN })).toBe('allow');
    expect(classifyNavigation('app://evil/index.html', { rendererOrigin: APP_ORIGIN })).toBe('deny');
    expect(classifyNavigation('http://localhost:5173/', { rendererOrigin: APP_ORIGIN })).toBe('deny');
    expect(classifyNavigation('file:///C:/x.html', { rendererOrigin: APP_ORIGIN })).toBe('deny');
  });

  it('permissions and IPC senders are recognised by the app origin', () => {
    expect(isPermissionAllowed('clipboard-sanitized-write', 'app://taskpilot/index.html', APP_ORIGIN)).toBe(true);
    expect(isPermissionAllowed('clipboard-sanitized-write', 'app://evil/index.html', APP_ORIGIN)).toBe(false);
    const mainFrame = { url: 'app://taskpilot/index.html' };
    const contents = { mainFrame };
    const win = { webContents: contents, isDestroyed: () => false };
    const isTrusted = createSenderValidator({ getMainWindow: () => win, rendererOrigin: APP_ORIGIN });
    expect(isTrusted({ sender: contents, senderFrame: mainFrame })).toBe(true);
    mainFrame.url = 'app://evil/index.html';
    expect(isTrusted({ sender: contents, senderFrame: mainFrame })).toBe(false);
    mainFrame.url = 'data:text/html,x';
    expect(isTrusted({ sender: contents, senderFrame: mainFrame })).toBe(false);
  });
});
