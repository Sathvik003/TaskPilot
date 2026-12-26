#!/usr/bin/env node
/**
 * End-to-end test of the INSTALLED TaskPilot test build (Phase 4 Step 6).
 *
 *   node packaging/test/e2e-packaged.mjs <installDir> <workDir>
 *
 * Uses only synthetic files and temporary databases below <workDir>:
 *   <workDir>/root      TASKPILOT_TEST_ROOT of the test build (its AppData + LocalAppData)
 *   <workDir>/files     organizer input · <workDir>/conv converter input · <workDir>/converted
 *   <workDir>/api       the fake TaskPilot API's databases (fake_taskpilot_api.py)
 * The test build talks to the fake API on http://127.0.0.1:18443 only. Nothing reaches the
 * production API. Duplicate review and Empty Section are PREVIEWED only: executing them moves
 * files to the real Windows Desktop, which this test never touches.
 *
 * The app is driven over the Chrome DevTools Protocol (test builds only; a production build
 * refuses to start with a debugging port). Tokens and OTPs stay in memory and are never
 * printed; the backend log is scanned for them at the end.
 */
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, '..', '..');
const PY = path.join(REPO, 'backend', 'venv', 'Scripts', 'python.exe');
const API_PORT = 18443;
const CDP_PORT = 9333;
const BACKEND = 'http://127.0.0.1:8000';
const EMAIL = 'e2e.user@example.test';

const [installDir, workDir] = process.argv.slice(2).map((p) => path.resolve(p));
const exe = path.join(installDir, 'TaskPilot Test.exe');
const root = path.join(workDir, 'root');
const results = [];
const secrets = new Set(); // values that must never appear in any log
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok, detail: String(detail).slice(0, 300) });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail && !ok ? `  -- ${String(detail).slice(0, 300)}` : ''}`);
}

function portFree(port) {
  return new Promise((resolve) => {
    const s = net.createServer().once('error', () => resolve(false)).once('listening', () => s.close(() => resolve(true)));
    s.listen(port, '127.0.0.1');
  });
}

async function waitFor(fn, timeoutMs, label) {
  const end = Date.now() + timeoutMs;
  let last;
  while (Date.now() < end) {
    try {
      last = await fn();
      if (last) return last;
    } catch (err) {
      last = err;
    }
    await sleep(400);
  }
  throw new Error(`timeout: ${label}${last instanceof Error ? ` (${last.message})` : ''}`);
}

// ── fake API ───────────────────────────────────────────────────────────────
let apiProc = null;
async function startApi() {
  apiProc = spawn(PY, ['-I', path.join(HERE, 'fake_taskpilot_api.py'), path.join(workDir, 'api'), String(API_PORT)], {
    cwd: path.join(REPO, 'backend'),
    stdio: ['ignore', fs.openSync(path.join(workDir, 'fake_api.log'), 'a'), fs.openSync(path.join(workDir, 'fake_api.log'), 'a')],
    windowsHide: true,
  });
  await waitFor(async () => (await fetch(`http://127.0.0.1:${API_PORT}/api/auth/jwks`)).ok, 60_000, 'fake API');
}
async function stopApi() {
  if (!apiProc) return;
  apiProc.kill();
  await waitFor(() => portFree(API_PORT), 20_000, 'fake API stop');
  apiProc = null;
}
const apiStats = async () => (await fetch(`http://127.0.0.1:${API_PORT}/__e2e__/stats`)).json();

// ── installed app ──────────────────────────────────────────────────────────
let app = null;
let ws = null;
let msgId = 0;
const pending = new Map();

