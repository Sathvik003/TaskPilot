# TaskPilot Windows packaging

Builds the TaskPilot Windows installer: the Electron app, the React interface served over
`app://taskpilot`, and the Python backend bundled with PyInstaller (one-folder).

## Build

```
cd frontend
npm run desktop:package
```

This runs `node ../packaging/build-desktop.mjs`, which:

1. builds the interface (`vite build` → `frontend/dist`);
2. creates a separate build virtualenv (`%LOCALAPPDATA%\TaskPilot-build\pyvenv`, never
   `backend/venv`), installs `backend/requirements.txt` and PyInstaller, and builds
   `packaging/backend/taskpilot-backend.spec` → `backend-dist\taskpilot-backend`;
3. stages the app: a `package.json` with no dependencies, the Electron main-process code
   (no tests, no dev scripts) and `dist/`;
4. runs electron-builder (`electron-builder.config.cjs`).

Output: `%LOCALAPPDATA%\TaskPilot-build\release-production\TaskPilot-Setup-<version>.exe`.
Options: `--skip-frontend`, `--skip-backend` (reuse the previous output), `--out <folder>`.

The installed app uses the API origin from `frontend/deployment.config.json`, baked in at build
time (for example `https://<service>.onrender.com`). That origin is also the token issuer it
verifies. Its backend runs in verify-only mode. A production build refuses the committed
`*.invalid` placeholders, so run `node frontend/scripts/configure-deployment.mjs --web … --api …`
first. Nothing in the environment can change the API, the renderer, the backend executable or
the port.

## What the installer does

- Per-user install to `%LOCALAPPDATA%\Programs\TaskPilot` (the folder can be changed). No
  administrator rights are needed (`asInvoker`, no elevation helper).
- Creates a Start-menu shortcut only, no desktop shortcut.
- Uninstalling or updating replaces the program folder only. It never deletes:
  - `%APPDATA%\TaskPilot`: logs and the encrypted sign-in session;
  - `%LOCALAPPDATA%\TaskPilot\data`: history, conversion records and backups;
  - `%LOCALAPPDATA%\TaskPilot\auth`: the public-key cache;
  - converted files and organized folders.

## End-to-end test (test build)

A test build is a separate installer ("TaskPilot Test"). It talks to a fake TaskPilot API on
this computer instead of the production API, and keeps all of its data below
`TASKPILOT_TEST_ROOT`:

```
node packaging/build-desktop.mjs --profile test --test-api-origin http://127.0.0.1:18443 --skip-backend
"<release-test>\TaskPilot-Test-Setup-<version>.exe" /S /currentuser /D=<temp>\install
backend\venv\Scripts\python.exe -I packaging\test\make_fixtures.py <temp>\work
node packaging/test/e2e-packaged.mjs <temp>\install <temp>\work
"<temp>\install\Uninstall TaskPilot Test.exe" /S /currentuser
```

`test/fake_taskpilot_api.py` runs the real auth service with a throwaway in-memory signing
key, temporary SQLite databases and mock email. Duplicate review and Empty Section are only
previewed, because running them moves files to the real Desktop.

## Before release

- Code-sign the installer, the app executable and `taskpilot-backend.exe` (an EV certificate
  is recommended for SmartScreen). Nothing is signed yet.
- Add an application icon (`packaging/resources/icon.ico`). The default Electron icon is used
  for now.
