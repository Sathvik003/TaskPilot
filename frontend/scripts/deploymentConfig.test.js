// @vitest-environment node
/**
 * One committed source for the deployment's addresses: the committed values are the real
 * production addresses, placeholders still fail closed, and vercel.json (proxy target +
 * CSP) always agrees with deployment.config.json.
 */
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { renderSettings } from './configure-deployment.mjs';
import {
  DEPLOYMENT_CONFIG_PATH,
  VERCEL_JSON_PATH,
  readDeploymentConfig,
  validateDeploymentConfig,
  validatePublicOrigin,
  vercelJsonFor,
  vercelJsonProblems,
} from './deploymentConfig.mjs';

// The production addresses configured in commit 1f9c954 ("Configure production Vercel and
// Render URLs"). A change to deployment.config.json must be deliberate and update these too.
const PRODUCTION = {
  webOrigin: 'https://taskpilot-web-chi.vercel.app',
  apiOrigin: 'https://taskpilot-api-a9sf.onrender.com',
};
const PLACEHOLDERS = { webOrigin: 'https://taskpilot-web.invalid', apiOrigin: 'https://taskpilot-api.invalid' };
const viteBin = (dir) => path.join(dir, 'node_modules', 'vite', 'bin', 'vite.js');
const buildEnv = () => {
  const env = { ...process.env, VERCEL: '1' };
  delete env.VITE_AUTH_API_BASE_URL; // must be empty on Vercel (see vite.config.js)
  return env;
};

const WEB = 'https://taskpilot-web.vercel.app';
const API = 'https://taskpilot-api.onrender.com';
const committedVercel = () => JSON.parse(fs.readFileSync(VERCEL_JSON_PATH, 'utf8'));
const csp = (v) => v.headers.flatMap((b) => b.headers).find((h) => h.key === 'Content-Security-Policy').value;

describe('deployment addresses', () => {
  it('the committed values are the configured production addresses and pass validation', () => {
    const committed = readDeploymentConfig();
    expect(committed).toEqual(PRODUCTION);
    expect(validateDeploymentConfig(committed)).toEqual(PRODUCTION);
  });

  it('placeholder addresses are still refused', () => {
    expect(() => validateDeploymentConfig(PLACEHOLDERS)).toThrow(/placeholder/);
    expect(() => validateDeploymentConfig({ ...PRODUCTION, apiOrigin: PLACEHOLDERS.apiOrigin })).toThrow(/placeholder/);
  });

  it('the committed vercel.json agrees with the committed config', () => {
    expect(vercelJsonProblems(committedVercel(), readDeploymentConfig().apiOrigin)).toEqual([]);
  });

  it('accepts only exact public https origins, and two different ones', () => {
    expect(validateDeploymentConfig({ webOrigin: WEB, apiOrigin: API })).toEqual({ webOrigin: WEB, apiOrigin: API });
    for (const bad of [
      'http://x.vercel.app', 'https://x.vercel.app/', 'https://x.vercel.app/app', 'https://u:p@x.vercel.app',
      'https://localhost', 'https://127.0.0.1', 'https://intranet', 'https://x.test', 'not a url', undefined,
    ]) {
      expect(() => validatePublicOrigin(bad, 'o'), String(bad)).toThrow();
    }
    expect(() => validateDeploymentConfig({ webOrigin: API, apiOrigin: API })).toThrow(/differ/);
  });

  it('vercel.json: /api is proxied first to the API, which is also the only extra connect-src', () => {
    const v = vercelJsonFor(committedVercel(), API);
    expect(v.rewrites[0]).toEqual({ source: '/api/:path*', destination: `${API}/api/:path*` });
    // The SPA fallback never swallows /api.
    expect(v.rewrites[1].source).toContain('api/');
    const policy = csp(v);
    expect(policy).toContain(`connect-src 'self' ${API}`);
    expect(policy).toContain("img-src 'self' data: blob:;");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).toContain("form-action 'self'");
    expect(policy).not.toContain('taskpilot.com');
    // Every other header and setting is untouched.
    const before = committedVercel();
    expect(v.headers.length).toBe(before.headers.length);
    expect(v.rewrites.slice(1)).toEqual(before.rewrites.slice(1));
    expect(vercelJsonProblems(v, API)).toEqual([]);
    expect(vercelJsonProblems(v, 'https://other.onrender.com')).not.toEqual([]);
  });

  it('prints the matching Render address settings', () => {
    expect(renderSettings({ webOrigin: WEB, apiOrigin: API })).toEqual({
      WEB_APP_BASE_URL: WEB,
      CORS_ALLOWED_ORIGINS: WEB,
      GOOGLE_OAUTH_REDIRECT_URI: `${WEB}/api/auth/google/callback`,
      TRUSTED_HOSTS: 'taskpilot-api.onrender.com',
      TASKPILOT_TOKEN_ISSUER: API,
    });
  });

  it('a production web build (VERCEL=1) succeeds with the configured addresses', () => {
    const frontend = path.dirname(DEPLOYMENT_CONFIG_PATH);
    const out = fs.mkdtempSync(path.join(os.tmpdir(), 'tp-vercel-build-'));
    try {
      const res = spawnSync(process.execPath, [viteBin(frontend), 'build', '--outDir', out, '--emptyOutDir'], {
        cwd: frontend,
        env: buildEnv(),
        encoding: 'utf8',
        timeout: 120_000,
      });
      expect(res.status, `${res.stdout}${res.stderr}`).toBe(0);
      expect(fs.existsSync(path.join(out, 'index.html'))).toBe(true);
    } finally {
      fs.rmSync(out, { recursive: true, force: true });
    }
  }, 130_000);

  it('a production web build (VERCEL=1) still refuses placeholder addresses (fail closed)', () => {
    // A disposable copy of the build setup with placeholder addresses; the real
    // deployment.config.json is never touched.
    const frontend = path.dirname(DEPLOYMENT_CONFIG_PATH);
    const work = fs.mkdtempSync(path.join(os.tmpdir(), 'tp-placeholder-build-'));
    const out = path.join(work, 'out');
    try {
      for (const name of ['vite.config.js', 'package.json', 'vercel.json']) fs.copyFileSync(path.join(frontend, name), path.join(work, name));
      fs.cpSync(path.join(frontend, 'scripts'), path.join(work, 'scripts'), { recursive: true });
      fs.writeFileSync(path.join(work, 'deployment.config.json'), JSON.stringify(PLACEHOLDERS));
      fs.symlinkSync(path.join(frontend, 'node_modules'), path.join(work, 'node_modules'), 'junction');
      const res = spawnSync(process.execPath, [viteBin(work), 'build', '--outDir', out, '--emptyOutDir'], {
        cwd: work,
        env: buildEnv(),
        encoding: 'utf8',
        timeout: 120_000,
      });
      expect(res.status).not.toBe(0);
      expect(`${res.stdout}${res.stderr}`).toMatch(/placeholder/);
      expect(fs.existsSync(path.join(out, 'index.html'))).toBe(false);
    } finally {
      // Remove the junction itself first; only if that worked is the copy deleted, so the
      // shared node_modules can never be reached through it.
      const link = path.join(work, 'node_modules');
      let linkGone = true;
      try {
        if (fs.lstatSync(link, { throwIfNoEntry: false })) fs.unlinkSync(link);
      } catch {
        linkGone = false;
      }
      if (linkGone) fs.rmSync(work, { recursive: true, force: true });
    }
  }, 130_000);
});