async function launch(label) {
  if (!(await portFree(8000))) throw new Error('port 8000 is in use before launch');
  const env = {
    ...process.env,
    TASKPILOT_TEST_ROOT: root,
    // None of these may change anything in an installed build:
    TASKPILOT_RENDERER_URL: 'http://localhost:5173',
    TASKPILOT_AUTH_API_BASE: 'https://example.invalid',
    TASKPILOT_BACKEND_PORT: '8123',
    TASKPILOT_BACKEND_DIR: workDir,
    TASKPILOT_PYTHON: PY,
    TASKPILOT_DESKTOP_AUTH_MODE: 'local',
    TASKPILOT_ENV: 'development',
    TASKPILOT_DB_PATH: path.join(workDir, 'hijack.db'),
    PYTHONPATH: path.join(workDir, 'evil'),
    GEMINI_API_KEY: 'synthetic-not-a-key',
    // Phase 4: cloud settings must not switch the installed backend out of desktop mode.
    TASKPILOT_RUNTIME_MODE: 'cloud',
    DATABASE_URL: 'postgresql://synthetic:none@127.0.0.1:9/none',
  };
  const out = fs.openSync(path.join(workDir, `electron-${label}.log`), 'w');
  app = spawn(exe, [`--remote-debugging-port=${CDP_PORT}`], { env, stdio: ['ignore', out, out], windowsHide: false });
  app.exitCode = null;
  app.on('exit', (code) => {
    if (app) app.exitCode = code;
  });
  const target = await waitFor(async () => {
    const list = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
    return list.find((t) => t.type === 'page' && t.url.startsWith('app://'));
  }, 120_000, 'app window');
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      pending.get(msg.id)(msg);
      pending.delete(msg.id);
    }
  };
  await waitFor(() => evaluate('return document.readyState === "complete" && !!window.electronAPI'), 60_000, 'page ready');
  await evaluate(`
    window.__e2e = {
      async api(method, p, body, token) {
        const headers = {};
        if (body !== undefined) headers['Content-Type'] = 'application/json';
        if (token) headers['X-TaskPilot-Token'] = token;
        const r = await fetch('${BACKEND}' + p, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
        const text = await r.text();
        let json = null; try { json = JSON.parse(text); } catch {}
        return { status: r.status, json, text: json ? null : text.slice(0, 200) };
      },
    };
    return true;`);
  return target;
}

function cdp(method, params = {}) {
  const id = ++msgId;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => {
    pending.set(id, resolve);
    setTimeout(() => pending.has(id) && (pending.delete(id), reject(new Error(`CDP timeout: ${method}`))), 120_000);
  });
}

async function evaluate(body, arg) {
  const expression = `(async (arg) => { ${body} })(${JSON.stringify(arg ?? null)})`;
  const res = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (res.result && res.result.exceptionDetails) {
    throw new Error(res.result.exceptionDetails.exception?.description || res.result.exceptionDetails.text);
  }
  return res.result && res.result.result ? res.result.result.value : undefined;
}
const api = (method, p, body, token) => evaluate('return window.__e2e.api(arg[0], arg[1], arg[2] ?? undefined, arg[3]);', [method, p, body ?? null, token ?? null]);

function backendPids() {
  const r = spawnSync('tasklist', ['/FI', 'IMAGENAME eq taskpilot-backend.exe', '/FO', 'CSV', '/NH'], { encoding: 'utf8' });
  return (r.stdout || '').split(/\r?\n/).filter((l) => l.includes('taskpilot-backend.exe'));
}

async function quit(label) {
  try {
    await cdp('Runtime.evaluate', { expression: 'setTimeout(() => window.close(), 50); true', returnByValue: true });
  } catch {
    /* the page may already be gone */
  }
  try {
    ws.close();
  } catch {
    /* ignore */
  }
  await waitFor(() => app.exitCode !== null, 60_000, `${label}: app exit`);
  check(`${label}: app exited cleanly (code ${app.exitCode})`, app.exitCode === 0, app.exitCode);
  await waitFor(() => portFree(8000), 30_000, `${label}: backend port released`);
  check(`${label}: bundled backend stopped, port 8000 released`, backendPids().length === 0, backendPids().join(';'));
  app = null;
}

async function authStatus() {
  const r = await evaluate('return window.electronAPI.auth.getStatus();');
  return r && r.ok ? r.data : null;
}

async function waitForAuthState(mode, label) {
  return waitFor(async () => {
    const s = await authStatus();
    return s && s.state === 'authenticated' && s.mode === mode ? s : null;
  }, 60_000, `${label}: authenticated (${mode})`);
}

async function organizerToken() {
  const r = await api('GET', '/organizer/auth-token');
  const token = r.json && (r.json.token || r.json.auth_token);
  if (token) secrets.add(token);
  return token;
}

