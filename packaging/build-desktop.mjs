#!/usr/bin/env node
/**
 * Builds the TaskPilot Windows installer (Phase 4 Step 6).
 *
 *   node packaging/build-desktop.mjs                       production installer
 *   node packaging/build-desktop.mjs --profile test --test-api-origin http://127.0.0.1:18443
 *                                                          test installer (fake API on this computer)
 *   --skip-frontend / --skip-backend                       reuse the previous build output
 *   --out <folder>                                         build folder (default %LOCALAPPDATA%\TaskPilot-build)
 *
 * Steps:
 *   1. frontend: `vite build` -> frontend/dist
 *   2. backend: a dedicated build virtualenv (<out>\pyvenv, never backend/venv) with
 *      backend/requirements.txt + PyInstaller, then the one-folder build
 *      (packaging/backend/taskpilot-backend.spec) -> <out>\backend-dist\taskpilot-backend
 *   3. stage the app: package.json (no dependencies; build profile baked in), the Electron
 *      main-process code (no tests, no dev scripts, no Python runner) and dist/
 *   4. electron-builder (packaging/electron-builder.config.cjs) -> <out>\release-<profile>
 *
 * Nothing secret is read or written: no .env, no keys, no databases. The production
 * profile targets the API origin in frontend/deployment.config.json (baked into the app
 * package; also the token issuer). A production build refuses the committed *.invalid
 * placeholders, so run frontend/scripts/configure-deployment.mjs first.
 */
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const PACKAGING_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(PACKAGING_DIR, '..');
const FRONTEND = path.join(REPO, 'frontend');
const ELECTRON_SRC = path.join(FRONTEND, 'electron');
const requireFromFrontend = createRequire(path.join(FRONTEND, 'package.json'));
const PYINSTALLER_VERSION = '6.22.3';

function parseArgs(argv) {
  const opts = { profile: 'production', testApiOrigin: null, skipFrontend: false, skipBackend: false, out: null };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--profile') opts.profile = argv[++i];
    else if (a === '--test-api-origin') opts.testApiOrigin = argv[++i];
    else if (a === '--skip-frontend') opts.skipFrontend = true;
    else if (a === '--skip-backend') opts.skipBackend = true;
    else if (a === '--out') opts.out = argv[++i];
    else throw new Error(`Unknown option: ${a}`);
  }
  if (!['production', 'test'].includes(opts.profile)) throw new Error('--profile must be production or test.');
  if (opts.profile === 'production' && opts.testApiOrigin) throw new Error('--test-api-origin is only for --profile test.');
  if (opts.profile === 'test' && !/^http:\/\/127\.0\.0\.1:\d{2,5}$/.test(opts.testApiOrigin || '')) {
    throw new Error('--profile test needs --test-api-origin http://127.0.0.1:<port>.');
  }
  const localAppData = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local');
  opts.out = path.resolve(opts.out || path.join(localAppData, 'TaskPilot-build'));
  return opts;
}

function run(cmd, args, { cwd, env } = {}) {
  console.log(`[build] ${path.basename(cmd)} ${args.join(' ')}`);
  const res = spawnSync(cmd, args, { cwd, env: env || process.env, stdio: 'inherit', shell: false, windowsHide: true });
  if (res.error) throw res.error;
  if (res.status !== 0) throw new Error(`${path.basename(cmd)} failed with exit code ${res.status}`);
}

/** The Python used only to create the build virtualenv (same version as backend/venv). */
function basePython() {
  const cfg = path.join(REPO, 'backend', 'venv', 'pyvenv.cfg');
  if (fs.existsSync(cfg)) {
    const home = /^home\s*=\s*(.+)$/m.exec(fs.readFileSync(cfg, 'utf8'));
    if (home) {
      const exe = path.join(home[1].trim(), 'python.exe');
      if (fs.existsSync(exe)) return exe;
    }
  }
  throw new Error('Cannot find the base Python interpreter (backend/venv/pyvenv.cfg).');
}

function buildFrontend() {
  const viteBin = path.join(FRONTEND, 'node_modules', 'vite', 'bin', 'vite.js');
  run(process.execPath, [viteBin, 'build'], { cwd: FRONTEND });
}

