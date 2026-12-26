/**
 * Web File Organizer: turning what the browser hands over into an upload batch.
 *
 * A web page cannot look at the computer's folders by itself. It only gets what the user
 * picks, and how much it learns depends on the way it was picked:
 *
 *   - "Choose Files" (<input type="file" multiple>): files only, no folder structure.
 *   - "Choose Folder" via <input webkitdirectory>: every file with its path inside the
 *     folder, but folders that hold no file are never reported.
 *   - The directory picker (window.showDirectoryPicker, Chromium browsers) and dragging a
 *     folder onto the page (webkitGetAsEntry): the whole tree, empty folders included.
 *
 * Only the last two can reveal empty folders, so every batch records `foldersKnown`.
 * Nothing here writes, moves or deletes anything on the computer: the directory picker is
 * opened read-only and entries are only read.
 */

export const SOURCE_FILES = 'files';
export const SOURCE_FOLDER_INPUT = 'folder-input';
export const SOURCE_DIRECTORY_PICKER = 'directory-picker';
export const SOURCE_DROP = 'drop';

/** True when this browser offers the directory picker (Chrome, Edge, Opera...). */
export function supportsDirectoryPicker() {
  return typeof window !== 'undefined' && typeof window.showDirectoryPicker === 'function';
}

/** True when this browser can read a dropped folder with its sub-folders. */
export function supportsFolderDrop() {
  return typeof window !== 'undefined' && typeof window.DataTransferItem !== 'undefined'
    && typeof window.DataTransferItem.prototype?.webkitGetAsEntry === 'function';
}

function joinPath(parent, name) {
  return parent ? `${parent}/${name}` : name;
}

/** Batch from a plain file selection: names only, no folder information. */
export function batchFromFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f && typeof f.size === 'number');
  return {
    source: SOURCE_FILES,
    rootName: null,
    foldersKnown: false,
    entries: files.map((file) => ({ file, name: file.name })),
    emptyFolders: [],
    folderCount: 0,
  };
}

/** Batch from <input webkitdirectory>: paths are kept, empty folders are unknowable. */
export function batchFromFolderInput(fileList) {
  const files = Array.from(fileList || []).filter((f) => f && typeof f.size === 'number');
  const folders = new Set();
  let rootName = null;
  const entries = files.map((file) => {
    const rel = typeof file.webkitRelativePath === 'string' && file.webkitRelativePath ? file.webkitRelativePath : file.name;
    const parts = rel.split('/');
    if (parts.length > 1) {
      rootName = rootName || parts[0];
      for (let i = 2; i < parts.length; i += 1) folders.add(parts.slice(1, i).join('/'));
    }
    return { file, name: parts.length > 1 ? parts.slice(1).join('/') : rel };
  });
  return { source: SOURCE_FOLDER_INPUT, rootName, foldersKnown: false, entries, emptyFolders: [], folderCount: folders.size };
}

/**
 * Walks a FileSystemDirectoryHandle (from showDirectoryPicker). Every file is listed with
 * its path relative to the picked folder; every folder that contains nothing at all is
 * listed in `emptyFolders` (one that holds only empty folders is found by the server).
 */
export async function readDirectoryHandle(root, { signal } = {}) {
  const entries = [];
  const emptyFolders = [];
  let folderCount = 0;

  async function walk(handle, path) {
    let children = 0;
    for await (const child of handle.values()) {
      if (signal?.aborted) throw new DOMException('Reading the folder was cancelled.', 'AbortError');
      children += 1;
      const childPath = joinPath(path, child.name);
      if (child.kind === 'directory') {
        folderCount += 1;
        await walk(child, childPath);
      } else if (child.kind === 'file') {
        entries.push({ file: await child.getFile(), name: childPath });
      }
    }
    if (path && children === 0) emptyFolders.push(path);
  }

  await walk(root, '');
  return {
    source: SOURCE_DIRECTORY_PICKER,
    rootName: root.name || null,
    foldersKnown: true,
    entries,
    emptyFolders,
    folderCount,
  };
}

/** Opens the browser's folder picker (read-only). Resolves null when the user cancels. */
export async function pickDirectory() {
  if (!supportsDirectoryPicker()) return null;
  try {
    const handle = await window.showDirectoryPicker({ mode: 'read' });
    return await readDirectoryHandle(handle);
  } catch (err) {
    if (err?.name === 'AbortError') return null;
    throw err;
  }
}

function readAllEntries(reader) {
  // readEntries returns the children in batches; an empty batch means the end.
  return new Promise((resolve, reject) => {
    const all = [];
    const next = () =>
      reader.readEntries((batch) => {
        if (!batch.length) resolve(all);
        else {
          all.push(...batch);
          next();
        }
      }, reject);
    next();
  });
}

function entryFile(entry) {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

/**
 * Captures the dropped items. Must be called synchronously inside the drop handler: the
 * browser empties the DataTransfer once the event is over. Returns the top-level entries
 * (or plain files when the browser has no entry API).
 */
export function captureDrop(dataTransfer) {
  const items = Array.from(dataTransfer?.items || []);
  const roots = items
    .filter((item) => item.kind === 'file')
    .map((item) => (typeof item.webkitGetAsEntry === 'function' ? item.webkitGetAsEntry() : null));
  if (roots.length > 0 && roots.every(Boolean)) return { roots, files: null };
  return { roots: null, files: Array.from(dataTransfer?.files || []) };
}

/**
 * Reads what was dropped. A single dropped folder becomes the batch root (its name is not
 * part of the paths); several items keep their top-level names. Folders are known only when
 * at least one folder was dropped.
 */
export async function readDrop({ roots, files }) {
  if (!roots) return batchFromFiles(files);
  const entries = [];
  const emptyFolders = [];
  let folderCount = 0;
  const singleFolder = roots.length === 1 && roots[0].isDirectory;

  async function walk(entry, path) {
    if (entry.isFile) {
      entries.push({ file: await entryFile(entry), name: path || entry.name });
      return;
    }
    if (!entry.isDirectory) return;
    const children = await readAllEntries(entry.createReader());
    if (path && children.length === 0) emptyFolders.push(path);
    for (const child of children) {
      const childPath = joinPath(path, child.name);
      if (child.isDirectory) folderCount += 1;
      await walk(child, childPath);
    }
  }

  if (singleFolder) await walk(roots[0], '');
  else {
    for (const root of roots) {
      if (root.isDirectory) folderCount += 1;
      await walk(root, root.name);
    }
  }
  const anyFolder = roots.some((r) => r.isDirectory);
  return {
    source: SOURCE_DROP,
    rootName: singleFolder ? roots[0].name : null,
    foldersKnown: anyFolder,
    entries,
    emptyFolders,
    folderCount,
  };
}
