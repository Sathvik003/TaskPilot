'use strict';
/**
 * IPC handlers behind window.electronAPI (Phase 1D-1).
 *
 * Exactly the four file helpers the React app already uses:
 *   openPath(path) · selectFiles() · getClipboardFiles() · saveFileAs(sourcePath)
 * Every request must come from the main frame of the TaskPilot window, loaded from the
 * app's own origin; anything else is rejected before the handler runs.
 */
const path = require('node:path');
const { hasOrigin } = require('./origins.cjs');

const CHANNELS = Object.freeze({
  openPath: 'taskpilot:open-path',
  selectFiles: 'taskpilot:select-files',
  getClipboardFiles: 'taskpilot:get-clipboard-files',
  saveFileAs: 'taskpilot:save-file-as',
});

/**
 * Opening these with the default handler could run code (programs, scripts, installers,
 * shortcuts, help files, shell/control-panel links, add-ins), so they are only revealed in
 * File Explorer, never opened.
 */
const LAUNCH_BLOCKED_EXTENSIONS = new Set([
  // Programs, libraries and drivers
  '.exe', '.com', '.scr', '.pif', '.dll', '.ocx', '.cpl', '.sys', '.drv',
  // Command and shell scripts
  '.bat', '.cmd', '.ps1', '.psm1', '.psd1', '.ps1xml', '.psc1', '.psc2',
  '.msh', '.msh1', '.msh2', '.mshxml', '.msh1xml', '.msh2xml',
  // Windows Script Host and scriptlets
  '.vb', '.vbs', '.vbe', '.js', '.jse', '.wsf', '.wsh', '.ws', '.wsc', '.sct',
  // Python (runs with the Python launcher when associated)
  '.py', '.pyw', '.pyc', '.pyo', '.pyz', '.pyzw',
  // Java
  '.jar', '.jnlp',
  // Installers and app packages
  '.msi', '.msp', '.mst', '.appx', '.appxbundle', '.msix', '.msixbundle', '.appinstaller',
  '.application', '.appref-ms', '.vsto', '.xbap', '.gadget',
  // HTML applications and compiled help
  '.hta', '.chm', '.hlp',
  // Shortcuts, shell links and search/library descriptors
  '.lnk', '.url', '.website', '.scf', '.settingcontent-ms', '.library-ms', '.search-ms',
  '.searchconnector-ms',
  // System configuration, consoles, diagnostics and add-ins
  '.reg', '.inf', '.msc', '.diagcab', '.xll', '.ins', '.isp',
]);

const MAX_PATH_LENGTH = 32_767;

class UntrustedSenderError extends Error {
  constructor() {
    super('Unauthorized IPC sender.');
    this.name = 'UntrustedSenderError';
  }
}

function createSenderValidator({ getMainWindow, rendererOrigin }) {
  return function isTrustedSender(event) {
    const win = getMainWindow();
    if (!win || win.isDestroyed() || !event || event.sender !== win.webContents) return false;
    const frame = event.senderFrame;
    if (!frame || frame !== event.sender.mainFrame) return false; // no iframes
    return hasOrigin(frame.url, rendererOrigin); // app://taskpilot aware
  };
}

/**
 * Validates a local absolute Windows path (from the renderer, or a resolved real path).
 * Returns the normalized path. Rejects anything Windows could interpret differently from
 * how it looks: alternate data streams, trailing dots/spaces (Windows silently strips them,
 * so "setup.exe." is setup.exe), network and device paths, and URLs.
 */
function validateLocalPath(value) {
  if (typeof value !== 'string') throw new Error('A file path is required.');
  const p = value.trim();
  if (!p || p.length > MAX_PATH_LENGTH || p.includes('\0')) throw new Error('Invalid file path.');
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(p)) throw new Error('Only local file paths are allowed.');
  // UNC and device paths (\\server\share, \\?\, \\.\) could reach the network or devices.
  if (p.startsWith('\\\\') || p.startsWith('//')) throw new Error('Network and device paths are not allowed.');
  if (!path.win32.isAbsolute(p) || !/^[a-zA-Z]:[\\/]/.test(p)) throw new Error('An absolute local path is required.');
  // The only colon allowed is the drive letter's ("C:"). Any other colon names an NTFS
  // alternate data stream (file.txt:stream, setup.exe::$DATA).
  if (p.indexOf(':', 2) !== -1) throw new Error('Alternate data streams are not allowed.');
  const normalized = path.win32.normalize(p);
  const segments = normalized.slice(3).split('\\').filter(Boolean);
  if (segments.some((segment) => /[. ]$/.test(segment))) {
    throw new Error('File and folder names ending with a dot or space are not allowed.');
  }
  return normalized;
}

