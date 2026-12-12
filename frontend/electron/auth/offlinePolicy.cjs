'use strict';
/**
 * Offline grace rules for the desktop app (Phase 1D-2). Pure functions, no I/O.
 *
 * Offline access is allowed only when ALL of these hold:
 *  1. The cached offline lease verifies against the cached JWKS (signature, issuer,
 *     audience "taskpilot-desktop-offline", token_use) and belongs to the stored user
 *     and session.
 *  2. The local clock has not moved backwards by more than CLOCK_ROLLBACK_TOLERANCE_MS
 *     compared with the latest time this app has already seen (persisted encrypted).
 *  3. The estimated server time is before BOTH the lease's own expiry and
 *     72 hours after the last successful online refresh. Server time is estimated from
 *     the local clock plus the offset measured at that refresh (the lease's signed iat),
 *     so a computer whose clock was wrong while online gains nothing.
 * The lease is never extended offline: only a successful online refresh replaces it.
 */
const { verifyJwt } = require('./jwtVerify.cjs');

const OFFLINE_GRACE_MS = 72 * 60 * 60 * 1000;
const CLOCK_ROLLBACK_TOLERANCE_MS = 5 * 60 * 1000;
const LEASE_AUDIENCE = 'taskpilot-desktop-offline';
const LEASE_TOKEN_USE = 'desktop_offline_lease';

const REASONS = Object.freeze({
  no_lease: 'No offline sign-in is saved on this computer.',
  clock_rollback:
    "This computer's clock was moved backwards, so offline access is paused. Connect to the internet to continue.",
  lease_invalid: 'The saved offline sign-in could not be verified. Connect to the internet to sign in again.',
  lease_expired: 'Your offline access has expired. Connect to the internet to continue.',
});

/** Detects a significant backwards jump of the local clock. */
function detectClockRollback({ nowMs, lastSeenLocalMs, lastOnlineLocalMs }) {
  const reference = Math.max(Number(lastSeenLocalMs) || 0, Number(lastOnlineLocalMs) || 0);
  return reference > 0 && nowMs + CLOCK_ROLLBACK_TOLERANCE_MS < reference;
}

/**
 * @param {object} p
 * @param {object} p.record  { lease, jwks, user: {id}, sessionId, lastOnline: {serverMs, localMs}, lastSeenLocalMs }
 * @param {number} p.nowMs   current local time
 * @param {string} [p.issuer] expected `iss` (the configured token issuer)
 * @returns {{allowed: boolean, reason: string|null, message: string|null, remainingMs: number, expiresAtLocalMs: number|null}}
 */
function evaluateOfflineGrace({ record, nowMs, issuer }) {
  const deny = (reason) => ({ allowed: false, reason, message: REASONS[reason], remainingMs: 0, expiresAtLocalMs: null });
  if (!record || !record.lease || !record.jwks || !record.lastOnline || !record.user || !record.sessionId) {
    return deny('no_lease');
  }
  const { serverMs, localMs } = record.lastOnline;
  if (!Number.isFinite(serverMs) || !Number.isFinite(localMs)) return deny('lease_invalid');
  if (detectClockRollback({ nowMs, lastSeenLocalMs: record.lastSeenLocalMs, lastOnlineLocalMs: localMs })) {
    return deny('clock_rollback');
  }
  const skewMs = serverMs - localMs;
  const estServerNowMs = nowMs + skewMs;

  let claims;
  try {
    claims = verifyJwt(record.lease, record.jwks, {
      audience: LEASE_AUDIENCE,
      tokenUse: LEASE_TOKEN_USE,
      nowSeconds: Math.floor(estServerNowMs / 1000),
      ...(issuer ? { issuer } : {}),
    });
  } catch (err) {
    return deny(err && err.code === 'expired' ? 'lease_expired' : 'lease_invalid');
  }
  if (claims.sub !== record.user.id || claims.sid !== record.sessionId || claims.scope !== 'local_desktop_only') {
    return deny('lease_invalid');
  }
  const graceEndServerMs = Math.min(claims.exp * 1000, serverMs + OFFLINE_GRACE_MS);
  if (estServerNowMs >= graceEndServerMs) return deny('lease_expired');
  return {
    allowed: true,
    reason: null,
    message: null,
    remainingMs: graceEndServerMs - estServerNowMs,
    expiresAtLocalMs: graceEndServerMs - skewMs,
  };
}

module.exports = {
  CLOCK_ROLLBACK_TOLERANCE_MS,
  LEASE_AUDIENCE,
  LEASE_TOKEN_USE,
  OFFLINE_GRACE_MS,
  REASONS,
  detectClockRollback,
  evaluateOfflineGrace,
};
