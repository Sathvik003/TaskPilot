# TaskPilot — Approved Architecture Decisions & Phase 1B Implementation Plan

- **Status:** Planning Only — Awaiting Explicit Approval Before Implementation
- **Strict Safety Guardrails:** Zero edits to existing application code, zero modifications to existing SQLite production databases (`taskpilot_history.db`, `taskpilot_conversions.db`, `taskpilot_history_pre_batch5b_backup.db`), zero legacy record claims, zero real credentials or secrets.

---

## 1. Approved Architecture Decisions (Locked Baseline)

### 1.1 Web Routing, Same-Site Cookies, CORS & CSRF
- **Production Origins:**
  - Frontend (Vercel): `https://app.taskpilot.com`
  - Backend (Render Cloud FastAPI): `https://api.taskpilot.com`
- **Same-Site / Separate-Origin Mechanics:**
  - `app.taskpilot.com` and `api.taskpilot.com` are **separate origins** under the **same registrable site** (`taskpilot.com`), NOT the same origin.
  - Because they share the registrable site `taskpilot.com`, **first-party `HttpOnly` cookies** work natively across both without Vercel proxy body limits:
    - Cookie attributes in production: `HttpOnly; Secure; SameSite=Lax; Domain=.taskpilot.com; Path=/`.
    - Direct uploads & downloads hit `https://api.taskpilot.com` directly, **never** passing through Vercel rewrites.
  - **Credentialed CORS (`backend/main.py` when `cloud` mode / auth enabled):**
    - `allow_credentials=True`
    - `allow_origins` built from strict exact allowlist (never `*`): `https://app.taskpilot.com`, local dev (`http://localhost:5173`, `http://localhost:5174`, `http://127.0.0.1:5173`, `http://127.0.0.1:5174`), plus explicit `CORS_ALLOWED_ORIGINS` env entries for temporary pre-domain staging URLs.
    - `allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]`
    - `allow_headers=["Content-Type", "X-TaskPilot-Token", "X-CSRF-Token", "Authorization"]`
  - **Temporary Dev/Staging Pre-Domain Behavior:**
    - While on temporary URLs (`*.vercel.app` + `*.onrender.com`), those suffixes are on the Public Suffix List (cross-site), so `SameSite=Lax` cookies will not be sent across them.
    - In **local dev**, Vite proxies `/api` to `127.0.0.1:8000` (or dev aligns on `localhost`), keeping cookies same-site.
    - In **temporary Render/Vercel staging** (prior to custom domain DNS `*.taskpilot.com`), either configure a staging subdomain under `.taskpilot.com` (`staging-app.taskpilot.com` + `staging-api.taskpilot.com`) or enable a staging-only Vite/Vercel rewrite for non-large auth API calls until `.taskpilot.com` DNS is active. Production **requires** `app.taskpilot.com` + `api.taskpilot.com`.
  - **CSRF Defense-in-Depth:**
    - `SameSite=Lax` session cookie (`tp_web_session`) + strict `Origin`/`Referer` verification against the exact allowlist + mandatory `X-CSRF-Token` header (`HMAC-SHA256(CSRF_SECRET, session_id)` returned by `/api/auth/me` & auth responses and/or readable cookie) on every state-changing `POST`/`PUT`/`PATCH`/`DELETE` endpoint.

