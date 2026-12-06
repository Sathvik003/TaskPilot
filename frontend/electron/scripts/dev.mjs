/**
 * `npm run desktop:dev` — starts the Vite dev server (unless TASKPILOT_RENDERER_URL is
 * given) and then the Electron shell, which starts and supervises the local backend.
 * Closing the Electron window stops everything; the backend is stopped by Electron's
 * safe quit flow, never by this script.
 */
import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import electronPath from 'electron';
import { createServer } from 'vite';

const electronDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const frontendDir = path.resolve(electronDir, '..');

async function startRenderer() {
  if (process.env.TASKPILOT_RENDERER_URL) return { url: process.env.TASKPILOT_RENDERER_URL, server: null };
  const port = Number(process.env.TASKPILOT_RENDERER_PORT || 5173);
  const url = `http://localhost:${port}`;
  const server = await createServer({
    root: frontendDir,
    configFile: path.join(frontendDir, 'vite.config.js'),
    server: { host: 'localhost', port, strictPort: true },
    clearScreen: false,
  });
  try {
    await server.listen();
    return { url, server };
  } catch (err) {
    await server.close();
    if (err && err.code === 'EADDRINUSE') {
      // A dev server is already running there (e.g. `npm run dev`): reuse it.
      const resp = await fetch(url).catch(() => null);
      if (resp && resp.ok && (await resp.text()).includes('id="root"')) {
        console.log(`[desktop:dev] Reusing the dev server already running at ${url}`);
        return { url, server: null };
      }
      throw new Error(`Port ${port} is used by another program. Set TASKPILOT_RENDERER_PORT to a free port.`);
    }
    throw err;
  }
}

const { url, server } = await startRenderer();
console.log(`[desktop:dev] Interface: ${url}`);

// Extra arguments (`npm run desktop:dev -- --some-electron-flag`) are passed to Electron.
const child = spawn(electronPath, [path.join(electronDir, 'main.cjs'), ...process.argv.slice(2)], {
  stdio: 'inherit',
  env: { ...process.env, TASKPILOT_RENDERER_URL: url },
});

child.on('exit', async (code) => {
  if (server) await server.close();
  process.exit(code ?? 0);
});
