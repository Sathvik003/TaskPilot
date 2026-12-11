'use strict';
/**
 * Cross-language contract driver (Phase 1D-2), run by
 * frontend/electron/python/test_desktop_auth_contract.py against a real FastAPI backend
 * on 127.0.0.1 with a fake Google verifier and mock email.
 *
 * Uses the real Electron auth modules (cloud client, loopback listener, PKCE, session
 * manager, lease verification). The "browser" is simulated with fetch(redirect: 'manual')
 * and never contacts Google: the fake Google URL is only parsed for the server state.
 * Prints one JSON line of results; never prints tokens.
 */
const path = require('node:path');

const authDir = path.join(__dirname, '..', '..', 'auth');
const { AuthManager } = require(path.join(authDir, 'authManager.cjs'));
const { createCloudClient } = require(path.join(authDir, 'cloudClient.cjs'));
const { startLoopbackCallback } = require(path.join(authDir, 'loopbackServer.cjs'));
const { evaluateOfflineGrace } = require(path.join(authDir, 'offlinePolicy.cjs'));

const base = process.env.TP_CONTRACT_BASE;
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(base || '')) {
  console.log(JSON.stringify({ fatal: 'TP_CONTRACT_BASE must be http://127.0.0.1:<port>' }));
  process.exit(2);
}

function memoryStore() {
  const s = { record: null };
  return {
    s,
    isAvailable: () => true,
    save: (r) => {
      s.record = JSON.parse(JSON.stringify(r));
      return true;
    },
    load: () => (s.record ? JSON.parse(JSON.stringify(s.record)) : null),
    clear: () => {
      s.record = null;
    },
  };
}

/** Simulated system browser: backend start -> (fake) Google -> backend callback -> loopback. */
function makeBrowser(results) {
  return async (startUrl) => {
    const u = new URL(startUrl);
    results.startParams = [...u.searchParams.keys()].sort();
    const start = await fetch(startUrl, { redirect: 'manual' });
    const googleUrl = new URL(start.headers.get('location'));
    if (googleUrl.hostname !== 'accounts.google.com') throw new Error('unexpected start redirect');
    const serverState = googleUrl.searchParams.get('state');
    results.serverStateDiffers = serverState !== u.searchParams.get('state');
    const cb = await fetch(`${base}/api/auth/google/callback?code=ok-code&state=${encodeURIComponent(serverState)}`, { redirect: 'manual' });
    const loopbackUrl = new URL(cb.headers.get('location'));
    results.loopbackHost = loopbackUrl.host.replace(/:\d+$/, ':PORT');
    results.loopbackStateIsClientState = loopbackUrl.searchParams.get('state') === u.searchParams.get('state');
    const done = await fetch(loopbackUrl, { redirect: 'manual' });
    results.loopbackStatus = done.status;
  };
}

async function main() {
  const results = {};
  const cloud = createCloudClient({ baseUrl: base });
  const store = memoryStore();
  const manager = new AuthManager({
    cloud,
    store,
    openExternal: makeBrowser(results),
    startLoopback: startLoopbackCallback,
    deviceLabel: 'TaskPilot Desktop · Contract test',
  });
  await manager.init();
  results.initial = manager.getStatus().state;

  // 1. New Google user: onboarding, consent, account creation, PKCE exchange
  const caps = await manager.capabilities();
  const g1 = await manager.startGoogleSignIn();
  results.onboarding = g1.onboarding === true && manager.getStatus().state === 'onboarding';
  await manager.completeGoogleRegistration({
    acceptedTerms: true,
    acceptedPrivacy: true,
    termsVersion: caps.current_terms_version,
    privacyVersion: caps.current_privacy_version,
  });
  const st = manager.getStatus();
  results.afterSignup = { state: st.state, mode: st.mode, hasUser: Boolean(st.user && st.user.email), welcome: Boolean(st.welcome) };
  results.leaseVerifiedWithServerJwks = Boolean(store.s.record.lease && store.s.record.jwks);
  results.refreshFormat = store.s.record.refreshToken.startsWith('rt1.');
  results.offlineGraceWithServerLease = evaluateOfflineGrace({ record: store.s.record, nowMs: Date.now() + 3600_000 }).allowed;
  results.statusHasNoSecrets = !JSON.stringify(st).includes(store.s.record.refreshToken) && !JSON.stringify(st).includes('eyJ');

  // 2. Bearer-only API through the main process
  const sessions = await manager.listSessions();
  results.sessionsListed = sessions.length === 1 && sessions[0].id === st.sessionId && !('token_hash' in sessions[0]);

  // 3. Rotation, then replay of the old refresh token revokes the session
  const r1 = store.s.record.refreshToken;
  await manager.refreshNow();
  const r2 = store.s.record.refreshToken;
  results.rotated = r1 !== r2 && manager.getStatus().mode === 'online';
  let replayStatus = null;
  try {
    await cloud.post('/desktop/refresh', { refresh_token: r1 });
  } catch (err) {
    replayStatus = err.status;
  }
  results.replayStatus = replayStatus;
  await manager.refreshNow();
  results.afterReplay = { state: manager.getStatus().state, stored: store.s.record !== null };

  // 4. Existing Google user: code path, then logout revokes the cloud session
  await manager.startGoogleSignIn();
  results.existingUser = manager.getStatus().state;
  const r3 = store.s.record.refreshToken;
  const out = await manager.logout();
  results.logout = { revokedRemotely: out.revokedRemotely, state: manager.getStatus().state, stored: store.s.record !== null };
  let afterLogoutStatus = null;
  try {
    await cloud.post('/desktop/refresh', { refresh_token: r3 });
  } catch (err) {
    afterLogoutStatus = err.status;
  }
  results.refreshAfterLogout = afterLogoutStatus;

  manager.shutdown();
  console.log(JSON.stringify(results));
}

main().catch((err) => {
  console.log(JSON.stringify({ fatal: err && err.message ? err.message.slice(0, 200) : 'error' }));
  process.exit(1);
});
