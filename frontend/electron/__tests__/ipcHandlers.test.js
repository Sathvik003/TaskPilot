// @vitest-environment node
/** IPC: sender validation, path validation, the four file helpers and the preload bridge. */
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const {
  CHANNELS,
  UntrustedSenderError,
  createIpcHandlers,
  createSenderValidator,
  POSIX_LAUNCH_BLOCKED_EXTENSIONS,
  decodeClipboardFileName,
  fileUrlsToPaths,
  isLaunchBlocked,
  registerIpcHandlers,
  validateLocalPath,
} = require('../ipcHandlers.cjs');

const here = path.dirname(fileURLToPath(import.meta.url));
const ORIGIN = 'http://localhost:5173';

function fakeWindow(url = `${ORIGIN}/`) {
  const mainFrame = { url };
  const webContents = { mainFrame };
  return { webContents, mainFrame, isDestroyed: () => false };
}

describe('createSenderValidator', () => {
  const win = fakeWindow();
  const isTrusted = createSenderValidator({ getMainWindow: () => win, rendererOrigin: ORIGIN });

  it('accepts the main frame of the TaskPilot window on the app origin', () => {
    expect(isTrusted({ sender: win.webContents, senderFrame: win.mainFrame })).toBe(true);
  });

  it('rejects other webContents', () => {
    const other = fakeWindow();
    expect(isTrusted({ sender: other.webContents, senderFrame: other.mainFrame })).toBe(false);
  });

  it('rejects sub-frames (iframes) of the TaskPilot window', () => {
    expect(isTrusted({ sender: win.webContents, senderFrame: { url: `${ORIGIN}/frame` } })).toBe(false);
  });

  it('rejects the main frame when it shows another origin', () => {
    const evil = fakeWindow('https://evil.example/');
    const check = createSenderValidator({ getMainWindow: () => evil, rendererOrigin: ORIGIN });
    expect(check({ sender: evil.webContents, senderFrame: evil.mainFrame })).toBe(false);
    const port = fakeWindow('http://localhost:5174/');
    const check2 = createSenderValidator({ getMainWindow: () => port, rendererOrigin: ORIGIN });
    expect(check2({ sender: port.webContents, senderFrame: port.mainFrame })).toBe(false);
  });

  it('rejects when there is no window, a destroyed window or a malformed event', () => {
    expect(createSenderValidator({ getMainWindow: () => null, rendererOrigin: ORIGIN })({})).toBe(false);
    const dead = { ...fakeWindow(), isDestroyed: () => true };
    expect(createSenderValidator({ getMainWindow: () => dead, rendererOrigin: ORIGIN })({ sender: dead.webContents, senderFrame: dead.mainFrame })).toBe(false);
    expect(isTrusted(null)).toBe(false);
    expect(isTrusted({ sender: win.webContents, senderFrame: null })).toBe(false);
  });
});

describe('registerIpcHandlers', () => {
  function setup(trusted) {
    const registered = new Map();
    const ipcMain = { handle: (ch, fn) => registered.set(ch, fn) };
    const handlers = {
      openPath: vi.fn(async () => ({ ok: true })),
      selectFiles: vi.fn(async () => ['C:\\a.txt']),
      selectFolder: vi.fn(async () => 'C:\\picked'),
      getClipboardFiles: vi.fn(async () => []),
      saveFileAs: vi.fn(async () => null),
    };
    const onRejected = vi.fn();
    const channels = registerIpcHandlers({ ipcMain, isTrustedSender: () => trusted, handlers, onRejected });
    return { registered, handlers, onRejected, channels };
  }

  it('registers exactly the five file-helper channels', () => {
    const { registered, channels } = setup(true);
    expect([...registered.keys()].sort()).toEqual(Object.values(CHANNELS).sort());
    expect(channels).toHaveLength(5);
  });

  it('runs handlers for a trusted sender', async () => {
    const { registered, handlers } = setup(true);
    await expect(registered.get(CHANNELS.selectFiles)({})).resolves.toEqual(['C:\\a.txt']);
    await registered.get(CHANNELS.openPath)({}, 'C:\\x.pdf', 'extra-arg-ignored');
    expect(handlers.openPath).toHaveBeenCalledWith('C:\\x.pdf');
    await expect(registered.get(CHANNELS.selectFolder)({}, 'destination', 'extra')).resolves.toBe('C:\\picked');
    expect(handlers.selectFolder).toHaveBeenCalledWith('destination');
  });

  it('rejects every channel for an untrusted sender before the handler runs', async () => {
    const { registered, handlers, onRejected } = setup(false);
    for (const [channel, fn] of registered) {
      await expect(fn({}, 'C:\\x.pdf')).rejects.toBeInstanceOf(UntrustedSenderError);
      expect(channel).toMatch(/^taskpilot:/);
    }
    for (const h of Object.values(handlers)) expect(h).not.toHaveBeenCalled();
    expect(onRejected).toHaveBeenCalledTimes(5);
  });
});

