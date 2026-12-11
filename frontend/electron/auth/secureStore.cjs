'use strict';
/**
 * Encrypted persistence for the desktop session (Phase 1D-2), using Electron safeStorage
 * (Windows: DPAPI, bound to the signed-in Windows user; macOS: Keychain; Linux: the
 * secret service / kwallet).
 *
 * Stored: refresh token, offline lease, cached JWKS, public profile, session id and the
 * last-seen server/local times. Never stored: the access token (main-process memory only).
 *
 * There is NO plaintext fallback. If encryption is unavailable (or on Linux only the
 * "basic_text" backend exists, which is not real encryption) nothing is written at all,
 * and the caller keeps the session in memory only.
 */
const nodeFs = require('node:fs');
const nodePath = require('node:path');
const crypto = require('node:crypto');

const RECORD_VERSION = 1;

function createSecureStore({ safeStorage, filePath, fs = nodeFs, platform = process.platform }) {
  if (!filePath || !nodePath.isAbsolute(filePath)) throw new Error('secureStore needs an absolute file path.');

  function isAvailable() {
    try {
      if (!safeStorage || typeof safeStorage.isEncryptionAvailable !== 'function') return false;
      if (!safeStorage.isEncryptionAvailable()) return false;
      if (platform === 'linux' && typeof safeStorage.getSelectedStorageBackend === 'function') {
        const backend = safeStorage.getSelectedStorageBackend();
        if (backend === 'basic_text' || backend === 'unknown') return false;
      }
      return true;
    } catch {
      return false;
    }
  }

  function clear() {
    try {
      fs.rmSync(filePath, { force: true });
    } catch {
      // nothing to remove
    }
  }

  /** Returns true when the record was encrypted and written; false when not persisted. */
  function save(record) {
    if (!isAvailable()) return false;
    const json = JSON.stringify({ ...record, v: RECORD_VERSION });
    let encrypted;
    try {
      encrypted = safeStorage.encryptString(json);
    } catch {
      return false; // never fall back to writing anything unencrypted
    }
    if (!Buffer.isBuffer(encrypted) || encrypted.length === 0) return false;
    const dir = nodePath.dirname(filePath);
    fs.mkdirSync(dir, { recursive: true });
    const tmp = `${filePath}.${crypto.randomBytes(6).toString('hex')}.tmp`;
    try {
      fs.writeFileSync(tmp, encrypted, { mode: 0o600, flag: 'wx' });
      fs.renameSync(tmp, filePath);
      return true;
    } catch {
      try {
        fs.rmSync(tmp, { force: true });
      } catch {
        // ignore
      }
      return false;
    }
  }

  /** Returns the stored record, or null. An unreadable/corrupt file is deleted. */
  function load() {
    if (!isAvailable()) return null;
    let raw;
    try {
      raw = fs.readFileSync(filePath);
    } catch {
      return null;
    }
    try {
      const record = JSON.parse(safeStorage.decryptString(raw));
      if (!record || typeof record !== 'object' || record.v !== RECORD_VERSION) throw new Error('bad record');
      return record;
    } catch {
      clear();
      return null;
    }
  }

  return Object.freeze({ isAvailable, save, load, clear, filePath });
}

module.exports = { RECORD_VERSION, createSecureStore };
