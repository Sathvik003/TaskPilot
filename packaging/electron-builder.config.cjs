'use strict';
/**
 * electron-builder configuration for the TaskPilot Windows installer (Phase 4 Step 6).
 * Used by packaging/build-desktop.mjs, which stages the app (built interface + Electron
 * main-process code + a package.json without dependencies) and the PyInstaller backend.
 *
 * Installer (NSIS):
 *   - per-user, no administrator rights: installs to %LOCALAPPDATA%\Programs\TaskPilot
 *     (the folder can be changed); asInvoker manifest, no elevation helper.
 *   - Start-menu shortcut only (no desktop shortcut).
 *   - Uninstall removes the program folder only. It never deletes user data:
 *       %APPDATA%\TaskPilot             (window state, logs, encrypted sign-in session)
 *       %LOCALAPPDATA%\TaskPilot\data   (history, conversion records, backups)
 *       %LOCALAPPDATA%\TaskPilot\auth   (public-key cache)
 *       converted files and organized folders wherever the user put them.
 *     An update (installing a newer version over an older one) replaces the program folder
 *     the same way, so updates and user data stay separate.
 * Electron fuses: no ELECTRON_RUN_AS_NODE, NODE_OPTIONS or --inspect; code only from the
 * integrity-checked app.asar; no extra file:// privileges; encrypted cookies.
 */
const path = require('node:path');

function createBuilderConfig({ stageDir, outputDir, backendDist, electronVersion, buildProfile, version }) {
  const test = buildProfile === 'test';
  return {
    appId: test ? 'com.taskpilot.desktop.test' : 'com.taskpilot.desktop',
    productName: test ? 'TaskPilot Test' : 'TaskPilot',
    copyright: 'Copyright © TaskPilot',
    electronVersion,
    directories: {
      app: stageDir,
      output: outputDir,
      buildResources: path.join(__dirname, 'resources'),
    },
    files: ['**/*', '!**/*.map'],
    asar: true,
    extraResources: [
      {
        from: backendDist,
        to: path.join('backend', 'taskpilot-backend'),
        filter: ['**/*'],
      },
    ],
    npmRebuild: false,
    nodeGypRebuild: false,
    buildDependenciesFromSource: false,
    includePdb: false,
    publish: null,
    electronFuses: {
      runAsNode: false,
      enableCookieEncryption: true,
      enableNodeOptionsEnvironmentVariable: false,
      enableNodeCliInspectArguments: false,
      enableEmbeddedAsarIntegrityValidation: true,
      onlyLoadAppFromAsar: true,
      loadBrowserProcessSpecificV8Snapshot: false,
      grantFileProtocolExtraPrivileges: false,
    },
    win: {
      target: [{ target: 'nsis', arch: ['x64'] }],
      requestedExecutionLevel: 'asInvoker',
      signAndEditExecutable: true,
      verifyUpdateCodeSignature: false,
      artifactName: `${test ? 'TaskPilot-Test' : 'TaskPilot'}-Setup-${version}.\${ext}`,
    },
    nsis: {
      oneClick: false,
      perMachine: false,
      selectPerMachineByDefault: false,
      allowElevation: false,
      packElevateHelper: false,
      allowToChangeInstallationDirectory: true,
      createDesktopShortcut: false,
      createStartMenuShortcut: true,
      shortcutName: test ? 'TaskPilot Test' : 'TaskPilot',
      uninstallDisplayName: test ? 'TaskPilot Test' : 'TaskPilot',
      deleteAppDataOnUninstall: false,
      runAfterFinish: false,
      differentialPackage: false,
      warningsAsErrors: true,
      include: path.join(__dirname, 'installer.nsh'),
    },
  };
}

module.exports = { createBuilderConfig };