describe('validateLocalPath', () => {
  it('accepts absolute local drive paths and normalizes them', () => {
    expect(validateLocalPath('C:\\Users\\me\\file.pdf')).toBe('C:\\Users\\me\\file.pdf');
    expect(validateLocalPath('D:/data/../data/a.txt')).toBe('D:\\data\\a.txt');
  });

  it.each([
    [123],
    [''],
    ['relative\\file.txt'],
    ['\\\\server\\share\\file.txt'],
    ['\\\\?\\C:\\file.txt'],
    ['\\\\.\\PhysicalDrive0'],
    ['//server/share'],
    ['file:///C:/x.txt'],
    ['https://example.com/a'],
    ['C:\\bad\0name.txt'],
    ['\\rooted-without-drive'],
  ])('rejects %j', (value) => {
    expect(() => validateLocalPath(value)).toThrow();
  });

  it.each([
    ['C:\\x\\setup.exe.'],
    ['C:\\x\\setup.exe..'],
    ['C:\\x\\setup.exe .'],
    ['C:\\x\\folder.\\file.txt'],
    ['C:\\x\\folder \\file.txt'],
  ])('rejects trailing dots or spaces in names: %j', (value) => {
    expect(() => validateLocalPath(value)).toThrow(/ending with a dot or space/);
  });

  it.each([
    ['C:\\x\\notes.txt:hidden'],
    ['C:\\x\\setup.exe::$DATA'],
    ['C:\\x\\notes.txt:payload.exe'],
    ['C:\\x\\dir:stream\\file.txt'],
    ['C:\\x\\C:\\file.txt'],
  ])('rejects alternate data streams and extra colons: %j', (value) => {
    expect(() => validateLocalPath(value)).toThrow(/Alternate data streams/);
  });

  it('collapses path traversal before any check', () => {
    expect(validateLocalPath('C:\\docs\\sub\\..\\..\\Windows\\notepad.exe')).toBe('C:\\Windows\\notepad.exe');
    expect(validateLocalPath('C:/docs/./a/../report.pdf')).toBe('C:\\docs\\report.pdf');
  });
});

describe('isLaunchBlocked', () => {
  it.each([
    'setup.exe', 'SETUP.EXE', 'run.bat', 'run.cmd', 'a.ps1', 'a.psm1', 'a.psd1', 'a.vbs', 'a.js', 'a.wsf', 'a.ws',
    'a.wsc', 'a.sct', 'a.py', 'a.pyw', 'a.pyc', 'a.pyz', 'a.jar', 'a.msi', 'a.msix', 'a.appx', 'a.appinstaller',
    'a.application', 'a.hta', 'a.chm', 'a.lnk', 'a.url', 'a.website', 'a.scf', 'a.settingcontent-ms', 'a.library-ms',
    'a.search-ms', 'a.searchconnector-ms', 'a.reg', 'a.inf', 'a.msc', 'a.diagcab', 'a.xll', 'a.cpl', 'a.ocx', 'a.dll',
    'a.scr', 'a.com', 'a.pif', 'report.pdf.exe',
  ])('blocks %s', (name) => {
    expect(isLaunchBlocked(`C:\\x\\${name}`)).toBe(true);
  });

  it.each(['report.pdf', 'photo.jpg', 'sheet.xlsx', 'notes.txt', 'data.csv', 'letter.docx', 'clip.mp4', 'page.html', 'README'])(
    'allows documents and media: %s',
    (name) => {
      expect(isLaunchBlocked(`C:\\x\\${name}`)).toBe(false);
    },
  );
});