const isLaunchBlocked = (filePath) => LAUNCH_BLOCKED_EXTENSIONS.has(path.win32.extname(filePath).toLowerCase());

function decodeClipboardFileName(buffer) {
  if (!buffer || buffer.length === 0) return [];
  const text = buffer.toString('utf16le').replace(/\0+$/g, '').split('\0')[0].trim();
  return text ? [text] : [];
}

function createIpcHandlers({ dialog, shell, clipboard, fs, getMainWindow }) {
  return {
    async openPath(rawPath) {
      const requested = validateLocalPath(rawPath);
      // Resolve the real location (symbolic links, junctions, 8.3 short names, letter case).
      // fs.promises.realpath uses the native implementation (same as fs.realpath.native).
      let resolved;
      try {
        resolved = await fs.promises.realpath(requested);
      } catch {
        throw new Error('That file or folder no longer exists.');
      }
      try {
        resolved = validateLocalPath(resolved);
      } catch {
        throw new Error('TaskPilot only opens items stored on this computer.');
      }
      let stats;
      try {
        stats = await fs.promises.stat(resolved);
      } catch {
        throw new Error('That file or folder no longer exists.');
      }
      if (!stats.isFile() && !stats.isDirectory()) throw new Error('Only files and folders can be opened.');
      // Checked on the resolved path AND the requested one: a link named "report.pdf"
      // pointing to a program is still a program.
      if (stats.isFile() && (isLaunchBlocked(resolved) || isLaunchBlocked(requested))) {
        shell.showItemInFolder(resolved); // reveals only; never opens or runs it
        throw new Error('For safety, TaskPilot does not launch programs or scripts. The file was shown in File Explorer instead.');
      }
      const failure = await shell.openPath(resolved);
      if (failure) throw new Error(`Could not open the item: ${failure}`);
      return { ok: true };
    },

    async selectFiles() {
      const result = await dialog.showOpenDialog(getMainWindow(), {
        title: 'Choose files to convert',
        properties: ['openFile', 'multiSelections'],
      });
      return result.canceled ? [] : result.filePaths;
    },

    async getClipboardFiles() {
      let candidates = [];
      try {
        candidates = decodeClipboardFileName(clipboard.readBuffer('FileNameW'));
      } catch {
        candidates = [];
      }
      const valid = [];
      for (const candidate of candidates) {
        try {
          const p = validateLocalPath(candidate);
          if ((await fs.promises.stat(p)).isFile()) valid.push(p);
        } catch {
          // not a usable local file
        }
      }
      return valid;
    },

    async saveFileAs(rawSourcePath) {
      const source = validateLocalPath(rawSourcePath);
      const ext = path.win32.extname(source).replace(/^\./, '');
      const result = await dialog.showSaveDialog(getMainWindow(), {
        title: 'Save converted file as',
        defaultPath: source,
        filters: ext ? [{ name: `${ext.toUpperCase()} file`, extensions: [ext] }] : [],
        properties: ['showOverwriteConfirmation', 'createDirectory'],
      });
      return result.canceled || !result.filePath ? null : result.filePath;
    },
  };
}

/** Registers the handlers; each one validates its sender first. Returns the channel list. */
function registerIpcHandlers({ ipcMain, isTrustedSender, handlers, onRejected }) {
  const wrap = (name, fn) => async (event, ...args) => {
    if (!isTrustedSender(event)) {
      if (onRejected) onRejected(name);
      throw new UntrustedSenderError();
    }
    return fn(...args);
  };
  ipcMain.handle(CHANNELS.openPath, wrap('openPath', (p) => handlers.openPath(p)));
  ipcMain.handle(CHANNELS.selectFiles, wrap('selectFiles', () => handlers.selectFiles()));
  ipcMain.handle(CHANNELS.getClipboardFiles, wrap('getClipboardFiles', () => handlers.getClipboardFiles()));
  ipcMain.handle(CHANNELS.saveFileAs, wrap('saveFileAs', (p) => handlers.saveFileAs(p)));
  return Object.values(CHANNELS);
}

module.exports = {
  CHANNELS,
  LAUNCH_BLOCKED_EXTENSIONS,
  UntrustedSenderError,
  createIpcHandlers,
  createSenderValidator,
  decodeClipboardFileName,
  isLaunchBlocked,
  registerIpcHandlers,
  validateLocalPath,
};
