'use strict';
/**
 * TaskPilot preload (sandboxed, contextIsolation). Exposes only window.electronAPI with
 * the four file helpers the React app already uses. No Node.js APIs, no ipcRenderer,
 * no generic "send any channel" function reaches the page.
 *
 * Sandboxed preloads cannot require local files, so the channel names are repeated here;
 * a unit test checks they match electron/ipcHandlers.cjs.
 */
const { contextBridge, ipcRenderer } = require('electron');

const asText = (value) => (typeof value === 'string' ? value : String(value ?? ''));

const electronAPI = Object.freeze({
  openPath: (filePath) => ipcRenderer.invoke('taskpilot:open-path', asText(filePath)),
  selectFiles: () => ipcRenderer.invoke('taskpilot:select-files'),
  getClipboardFiles: () => ipcRenderer.invoke('taskpilot:get-clipboard-files'),
  saveFileAs: (sourcePath) => ipcRenderer.invoke('taskpilot:save-file-as', asText(sourcePath)),
});

contextBridge.exposeInMainWorld('electronAPI', electronAPI);
