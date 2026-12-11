# TaskPilot Phase 1D-2 — Desktop Authentication

Status: implemented, not committed (awaiting review).
Scope: Electron desktop sign-in (Google + email code), session storage, offline grace.
The browser (cookie) sign-in is unchanged.

## 1. Where things live

| Piece | Location | Holds secrets? |
|---|---|---|
| Session manager | `frontend/electron/auth/authManager.cjs` (Electron main process) | Yes: access token in memory; refresh token, offline lease, JWKS in the encrypted store |
| Encrypted store | `frontend/electron/auth/secureStore.cjs` → `%APPDATA%\TaskPilot\auth\session.enc` | Yes, encrypted with Electron `safeStorage` (Windows DPAPI) |
| Google loopback listener | `frontend/electron/auth/loopbackServer.cjs` | Briefly: the one-time code / onboarding token |
| Offline rules | `frontend/electron/auth/offlinePolicy.cjs`, `jwtVerify.cjs` | No (pure checks) |
| IPC + preload | `frontend/electron/auth/authIpc.cjs`, `frontend/electron/preload.cjs` (`window.electronAPI.auth`) | No: status and public profile only |
| React | `src/context/DesktopAuthContext.jsx`, `src/services/desktopAuthBridge.js` | No |
| Backend changes | `backend/auth/{service,crypto,config,db,routes}.py` | Signing key only (server side) |

The React page never receives an access token, refresh token, authorization code,
PKCE verifier, onboarding token or lease. In desktop mode it never calls the auth API
itself; every request goes through the main process.

## 2. Flows

**Google (RFC 8252 loopback + PKCE):**
1. Main process creates a PKCE pair and a 256-bit state.
2. It starts a single-use listener on `127.0.0.1:<random port>/callback`, with a 180 s timeout.
3. The system browser opens
   `GET /api/auth/google/start?platform=desktop&redirect_uri=…&code_challenge=…&state=…`.
4. The backend keeps the Google-facing state, nonce and verifier server-side. The app's own state is stored inside the existing encrypted transaction field, so no schema change was needed.
5. After Google, the backend redirects to the loopback address with `code` (existing user) or `onboarding_token` (new user), plus the app's state.
6. The listener checks the Host header, the path and the state (constant-time comparison).
7. The main process calls `POST /desktop/exchange` with the code and the PKCE verifier.

New Google users see the Terms & Privacy consent screen. The account is created only on
`POST /google/complete-registration`, which returns a code that is exchanged the same way.
For desktop sign-up this request must also carry the app's PKCE `code_verifier`, checked
against the challenge stored with the onboarding token. The onboarding token passed through
the browser, so holding it alone is not enough. A missing or wrong proof uses up the token
and the app must start Google sign-in again. Web sign-up is unchanged.

If the user cancels at Google or the exchange fails, the backend sends `error=` back to
the loopback address, so the app stops waiting immediately.

**Email code:** the main process calls `/otp/request` or `/register/start`, then `/desktop/otp/verify`.

**Session:**
- The access token (15 min) is refreshed 60 s before it expires. Only one refresh runs at a time.
- The refresh token rotates on every refresh. The new token is written to the encrypted store before anything else happens.

**Logout:**
- Local credentials are always deleted.
- `/desktop/logout` ends the cloud session when the computer is online.
- "Switch account" means sign out, then sign in again; Google shows its account chooser.

## 3. Security rules

