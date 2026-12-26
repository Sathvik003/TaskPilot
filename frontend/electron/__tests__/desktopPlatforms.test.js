// @vitest-environment node
/**
 * Phase 4 (desktop reliability and cross-platform packaging):
 * - the backend always runs in desktop mode (development and installed), whatever the
 *   inherited environment or backend/.env says;
 * - per-OS config: backend program name, development interpreter, local data folder;
 * - the installed backend's clean environment on macOS and Linux;
 * - electron-builder config for Windows, macOS and Linux; no publishing by default.
 * Pure functions only: nothing is spawned, built, installed or published.
 */
import { describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);
const {
  SUPPORTED_PLATFORMS,
  localDataBase,
  packagedBackendExecutable,
  resolveDesktopConfig,
  venvPython,
} = require('../config.cjs');
const {
  DESKTOP_PINNED_ENV,
  PACKAGED_POSIX_PATH,
  createBackendSpec,
  createPythonBackendSpec,
  packagedBaseEnv,
} = require('../backendSupervisor.cjs');
const { createBuilderConfig, parseGithubRepo } = require('../../../packaging/electron-builder.config.cjs');

const CLOUD_ENV = {
  TASKPILOT_RUNTIME_MODE: 'cloud',
  DATABASE_URL: 'postgresql://user:pw@remote.example/db',
  TASKPILOT_DB_MIGRATIONS: 'off',
};

describe('desktop mode is pinned', () => {
  it('development backend: inherited cloud settings cannot switch the runtime or database', () => {
    const cfg = resolveDesktopConfig({}, { electronDir: path.resolve('C:\\repo\\frontend\\electron'), platform: 'win32' });
    const { env } = createPythonBackendSpec(cfg, { ...CLOUD_ENV, KEEP_ME: '1' });
    expect(env).toMatchObject({ TASKPILOT_RUNTIME_MODE: 'desktop', DATABASE_URL: '', TASKPILOT_DB_MIGRATIONS: 'auto', KEEP_ME: '1' });
  });

  it.each(['win32', 'darwin', 'linux'])('installed backend on %s: desktop mode, local databases, no remote database', (platform) => {
    const cfg = resolveDesktopConfig(
      { ...CLOUD_ENV, TASKPILOT_TEST_ROOT: '' },
      {
        packaged: true,
        platform,
        electronDir: path.resolve('/opt/TaskPilot/resources/app.asar/electron'),
        resourcesPath: path.resolve('/opt/TaskPilot/resources'),
        localAppData: path.resolve('/home/u/.local/share'),
        buildInfo: { profile: 'production', apiOrigin: 'https://taskpilot-api.onrender.com' },
      },
    );
    const spec = createBackendSpec(cfg, CLOUD_ENV);
    expect(spec.env).toMatchObject(DESKTOP_PINNED_ENV);
    expect(spec.env.TASKPILOT_DB_PATH.startsWith(cfg.dataDir)).toBe(true);
    expect(spec.missingCode).toBe('BACKEND_MISSING');
    expect(path.basename(spec.command)).toBe(platform === 'win32' ? 'taskpilot-backend.exe' : 'taskpilot-backend');
  });

  it('the pinned values are fixed', () => {
    expect(DESKTOP_PINNED_ENV).toEqual({ TASKPILOT_RUNTIME_MODE: 'desktop', DATABASE_URL: '', TASKPILOT_DB_MIGRATIONS: 'auto' });
    expect(Object.isFrozen(DESKTOP_PINNED_ENV)).toBe(true);
  });
});

describe('per-OS config', () => {
  it('supports exactly Windows, macOS and Linux', () => {
    expect([...SUPPORTED_PLATFORMS].sort()).toEqual(['darwin', 'linux', 'win32']);
    expect(() => resolveDesktopConfig({}, { platform: 'freebsd' })).toThrow(/does not support/);
    expect(() => packagedBackendExecutable('aix')).toThrow();
  });

  it('names the backend program and development interpreter per OS', () => {
    expect(packagedBackendExecutable('win32')).toBe('taskpilot-backend.exe');
    expect(packagedBackendExecutable('darwin')).toBe('taskpilot-backend');
    expect(packagedBackendExecutable('linux')).toBe('taskpilot-backend');
    expect(venvPython('B', 'win32')).toBe(path.join('B', 'venv', 'Scripts', 'python.exe'));
    expect(venvPython('B', 'linux')).toBe(path.join('B', 'venv', 'bin', 'python'));
  });

  it('keeps local data in the per-user application data folder of each OS', () => {
    expect(localDataBase('win32', { appData: 'C:\\Users\\u\\AppData\\Roaming', home: 'C:\\Users\\u' })).toBe('C:\\Users\\u\\AppData\\Local');
    expect(localDataBase('darwin', { appData: '/Users/u/Library/Application Support', home: '/Users/u' })).toBe('/Users/u/Library/Application Support');
    expect(localDataBase('linux', { appData: '/home/u/.config', home: '/home/u' })).toBe('/home/u/.local/share');
    expect(localDataBase('linux', { appData: '/home/u/.config', home: '/home/u', env: { XDG_DATA_HOME: '/data/u' } })).toBe('/data/u');
    expect(localDataBase('linux', { appData: '/home/u/.config', home: '/home/u', env: { XDG_DATA_HOME: 'relative' } })).toBe('/home/u/.local/share');
  });
});