describe('openPath on the real file system (temporary folder; nothing is opened or launched)', () => {
  const realFs = fs;
  let dir;
  let shell;
  let h;
  const real = (p) => realFs.realpathSync.native(p);

  beforeAll(() => {
    dir = realFs.mkdtempSync(path.join(os.tmpdir(), 'tp-ipc-test-'));
    for (const name of ['notes.txt', 'Setup.EXE', 'script.py', 'help.chm', 'shortcut.lnk']) {
      realFs.writeFileSync(path.join(dir, name), 'test fixture');
    }
    realFs.mkdirSync(path.join(dir, 'sub'));
    realFs.writeFileSync(path.join(dir, 'sub', 'photo.jpg'), 'test fixture');
    realFs.symlinkSync(path.join(dir, 'sub'), path.join(dir, 'junction-to-sub'), 'junction');
  });

  afterAll(() => {
    realFs.rmSync(dir, { recursive: true, force: true });
  });

  beforeEach(() => {
    shell = { openPath: vi.fn(async () => ''), showItemInFolder: vi.fn() };
    h = createIpcHandlers({ shell, fs: realFs, dialog: {}, clipboard: {}, getMainWindow: () => null });
  });

  it('opens a legitimate file by its resolved real path', async () => {
    await expect(h.openPath(path.join(dir, 'notes.txt'))).resolves.toEqual({ ok: true });
    expect(shell.openPath).toHaveBeenCalledWith(real(path.join(dir, 'notes.txt')));
  });

  it('opens folders and follows junctions to their real location', async () => {
    await h.openPath(path.join(dir, 'sub'));
    await h.openPath(path.join(dir, 'junction-to-sub', 'photo.jpg'));
    expect(shell.openPath.mock.calls).toEqual([[real(path.join(dir, 'sub'))], [real(path.join(dir, 'sub', 'photo.jpg'))]]);
  });

  it('resolves traversal and still allows a legitimate target', async () => {
    await h.openPath(`${dir}\\sub\\..\\notes.txt`);
    expect(shell.openPath).toHaveBeenCalledWith(real(path.join(dir, 'notes.txt')));
  });

  it('never launches programs, scripts, help files or shortcuts, including via traversal', async () => {
    for (const p of [
      path.join(dir, 'Setup.EXE'),
      `${dir}\\sub\\..\\Setup.EXE`,
      `${dir}\\junction-to-sub\\..\\script.py`,
      path.join(dir, 'help.chm'),
      path.join(dir, 'shortcut.lnk'),
    ]) {
      await expect(h.openPath(p)).rejects.toThrow(/does not launch/);
    }
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).toHaveBeenCalledTimes(5);
  });

  it('rejects trailing-dot and alternate-data-stream forms of a program before touching the disk', async () => {
    for (const p of [`${path.join(dir, 'Setup.EXE')}.`, `${path.join(dir, 'Setup.EXE')}::$DATA`, `${path.join(dir, 'notes.txt')}:hidden`]) {
      await expect(h.openPath(p)).rejects.toThrow(/dot or space|Alternate data streams/);
    }
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).not.toHaveBeenCalled();
  });

  it('blocks a file symbolic link whose target is a program (skipped without symlink permission)', async (ctx) => {
    const link = path.join(dir, 'innocent-report.pdf');
    try {
      realFs.symlinkSync(path.join(dir, 'Setup.EXE'), link, 'file');
    } catch (err) {
      if (err.code === 'EPERM') return ctx.skip();
      throw err;
    }
    await expect(h.openPath(link)).rejects.toThrow(/does not launch/);
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).toHaveBeenCalledWith(real(path.join(dir, 'Setup.EXE')));
  });

  it('reports missing files', async () => {
    await expect(h.openPath(path.join(dir, 'missing.txt'))).rejects.toThrow(/no longer exists/);
  });
});