async function pollJob(p, token, label) {
  return waitFor(async () => {
    const r = await api('GET', p, undefined, token);
    const st = r.json && r.json.status;
    return st && !['QUEUED', 'PROCESSING', 'RUNNING', 'PENDING', 'IN_PROGRESS', 'queued', 'running'].includes(st) ? r.json : null;
  }, 120_000, label);
}

// ── phases ────────────────────────────────────────────────────────────────
async function run1() {
  await launch('run1');
  const loc = await evaluate('return location.href;');
  check('renderer loaded from app://taskpilot', loc.startsWith('app://taskpilot/'), loc);
  const page = await evaluate(`
    const r = await fetch('app://taskpilot/index.html');
    const trav = await fetch('app://taskpilot/..%2f..%2fpackage.json').then((x) => x.status).catch(() => 'blocked');
    const trav2 = await fetch('app://taskpilot/%2e%2e/%2e%2e/package.json').then((x) => x.status).catch(() => 'blocked');
    const missing = await fetch('app://taskpilot/assets/does-not-exist.js').then((x) => x.status).catch(() => 'blocked');
    const post = await fetch('app://taskpilot/index.html', { method: 'POST', body: 'x' }).then((x) => x.status).catch(() => 'blocked');
    window.__inlineRan = false;
    const s = document.createElement('script'); s.textContent = 'window.__inlineRan = true;'; document.head.appendChild(s);
    await new Promise((res) => setTimeout(res, 100));
    const viteClient = await fetch('http://localhost:5173/@vite/client').then(() => 'reachable').catch(() => 'blocked');
    return { csp: r.headers.get('content-security-policy'), status: r.status, trav, trav2, missing, post,
      inlineRan: window.__inlineRan, viteClient, nodeRequire: typeof require, process: typeof process,
      bridge: Object.keys(window.electronAPI).sort() };`);
  check('production CSP on app:// documents', page.csp && page.csp.includes("script-src 'self'") && !/script-src[^;]*unsafe-inline/.test(page.csp) && !page.csp.includes('ws://'), page.csp);
  check('inline script blocked by CSP', page.inlineRan === false);
  check('app:// path traversal refused', page.trav !== 200 && page.trav2 !== 200, `${page.trav}/${page.trav2}`);
  check('app:// missing asset is 404, POST refused', page.missing === 404 && page.post !== 200, `${page.missing}/${page.post}`);
  check('no dev server / Node in the page', page.viteClient === 'blocked' && page.nodeRequire === 'undefined' && page.process === 'undefined', JSON.stringify(page));
  check('preload bridge: file helpers (with the Phase 4 folder dialog), auth and optimizer only', page.bridge.join(',') === 'auth,getClipboardFiles,openPath,optimizer,saveFileAs,selectFiles,selectFolder', page.bridge.join(','));

  const home = await api('GET', '/');
  check('bundled backend on 127.0.0.1:8000 (env port override ignored)', home.status === 200 && /TaskPilot backend is running/.test(JSON.stringify(home.json)), JSON.stringify(home));
  const docs = await api('GET', '/docs');
  const localAuth = await api('GET', '/api/auth/capabilities');
  const localJwks = await api('GET', '/api/auth/jwks');
  const localOpt = await api('POST', '/optimize', { code: 'x' });
  check('verify-only backend: no docs, no local auth routes, no local optimizer', docs.status === 404 && localAuth.status === 404 && localJwks.status === 404 && [404, 405].includes(localOpt.status), `${docs.status}/${localAuth.status}/${localJwks.status}/${localOpt.status}`);
  const cloudRoute = await api('GET', '/api/cloud/limits');
  check('desktop mode despite TASKPILOT_RUNTIME_MODE=cloud / DATABASE_URL: no /api/cloud routes', cloudRoute.status === 404, cloudRoute.status);
  const anon = await api('GET', '/organizer/sessions');
  check('signed out: local data refused (401)', anon.status === 401, anon.status);
  // fetch() drops a custom Host header, so use a raw request.
  const evilHost = await new Promise((resolve) => {
    http.get({ host: '127.0.0.1', port: 8000, path: '/', headers: { Host: 'evil.example' } }, (res) => { res.resume(); resolve(res.statusCode); }).on('error', () => resolve('error'));
  });
  check('backend rejects foreign Host header', evilHost === 400, evilHost);
  const cors = await fetch(`${BACKEND}/organizer/sessions`, { method: 'OPTIONS', headers: { Origin: 'http://localhost:5173', 'Access-Control-Request-Method': 'GET' } });
  const corsApp = await fetch(`${BACKEND}/organizer/sessions`, { method: 'OPTIONS', headers: { Origin: 'app://taskpilot', 'Access-Control-Request-Method': 'GET' } });
  check('CORS: only app://taskpilot allowed', !cors.headers.get('access-control-allow-origin') && corsApp.headers.get('access-control-allow-origin') === 'app://taskpilot', `${cors.headers.get('access-control-allow-origin')}|${corsApp.headers.get('access-control-allow-origin')}`);

  // Sign-up and sign-in through the fake API (main process); OTP read over loopback, never printed.
  const caps = ((await evaluate('return window.electronAPI.auth.capabilities();')) || {}).data || {};
  const reg = await evaluate('return window.electronAPI.auth.startRegistration(arg);', {
    fullName: 'E2E Synthetic User', email: EMAIL, acceptedTerms: true, acceptedPrivacy: true,
    termsVersion: caps.current_terms_version || caps.currentTermsVersion, privacyVersion: caps.current_privacy_version || caps.currentPrivacyVersion,
  });
  const { otp } = await (await fetch(`http://127.0.0.1:${API_PORT}/__e2e__/otp`)).json();
  check('registration code sent (mock email)', !!otp, JSON.stringify(reg));
  secrets.add(otp);
  const ver = await evaluate('return window.electronAPI.auth.verifyCode(arg);', { email: EMAIL, otp, purpose: 'register' });
  check('verification accepted', ver && ver.ok, JSON.stringify(ver) + ' ' + JSON.stringify(await authStatus()));
  const st = await waitForAuthState('online', 'run1');
  check('signed in through the TaskPilot API (test build: loopback fake)', !!st, st && st.state);
  const statusText = JSON.stringify(st);
  check('renderer status carries no tokens', !/eyJ[A-Za-z0-9_-]{10,}/.test(statusText), '');

  const sessions = await api('GET', '/organizer/sessions');
  check('signed in: local data available (token verified with remote JWKS)', sessions.status === 200, sessions.status);
  const stats1 = await apiStats();
  check('backend fetched the public JWKS from the API', stats1.jwks >= 1, JSON.stringify(stats1));
  const cache = path.join(root, 'LocalAppData', 'TaskPilot', 'auth', 'remote_jwks_cache.json');
  const cacheText = fs.existsSync(cache) ? fs.readFileSync(cache, 'utf8') : '';
  check('JWKS cache below the app data folder, public keys only', cacheText.includes('"x"') && !/"d"\s*:/.test(cacheText), cache);

  // Remote Code Optimizer (main process + desktop access token).
  const opt = await evaluate('return window.electronAPI.optimizer.run({ code: "  print(1)  ", language: "Python", context: "" });');
  const stats2 = await apiStats();
  check('remote Code Optimizer authenticated via the API', opt && opt.ok !== false && JSON.stringify(opt).includes('print(1)') && stats2.optimize === stats1.optimize + 1, JSON.stringify(opt).slice(0, 200));

  // Organizer: scan → organize (temp folder only) → history.
  const token = await organizerToken();
  check('organizer auth token issued', !!token);
  for (const forbidden of [process.env.SystemRoot || 'C:\\Windows', process.env.APPDATA, 'C:\\']) {
    if (!forbidden) continue;
    const refused = await api('POST', '/organizer/scan', { folder_path: forbidden, include_subfolders: false, detect_duplicates: false, generate_plan: false }, token);
    check(`scan of a protected location refused (${forbidden.length > 3 ? path.basename(forbidden) : 'drive root'})`, refused.status === 400, refused.status);
  }
  const filesDir = path.join(workDir, 'files');
  const scan = await api('POST', '/organizer/scan', { folder_path: filesDir, include_subfolders: true, detect_duplicates: true, generate_plan: true }, token);
  check('organizer scan', scan.status === 200, scan.status + ' ' + (scan.text || JSON.stringify(scan.json).slice(0, 200)));
  const plan = scan.json || {};
  const moves = (plan.organization_plan?.entries || []).filter((e) => e.proposed_action === 'MOVE');
  check('organization plan proposes moves', moves.length >= 3, moves.length);
  const dupGroups = plan.duplicates?.groups || plan.duplicates?.duplicate_groups || [];
  check('duplicate detected', (plan.duplicates?.total_duplicate_groups || 0) >= 1, JSON.stringify(plan.duplicates || {}).slice(0, 200));
  check('empty file and folder detected', (plan.empty_items?.total_empty_files || 0) >= 1 && (plan.empty_items?.total_empty_folders || 0) >= 1, JSON.stringify(plan.empty_items || {}).slice(0, 200));

  // Duplicate review + Empty Section: PREVIEW only (execution writes to the real Desktop).
  const g = dupGroups[0];
  if (g) {
    const copy = g.files.find((f) => f.path !== g.suggested_retained_path) || g.files[1];
    const prev = await api('POST', '/organizer/review-duplicates/preview', {
      folder_path: filesDir, selected_duplicates: [{ original_path: copy.path, expected_hash: g.file_hash, expected_size_bytes: g.file_size_bytes, retained_copy_path: g.suggested_retained_path, group_id: g.group_id }],
    }, token);
    check('duplicate review preview', prev.status === 200, prev.status + ' ' + (prev.text || JSON.stringify(prev.json).slice(0, 200)));
  } else {
    check('duplicate review preview', false, 'no duplicate group in scan response');
  }
  const ef = plan.empty_items?.empty_files?.[0];
  const ed = plan.empty_items?.empty_folders?.[0];
  const eprev = await api('POST', '/organizer/review-empty/preview', {
    folder_path: filesDir,
    selected_empty_files: ef ? [{ original_path: ef.path, expected_size_bytes: 0, expected_modified_date: ef.modified_date }] : [],
    selected_empty_folders: ed ? [{ original_path: ed.path, relative_path: ed.relative_path }] : [],
  }, token);
  check('empty section preview', eprev.status === 200, eprev.status + ' ' + (eprev.text || JSON.stringify(eprev.json).slice(0, 200)));

  const byPath = new Map((plan.files || []).map((f) => [f.path, f]));
  const exec = await api('POST', '/organizer/execute', {
    folder_path: filesDir,
    approved_moves: moves.map((m) => ({ original_path: m.original_path, category: m.category, expected_size_bytes: m.size_bytes, expected_modified_date: byPath.get(m.original_path)?.modified_date })),
  }, token);
  const moved = moves.filter((m) => fs.existsSync(m.proposed_destination_path) && !fs.existsSync(m.original_path)).length;
  check('organize executed in the synthetic folder', exec.status === 200 && moved === moves.length, `${exec.status} moved=${moved}/${moves.length} ${exec.text || JSON.stringify(exec.json).slice(0, 200)}`);

  // Converter: PNG -> PDF into a temp destination.
  const caps2 = await api('GET', '/conversion/capabilities', undefined, token);
  check('converter capabilities', caps2.status === 200, caps2.status);
  const job = await api('POST', '/conversion/jobs', { file_paths: [path.join(workDir, 'conv', 'sample.png')], target_format: 'pdf', destination_dir: path.join(workDir, 'converted') }, token);
  check('conversion job accepted', job.status === 200 && job.json?.job_id, job.status + ' ' + (job.text || JSON.stringify(job.json).slice(0, 200)));
  if (job.json?.job_id) {
    const done = await pollJob(`/conversion/jobs/${encodeURIComponent(job.json.job_id)}`, token, 'conversion');
    const out = fs.existsSync(path.join(workDir, 'converted')) ? fs.readdirSync(path.join(workDir, 'converted')) : [];
    check('conversion completed, PDF written to the chosen folder', done.status === 'COMPLETED' && out.some((f) => f.endsWith('.pdf')), `${done.status} ${out.join(',')}`);
  }
  const ch = await api('GET', '/conversion/history?limit=10', undefined, token);
  check('conversion history recorded', ch.status === 200 && JSON.stringify(ch.json).includes('sample'), ch.status);
  const hist = await api('GET', '/organizer/sessions?limit=10', undefined, token);
  const sid = hist.json?.sessions?.[0]?.session_id;
  check('organizer history recorded', hist.status === 200 && !!sid, hist.status);
  await quit('run1');
  return { sid, moves };
}

