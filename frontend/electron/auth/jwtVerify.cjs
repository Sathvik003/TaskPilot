'use strict';
/**
 * Minimal EdDSA (Ed25519) JWT verification against a JWKS, using Node's crypto only.
 * Used to check the desktop offline lease before granting offline access (Phase 1D-2).
 *
 * Accepts only alg "EdDSA" with an OKP/Ed25519 key whose kid matches the token header.
 * Validates signature, issuer, audience, expiry, token_use and the presence of sub/sid.
 */
const crypto = require('node:crypto');

const ISSUER = 'https://api.taskpilot.com';

class JwtVerifyError extends Error {
  constructor(code) {
    super(`JWT rejected: ${code}`);
    this.name = 'JwtVerifyError';
    this.code = code;
  }
}

function decodeSegment(seg) {
  if (typeof seg !== 'string' || !/^[A-Za-z0-9_-]+$/.test(seg)) throw new JwtVerifyError('malformed');
  try {
    return JSON.parse(Buffer.from(seg, 'base64url').toString('utf8'));
  } catch {
    throw new JwtVerifyError('malformed');
  }
}

/** Unverified payload (never trust it for decisions without verifyJwt). */
function decodeJwtPayload(token) {
  const parts = String(token || '').split('.');
  if (parts.length !== 3) throw new JwtVerifyError('malformed');
  return decodeSegment(parts[1]);
}

function isValidJwks(jwks) {
  return (
    Boolean(jwks) &&
    Array.isArray(jwks.keys) &&
    jwks.keys.length > 0 &&
    jwks.keys.length <= 10 &&
    jwks.keys.every(
      (k) =>
        k && k.kty === 'OKP' && k.crv === 'Ed25519' && typeof k.x === 'string' && typeof k.kid === 'string' &&
        (k.alg === undefined || k.alg === 'EdDSA') && (k.use === undefined || k.use === 'sig'),
    )
  );
}

/** Keeps only the public fields of valid keys (nothing else from the server is stored). */
function sanitizeJwks(jwks) {
  if (!isValidJwks(jwks)) return null;
  return { keys: jwks.keys.map(({ kty, crv, x, kid, alg, use }) => ({ kty, crv, x, kid, alg: alg || 'EdDSA', use: use || 'sig' })) };
}

/**
 * @param {string} token
 * @param {object} jwks
 * @param {{audience: string, tokenUse: string, nowSeconds: number, issuer?: string}} opts
 * @returns {object} the verified claims
 */
function verifyJwt(token, jwks, { audience, tokenUse, nowSeconds, issuer = ISSUER }) {
  if (typeof token !== 'string' || token.length > 8192) throw new JwtVerifyError('malformed');
  const parts = token.split('.');
  if (parts.length !== 3) throw new JwtVerifyError('malformed');
  const header = decodeSegment(parts[0]);
  const claims = decodeSegment(parts[1]);
  if (header.alg !== 'EdDSA') throw new JwtVerifyError('bad_alg');
  if (!isValidJwks(jwks)) throw new JwtVerifyError('no_jwks');
  const jwk = jwks.keys.find((k) => k.kid === header.kid);
  if (!jwk) throw new JwtVerifyError('unknown_kid');

  let key;
  try {
    key = crypto.createPublicKey({ key: { kty: 'OKP', crv: 'Ed25519', x: jwk.x }, format: 'jwk' });
  } catch {
    throw new JwtVerifyError('bad_key');
  }
  if (!/^[A-Za-z0-9_-]+$/.test(parts[2])) throw new JwtVerifyError('malformed');
  const ok = crypto.verify(null, Buffer.from(`${parts[0]}.${parts[1]}`, 'ascii'), key, Buffer.from(parts[2], 'base64url'));
  if (!ok) throw new JwtVerifyError('bad_signature');

  if (claims.iss !== issuer) throw new JwtVerifyError('bad_issuer');
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (!aud.includes(audience)) throw new JwtVerifyError('bad_audience');
  if (claims.token_use !== tokenUse) throw new JwtVerifyError('bad_token_use');
  if (typeof claims.sub !== 'string' || !claims.sub || typeof claims.sid !== 'string' || !claims.sid) {
    throw new JwtVerifyError('missing_claims');
  }
  if (!Number.isFinite(claims.exp) || !Number.isFinite(claims.iat) || claims.exp <= claims.iat) {
    throw new JwtVerifyError('bad_times');
  }
  if (!Number.isFinite(nowSeconds) || nowSeconds >= claims.exp) throw new JwtVerifyError('expired');
  return claims;
}

module.exports = { ISSUER, JwtVerifyError, decodeJwtPayload, isValidJwks, sanitizeJwks, verifyJwt };