describe('file helpers', () => {
  const statFile = { isFile: () => true, isDirectory: () => false };
  const makeFs = (stat = async () => statFile, realpath = async (p) => p) => ({
    promises: { stat: vi.fn(stat), realpath: vi.fn(realpath) },
  });

  it('openPath opens documents with the default app', async () => {
    const shell = { openPath: vi.fn(async () => ''), showItemInFolder: vi.fn() };
    const h = createIpcHandlers({ shell, fs: makeFs(), dialog: {}, clipboard: {}, getMainWindow: () => null });
    await expect(h.openPath('C:\\docs\\report.pdf')).resolves.toEqual({ ok: true });
    expect(shell.openPath).toHaveBeenCalledWith('C:\\docs\\report.pdf');
  });

  it('openPath never launches programs or scripts; it only reveals them', async () => {
    const shell = { openPath: vi.fn(async () => ''), showItemInFolder: vi.fn() };
    const h = createIpcHandlers({ shell, fs: makeFs(), dialog: {}, clipboard: {}, getMainWindow: () => null });
    for (const p of ['C:\\x\\setup.exe', 'C:\\x\\run.BAT', 'C:\\x\\a.ps1', 'C:\\x\\link.lnk', 'C:\\x\\s.js']) {
      await expect(h.openPath(p)).rejects.toThrow(/does not launch/);
    }
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).toHaveBeenCalledTimes(5);
  });

  it('openPath checks the resolved real path: a harmless-looking link to a program is not launched', async () => {
    const shell = { openPath: vi.fn(async () => ''), showItemInFolder: vi.fn() };
    const fsStub = makeFs(undefined, async () => 'C:\\tools\\payload.exe');
    const h = createIpcHandlers({ shell, fs: fsStub, dialog: {}, clipboard: {}, getMainWindow: () => null });
    await expect(h.openPath('C:\\docs\\report.pdf')).rejects.toThrow(/does not launch/);
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).toHaveBeenCalledWith('C:\\tools\\payload.exe');
  });

  it('openPath refuses items whose real location is a network share', async () => {
    const shell = { openPath: vi.fn(async () => ''), showItemInFolder: vi.fn() };
    const fsStub = makeFs(undefined, async () => '\\\\server\\share\\report.pdf');
    const h = createIpcHandlers({ shell, fs: fsStub, dialog: {}, clipboard: {}, getMainWindow: () => null });
    await expect(h.openPath('C:\\links\\report.pdf')).rejects.toThrow(/stored on this computer/);
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).not.toHaveBeenCalled();
  });

  it('openPath reports missing items and refuses invalid paths', async () => {
    const shell = { openPath: vi.fn(), showItemInFolder: vi.fn() };
    const h = createIpcHandlers({
      shell,
      fs: makeFs(undefined, async () => {
        throw new Error('ENOENT');
      }),
      dialog: {},
      clipboard: {},
      getMainWindow: () => null,
    });
    await expect(h.openPath('C:\\gone.txt')).rejects.toThrow(/no longer exists/);
    await expect(h.openPath('\\\\server\\share\\a.txt')).rejects.toThrow();
    expect(shell.openPath).not.toHaveBeenCalled();
  });

  it('selectFiles returns the picked paths or an empty array', async () => {
    const dialog = { showOpenDialog: vi.fn().mockResolvedValueOnce({ canceled: false, filePaths: ['C:\\a.png'] }).mockResolvedValueOnce({ canceled: true, filePaths: [] }) };
    const h = createIpcHandlers({ dialog, shell: {}, fs: makeFs(), clipboard: {}, getMainWindow: () => 'WIN' });
    await expect(h.selectFiles()).resolves.toEqual(['C:\\a.png']);
    await expect(h.selectFiles()).resolves.toEqual([]);
    expect(dialog.showOpenDialog.mock.calls[0][0]).toBe('WIN');
    expect(dialog.showOpenDialog.mock.calls[0][1].properties).toEqual(['openFile', 'multiSelections']);
  });

  it('selectFolder opens a directory-only dialog and returns the validated folder or null', async () => {
    const dialog = {
      showOpenDialog: vi
        .fn()
        .mockResolvedValueOnce({ canceled: false, filePaths: ['D:/photos/../photos/2024'] })
        .mockResolvedValueOnce({ canceled: true, filePaths: [] })
        .mockResolvedValueOnce({ canceled: false, filePaths: ['\\\\srv\\share'] })
        .mockResolvedValueOnce({ canceled: false, filePaths: [] }),
    };
    const fsStub = makeFs();
    const h = createIpcHandlers({ dialog, shell: {}, fs: fsStub, clipboard: {}, getMainWindow: () => 'WIN' });
    await expect(h.selectFolder('organize')).resolves.toBe('D:\\photos\\2024');
    await expect(h.selectFolder('destination')).resolves.toBeNull();
    await expect(h.selectFolder('organize')).resolves.toBeNull(); // network share refused
    await expect(h.selectFolder()).resolves.toBeNull();
    const [win, opts] = dialog.showOpenDialog.mock.calls[0];
    expect(win).toBe('WIN');
    expect(opts.properties).toEqual(['openDirectory', 'createDirectory']);
    expect(opts.title).toMatch(/organize/);
    expect(dialog.showOpenDialog.mock.calls[1][1].title).toMatch(/save converted/);
    expect(fsStub.promises.stat).not.toHaveBeenCalled(); // it only reports the choice
  });

  it('saveFileAs returns the chosen path or null; it does not write anything itself', async () => {
    const dialog = { showSaveDialog: vi.fn().mockResolvedValueOnce({ canceled: false, filePath: 'D:\\out.pdf' }).mockResolvedValueOnce({ canceled: true }) };
    const fsStub = makeFs();
    const h = createIpcHandlers({ dialog, shell: {}, fs: fsStub, clipboard: {}, getMainWindow: () => null });
    await expect(h.saveFileAs('C:\\conv\\out.pdf')).resolves.toBe('D:\\out.pdf');
    await expect(h.saveFileAs('C:\\conv\\out.pdf')).resolves.toBeNull();
    expect(dialog.showSaveDialog.mock.calls[0][1]).toMatchObject({ defaultPath: 'C:\\conv\\out.pdf', filters: [{ extensions: ['pdf'] }] });
    await expect(h.saveFileAs('https://x/y')).rejects.toThrow();
    expect(Object.keys(fsStub.promises).sort()).toEqual(['realpath', 'stat']); // read-only helpers only
  });

  it('getClipboardFiles returns only existing local files', async () => {
    const buf = Buffer.from('C:\\clip\\photo.jpg\0', 'utf16le');
    const clipboard = { readBuffer: vi.fn(() => buf) };
    const h = createIpcHandlers({ dialog: {}, shell: {}, fs: makeFs(), clipboard, getMainWindow: () => null });
    await expect(h.getClipboardFiles()).resolves.toEqual(['C:\\clip\\photo.jpg']);
    expect(clipboard.readBuffer).toHaveBeenCalledWith('FileNameW');

    const unc = { readBuffer: () => Buffer.from('\\\\srv\\share\\a.jpg\0', 'utf16le') };
    const h2 = createIpcHandlers({ dialog: {}, shell: {}, fs: makeFs(), clipboard: unc, getMainWindow: () => null });
    await expect(h2.getClipboardFiles()).resolves.toEqual([]);

    const broken = { readBuffer: () => { throw new Error('no format'); } };
    const h3 = createIpcHandlers({ dialog: {}, shell: {}, fs: makeFs(), clipboard: broken, getMainWindow: () => null });
    await expect(h3.getClipboardFiles()).resolves.toEqual([]);
  });

  it('decodeClipboardFileName handles empty buffers', () => {
    expect(decodeClipboardFileName(Buffer.alloc(0))).toEqual([]);
    expect(decodeClipboardFileName(null)).toEqual([]);
  });
});