describe('installed backend environment on macOS and Linux', () => {
  const inherited = {
    HOME: '/home/u', USER: 'u', LANG: 'en_US.UTF-8', TMPDIR: '/tmp/u', XDG_RUNTIME_DIR: '/run/user/1000',
    PATH: '/evil/bin:/usr/bin', PYTHONPATH: '/evil', PYTHONHOME: '/evil', LD_PRELOAD: '/evil/x.so',
    DYLD_INSERT_LIBRARIES: '/evil/x.dylib', HTTPS_PROXY: 'http://evil:8080', NODE_OPTIONS: '--require evil',
    GEMINI_API_KEY: 'k', DATABASE_URL: 'postgresql://x',
  };

  it.each(['darwin', 'linux'])('%s: only the home, locale, temp and XDG variables, plus a fixed PATH', (platform) => {
    const env = packagedBaseEnv(inherited, platform);
    expect(env).toEqual({
      HOME: '/home/u', USER: 'u', LANG: 'en_US.UTF-8', TMPDIR: '/tmp/u', XDG_RUNTIME_DIR: '/run/user/1000', PATH: PACKAGED_POSIX_PATH,
    });
    expect(PACKAGED_POSIX_PATH.split(':').every((p) => p.startsWith('/'))).toBe(true);
  });

  it('Windows keeps its allow-list unchanged', () => {
    expect(packagedBaseEnv({ SystemRoot: 'C:\\Windows', HOME: '/x' }, 'win32')).toEqual({ SystemRoot: 'C:\\Windows', PATH: 'C:\\Windows\\System32;C:\\Windows' });
  });
});

describe('electron-builder config', () => {
  const base = {
    stageDir: path.resolve('stage'),
    outputDir: path.resolve('out'),
    backendDist: path.resolve('backend-dist'),
    electronVersion: '35.0.0',
    buildProfile: 'production',
    version: '1.2.3',
  };

  it('Windows: NSIS installer with the TaskPilot icon, nothing published', () => {
    const cfg = createBuilderConfig({ ...base, platform: 'win32', arch: 'x64' });
    expect(cfg.publish).toBeNull();
    expect(JSON.stringify(cfg.win.target)).toMatch(/nsis/);
    expect(cfg.win.icon || cfg.icon).toMatch(/icon\.png$/);
    expect(cfg.nsis).toBeTruthy();
  });

  it('macOS: dmg with hardened runtime and entitlements; notarizes only when Apple credentials exist', () => {
    const saved = { ...process.env };
    for (const k of ['APPLE_TEAM_ID', 'APPLE_API_KEY', 'APPLE_ID']) delete process.env[k];
    try {
      const cfg = createBuilderConfig({ ...base, platform: 'darwin', arch: 'arm64' });
      expect(JSON.stringify(cfg.mac.target)).toMatch(/dmg/);
      expect(JSON.stringify(cfg.mac.target)).not.toMatch(/zip/);
      expect(cfg.mac.hardenedRuntime).toBe(true);
      expect(cfg.mac.entitlements).toMatch(/entitlements\.mac\.plist$/);
      expect(cfg.mac.notarize).toBeFalsy();
      expect(cfg.mac.artifactName).toMatch(/\$\{arch\}/);
      expect(cfg.publish).toBeNull();
    } finally {
      process.env = saved;
    }
  });

  it('Linux: AppImage and deb with an executable name and maintainer', () => {
    const cfg = createBuilderConfig({ ...base, platform: 'linux', arch: 'x64' });
    const targets = JSON.stringify(cfg.linux.target);
    expect(targets).toMatch(/AppImage/);
    expect(targets).toMatch(/deb/);
    expect(cfg.linux.executableName).toBe('taskpilot');
    expect(cfg.linux.maintainer).toBeTruthy();
    expect(cfg.publish).toBeNull();
  });

  it('every platform ships the frozen backend as an extra resource, never env files or keys', () => {
    for (const platform of ['win32', 'darwin', 'linux']) {
      const cfg = createBuilderConfig({ ...base, platform, arch: 'x64' });
      const text = JSON.stringify(cfg);
      expect(text).toMatch(/taskpilot-backend|backend-dist/);
      expect(text).not.toMatch(/\.env"|\.pem"|private[_-]?key/i);
    }
  });

  it('GitHub Releases: only an explicit owner/repo enables a draft release target', () => {
    expect(parseGithubRepo('Sathvik003/TaskPilot')).toEqual({ provider: 'github', owner: 'Sathvik003', repo: 'TaskPilot', releaseType: 'draft' });
    expect(parseGithubRepo('')).toBeNull();
    expect(parseGithubRepo(undefined)).toBeNull();
    for (const bad of ['x', 'a/b/c', 'https://github.com/a/b', '../x', 'a/..', 'a b/c']) expect(() => parseGithubRepo(bad), bad).toThrow();
    const cfg = createBuilderConfig({ ...base, platform: 'win32', arch: 'x64', github: 'Sathvik003/TaskPilot' });
    expect(cfg.publish).toMatchObject({ provider: 'github', releaseType: 'draft' });
  });
});
