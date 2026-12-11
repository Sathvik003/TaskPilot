'use strict';
/**
 * PKCE (RFC 7636, S256) and OAuth state helpers for the desktop sign-in (Phase 1D-2).
 * All randomness comes from the operating system CSPRNG (crypto.randomBytes).
 */
const crypto = require('node:crypto');

/** 48 random bytes -> 64 base64url characters (RFC 7636 allows 43-128). */
function createPkcePair() {
  const verifier = crypto.randomBytes(48).toString('base64url');
  return { verifier, challenge: s256Challenge(verifier), method: 'S256' };
}

function s256Challenge(verifier) {
  return crypto.createHash('sha256').update(verifier, 'ascii').digest('base64url');
}

/** 32 random bytes -> 43 base64url characters (the backend accepts 32-128). */
function createState() {
  return crypto.randomBytes(32).toString('base64url');
}

/** Constant-time string comparison; false for non-strings or different lengths. */
function safeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const ba = Buffer.from(a, 'utf8');
  const bb = Buffer.from(b, 'utf8');
  if (ba.length !== bb.length) return false;
  return crypto.timingSafeEqual(ba, bb);
}

module.exports = { createPkcePair, createState, s256Challenge, safeEqual };