describe('preload bridge', () => {
  function loadPreload() {
    const exposed = {};
    const invoke = vi.fn(async () => 'ok');
    const requested = [];
    const fakeRequire = (name) => {
      requested.push(name);
      if (name !== 'electron') throw new Error(`preload must not require ${name}`);
      return {
        contextBridge: { exposeInMainWorld: (key, api) => (exposed[key] = api) },
        ipcRenderer: { invoke },
      };
    };
    const source = fs.readFileSync(path.join(here, '..', 'preload.cjs'), 'utf8');
    vm.runInNewContext(source, { require: fakeRequire, String });
    return { exposed, invoke, requested };
  }

  it('exposes only window.electronAPI with the five file helpers, the auth bridge and the optimizer bridge', () => {
    const { exposed, requested } = loadPreload();
    expect(Object.keys(exposed)).toEqual(['electronAPI']);
    // Phase 1D-2 adds `auth` (covered by authIpc.test.js); Phase 4 adds `optimizer`
    // (covered by desktopOptimizer.test.js); nothing else.
    expect(Object.keys(exposed.electronAPI).sort()).toEqual([
      'auth', 'getClipboardFiles', 'openPath', 'optimizer', 'saveFileAs', 'selectFiles', 'selectFolder',
    ]);
    expect(Object.keys(exposed.electronAPI.optimizer)).toEqual(['run']);
    expect(Object.isFrozen(exposed.electronAPI)).toBe(true);
    expect(requested).toEqual(['electron']);
  });

  it('uses the same channel names as the main process', async () => {
    const { exposed, invoke } = loadPreload();
    await exposed.electronAPI.openPath('C:\\a.txt');
    await exposed.electronAPI.selectFiles();
    await exposed.electronAPI.getClipboardFiles();
    await exposed.electronAPI.saveFileAs('C:\\b.pdf');
    await exposed.electronAPI.selectFolder('destination');
    await exposed.electronAPI.selectFolder({ evil: true });
    expect(invoke.mock.calls).toEqual([
      [CHANNELS.openPath, 'C:\\a.txt'],
      [CHANNELS.selectFiles],
      [CHANNELS.getClipboardFiles],
      [CHANNELS.saveFileAs, 'C:\\b.pdf'],
      [CHANNELS.selectFolder, 'destination'],
      [CHANNELS.selectFolder, 'organize'],
    ]);
  });

  it('passes only strings for paths', async () => {
    const { exposed, invoke } = loadPreload();
    await exposed.electronAPI.openPath({ toString: () => 'C:\\x' });
    expect(typeof invoke.mock.calls[0][1]).toBe('string');
  });
});