function buildBackend(out) {
  const venv = path.join(out, 'pyvenv');
  const py = path.join(venv, 'Scripts', 'python.exe');
  if (!fs.existsSync(py)) run(basePython(), ['-I', '-m', 'venv', venv]);
  // Clean build environment: no user site, no PYTHON* variables, no .env.
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !/^PYTHON/i.test(k)));
  run(py, ['-I', '-m', 'pip', 'install', '--disable-pip-version-check', '-q', '-r', path.join(REPO, 'backend', 'requirements.txt'), `pyinstaller==${PYINSTALLER_VERSION}`], { env });
  run(py, ['-I', '-m', 'PyInstaller', '--noconfirm', '--clean', '--log-level', 'WARN',
    '--distpath', path.join(out, 'backend-dist'), '--workpath', path.join(out, 'pyi-work'),
    path.join(PACKAGING_DIR, 'backend', 'taskpilot-backend.spec')], { cwd: path.join(PACKAGING_DIR, 'backend'), env });
}

const STAGE_EXCLUDE = new Set(['__tests__', 'python', 'scripts', '__pycache__', 'fixtures']);

function copyElectronSources(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    if (STAGE_EXCLUDE.has(entry.name)) continue;
    const from = path.join(src, entry.name);
    const to = path.join(dest, entry.name);
    if (entry.isDirectory()) copyElectronSources(from, to);
    else if (entry.isFile() && entry.name.endsWith('.cjs') && !/\.test\./.test(entry.name)) fs.copyFileSync(from, to);
  }
}

/** The production API origin from frontend/deployment.config.json, checked exactly as the
 *  installed app will check it (placeholders and non-public origins are refused). */
function productionApiOrigin() {
  const { parseProductionApiOrigin } = requireFromFrontend('./electron/config.cjs');
  const cfg = JSON.parse(fs.readFileSync(path.join(FRONTEND, 'deployment.config.json'), 'utf8'));
  return parseProductionApiOrigin(cfg.apiOrigin);
}

function stageApp(opts, version) {
  const stage = path.join(opts.out, `app-${opts.profile}`);
  fs.rmSync(stage, { recursive: true, force: true });
  fs.mkdirSync(stage, { recursive: true });
  const dist = path.join(FRONTEND, 'dist');
  if (!fs.existsSync(path.join(dist, 'index.html'))) throw new Error('frontend/dist is missing: build the frontend first.');
  fs.cpSync(dist, path.join(stage, 'dist'), { recursive: true, filter: (p) => !p.endsWith('.map') });
  copyElectronSources(ELECTRON_SRC, path.join(stage, 'electron'));
  const taskpilotBuild = opts.profile === 'test'
    ? { profile: 'test', apiOrigin: opts.testApiOrigin }
    : { profile: 'production', apiOrigin: productionApiOrigin() };
  const pkg = {
    name: opts.profile === 'test' ? 'taskpilot-test' : 'taskpilot',
    productName: opts.profile === 'test' ? 'TaskPilot Test' : 'TaskPilot',
    version,
    description: 'TaskPilot desktop',
    author: 'TaskPilot',
    private: true,
    main: 'electron/main.cjs',
    taskpilotBuild,
  };
  fs.writeFileSync(path.join(stage, 'package.json'), `${JSON.stringify(pkg, null, 2)}\n`);
  return stage;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  // Refuse a production build with placeholder addresses before spending time building.
  if (opts.profile === 'production') productionApiOrigin();
  fs.mkdirSync(opts.out, { recursive: true });
  const frontendPkg = JSON.parse(fs.readFileSync(path.join(FRONTEND, 'package.json'), 'utf8'));
  const version = frontendPkg.version;
  const electronVersion = JSON.parse(fs.readFileSync(requireFromFrontend.resolve('electron/package.json'), 'utf8')).version;

  if (!opts.skipFrontend) buildFrontend();
  if (!opts.skipBackend) buildBackend(opts.out);
  const backendDist = path.join(opts.out, 'backend-dist', 'taskpilot-backend');
  if (!fs.existsSync(path.join(backendDist, 'taskpilot-backend.exe'))) throw new Error('The backend build is missing.');

  const stageDir = stageApp(opts, version);
  const outputDir = path.join(opts.out, `release-${opts.profile}`);
  fs.rmSync(outputDir, { recursive: true, force: true });
  const { createBuilderConfig } = await import(pathToFileURL(path.join(PACKAGING_DIR, 'electron-builder.config.cjs')).href);
  const builder = requireFromFrontend('electron-builder');
  const config = createBuilderConfig({ stageDir, outputDir, backendDist, electronVersion, buildProfile: opts.profile, version });
  const artifacts = await builder.build({ targets: builder.Platform.WINDOWS.createTarget(), config, projectDir: stageDir });
  for (const file of artifacts.filter((f) => f.endsWith('.exe'))) {
    console.log(`[build] installer: ${file} (${(fs.statSync(file).size / 1024 / 1024).toFixed(1)} MiB)`);
  }
}


main().catch((err) => {
  console.error(`[build] failed: ${err && err.message}`);
  process.exit(1);
});
