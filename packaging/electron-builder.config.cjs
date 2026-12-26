'use strict';
/**
 * electron-builder configuration for the TaskPilot desktop installers (Phase 4 Step 6;
 * cross-platform in Phase 4 desktop reliability). Used by packaging/build-desktop.mjs, which
 * stages the app (built interface + Electron main-process code + a package.json without
 * dependencies) and the PyInstaller backend built on the same operating system.
 *
 * Windows (NSIS .exe):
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
 * macOS (.dmg): an app bundle for the build machine's architecture (the bundled Python
 *   backend is built for one architecture), hardened runtime with packaging/resources/
 *   entitlements.mac.plist. Signing and notarization need an Apple Developer ID (see
 *   packaging/README.md); without one the build is unsigned and Gatekeeper warns.
 *   User data: ~/Library/Application Support/TaskPilot (logs, session, and data/).
 * Linux (.AppImage and .deb): user data in ~/.config/TaskPilot (logs, session) and
 *   ~/.local/share/TaskPilot/data (history, conversion records, backups).
 *
 * Electron fuses: no ELECTRON_RUN_AS_NODE, NODE_OPTIONS or --inspect; code only from the
 * integrity-checked app.asar; no extra file:// privileges; encrypted cookies.
 *
 * Releases: nothing is published by a build (publish is never run). With `github` set, the
 * build also writes the update metadata (latest*.yml) that GitHub Releases-based updaters
 * read; uploading the artifacts to a draft release is a separate, manual step.
 */
const path = require('node:path');

const RESOURCES = path.join(__dirname, 'resources');
const ICON = path.join(RESOURCES, 'icon.png');
const ENTITLEMENTS = path.join(RESOURCES, 'entitlements.mac.plist');
const PLATFORMS = new Set(['win32', 'darwin', 'linux']);

function parseGithubRepo(raw) {
  if (raw === undefined || raw === null || raw === '') return null;
  const m = /^([A-Za-z0-9-]{1,39})\/([A-Za-z0-9._-]{1,100})$/.exec(String(raw));
  if (!m || m[2] === '.' || m[2] === '..') throw new Error('--github must look like owner/repository.');
  return { provider: 'github', owner: m[1], repo: m[2], releaseType: 'draft' };
}

function createBuilderConfig({
  stageDir,
  outputDir,
  backendDist,
  electronVersion,
  buildProfile,
  version,
  platform = process.platform,
  arch = process.arch,
  github = null,
}) {
  if (!PLATFORMS.has(platform)) throw new Error(`Unsupported platform: ${platform}`);
  const test = buildProfile === 'test';
  const product = test ? 'TaskPilot Test' : 'TaskPilot';
  const fileBase = test ? 'TaskPilot-Test' : 'TaskPilot';
  const publish = parseGithubRepo(github);
  return {
    appId: test ? 'com.taskpilot.desktop.test' : 'com.taskpilot.desktop',
    productName: product,
    copyright: 'Copyright © TaskPilot',
    electronVersion,
    directories: {
      app: stageDir,
      output: outputDir,
      buildResources: RESOURCES,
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
    publish,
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
      icon: ICON,
      requestedExecutionLevel: 'asInvoker',
      signAndEditExecutable: true,
      verifyUpdateCodeSignature: false,
      artifactName: `${fileBase}-Setup-${version}.\${ext}`,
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
      shortcutName: product,
      uninstallDisplayName: product,
      deleteAppDataOnUninstall: false,
      runAfterFinish: false,
      differentialPackage: false,
      warningsAsErrors: true,
      include: path.join(__dirname, 'installer.nsh'),
    },
    mac: {
      target: [{ target: 'dmg', arch: [arch] }, ...(publish ? [{ target: 'zip', arch: [arch] }] : [])],
      icon: ICON,
      category: 'public.app-category.productivity',
      minimumSystemVersion: '12.0',
      hardenedRuntime: true,
      gatekeeperAssess: false,
      entitlements: ENTITLEMENTS,
      entitlementsInherit: ENTITLEMENTS,
      // Signed only when a Developer ID is available (CSC_LINK / keychain); notarized only
      // when the APPLE_* credentials are set (see packaging/README.md).
      notarize: Boolean(process.env.APPLE_TEAM_ID && (process.env.APPLE_API_KEY || process.env.APPLE_ID)),
      artifactName: `${fileBase}-${version}-\${arch}.\${ext}`,
      extendInfo: {
        // Shown by macOS the first time the backend reads one of these folders.
        NSDesktopFolderUsageDescription: 'TaskPilot organizes, reviews and converts files in folders you choose.',
        NSDocumentsFolderUsageDescription: 'TaskPilot organizes, reviews and converts files in folders you choose.',
        NSDownloadsFolderUsageDescription: 'TaskPilot organizes, reviews and converts files in folders you choose.',
        NSRemovableVolumesUsageDescription: 'TaskPilot organizes, reviews and converts files in folders you choose.',
      },
    },
    dmg: {
      title: `${product} ${version}`,
      artifactName: `${fileBase}-${version}-\${arch}.\${ext}`,
    },
    linux: {
      target: [
        { target: 'AppImage', arch: [arch] },
        { target: 'deb', arch: [arch] },
      ],
      icon: ICON,
      category: 'Utility',
      executableName: test ? 'taskpilot-test' : 'taskpilot',
      synopsis: 'Organize, review and convert files on your computer',
      description: 'TaskPilot organizes folders, reviews duplicates and empty items, and converts files locally.',
      maintainer: 'TaskPilot',
      vendor: 'TaskPilot',
      artifactName: `${fileBase}-${version}-\${arch}.\${ext}`,
    },
    appImage: {
      artifactName: `${fileBase}-${version}-\${arch}.\${ext}`,
    },
    deb: {
      packageCategory: 'utils',
      priority: 'optional',
      artifactName: `${test ? 'taskpilot-test' : 'taskpilot'}_${version}_\${arch}.\${ext}`,
    },
  };
}

module.exports = { createBuilderConfig, parseGithubRepo };