describe('macOS and Linux (Phase 4)', () => {
  const statFile = { isFile: () => true, isDirectory: () => false };
  const statDir = { isFile: () => false, isDirectory: () => true };
  const makeFs = (stat = async () => ({ ...statFile, mode: 0o644 })) => ({
    promises: { stat: vi.fn(stat), realpath: vi.fn(async (p) => p) },
  });

  it.each(['darwin', 'linux'])('validateLocalPath accepts absolute POSIX paths on %s', (platform) => {
    expect(validateLocalPath('/Users/me/docs/../docs/a.pdf', platform)).toBe('/Users/me/docs/a.pdf');
    expect(validateLocalPath('/home/me/My Files/a b.txt', platform)).toBe('/home/me/My Files/a b.txt');
  });

  it.each([[123], [''], ['docs/a.pdf'], ['./a'], ['~/a.pdf'], ['//server/share'], ['file:///etc/passwd'], ['smb://srv/a'], ['/tmp/bad\0name'], ['C:\\x.pdf']])(
    'validateLocalPath rejects %j on linux',
    (value) => {
      expect(() => validateLocalPath(value, 'linux')).toThrow();
    },
  );

  it('blocks app bundles, scripts, packages and libraries; allows documents', () => {
    for (const p of ['/Applications/Calc.app', '/x/Thing.app/Contents/MacOS/run', '/x/a.command', '/x/a.sh', '/x/a.desktop',
      '/x/TaskPilot.AppImage', '/x/a.deb', '/x/a.so', '/x/a.dylib', '/x/a.pkg', '/x/a.dmg', '/x/a.py', '/x/a.jar', '/x/a.scpt', '/x/a.webloc']) {
      expect(isLaunchBlocked(p, 'darwin') || isLaunchBlocked(p, 'linux'), p).toBe(true);
    }
    for (const p of ['/x/report.pdf', '/x/photo.jpg', '/x/notes.txt', '/x/sheet.xlsx', '/x/README']) {
      expect(isLaunchBlocked(p, 'linux'), p).toBe(false);
      expect(isLaunchBlocked(p, 'darwin'), p).toBe(false);
    }
    expect(POSIX_LAUNCH_BLOCKED_EXTENSIONS.has('.appimage')).toBe(true);
  });

  it('openPath reveals (never opens) executable files and app bundles, and names Finder on macOS', async () => {
    const shell = { openPath: vi.fn(async () => ''), showItemInFolder: vi.fn() };
    const execFs = makeFs(async () => ({ ...statFile, mode: 0o755 }));
    const mac = createIpcHandlers({ shell, fs: execFs, dialog: {}, clipboard: {}, getMainWindow: () => null, platform: 'darwin' });
    await expect(mac.openPath('/Users/me/tool')).rejects.toThrow(/shown in Finder/);
    const bundle = createIpcHandlers({ shell, fs: makeFs(async () => ({ ...statDir, mode: 0o755 })), dialog: {}, clipboard: {}, getMainWindow: () => null, platform: 'darwin' });
    await expect(bundle.openPath('/Applications/Calc.app')).rejects.toThrow(/does not launch/);
    const linux = createIpcHandlers({ shell, fs: makeFs(), dialog: {}, clipboard: {}, getMainWindow: () => null, platform: 'linux' });
    await expect(linux.openPath('/home/me/run.sh')).rejects.toThrow(/the file manager/);
    expect(shell.openPath).not.toHaveBeenCalled();
    expect(shell.showItemInFolder).toHaveBeenCalledTimes(3);
    await expect(linux.openPath('/home/me/report.pdf')).resolves.toEqual({ ok: true });
    expect(shell.openPath).toHaveBeenCalledWith('/home/me/report.pdf');
  });

  it('fileUrlsToPaths keeps only local file: URLs', () => {
    expect(fileUrlsToPaths(['file:///home/me/a%20b.pdf', '# comment', 'https://x/y', 'file://remote-host/share/a.txt', 'file://localhost/tmp/c.txt', '']))
      .toEqual(['/home/me/a b.pdf', '/tmp/c.txt']);
    expect(fileUrlsToPaths([])).toEqual([]);
  });

  it('getClipboardFiles reads file URLs (public.file-url on macOS, text/uri-list on Linux)', async () => {
    const mac = { read: vi.fn((fmt) => (fmt === 'public.file-url' ? 'file:///Users/me/a.pdf' : '')) };
    const hMac = createIpcHandlers({ dialog: {}, shell: {}, fs: makeFs(), clipboard: mac, getMainWindow: () => null, platform: 'darwin' });
    await expect(hMac.getClipboardFiles()).resolves.toEqual(['/Users/me/a.pdf']);
    const lin = { readBuffer: vi.fn((fmt) => (fmt === 'text/uri-list' ? Buffer.from('file:///home/me/a.pdf\r\nfile:///home/me/b.png\r\n') : Buffer.alloc(0))) };
    const hLin = createIpcHandlers({ dialog: {}, shell: {}, fs: makeFs(), clipboard: lin, getMainWindow: () => null, platform: 'linux' });
    await expect(hLin.getClipboardFiles()).resolves.toEqual(['/home/me/a.pdf', '/home/me/b.png']);
  });

  it('selectFolder returns a validated POSIX folder', async () => {
    const dialog = { showOpenDialog: vi.fn(async () => ({ canceled: false, filePaths: ['/home/me/Downloads/../Pictures'] })) };
    const h = createIpcHandlers({ dialog, shell: {}, fs: makeFs(), clipboard: {}, getMainWindow: () => null, platform: 'linux' });
    await expect(h.selectFolder('organize')).resolves.toBe('/home/me/Pictures');
  });
});