async function run2({ sid, moves }) {
  await launch('run2');
  const st = await waitForAuthState('online', 'run2');
  check('restart: session restored from the secure store', !!st, st && st.state);
  const token = await organizerToken();
  const hist = await api('GET', '/organizer/sessions?limit=10', undefined, token);
  check('restart: history persisted (AppData data folder)', hist.status === 200 && hist.json.sessions.some((s) => s.session_id === sid), hist.status);
  const rb = await api('POST', '/organizer/rollback', { session_id: sid }, token);
  const restored = moves.filter((m) => fs.existsSync(m.original_path)).length;
  check('rollback restored the synthetic files', rb.status === 200 && restored === moves.length, `${rb.status} restored=${restored}/${moves.length} ${rb.text || JSON.stringify(rb.json).slice(0, 200)}`);
  await quit('run2');
}

async function run3() {
  await stopApi(); // API unreachable: the offline lease (verified with cached public keys) must still work
  await launch('run3');
  const st = await waitForAuthState('offline', 'run3');
  check('offline: signed in with the offline lease', !!st, st && st.state);
  const r = await api('GET', '/organizer/sessions');
  check('offline: local history readable (lease verified with cached JWKS)', r.status === 200, r.status);
  const opt = await evaluate('return window.electronAPI.optimizer.run({ code: "x=1", language: "Python", context: "" }).catch((e) => ({ thrown: String(e && e.message) }));');
  check('offline: remote optimizer fails safely', !opt || opt.ok === false || opt.thrown || opt.error, JSON.stringify(opt).slice(0, 200));
  await quit('run3');
}

