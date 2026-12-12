#!/usr/bin/env node
/**
 * Sets the deployment's public addresses (no secrets) in the committed configuration:
 *
 *   node scripts/configure-deployment.mjs --web https://<project>.vercel.app --api https://<service>.onrender.com
 *   node scripts/configure-deployment.mjs --check      verify the committed files agree (no changes)
 *
 * Updates frontend/deployment.config.json and frontend/vercel.json (the /api proxy target
 * and the CSP connect-src), then prints the matching non-secret Render settings.
 */
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import {
  DEPLOYMENT_CONFIG_PATH,
  VERCEL_JSON_PATH,
  readDeploymentConfig,
  validateDeploymentConfig,
  vercelJsonFor,
  vercelJsonProblems,
} from './deploymentConfig.mjs';

export function renderSettings({ webOrigin, apiOrigin }) {
  return {
    WEB_APP_BASE_URL: webOrigin,
    CORS_ALLOWED_ORIGINS: webOrigin,
    GOOGLE_OAUTH_REDIRECT_URI: `${webOrigin}/api/auth/google/callback`,
    TRUSTED_HOSTS: new URL(apiOrigin).hostname,
    TASKPILOT_TOKEN_ISSUER: apiOrigin,
  };
}

function parseArgs(argv) {
  const opts = { web: null, api: null, check: false };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--web') opts.web = argv[++i];
    else if (a === '--api') opts.api = argv[++i];
    else if (a === '--check') opts.check = true;
    else throw new Error(`Unknown argument: ${a}`);
  }
  if (!opts.check && (!opts.web || !opts.api)) throw new Error('Usage: --web <https origin> --api <https origin>, or --check.');
  return opts;
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  const vercel = JSON.parse(fs.readFileSync(VERCEL_JSON_PATH, 'utf8'));
  if (opts.check) {
    const cfg = validateDeploymentConfig(readDeploymentConfig());
    const problems = vercelJsonProblems(vercel, cfg.apiOrigin);
    if (problems.length) throw new Error(problems.join('; '));
    console.log('[deployment] frontend/deployment.config.json and frontend/vercel.json agree.');
    return;
  }
  const cfg = validateDeploymentConfig({ webOrigin: opts.web, apiOrigin: opts.api });
  fs.writeFileSync(DEPLOYMENT_CONFIG_PATH, `${JSON.stringify(cfg, null, 2)}\n`);
  fs.writeFileSync(VERCEL_JSON_PATH, `${JSON.stringify(vercelJsonFor(vercel, cfg.apiOrigin), null, 2)}\n`);
  console.log('[deployment] updated frontend/deployment.config.json and frontend/vercel.json.');
  console.log('[deployment] Render environment (non-secret; enter in the Render Dashboard):');
  for (const [k, v] of Object.entries(renderSettings(cfg))) console.log(`  ${k}=${v}`);
  console.log('[deployment] Google Cloud Console authorized redirect URI:');
  console.log(`  ${cfg.webOrigin}/api/auth/google/callback`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    main();
  } catch (err) {
    console.error(`[deployment] ${err.message}`);
    process.exit(1);
  }
}
