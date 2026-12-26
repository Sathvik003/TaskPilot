'use strict';
/**
 * TaskPilot preload (sandboxed, contextIsolation). Exposes only window.electronAPI with
 * the file helpers the React app uses, plus (Phase 1D-2) electronAPI.auth.
 * No Node.js APIs, no ipcRenderer, no generic "send any channel" function reaches the page.
 *
 * electronAPI.auth only carries requests and status: tokens, authorization codes, the
 * PKCE verifier, onboarding tokens and offline leases stay in the main process.
 *
 * Sandboxed preloads cannot require local files, so the channel names are repeated here;
 * unit tests check they match electron/ipcHandlers.cjs and electron/auth/authIpc.cjs.
 */
const { contextBridge, ipcRenderer } = require('electron');

const asText = (value) => (typeof value === 'string' ? value : String(value ?? ''));
const optText = (value) => (typeof value === 'string' ? value : null);
const asFlag = (value) => value === true;

const authCall = (channel, ...args) => ipcRenderer.invoke(channel, ...args);

const auth = Object.freeze({
  getStatus: () => authCall('taskpilot:auth:get-status'),
  capabilities: () => authCall('taskpilot:auth:capabilities'),
  startGoogleSignIn: () => authCall('taskpilot:auth:start-google'),
  cancelGoogleSignIn: () => authCall('taskpilot:auth:cancel-google'),
  requestLoginCode: (email) => authCall('taskpilot:auth:request-otp', asText(email)),
  startRegistration: (form) =>
    authCall('taskpilot:auth:start-registration', {
      fullName: asText(form?.fullName),
      email: asText(form?.email),
      phoneNumber: optText(form?.phoneNumber),
      acceptedTerms: asFlag(form?.acceptedTerms),
      acceptedPrivacy: asFlag(form?.acceptedPrivacy),
      termsVersion: optText(form?.termsVersion),
      privacyVersion: optText(form?.privacyVersion),
    }),
  verifyCode: (payload) =>
    authCall('taskpilot:auth:verify-otp', {
      email: asText(payload?.email),
      otp: asText(payload?.otp),
      purpose: asText(payload?.purpose),
    }),
  completeGoogleRegistration: (payload) =>
    authCall('taskpilot:auth:complete-google-registration', {
      acceptedTerms: asFlag(payload?.acceptedTerms),
      acceptedPrivacy: asFlag(payload?.acceptedPrivacy),
      phoneNumber: optText(payload?.phoneNumber),
      termsVersion: optText(payload?.termsVersion),
      privacyVersion: optText(payload?.privacyVersion),
    }),
  cancelOnboarding: () => authCall('taskpilot:auth:cancel-onboarding'),
  logout: () => authCall('taskpilot:auth:logout'),
  logoutAll: () => authCall('taskpilot:auth:logout-all'),
  switchAccount: () => authCall('taskpilot:auth:switch-account'),
  listSessions: () => authCall('taskpilot:auth:list-sessions'),
  revokeSession: (sessionId) => authCall('taskpilot:auth:revoke-session', asText(sessionId)),
  retry: () => authCall('taskpilot:auth:retry'),
  clearNotice: () => authCall('taskpilot:auth:clear-notice'),
  dismissWelcome: () => authCall('taskpilot:auth:dismiss-welcome'),
  /** Calls `callback(status)` on every status change; returns an unsubscribe function. */
  onStatusChange: (callback) => {
    if (typeof callback !== 'function') return () => {};
    const listener = (_event, status) => callback(status); // the IPC event never reaches the page
    ipcRenderer.on('taskpilot:auth:status', listener);
    return () => ipcRenderer.removeListener('taskpilot:auth:status', listener);
  },
});

// Phase 4: the Code Optimizer. In the installed app the main process calls the TaskPilot
// service with the signed-in session; in development it answers { mode: 'local' } and the
// page uses the local backend. Only the code, language and context are sent.
const optimizer = Object.freeze({
  run: (payload) =>
    ipcRenderer.invoke('taskpilot:optimizer:run', {
      code: asText(payload?.code),
      language: asText(payload?.language),
      context: asText(payload?.context),
    }),
});

const electronAPI = Object.freeze({
  openPath: (filePath) => ipcRenderer.invoke('taskpilot:open-path', asText(filePath)),
  selectFiles: () => ipcRenderer.invoke('taskpilot:select-files'),
  selectFolder: (purpose) =>
    ipcRenderer.invoke('taskpilot:select-folder', purpose === 'destination' ? 'destination' : 'organize'),
  getClipboardFiles: () => ipcRenderer.invoke('taskpilot:get-clipboard-files'),
  saveFileAs: (sourcePath) => ipcRenderer.invoke('taskpilot:save-file-as', asText(sourcePath)),
  auth,
  optimizer,
});

contextBridge.exposeInMainWorld('electronAPI', electronAPI);
