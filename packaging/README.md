# TaskPilot desktop packaging (Windows, macOS, Linux)

Builds the TaskPilot desktop app: the Electron shell, the React interface served over
`app://taskpilot`, and the Python backend bundled with PyInstaller (one-folder).

| OS | Installer | Status |
| --- | --- | --- |
| Windows 10/11 x64 | NSIS `TaskPilot-Setup-<version>.exe` | Built, installed, end-to-end tested and uninstalled on Windows 11 |
| macOS 12+ (arm64 or x64) | `TaskPilot-<version>-<arch>.dmg` (+ `.zip` for releases) | Not built yet: only the configuration is unit-tested |
| Linux x64 | `TaskPilot-<version>-<arch>.AppImage`, `taskpilot_<version>_<arch>.deb` | Not built yet: only the configuration is unit-tested |

**Build each installer on its own OS.** PyInstaller cannot cross-compile, so the macOS backend
must be built on a Mac and the Linux backend on Linux. Build on the oldest system you
support:
- on Linux, the glibc version decides which distributions can run the build;
- on macOS, the system version and the CPU architecture (`arm64` or `x64`) do.

## Build

Requirements:
- Node 20+, with `npm ci` already run in `frontend/`;
- Python 3.12+:
  - Windows: `py -3` or `python`;
  - macOS: `python3`;
  - Linux: `python3` with `python3-venv`.
- For the Linux `.deb`: `dpkg` and `fakeroot`.

```
cd frontend
npm run desktop:package
```

This runs `node ../packaging/build-desktop.mjs`, which:

1. builds the interface (`vite build` → `frontend/dist`);
2. creates a separate build virtualenv (never `backend/venv`) and installs
   `backend/requirements.txt` plus PyInstaller. It then builds
   `packaging/backend/taskpilot-backend.spec` into `backend-dist/taskpilot-backend`; the
   spec refuses to bundle `.env` files, keys, databases, backups or tests;
3. stages the app: a `package.json` with no dependencies, the Electron main-process code
   (no tests, no dev scripts) and `dist/`;
4. runs electron-builder (`electron-builder.config.cjs`) for the current OS and CPU. It never
   publishes anything.

The build folder holds everything above, plus `release-<profile>/` with the installers:

- Windows: `%LOCALAPPDATA%\TaskPilot-build`
- macOS: `~/Library/Caches/TaskPilot-build`
- Linux: `$XDG_CACHE_HOME/TaskPilot-build` or `~/.cache/TaskPilot-build`

Options:
- `--skip-frontend` and `--skip-backend` reuse the previous output;
- `--out <folder>`;
- `--maintainer "Name <email>"` sets the Linux package maintainer;
- `--github owner/repo` is described under "GitHub Releases" below.

The installed app uses the API origin from `frontend/deployment.config.json`, baked in at build
time. That origin is also the token issuer it verifies. Its backend runs in verify-only mode.
A production build refuses the committed `*.invalid` placeholders. Nothing in the environment
can change the API, the renderer, the backend executable or the port.

### Icon

The source is `resources/icon.svg`, rendered to `resources/icon.png` (1024×1024).
electron-builder generates the `.ico`, `.icns` and Linux sizes from that PNG. After changing
the SVG, regenerate the PNG:

```
cd frontend
npx electron ../packaging/resources/render-icon.cjs
```

## How the desktop app runs

- **Always desktop mode.** The Electron backend supervisor sets
  `TASKPILOT_RUNTIME_MODE=desktop`, `DATABASE_URL=` (empty) and `TASKPILOT_DB_MIGRATIONS=auto`
  after every inherited variable. This applies to both the installed app and development.
  The backend runner (`frontend/electron/python/run_backend.py`) pins the same values again
  before importing the app. It then refuses to serve an app that has any `/api/cloud` route.
  The backend's own `build_app` refuses cloud mode in a packaged build. A cloud `.env` or
  `DATABASE_URL` therefore can never point the desktop app at the cloud database.
- **Installed backend environment.** The backend gets a clean, allow-listed environment.
  - Windows: only the system and user-folder variables.
  - macOS and Linux: only `HOME`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, locale and `XDG_*`,
    with a fixed `PATH`.
  - No `PYTHON*`, proxy, key or TaskPilot variables are passed on.
- **One backend only.** A single-instance lock keeps one app running. Before starting, the
  supervisor checks port 8000:
  - if TaskPilot is already there, an installed app refuses to start;
  - if another program is there, startup stops with an error.

  `start()` refuses while a backend is already running.
- **Shutdown.** On quit, the backend is asked over its stdin control channel to finish running
  file jobs and exit. If the app dies, stdin closes and the backend drains and exits on its own.
  The supervisor force-stops it only when the user confirms. The force stop covers the
  process tree: `taskkill /T` on Windows, the backend's own process group on macOS and Linux.
- **Startup errors** name the cause:
  - "installation is incomplete … Reinstall TaskPilot" (missing backend program);
  - the port being in use;
  - a backend that exited early (with its last log lines).

  If the backend stops unexpectedly, a dialog offers a restart.
- **Local data** stays outside the program folder, so updates and uninstalling never touch it:

| OS | Data (history, conversion records, backups) | Sign-in session and logs |
| --- | --- | --- |
| Windows | `%LOCALAPPDATA%\TaskPilot\data` | `%APPDATA%\TaskPilot` |
| macOS | `~/Library/Application Support/TaskPilot/data` | `~/Library/Application Support/TaskPilot` |
| Linux | `$XDG_DATA_HOME/TaskPilot/data` or `~/.local/share/TaskPilot/data` | `~/.config/TaskPilot` |

- **Files and folders.** The page has no Node.js or file-system access: context isolation,
  the sandbox, and no Node integration. It uses five IPC helpers, each of which checks that it
  was called from the TaskPilot window:
  - `openPath`, which never launches programs, scripts, app bundles or packages: it only
    reveals them in Explorer, Finder or the file manager;
  - `selectFiles`;
  - `selectFolder`, the OS folder dialog;
  - `getClipboardFiles`;
  - `saveFileAs`.

  The installed backend has no tkinter, so folder choosing always goes through
  `selectFolder`.

  Every folder the backend scans, organizes, reviews or rolls back is checked by
  `validate_folder_path`. That check refuses drive roots, the home folder itself, system
  folders (`C:\Windows`, Program Files and AppData on Windows; `/System`, `/Library`, `/usr`,
  `/etc` and similar on macOS and Linux), `~/Library` and hidden home folders such as
  `~/.ssh` and `~/.config`.

## What the installers do

- **Windows:**
  - Per-user install to `%LOCALAPPDATA%\Programs\TaskPilot` (the folder can be changed); no
    administrator rights.
  - Start-menu shortcut only.
  - Uninstalling removes the program folder only, never the data folders above, converted
    files or organized folders.
- **macOS:**
  - Drag TaskPilot to Applications from the `.dmg`.
  - Uninstall by deleting the app; the data folders stay.
- **Linux:**
  - `.AppImage`: `chmod +x` the file and run it. It needs FUSE 2 (`libfuse2`) on recent Ubuntu.
  - `.deb`: `sudo apt install ./taskpilot_<version>_amd64.deb` installs to `/opt/TaskPilot`
    with a menu entry. `apt remove` keeps the data in the home folder.

## Code signing and notarization (required before public release)

Nothing is signed yet. Unsigned builds work, but:
- Windows SmartScreen warns about them;
- macOS Gatekeeper blocks them (right-click → Open, or `xattr -dr com.apple.quarantine`).

- **Windows.** Use an OV or EV code-signing certificate; EV builds SmartScreen reputation
  fastest. Set `CSC_LINK` (a `.pfx` path or base64) and `CSC_KEY_PASSWORD`, or use a cloud
  signing service. electron-builder signs:
  - `TaskPilot.exe`;
  - the installer;
  - `taskpilot-backend.exe`.
- **macOS:**
  - You need an Apple Developer ID Application certificate in the keychain, or set `CSC_LINK`
    and `CSC_KEY_PASSWORD`.
  - The app is built with the hardened runtime and `resources/entitlements.mac.plist`. These
    entitlements let the bundled Python backend run: JIT, unsigned executable memory, and
    library validation off.
  - electron-builder signs the nested PyInstaller binaries as part of the app.
  - Notarization runs automatically when `APPLE_TEAM_ID` is set together with either:
    - `APPLE_API_KEY`, `APPLE_API_KEY_ID` and `APPLE_API_ISSUER` (App Store Connect API key,
      recommended), or
    - `APPLE_ID` and `APPLE_APP_SPECIFIC_PASSWORD`.

    Without them, the build is signed (if a certificate is present) but not notarized.
- **Linux.** No signing is required. Optionally publish checksums (`sha256sum`) or a
  GPG-signed `SHA256SUMS` file next to the downloads.

Never commit certificates, `.p12`/`.pfx` files, API keys or passwords. Pass them as
environment variables or CI secrets only.

## GitHub Releases

Builds never publish. To produce release-ready artifacts and the update metadata files
(`latest.yml`, `latest-mac.yml`, `latest-linux.yml`) for a repository:

```
node packaging/build-desktop.mjs --github owner/repo
```

This only writes the GitHub publish settings (draft release) into the build configuration and
the metadata files. Upload the installers yourself:
- with `gh release create v<version> --draft <files>`;
- or by setting `GH_TOKEN` and running electron-builder with `--publish always` in CI.

Review the draft before publishing it. The version comes from `frontend/package.json`; bump it
before each release.

The app does not update itself yet: `electron-updater` is not included. Users download new
versions from the release page. To add automatic updates later:
1. add `electron-updater`;
2. call it from the main process;
3. keep the same `--github` settings.

Automatic updates on macOS require a signed and notarized app.

## End-to-end test (Windows test build)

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

`test/fake_taskpilot_api.py` runs the real auth service with:
- a throwaway in-memory signing key;
- temporary SQLite databases;
- mock email.

Duplicate review and Empty Section are only previewed, because running them moves files to
the real Desktop. The harness is Windows-only (it drives the NSIS installer). On macOS and
Linux, test by hand with synthetic folders until an equivalent harness exists.