function finalChecks() {
  const walk = (d) => (fs.existsSync(d) ? fs.readdirSync(d, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(path.join(d, e.name)) : [path.join(d, e.name)])) : []);
  const appFiles = walk(root);
  const keys = appFiles.filter((f) => /\.pem$|\.key$|(^|[\\/])\.env|jwt_dev|dev_signing/i.test(f));
  check('no signing key or .env created by the app', keys.length === 0, keys.join(';'));
  const dataDir = path.join(root, 'LocalAppData', 'TaskPilot', 'data');
  const data = walk(dataDir).map((f) => path.relative(dataDir, f));
  check('local databases in LocalAppData\\TaskPilot\\data', data.includes('taskpilot_history.db') && data.includes('taskpilot_conversions.db'), data.join(','));
  check('environment overrides ignored (no hijack DB, no dev backend)', !fs.existsSync(path.join(workDir, 'hijack.db')));
  const installFiles = walk(installDir).filter((f) => /\.db$|\.sqlite3?$|\.env$|remote_jwks_cache/i.test(f));
  check('nothing written into the install folder', installFiles.length === 0, installFiles.join(';'));
  const logs = [
    ...walk(path.join(root, 'RoamingAppData')).filter((f) => f.endsWith('.log')),
    ...fs.readdirSync(workDir).filter((f) => f.endsWith('.log')).map((f) => path.join(workDir, f)),
  ];
  const leaks = [];
  for (const f of logs) {
    const text = fs.readFileSync(f, 'utf8');
    if (/eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}/.test(text)) leaks.push(`${path.basename(f)}: JWT`);
    if (/Bearer\s+[A-Za-z0-9_.-]{10,}/i.test(text)) leaks.push(`${path.basename(f)}: Bearer`);
    for (const s of secrets) if (s && text.includes(s)) leaks.push(`${path.basename(f)}: secret value`);
  }
  check(`logs contain no tokens, OTPs or credentials (${logs.length} files)`, leaks.length === 0, leaks.join(';'));
}

(async () => {
  let fatal = null;
  try {
    for (const p of [8000, API_PORT, CDP_PORT]) if (!(await portFree(p))) throw new Error(`port ${p} busy`);
    await startApi();
    const r1 = await run1();
    await run2(r1);
    await run3();
    finalChecks();
  } catch (err) {
    fatal = err;
    check('e2e run completed', false, err && err.stack);
  } finally {
    if (app && app.exitCode === null) app.kill();
    await stopApi().catch(() => {});
  }
  const failed = results.filter((r) => !r.ok);
  fs.writeFileSync(path.join(workDir, 'e2e-results.json'), JSON.stringify({ results, failed: failed.length }, null, 2));
  console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
  process.exit(failed.length || fatal ? 1 : 0);
})();
