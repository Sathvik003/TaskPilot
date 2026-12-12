// @vitest-environment node
/**
 * One committed source for the deployment's addresses: placeholders fail closed, and
 * vercel.json (proxy target + CSP) always agrees with deployment.config.json.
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

const WEB = 'https://taskpilot-web.vercel.app';
const API = 'https://taskpilot-api.onrender.com';
const committedVercel = () => JSON.parse(fs.readFileSync(VERCEL_JSON_PATH, 'utf8'));
const csp = (v) => v.headers.flatMap((b) => b.headers).find((h) => h.key === 'Content-Security-Policy').value;

describe('deployment addresses', () => {
  it('the committed values are placeholders that every production build refuses', () => {
    const committed = readDeploymentConfig();
    expect(committed.webOrigin).toMatch(/\.invalid$/);
    expect(committed.apiOrigin).toMatch(/\.invalid$/);
    expect(() => validateDeploymentConfig(committed)).toThrow(/placeholder/);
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

  it('a production web build (VERCEL=1) refuses the placeholders', () => {
    const vite = path.join(path.dirname(DEPLOYMENT_CONFIG_PATH), 'node_modules', 'vite', 'bin', 'vite.js');
    const out = fs.mkdtempSync(path.join(os.tmpdir(), 'tp-vercel-build-'));
    try {
      const res = spawnSync(process.execPath, [vite, 'build', '--outDir', out, '--emptyOutDir'], {
        cwd: path.dirname(DEPLOYMENT_CONFIG_PATH),
        env: { ...process.env, VERCEL: '1' },
        encoding: 'utf8',
        timeout: 120_000,
      });
      expect(res.status).not.toBe(0);
      expect(`${res.stdout}${res.stderr}`).toMatch(/placeholder/);
      expect(fs.readdirSync(out)).toEqual([]);
    } finally {
      fs.rmSync(out, { recursive: true, force: true });
    }
  }, 130_000);
});
