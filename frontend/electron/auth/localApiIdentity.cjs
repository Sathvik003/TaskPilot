'use strict';
/**
 * Phase 2A: tells the local backend which signed-in user a request comes from, without
 * ever giving the token to the page.
 *
 * For requests from the TaskPilot window to the local backend origin only, the main
 * process sets `Authorization: Bearer <credential>` (the in-memory access token, or the
 * offline lease in verified offline mode; see AuthManager.localApiCredential). Any
 * Authorization header the page tried to set itself is removed first, so the page can
 * neither read nor choose the identity. Auth API paths (/api/auth/...) and requests from
 * any other web contents get no credential.
 *
 * The backend uses this for record ownership (attribution) and the explicit legacy claim.
 */

const AUTH_API_PREFIX = '/api/auth';

function withoutAuthorization(headers) {
  const out = {};
  for (const [name, value] of Object.entries(headers || {})) {
    if (name.toLowerCase() !== 'authorization') out[name] = value;
  }
  return out;
}

/**
 * Pure decision (unit-tested): the request headers to send for one request.
 * @param {object} p
 * @param {object} p.details           webRequest details (url, webContentsId, requestHeaders)
 * @param {string} p.backendOrigin     e.g. http://127.0.0.1:8000
 * @param {() => number|null} p.getMainWebContentsId
 * @param {() => string|null} p.getCredential
 */
function decideRequestHeaders({ details, backendOrigin, getMainWebContentsId, getCredential }) {
  const headers = withoutAuthorization(details.requestHeaders);
  let url;
  try {
    url = new URL(details.url);
  } catch {
    return headers;
  }
  if (url.origin !== backendOrigin) return headers;
  if (url.pathname === AUTH_API_PREFIX || url.pathname.startsWith(`${AUTH_API_PREFIX}/`)) return headers;
  const mainId = getMainWebContentsId();
  if (mainId == null || details.webContentsId !== mainId) return headers;
  let credential = null;
  try {
    credential = getCredential();
  } catch {
    credential = null;
  }
  if (typeof credential === 'string' && credential && !/[\r\n]/.test(credential)) {
    headers.Authorization = `Bearer ${credential}`;
  }
  return headers;
}

function attachLocalApiIdentity({ session, backendOrigin, getMainWebContentsId, getCredential }) {
  const filter = { urls: [`${backendOrigin}/*`] };
  session.webRequest.onBeforeSendHeaders(filter, (details, callback) => {
    let requestHeaders;
    try {
      requestHeaders = decideRequestHeaders({ details, backendOrigin, getMainWebContentsId, getCredential });
    } catch {
      requestHeaders = withoutAuthorization(details.requestHeaders);
    }
    callback({ requestHeaders });
  });
}

module.exports = { attachLocalApiIdentity, decideRequestHeaders };
