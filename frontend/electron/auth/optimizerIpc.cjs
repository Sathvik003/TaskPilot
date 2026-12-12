'use strict';
/**
 * Phase 4: IPC for the desktop Code Optimizer, behind window.electronAPI.optimizer.run.
 *
 * - Same sender rule as the auth IPC: only the main frame of the TaskPilot window.
 * - mode "local" (development): replies { ok: true, mode: 'local' } and the page keeps
 *   calling the local backend's /optimize as before.
 * - mode "remote" (production): the main process calls the cloud /api/optimize with the
 *   desktop access token (AuthManager.withAccessToken) and replies
 *   { ok: true, mode: 'remote', data } or { ok: false, mode: 'remote', error }.
 *   The token is never part of a reply.
 */
const { AuthUserError } = require('./authManager.cjs');
const { OptimizerInputError, validateOptimizeInput } = require('./optimizerClient.cjs');

const OPTIMIZER_CHANNEL = 'taskpilot:optimizer:run';

function replyError(err) {
  if (err instanceof OptimizerInputError) {
    return { message: err.message, status: 400, retryAfterSeconds: null, isNetworkError: false };
  }
  if (err instanceof AuthUserError) {
    return {
      message: err.message,
      status: err.status || 0,
      retryAfterSeconds: err.retryAfterSeconds || null,
      isNetworkError: Boolean(err.isNetworkError),
    };
  }
  return { message: 'The code could not be optimized. Please try again.', status: 0, retryAfterSeconds: null, isNetworkError: false };
}

/**
 * @param {object} p
 * @param {'local'|'remote'} p.mode
 * @param {{ withAccessToken: Function }} [p.manager]   required for remote
 * @param {{ optimize: Function }} [p.client]           required for remote
 */
function registerOptimizerIpc({ ipcMain, isTrustedSender, mode, manager, client, onRejected }) {
  if (mode !== 'local' && mode !== 'remote') throw new Error('Unknown optimizer mode.');
  if (mode === 'remote' && (!manager || !client)) throw new Error('The remote optimizer needs the auth manager and API client.');
  ipcMain.handle(OPTIMIZER_CHANNEL, async (event, payload) => {
    if (!isTrustedSender(event)) {
      if (onRejected) onRejected('optimizer.run');
      return { ok: false, mode, error: { message: 'Request rejected.', status: 403, retryAfterSeconds: null, isNetworkError: false } };
    }
    if (mode === 'local') return { ok: true, mode };
    try {
      const input = validateOptimizeInput(payload);
      const data = await manager.withAccessToken((token) => client.optimize(input, token));
      return { ok: true, mode, data };
    } catch (err) {
      return { ok: false, mode, error: replyError(err) };
    }
  });
  return [OPTIMIZER_CHANNEL];
}

module.exports = { OPTIMIZER_CHANNEL, registerOptimizerIpc };