- **Refresh-token reuse.** Refresh tokens look like `rt1.<session>.<random>.<mac>`. If a token with a valid server MAC is presented after it has been rotated, the whole session is revoked (audit event `refresh_token_reuse_detected`). A forged token with a known session id cannot revoke anything.
- **Immediate revocation.** Bearer access tokens are rejected as soon as their session is revoked or expired, without waiting for the 15-minute expiry. Offline leases are never accepted as bearer tokens.
- **401/403 from the server** clears local credentials immediately. No offline grace is given.
- **Offline grace** applies only after a genuine network failure: no HTTP answer, or a 502/503/504 gateway error. Any other server error never grants offline access.
- **Offline checks.** The lease's EdDSA signature is checked against the cached JWKS, along with issuer, audience `taskpilot-desktop-offline`, `token_use`, `scope`, user id and session id.
- **Offline time limit.** Offline use ends at whichever comes first: the lease's own expiry, or 72 hours after the last successful online refresh. Time is measured as estimated server time, using the clock offset recorded at that refresh.
- **The lease is never extended offline.**
- **Clock protection.** A last-seen local time is stored encrypted and only ever moves forward. If the clock moves back more than 5 minutes, offline access pauses until the next successful online refresh.
- **No plaintext fallback.** If `safeStorage` is unavailable (or Linux offers only `basic_text`), nothing is written to disk. The session stays in memory only, and the app tells the user they will have to sign in again after a restart.
- **IPC checks.** Every auth IPC call must come from the TaskPilot window's main frame at the app origin. Arguments are validated and copied field by field.
- **No secrets in logs.** The runner removes query strings from uvicorn access-log lines, so one-time OAuth values never reach `backend.log`.
- **Persistent development key.** `TASKPILOT_ENV=development` without a configured key uses a persistent per-user key at `%LOCALAPPDATA%\TaskPilot\auth\dev_jwt_ed25519.pem` (override: `TASKPILOT_JWT_DEV_KEY_PATH`; paths inside the repository are refused).
  - On Windows, a new key file is created with an explicit, protected owner-only DACL (no inherited permissions). Elsewhere it is created with mode 0600.
  - A new key is written to a temporary file and then renamed into place without replacing anything. A partially written key is never active, and backends starting at the same time all load the one key that won.
  - An existing key is never rewritten. Only its permissions are made owner-only, and the result is verified. A key owned by another account, or one whose permissions cannot be restricted, is refused with recovery steps.
  - The development key has its own key id, `tp-dev-ed25519-<thumbprint>`. Tokens issued earlier under `tp-ed25519-1` stay valid, because the server verifies with the key itself.
  - Tests stay ephemeral. Staging and production still require `TASKPILOT_JWT_PRIVATE_KEY_PEM` or `_PATH`.

## 4. Accepted limitations

- **Remote revocation versus offline devices.** A computer that stays fully offline keeps working until its 72-hour lease expires, even after the account or session is revoked remotely. Revocation takes effect the next time it goes online.
- **Lost refresh responses.** If the app crashes or loses the response between the server rotating the refresh token and the app saving it, the next start presents the old token. That counts as reuse, so the session is revoked and the user signs in again. This is deliberate: it fails safe.
- **`safeStorage` limits.** On Windows, DPAPI protects the stored session from other Windows users and from a copied disk. It does not protect against malware running as the same user.
- **Small clock changes.** Clock changes under 5 minutes are tolerated.
- **Clock rollback while closed (M4).** The clock check only compares against times this app has itself seen. Suppose the system clock is set back while TaskPilot is closed, to a time just after the last one it saw. The check cannot detect this, so the 72-hour limit can be stretched in calendar time. Time spent running offline is still capped at 72 hours. This is a limit of the current approach, which has no trusted time source.
- **Local API authentication (M3).** Desktop sign-in and offline lease expiry are currently enforced by the UI (`AuthGate`), not by every local FastAPI route. Direct requests to the local API can bypass the UI gate. To be addressed in Phase 2B.
- **Development backend trust (M2).** In development the app can reuse a backend that is already running on the configured local port ("Use the running backend"). The auth API also defaults to that origin, so a lookalike process on that port could receive sign-in credentials. Before packaging, use a fixed HTTPS cloud auth endpoint and never send credentials to a backend the app did not start and verify.
- **Renderer trust (M6).** In development, the renderer is trusted by its local origin, which is weaker than trusting packaged application files. Before packaging, load the renderer from packaged files and disable `TASKPILOT_RENDERER_URL` overrides in release builds.
- **Legacy refresh tokens.** Tokens issued before this phase (opaque format) still refresh normally, but reuse of them cannot be detected. They switch to the new format at their first refresh.
- **Packaging (later phase).** `TASKPILOT_AUTH_API_BASE` and the other `TASKPILOT_*` overrides must be locked in packaged builds. The renderer is still loaded from the local Vite server.

## 5. Configuration

- **Development:** nothing new. The auth API defaults to the local backend (`http://127.0.0.1:<port>`).
  - Optional `TASKPILOT_AUTH_API_BASE`: https, or http on loopback only.
  - Optional `TASKPILOT_JWT_DEV_KEY_PATH`.
- **Google sign-in:** needs the existing `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` and `GOOGLE_OAUTH_REDIRECT_URI`. Only the backend callback is registered at Google; the loopback address is never registered there.