### 1.2 Windows Desktop Offline Policy (72-Hour Grace)
- **Maximum Offline Grace:** `72 hours` after the last successful online authentication or refresh.
- **Permitted Offline Operations:** Local desktop operations only (File Organizer, Duplicate Review, Empty Section, Scan History & Rollback, local File Converter) against local SQLite rows owned by `current_user.id`.
- **Disabled While Offline:** Cloud preference synchronization, profile/account changes, active session management/revocation, Cloud Web jobs, and online-only AI Code Optimizer calls when internet/API connectivity is unavailable.
- **Cryptographic Enforcement:**
  - Refresh token + signed offline entitlement are encrypted at rest via Electron `safeStorage` (Windows **DPAPI**).
  - Cloud Auth signs **two** EdDSA (`Ed25519`) JWTs using its private key (verified locally via Local FastAPI's cached Cloud JWKS public key):
    1. `access_jwt` (`15m` TTL, `aud="taskpilot-api"`): accepted by Cloud API and Local FastAPI.
    2. `desktop_offline_lease` (`72h` max `exp`, `aud="taskpilot-desktop-offline"`, bound to `user_id`, `session_id`, `device_id_hash`): accepted **strictly** by Local FastAPI for local-only routes when `access_jwt` has expired (`<72h` since last online verification) and client is offline.
- **Security Implications of Delayed Remote Revocation (Explicitly Documented):**
  1. *Revocation lag window:* If a user revokes a lost/compromised Windows device session remotely on the Web (`POST /api/auth/sessions/{id}/revoke`), Local FastAPI will reject the device **immediately once online** (when refresh fails `401` and Electron wipes DPAPI state), **but** an offline attacker with access to that unlocked Windows logon can continue running local desktop operations until the `72h` `desktop_offline_lease` expires.
  2. *OS account trust boundary:* Windows DPAPI protects tokens at rest against *other* Windows OS accounts, not malware or users executing inside the *same* unlocked Windows session.
  3. *Mitigation:* Locking sensitive cloud actions (cloud sync, profile edits, session controls, passwordless email/OAuth re-link) to fresh online `access_jwt` checks (`<=15m`) ensures a revoked offline device can never mutate cloud account state or sync data.

### 1.3 Web Upload Limits
- **Individual file cap:** `100 MB` (`104,857,600` bytes).
- **Total batch upload cap:** `250 MB` (`262,144,000` bytes).
- **Dual Enforcement:**
  - Frontend rejects oversized files/batches before upload begins and prompts the user to use the **Windows Desktop application** for larger files/folders.
  - Backend enforces both `Content-Length` pre-check and streaming byte-count enforcement (`413 Payload Too Large`), preventing memory/disk exhaustion even from forged requests.

### 1.4 Terms & Privacy Consent Policy
- **Email OTP Registration:** Requires explicit acceptance of Terms of Service and Privacy Policy before issuing the registration OTP and storing `pending_profile_json`.
- **Google OAuth New Users:** Uses a **post-OAuth onboarding consent screen before account creation**:
  - When a first-time Google user completes OAuth (`sub` not found in `auth_identities` and email not already verified in `users`), Cloud Auth **does not insert into `users` yet**.
  - Cloud Auth returns a short-lived single-use `onboarding_token` (`10m` TTL) containing the verified Google profile (`sub`, `email`, `full_name`, `avatar_url`).
  - Only after the user explicitly checks Terms & Privacy on the onboarding consent screen (`POST /api/auth/google/complete-registration`) does the backend create the `users` + `auth_identities` rows, record consent versions/timestamps, issue the session, and send the Resend welcome email.
- **Consent Audit Fields Stored:** `terms_version`, `terms_accepted_at`, `privacy_version`, `privacy_accepted_at` (plus immutable entry in `auth_audit_events`).

### 1.5 Cloud Hosting Stack
- **Frontend:** Vercel (`app.taskpilot.com`)
- **Cloud Backend:** Render (`api.taskpilot.com`)
- **Cloud Database:** Render Managed PostgreSQL
- **Email Provider:** Resend (mock email sink in dev/automated tests)
- **OAuth Provider:** Google OAuth 2.0 / OIDC
- **Rollout Path:** Temporary Render/Vercel dev & staging URLs initially; custom domain `app.taskpilot.com` & `api.taskpilot.com` configured before production cutover.

---

## 2. Phase 1B Detailed Implementation Plan (Core Cloud Authentication)

> **Scope Note:** Phase 1B builds the **standalone Cloud Auth backend core (`backend/auth/`)** and its automated test suite. Existing organizer, duplicate review, empty section, rollback, converter, and optimizer routes remain **100% untouched** during Phase 1B.

### 2.1 Proposed File Layout (`backend/auth/` — New Module Only)
- `backend/auth/__init__.py` — package exports
- `backend/auth/config.py` — typed env configuration loader (`AuthSettings`, validating missing prod secrets cleanly, defining `CURRENT_TERMS_VERSION`, `CURRENT_PRIVACY_VERSION`, rate limits, TTLs)
- `backend/auth/migrations/001_initial_auth.sql` — idempotent forward PostgreSQL schema
- `backend/auth/migrations/001_rollback_auth.sql` — clean Phase 1B schema teardown script (auth tables only)
- `backend/auth/db.py` — `psycopg` / `psycopg_pool` PostgreSQL connection & migration runner + isolated `SQLiteAuthStore` test adapter implementing the identical repository interface so all unit/security tests execute fast locally without requiring external network DB access
- `backend/auth/crypto.py` — CSPRNG OTP generation (`secrets.randbelow`), salted `HMAC-SHA256` OTP hashing & `hmac.compare_digest` verification, EdDSA (`Ed25519`) JWT signing/verification + JWKS export, `desktop_offline_lease` signing, opaque session token hashing (`SHA-256`), and CSRF HMAC helpers
- `backend/auth/email_service.py` — `EmailProvider` interface + `MockEmailProvider` (in-memory capture & redacted dev logging) + `ResendEmailProvider` (`https://api.resend.com/emails` via `requests` with timeout, retry guard, and structured error handling)
- `backend/auth/google_oidc.py` — PKCE (`S256`), `state`/`nonce` management, Google auth URL builder, authorization-code exchange, and server-side ID token validation via `google.oauth2.id_token.verify_oauth2_token`
- `backend/auth/rate_limit.py` — per-email OTP cooldown (`60s`), per-email hourly cap (`5/hr`), per-IP sliding window (`15/15m`), and auth endpoint brute-force throttling (DB/memory backed)
- `backend/auth/schemas.py` — strict Pydantic request/response models (email normalization, phone format validation, mandatory `accepted_terms` & `accepted_privacy` literals for registration/onboarding)
- `backend/auth/service.py` — orchestration for:
  - Registration OTP start + verification + Welcome Email trigger
  - Passwordless Login OTP request (anti-enumeration) + verification
  - Google OAuth start, callback, existing-user login, `oauth_onboarding_tokens` creation, and post-OAuth consent completion (`complete_google_registration`)
  - Web session creation, sliding validation, CSRF check, logout, logout-all, and session listing/revocation
  - Desktop session token issuance (`access_jwt` `15m` + `desktop_offline_lease` `72h` + `refresh_token`), refresh rotation, and revocation
- `backend/auth/routes.py` — FastAPI `APIRouter(prefix="/api/auth")` + `dependencies.py` (`get_current_user`, `require_csrf`, `get_optional_client_ip`)
- `backend/.env.example` — placeholder env variable template (zero real values)
- `backend/test_auth_phase1b.py` — comprehensive `unittest` + FastAPI `TestClient` security & functional test suite

### 2.2 PostgreSQL Schema & Migrations (Phase 1B Additions for Consent & Onboarding)
Includes all auth tables from Phase 1A Section 2.1 (`users`, `auth_identities`, `email_otp_challenges`, `oauth_transactions`, `desktop_auth_codes`, `auth_sessions`, `auth_audit_events`, `user_preferences`), updated with:
- **`users` consent tracking columns:**
  - `terms_version TEXT NOT NULL`
  - `terms_accepted_at TIMESTAMPTZ NOT NULL`
  - `privacy_version TEXT NOT NULL`
  - `privacy_accepted_at TIMESTAMPTZ NOT NULL`
- **`oauth_onboarding_tokens` table (supports post-OAuth Google consent before `users` creation):**
  ```sql
  CREATE TABLE oauth_onboarding_tokens (
      token_hash         TEXT PRIMARY KEY,
      provider           TEXT NOT NULL DEFAULT 'google',
      provider_subject   TEXT NOT NULL,
      email              CITEXT NOT NULL,
      full_name          TEXT NOT NULL,
      avatar_url         TEXT NULL,
      email_verified     BOOLEAN NOT NULL,
      platform           TEXT NOT NULL CHECK (platform IN ('web', 'desktop')),
      code_challenge     TEXT NULL, -- present if desktop PKCE completion needed
      expires_at         TIMESTAMPTZ NOT NULL, -- 15m TTL
      consumed_at        TIMESTAMPTZ NULL,
      created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
  );
  ```
- **`schema_migrations` table:** tracks `(version, applied_at)` so migrations apply idempotently on Render PostgreSQL startup/deploy step.

### 2.3 Email OTP & Resend Service Details
1. **Registration (`POST /api/auth/register/start`):**
   - Requires `full_name` (non-empty), `email`, optional `phone_number`, `accepted_terms=True`, `accepted_privacy=True`, `terms_version`, `privacy_version`.
   - Generates 6-digit OTP -> hashes with per-challenge random 16-byte `salt` + `TASKPILOT_OTP_PEPPER` -> writes `email_otp_challenges(purpose='register', pending_profile_json=...)`.
   - Sends OTP via `EmailProvider.send_otp_email(...)`. Account is **not** created until `POST /api/auth/otp/verify` succeeds.
   - Upon verification: creates `users` + `auth_identities(provider='email_otp')` + `user_preferences`, sets session, and dispatches `EmailProvider.send_welcome_email(...)`.
2. **Passwordless Login (`POST /api/auth/otp/request` -> `/verify`):**
   - Enforces rate limits (`60s` cooldown, `5/hr` email, `15/15m` IP).
   - If active user exists, generates login OTP & sends via Resend; if not, skips email send and returns the **identical** generic HTTP `200` message (`"If an account exists for this email, a verification code has been sent."`) plus constant-time pacing guard.
   - Verify enforces max `5` failed attempts (atomic increment + lock challenge on 5th failure), single-use `consumed_at` atomic `UPDATE`, and `10m` TTL.
3. **Resend Provider & Mock Mode:**
   - `TASKPILOT_EMAIL_MODE=mock|resend` (`mock` default in local dev & tests).
   - `MockEmailProvider` stores rendered messages in memory (inspectable by automated tests) and logs **redacted** metadata (never logging OTP codes in `production` mode!).
   - `ResendEmailProvider` posts to `https://api.resend.com/emails` with `Authorization: Bearer <RESEND_API_KEY>`, verified `RESEND_FROM_EMAIL`, `10s` HTTP timeout, and graceful error handling.

### 2.4 Google OAuth / OIDC & Post-OAuth Onboarding Consent
1. `GET /api/auth/google/start?platform=web|desktop`: generates PKCE `code_verifier`/`code_challenge`, `state`, and `nonce`, saves `oauth_transactions` (`5m` TTL), sets short-lived `HttpOnly` `tp_oauth_tx` cookie (for web), and redirects to Google.
2. `GET /api/auth/google/callback`:
   - Validates `state` against unconsumed, non-expired `oauth_transactions` (+ `tp_oauth_tx` cookie for web), exchanges authorization code with Google Token Endpoint, verifies ID Token (`google-auth` `verify_oauth2_token`: `aud`, `iss`, `exp`, `nonce`, **`email_verified == True`**).
   - **Existing account match** (`auth_identities(provider='google', provider_subject=sub)` or verified `users.email`): updates identity link if needed, creates Web session (cookie + CSRF) OR Desktop `desktop_auth_code` (`60s` TTL) -> redirects back to frontend/loopback.
   - **New Google user (no `users` row yet):** creates `oauth_onboarding_tokens` (`15m` TTL) **without creating `users`**, redirects to Web `/auth/consent?token=...` (or passes onboarding indicator via loopback for Desktop).
3. `POST /api/auth/google/complete-registration`: requires valid unconsumed `onboarding_token` + `accepted_terms == True` + `accepted_privacy == True` + versions -> atomically creates `users`, `auth_identities`, `user_preferences`, triggers Resend welcome email, and issues Web cookie/CSRF OR Desktop `desktop_auth_code`.

### 2.5 Session Management, CSRF & CORS Protections
- **Session Lifecycle:**
  - Web: 256-bit opaque token -> `SHA-256` stored in `auth_sessions(platform='web')`, `7`-day sliding idle / `30`-day absolute max. Cookie: `tp_web_session` (`HttpOnly`, `SameSite=Lax`, `Secure` in prod, `Domain=.taskpilot.com` when configured).
  - Desktop: `refresh_token` (`30`-day TTL, rotated on every refresh), `access_jwt` (`15m` EdDSA), and `desktop_offline_lease` (`72h` EdDSA).
  - Revocation: `POST /api/auth/logout`, `POST /api/auth/logout-all`, `POST /api/auth/sessions/{id}/revoke`, `POST /api/auth/desktop/logout`, `POST /api/auth/desktop/refresh`.
- **CSRF & CORS Dependencies:**
  - `require_csrf`: on mutating Cookie-authenticated web requests, checks (1) `Origin` (or `Referer` host) is in exact configured allowlist AND (2) `X-CSRF-Token` matches expected session-bound HMAC via `hmac.compare_digest`.
  - CORS middleware updates cleanly via env settings without changing existing local behavior until auth UI/cloud mode is wired in Phase 1C/3.

### 2.6 Configuration & Environment Variables (`backend/.env.example`)
Only variable names & safe format hints will be created (no real secrets):
- `TASKPILOT_RUNTIME_MODE` (`desktop` | `cloud`, default `desktop`)
- `TASKPILOT_ENV` (`development` | `staging` | `production`)
- `DATABASE_URL` (PostgreSQL DSN for cloud/staging/prod)
- `TASKPILOT_EMAIL_MODE` (`mock` | `resend`)
- `RESEND_API_KEY`, `RESEND_FROM_EMAIL`
- `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`
- `TASKPILOT_JWT_PRIVATE_KEY_PEM`, `TASKPILOT_JWT_PUBLIC_KEY_PEM`, `TASKPILOT_JWT_KEY_ID`
- `TASKPILOT_OTP_PEPPER`, `TASKPILOT_CSRF_SECRET`
- `TASKPILOT_COOKIE_DOMAIN` (empty in local dev, `.taskpilot.com` in prod)
- `TASKPILOT_COOKIE_SECURE` (`false` in local HTTP dev, `true` in staging/prod HTTPS)
- `CORS_ALLOWED_ORIGINS` (comma-separated exact origins)
- `WEB_APP_BASE_URL` (`http://localhost:5174` / `https://app.taskpilot.com`)
- `CURRENT_TERMS_VERSION` (`2026-12-01`), `CURRENT_PRIVACY_VERSION` (`2026-12-01`)
- `WEB_MAX_FILE_BYTES` (`104857600`), `WEB_MAX_BATCH_BYTES` (`262144000`)

### 2.7 Automated Tests, Security Tests & Rollback Procedures
- **Phase 1B Automated Test Suite (`backend/test_auth_phase1b.py`, `unittest` + `TestClient`):**
  - Registration: Terms/Privacy rejection if unchecked, duplicate email handling, OTP verification before account creation, welcome email dispatched via `MockEmailProvider`.
  - OTP Security: wrong-code rejection, 5-attempt lockout, expired TTL rejection, single-use replay rejection, per-email cooldown + hourly rate limit (`429`), anti-enumeration identical response for unknown vs existing email.
  - Google OIDC: valid existing-user login (mocked Google token exchange & `verify_oauth2_token`), **post-OAuth consent gate** proving new Google user is NOT created until `complete-registration` with Terms accepted, rejection of `email_verified=false`, wrong `aud`/`iss`, expired ID token, `state`/`nonce` mismatch, and invalid PKCE `code_verifier`.
  - Sessions, JWT & CSRF: cookie flags (`HttpOnly`, `SameSite=Lax`, `Domain` setting), sliding expiry, session revocation immediately invalidating `/api/auth/me`, refresh token rotation, EdDSA `access_jwt` (`15m`) + `desktop_offline_lease` (`72h`) JWKS signature verification, CSRF missing/mismatched header rejection (`403`), cross-origin header rejection (`403`).
  - Existing regression check: verify all 18 existing `backend/test_*.py` suites continue passing with zero modifications.
- **Phase 1B Rollback Procedures:**
  - Application rollback: revert `backend/auth/` router mount/files; zero existing modules or SQLite databases were altered.
  - Cloud DB rollback: run `backend/auth/migrations/001_rollback_auth.sql` inside Render PostgreSQL staging/dev (drops only newly created auth tables) or restore Render PostgreSQL PITR snapshot.

---

## 3. Explicit Scope Boundaries Across Phases

| Phase | Included in That Phase | Explicitly Excluded / Deferred |
|---|---|---|
| **Phase 1B (Next — Pending Approval)** | `backend/auth/` core modules, PostgreSQL schema & rollback SQL, Resend + Mock email provider, OTP & Google OIDC + post-OAuth consent API, sessions/JWT/JWKS/CSRF/CORS config, `test_auth_phase1b.py` | No changes to React UI, Electron, existing organizer/converter/optimizer routes, or existing SQLite DBs |
| **Phase 1C: Web Authentication UI** | React `AuthContext`, Registration UI (with Terms/Privacy), OTP entry, Google Sign-In + post-OAuth Consent page, Session/Account drawer, login gate in `App.jsx`, Vite `/api` dev proxy | Electron IPC/DPAPI bridge, SQLite migrations, Cloud file upload pipelines |
| **Phase 1D: Electron Auth Bridge** | Electron Main/Preload `contextBridge`, system-browser PKCE loopback, `safeStorage` (DPAPI) persistence, `72h` offline lease verification & offline UI restrictions, `TASKPILOT_LOCAL_SECRET` subprocess handoff | Local SQLite schema changes & legacy data claim |
| **Phase 2A: Local SQLite Ownership Migration** | Pre-migration verified SQLite backups, additive `user_id` columns on `taskpilot_history.db` & `taskpilot_conversions.db`, explicit opt-in `"Claim Legacy Local History"` workflow | Route enforcement enforcement on existing endpoints (handled cleanly with 2B or gated by feature flag) |
| **Phase 2B: API Route & File Ownership Protection** | Protect all organizer, duplicate, empty, rollback, converter, optimizer, scan-job, execution-job, and preview/file routes with `current_user.id` ownership checks; user-scoped browser storage | Cloud Web upload/ZIP file processing pipelines |
| **Phase 3: Cloud File Processing** | `TASKPILOT_RUNTIME_MODE=cloud` file upload pipelines (`100 MB` file / `250 MB` batch limit enforcement), isolated temp storage TTL cleanup, Cloud Web Converter & Batch Organizer -> ZIP, preference & opt-in summary sync | Production deployment & Windows installer build |
| **Phase 4: Windows Packaging & Deployment** | Vercel (`app.taskpilot.com`) + Render (`api.taskpilot.com`) + Render Postgres + Resend DNS + Google Prod OAuth + `electron-builder` NSIS/MSI Windows installer on GitHub Releases | — |

---

## 4. Phase 1B Implementation Checklist (Ready Upon Approval)

- [ ] **1.** Pin/verify required backend auth dependencies (`psycopg[binary]`, `psycopg-pool`, `PyJWT`) in `backend/` requirements without breaking existing `venv` tools (`google-auth`, `cryptography`, `requests`, `fastapi` already installed).
- [ ] **2.** Create `backend/auth/config.py` and `backend/.env.example` (zero real credentials).
- [ ] **3.** Write `backend/auth/migrations/001_initial_auth.sql` & `001_rollback_auth.sql` + dual Postgres/SQLite-test DB repository (`backend/auth/db.py`).
- [ ] **4.** Implement `backend/auth/crypto.py` (HMAC OTP, EdDSA `access_jwt` `15m` + `desktop_offline_lease` `72h` + JWKS, session hashes, CSRF HMAC).
- [ ] **5.** Implement `backend/auth/email_service.py` (`MockEmailProvider` + `ResendEmailProvider`).
- [ ] **6.** Implement `backend/auth/rate_limit.py` and `backend/auth/google_oidc.py`.
- [ ] **7.** Implement `backend/auth/schemas.py`, `backend/auth/service.py`, `backend/auth/dependencies.py`, and `backend/auth/routes.py`.
- [ ] **8.** Mount `auth_router` safely in `backend/main.py` behind env configuration without altering existing `/organizer/*`, `/conversion/*`, or `/optimize` behavior.
- [ ] **9.** Implement and run `backend/test_auth_phase1b.py` + re-run existing backend regression suites in isolated temp directories.
