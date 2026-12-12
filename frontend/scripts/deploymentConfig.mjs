/**
 * The two public addresses of a TaskPilot deployment, kept in ONE committed file
 * (frontend/deployment.config.json) and checked everywhere they are used:
 *
 *   webOrigin  the web app, e.g. https://<project>.vercel.app. It also serves /api/* by
 *              proxying to the API (frontend/vercel.json), so browser sign-in cookies are
 *              first-party and work without third-party cookies.
 *   apiOrigin  the API, e.g. https://<service>.onrender.com: the Vercel proxy target, the
 *              direct-upload target, the desktop app's API and the token issuer.
 *
 * The committed values are *.invalid placeholders: every production build refuses them, so
 * nothing can be deployed until `node scripts/configure-deployment.mjs` sets real values.
 * Nothing here is secret.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const DEPLOYMENT_CONFIG_PATH = path.join(FRONTEND_DIR, 'deployment.config.json');
export const VERCEL_JSON_PATH = path.join(FRONTEND_DIR, 'vercel.json');
export const API_PROXY_SOURCE = '/api/:path*';
const NON_PUBLIC_SUFFIXES = ['.invalid', '.test', '.example', '.localhost', '.local', '.internal'];

/** Returns the normalized origin, or throws with a message naming `label`. */
export function validatePublicOrigin(raw, label) {
  let url;
  try {
    url = new URL(String(raw));
  } catch {
    throw new Error(`${label} must be an https origin such as https://name.example.com.`);
  }
  const host = url.hostname.toLowerCase();
  if (url.protocol !== 'https:' || url.origin !== String(raw) || url.username || url.password) {
    throw new Error(`${label} must be exactly an https origin (no trailing slash, path, query or credentials).`);
  }
  if (!host.includes('.') || host === 'localhost' || /^[\d.]+$/.test(host) || host.startsWith('[')) {
    throw new Error(`${label} must use a public host name.`);
  }
  if (NON_PUBLIC_SUFFIXES.some((s) => host.endsWith(s))) {
    throw new Error(`${label} is still a placeholder (${host}); run scripts/configure-deployment.mjs first.`);
  }
  return url.origin;
}

export function validateDeploymentConfig(cfg) {
  const webOrigin = validatePublicOrigin(cfg?.webOrigin, 'webOrigin');
  const apiOrigin = validatePublicOrigin(cfg?.apiOrigin, 'apiOrigin');
  if (webOrigin === apiOrigin) throw new Error('webOrigin and apiOrigin must differ.');
  return { webOrigin, apiOrigin };
}

export function readDeploymentConfig(file = DEPLOYMENT_CONFIG_PATH) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

/** vercel.json with the proxy target and CSP set for `apiOrigin` (everything else kept). */
export function vercelJsonFor(vercel, apiOrigin) {
  const out = structuredClone(vercel);
  const proxy = out.rewrites?.find((r) => r.source === API_PROXY_SOURCE);
  if (!proxy || out.rewrites[0] !== proxy) throw new Error(`vercel.json must start its rewrites with ${API_PROXY_SOURCE}.`);
  proxy.destination = `${apiOrigin}/api/:path*`;
  let found = false;
  for (const block of out.headers || []) {
    for (const h of block.headers || []) {
      if (h.key !== 'Content-Security-Policy') continue;
      found = true;
      h.value = h.value
        .split(';')
        .map((d) => d.trim())
        .filter(Boolean)
        .map((d) => (d.startsWith('connect-src ') ? `connect-src 'self' ${apiOrigin}` : d))
        .join('; ');
    }
  }
  if (!found) throw new Error('vercel.json has no Content-Security-Policy header.');
  return out;
}

/** Problems that make vercel.json disagree with deployment.config.json (empty = consistent). */
export function vercelJsonProblems(vercel, apiOrigin) {
  try {
    const expected = vercelJsonFor(vercel, apiOrigin);
    return JSON.stringify(expected) === JSON.stringify(vercel)
      ? []
      : ['frontend/vercel.json does not match frontend/deployment.config.json (run scripts/configure-deployment.mjs)'];
  } catch (err) {
    return [err.message];
  }
}
