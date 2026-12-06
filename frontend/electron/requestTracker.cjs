'use strict';
/**
 * Counts state-changing requests (POST/PUT/PATCH/DELETE) from the app window to the
 * local backend that have not finished yet. A synchronous file operation runs inside
 * such a request, so the quit flow treats a non-zero count as "work in progress".
 * Only request metadata (method, URL, id) is used; bodies are never read.
 */
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

function createRequestTracker({ backendOrigin }) {
  const inflight = new Set();
  const isTracked = (details) => {
    if (!details || SAFE_METHODS.has(String(details.method || 'GET').toUpperCase())) return false;
    try {
      return new URL(details.url).origin === backendOrigin;
    } catch {
      return false;
    }
  };

  return {
    onBeforeRequest(details) {
      if (isTracked(details)) inflight.add(details.id);
    },
    onFinished(details) {
      if (details) inflight.delete(details.id);
    },
    count() {
      return inflight.size;
    },
    /** Hooks into an Electron session (only listens; never blocks or changes requests). */
    attach(session) {
      const filter = { urls: [`${backendOrigin}/*`] };
      session.webRequest.onBeforeRequest(filter, (details, callback) => {
        this.onBeforeRequest(details);
        callback({});
      });
      session.webRequest.onCompleted(filter, (details) => this.onFinished(details));
      session.webRequest.onErrorOccurred(filter, (details) => this.onFinished(details));
    },
  };
}

module.exports = { createRequestTracker };
