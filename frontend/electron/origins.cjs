'use strict';
/**
 * Origin comparison shared by the window rules, IPC sender checks and auth status
 * forwarding (Phase 4 Step 6).
 *
 * The installed app loads its pages from app://taskpilot. Node's WHATWG URL gives every
 * non-special scheme the opaque origin "null", so `new URL(u).origin` can't be used to
 * compare app:// URLs: two different app:// hosts would both be "null". This helper
 * returns "app://<host>" for the app scheme and the normal origin for http(s), and null
 * for anything else (including any opaque origin).
 */
const APP_SCHEME = 'app';
const APP_HOST = 'taskpilot';
const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;

function urlOrigin(value) {
  let url;
  try {
    url = new URL(String(value));
  } catch {
    return null;
  }
  if (url.protocol === `${APP_SCHEME}:`) {
    // Only the plain form app://<host>/...: no credentials, no port.
    if (!url.hostname || url.username || url.password || url.port) return null;
    return `${APP_SCHEME}://${url.hostname.toLowerCase()}`;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
  const origin = url.origin;
  return origin && origin !== 'null' ? origin : null;
}

/** True only when `value` is a URL whose origin is exactly `expectedOrigin`. */
function hasOrigin(value, expectedOrigin) {
  if (typeof expectedOrigin !== 'string' || !expectedOrigin || expectedOrigin === 'null') return false;
  return urlOrigin(value) === expectedOrigin;
}

module.exports = { APP_HOST, APP_ORIGIN, APP_SCHEME, hasOrigin, urlOrigin };
