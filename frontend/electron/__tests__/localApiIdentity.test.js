// @vitest-environment node
/**
 * Phase 2A: the main process attaches the signed-in user's credential to requests from
 * the TaskPilot window to the local backend only, and the page can never set or read it.
 */
import { describe, expect, it } from 'vitest';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { attachLocalApiIdentity, decideRequestHeaders } = require('../auth/localApiIdentity.cjs');

const BACKEND = 'http://127.0.0.1:8000';
const MAIN_ID = 7;
const CRED = 'cred.header.value';

function decide({ url = `${BACKEND}/api/history`, webContentsId = MAIN_ID, requestHeaders = {}, mainId = MAIN_ID, credential = CRED } = {}) {
  return decideRequestHeaders({
    details: { url, webContentsId, requestHeaders },
    backendOrigin: BACKEND,
    getMainWebContentsId: () => mainId,
    getCredential: typeof credential === 'function' ? credential : () => credential,
  });
}

describe('decideRequestHeaders', () => {
  it('adds the credential to main-window requests to the local backend', () => {
    const headers = decide({ requestHeaders: { 'X-TaskPilot-Token': 'runtime', Accept: 'application/json' } });
    expect(headers).toEqual({ 'X-TaskPilot-Token': 'runtime', Accept: 'application/json', Authorization: `Bearer ${CRED}` });
  });

  it('replaces any Authorization header the page set, whatever its case', () => {
    for (const name of ['Authorization', 'authorization', 'AUTHORIZATION']) {
      const headers = decide({ requestHeaders: { [name]: 'Bearer forged' } });
      expect(Object.keys(headers).filter((k) => k.toLowerCase() === 'authorization')).toEqual(['Authorization']);
      expect(headers.Authorization).toBe(`Bearer ${CRED}`);
    }
  });

  it('strips a page-set Authorization and adds nothing when signed out', () => {
    const headers = decide({ credential: null, requestHeaders: { authorization: 'Bearer forged', 'X-TaskPilot-Token': 't' } });
    expect(headers).toEqual({ 'X-TaskPilot-Token': 't' });
  });

  it('never sends the credential to the auth API', () => {
    for (const path of ['/api/auth', '/api/auth/me', '/api/auth/login']) {
      expect(decide({ url: `${BACKEND}${path}` })).not.toHaveProperty('Authorization');
    }
    // A sibling path that only shares the prefix is not the auth API
    expect(decide({ url: `${BACKEND}/api/authority` }).Authorization).toBe(`Bearer ${CRED}`);
  });

  it('never sends the credential to other origins', () => {
    for (const url of ['http://127.0.0.1:8001/api/x', 'http://localhost:8000/api/x', 'https://127.0.0.1:8000/api/x', 'https://evil.example/api/x', 'not a url']) {
      expect(decide({ url, requestHeaders: { Authorization: 'Bearer forged' } })).toEqual({});
    }
  });

  it('only for the main window', () => {
    expect(decide({ webContentsId: 99 })).not.toHaveProperty('Authorization');
    expect(decide({ webContentsId: null })).not.toHaveProperty('Authorization');
    expect(decide({ mainId: null })).not.toHaveProperty('Authorization');
  });

  it('rejects credentials that could inject headers, and survives a throwing provider', () => {
    expect(decide({ credential: 'abc\r\nX-Evil: 1' })).not.toHaveProperty('Authorization');
    expect(decide({ credential: 'abc\nx' })).not.toHaveProperty('Authorization');
    expect(decide({ credential: '' })).not.toHaveProperty('Authorization');
    expect(decide({ credential: 42 })).not.toHaveProperty('Authorization');
    expect(decide({ credential: () => { throw new Error('boom'); } })).not.toHaveProperty('Authorization');
  });
});

describe('attachLocalApiIdentity', () => {
  function fakeSession() {
    const registered = [];
    return { registered, webRequest: { onBeforeSendHeaders: (filter, listener) => registered.push({ filter, listener }) } };
  }

  it('registers one listener filtered to the backend origin and answers every request', () => {
    const session = fakeSession();
    attachLocalApiIdentity({ session, backendOrigin: BACKEND, getMainWebContentsId: () => MAIN_ID, getCredential: () => CRED });
    expect(session.registered).toHaveLength(1);
    expect(session.registered[0].filter).toEqual({ urls: [`${BACKEND}/*`] });

    const results = [];
    session.registered[0].listener({ url: `${BACKEND}/api/x`, webContentsId: MAIN_ID, requestHeaders: { authorization: 'Bearer forged' } }, (r) => results.push(r));
    session.registered[0].listener({ url: `${BACKEND}/api/x`, webContentsId: 3, requestHeaders: {} }, (r) => results.push(r));
    expect(results).toEqual([{ requestHeaders: { Authorization: `Bearer ${CRED}` } }, { requestHeaders: {} }]);
  });

  it('still strips the page header if deciding fails', () => {
    const session = fakeSession();
    attachLocalApiIdentity({ session, backendOrigin: BACKEND, getMainWebContentsId: () => { throw new Error('gone'); }, getCredential: () => CRED });
    const results = [];
    session.registered[0].listener({ url: `${BACKEND}/api/x`, webContentsId: MAIN_ID, requestHeaders: { Authorization: 'Bearer forged', A: '1' } }, (r) => results.push(r));
    expect(results).toEqual([{ requestHeaders: { A: '1' } }]);
  });
});
