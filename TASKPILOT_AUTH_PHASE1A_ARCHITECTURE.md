# TaskPilot — Phase 1A: Dual-Platform Authentication & Multi-Tenant Architecture

- **Document Status:** Architecture Plan Only (No code edits, no DB mutations, no migrations executed)
- **Baseline Reference:** [TASKPILOT_AUTH_PHASE0_AUDIT.md](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/TASKPILOT_AUTH_PHASE0_AUDIT.md)
- **Target Platforms:**
  1. **Web App:** React + Vite on Vercel -> Cloud FastAPI (Render/Railway) -> Managed PostgreSQL + Resend + Google OAuth 2.0
  2. **Windows Desktop App:** React packaged in Electron -> Local FastAPI (`127.0.0.1`) -> Local SQLite + Direct Local Filesystem
- **Locked Decisions:** Passwordless Email OTP + Google OAuth, Resend email provider, Mandatory Login, Server-managed sessions, `HttpOnly` cookies where safely supported, CSRF protection, Legacy SQLite records kept unclaimed until explicit opt-in claim, Mock email delivery in dev/tests, Env-var credentials.

---

## 1. Architecture Overview & Shared Account Model

### 1.1 Unified Identity Topology

Both **Web** and **Windows Desktop** share a **single canonical user account** anchored in **Cloud PostgreSQL**:

```text
                        +---------------------------------------+
                        |      Cloud Auth & Account Core        |
                        |   (FastAPI Cloud + PostgreSQL +       |
                        |    Resend OTP + Google OIDC)          |
                        +---------+-------------------+---------+
                                  |                   |
          Same-Origin HTTPS       |                   | System Browser PKCE / HTTPS
       HttpOnly Cookie + CSRF     |                   | Access JWT (EdDSA) + Refresh
                                  v                   v
                 +--------------------+     +-----------------------------+
                 |   Web Frontend     |     |   Windows Desktop App       |
                 |  React on Vercel   |     |  Electron + React Renderer  |
                 |  (/api/* proxy)    |     |  (safeStorage DPAPI tokens) |
                 +--------------------+     +--------------+--------------+
                          |                                |
                          | Browser Upload /               | X-TaskPilot-Local-Secret
                          | Presigned Storage              | + Authorization: Bearer <JWT>
                          v                                v
                 +--------------------+     +-----------------------------+
                 | Cloud FastAPI      |     | Local FastAPI (127.0.0.1)   |
                 | TASKPILOT_RUNTIME  |     | TASKPILOT_RUNTIME_MODE      |
                 | _MODE=cloud        |     | =desktop                    |
                 | Temp Jobs + Cloud  |     | Local Filesystem + Local    |
                 | Postgres Workspaces|     | SQLite (user_id isolated)   |
                 +--------------------+     +-----------------------------+
```

### 1.2 Shared Identity Resolution Rules

1. **Canonical Primary Key:** `users.id` (`UUIDv4`) in Cloud PostgreSQL is the universal `user_id` across both Web and Desktop.
2. **Email Normalization:** `email_normalized = email.strip().lower()`. Case-insensitive uniqueness is enforced via PostgreSQL `CITEXT` or a unique index on `LOWER(email)`.
3. **Provider Linking (`auth_identities`):**
   - A single user can sign in via **Email OTP** (`provider='email_otp'`) and/or **Google OAuth** (`provider='google'`, keyed by immutable Google `sub`, **not** mutable email).
   - Automatic cross-provider linking happens **only** when `email_verified == true` on the incoming Google ID Token and the target user's email is already verified.
   - If a user changes their Google primary email later, immutable `(provider='google', provider_subject=sub)` still resolves cleanly to their `users.id`.
4. **How Desktop Verifies Cloud Identity Locally (Offline-Capable Asymmetric JWT + JWKS):**
   - Cloud Auth signs Desktop `access_token` JWTs with an **asymmetric private key (`EdDSA` / Ed25519 or `RS256`)** held exclusively by Cloud Auth.
   - Desktop Local FastAPI verifies `Authorization: Bearer <access_token>` using the **Cloud JWKS Public Key** fetched on startup/login and cached in local memory/disk (`jwks_cache.json`).
   - **Security benefit:** The packaged Windows installer **never contains** Cloud signing private keys, Resend API keys, Google OAuth secrets, or PostgreSQL credentials, yet Local FastAPI verifies `user_id` locally with zero network round-trip per scan/conversion request.

### 1.3 Cloud vs. Local Responsibility Matrix

| Data / Responsibility | Cloud (PostgreSQL / Object Store) | Local Windows Desktop (SQLite / Electron) | Sync Behavior |
|---|---|---|---|
| **User Account (`users`, `auth_identities`, Terms, Profile)** | **Source of Truth** | Cached read-only snapshot (`user_id`, `full_name`, `email`, `avatar_url`) | Pulled on login & refresh; profile edits write to Cloud first |
| **Auth Sessions (`auth_sessions`) & Revocation** | **Source of Truth** (Web + Desktop sessions) | Electron `safeStorage` holds encrypted `refresh_token`; memory holds `access_jwt` | Desktop refreshes every ~15 min; logout/revoke deletes Cloud session immediately |
| **User Preferences (`reduced_motion`, `default_view`, shortcuts, bio)** | **Source of Truth** (`user_preferences`) | Cached per `user_id`; desktop-only paths (`default_dest`) stay local-only | Bidirectional sync on login & Settings save |
| **Local Organizer Sessions, Operation Records, Rollback, Quarantine** | **Never uploaded by default** | **Source of Truth** (`taskpilot_history.db` scoped by `user_id`) | Optional opt-in aggregate summary only (counts/MB, **zero local paths**) |
| **Local Conversion History & Output Paths** | **Never uploaded by default** | **Source of Truth** (`taskpilot_conversions.db` scoped by `user_id`) | Local-only; optional opt-in aggregate summary |
| **Web Uploaded Conversions & Virtual Organize Batches** | **Source of Truth** (`cloud_conversion_jobs`, `cloud_organizer_batches`, ephemeral temp files) | Not applicable | Scoped strictly to `user_id` + short TTL auto-cleanup |
| **Legacy Pre-Auth SQLite Data (`65,472` records, `27` sessions, `8` conversions)** | Untouched | Remains `user_id IS NULL` (unclaimed) until user opts in | Explicit authenticated "Claim Legacy Local Data" action only |

---

## 2. Proposed Database Schemas

### 2.1 Cloud PostgreSQL Schema

#### A. Authentication & Identity Tables
```sql
CREATE EXTENSION IF NOT EXISTS citext;

CREATE TABLE users (
    id                  UUID PRIMARY KEY,
    email               CITEXT NOT NULL UNIQUE,
    full_name           TEXT NOT NULL,
    phone_number        TEXT NULL,
    avatar_url          TEXT NULL,
    bio                 TEXT NOT NULL DEFAULT '',
    email_verified_at   TIMESTAMPTZ NOT NULL,
    terms_accepted_at   TIMESTAMPTZ NOT NULL,
    privacy_accepted_at TIMESTAMPTZ NOT NULL,
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'deleted')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE auth_identities (
    id                  UUID PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider            TEXT NOT NULL CHECK (provider IN ('email_otp', 'google')),
    provider_subject    TEXT NOT NULL, -- Google OIDC 'sub', or normalized email for email_otp
    provider_email      CITEXT NOT NULL,
    email_verified      BOOLEAN NOT NULL DEFAULT FALSE,
    last_login_at       TIMESTAMPTZ NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (provider, provider_subject)
);
CREATE INDEX idx_auth_identities_user ON auth_identities(user_id);

CREATE TABLE email_otp_challenges (
    id                    UUID PRIMARY KEY,
    email                 CITEXT NOT NULL,
    purpose               TEXT NOT NULL CHECK (purpose IN ('register', 'login')),
    otp_hmac              TEXT NOT NULL, -- hex(HMAC-SHA256(OTP_PEPPER, challenge_id || salt || otp))
    salt                  TEXT NOT NULL,
    pending_profile_json  JSONB NULL,    -- stores {full_name, phone_number, accepted_terms, accepted_privacy} until verified
    attempts              INTEGER NOT NULL DEFAULT 0,
    max_attempts          INTEGER NOT NULL DEFAULT 5,
    expires_at            TIMESTAMPTZ NOT NULL,
    consumed_at           TIMESTAMPTZ NULL,
    request_ip            INET NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_otp_email_created ON email_otp_challenges(email, created_at DESC);

CREATE TABLE oauth_transactions (
    state                 TEXT PRIMARY KEY,
    nonce                 TEXT NOT NULL,
    code_verifier_hash    TEXT NULL,     -- optional validation; encrypted code_verifier stored server-side for Google exchange
    code_verifier_enc     TEXT NOT NULL,
    platform              TEXT NOT NULL CHECK (platform IN ('web', 'desktop')),
    desktop_redirect_uri  TEXT NULL,     -- strictly http://127.0.0.1:<port>/callback validated
    accepted_terms_token  TEXT NULL,
    expires_at            TIMESTAMPTZ NOT NULL,
    consumed_at           TIMESTAMPTZ NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE desktop_auth_codes (
    code_hash             TEXT PRIMARY KEY, -- SHA-256 of single-use authorization code returned to localhost loopback
    user_id               UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_challenge        TEXT NOT NULL,    -- PKCE S256 challenge generated by Electron
    expires_at            TIMESTAMPTZ NOT NULL, -- 60s TTL
    consumed_at           TIMESTAMPTZ NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE auth_sessions (
    id                    UUID PRIMARY KEY,
    user_id               UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    platform              TEXT NOT NULL CHECK (platform IN ('web', 'desktop')),
    token_hash            TEXT NOT NULL UNIQUE, -- SHA-256 of opaque web session cookie OR desktop refresh token
    csrf_secret_hash      TEXT NULL,            -- used for web CSRF validation
    device_label          TEXT NULL,
    user_agent            TEXT NULL,
    ip_address            INET NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at            TIMESTAMPTZ NOT NULL,
    revoked_at            TIMESTAMPTZ NULL
);
CREATE INDEX idx_auth_sessions_user ON auth_sessions(user_id, revoked_at);

CREATE TABLE auth_audit_events (
    id                    BIGSERIAL PRIMARY KEY,
    user_id               UUID NULL REFERENCES users(id) ON DELETE SET NULL,
    event_type            TEXT NOT NULL, -- otp_requested, otp_verified, otp_failed, google_login, session_revoked, legacy_claimed
    platform              TEXT NOT NULL,
    ip_address            INET NULL,
    metadata_json         JSONB NOT NULL DEFAULT '{}'::jsonb, -- never store OTPs, tokens, or secrets
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_audit_user_time ON auth_audit_events(user_id, created_at DESC);
```

#### B. Cloud Preferences, Web Processing & Optional Activity Tables
```sql
CREATE TABLE user_preferences (
    user_id               UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    reduced_motion        BOOLEAN NOT NULL DEFAULT FALSE,
    default_nav           TEXT NOT NULL DEFAULT 'dashboard',
    converter_shortcut    TEXT NOT NULL DEFAULT 'Ctrl+Shift+Space',
    sync_summary_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE cloud_conversion_jobs (
    job_id                UUID PRIMARY KEY,
    user_id               UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status                TEXT NOT NULL,
    target_format         TEXT NOT NULL,
    total_files           INTEGER NOT NULL,
    completed_count       INTEGER NOT NULL DEFAULT 0,
    failed_count          INTEGER NOT NULL DEFAULT 0,
    progress_pct          INTEGER NOT NULL DEFAULT 0,
    phase_label           TEXT NOT NULL,
    items_json            JSONB NOT NULL,   -- stores storage_key (no raw host paths), filename, output_artifact_id
    expires_at            TIMESTAMPTZ NOT NULL, -- temp input/output file TTL cleanup timestamp
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_cloud_conv_user ON cloud_conversion_jobs(user_id, created_at DESC);

CREATE TABLE cloud_organizer_batches (
    batch_id              UUID PRIMARY KEY,
    user_id               UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    batch_type            TEXT NOT NULL CHECK (batch_type IN ('organize', 'duplicates', 'empty')),
    status                TEXT NOT NULL,
    summary_json          JSONB NOT NULL,
    output_zip_key        TEXT NULL,
    expires_at            TIMESTAMPTZ NOT NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_cloud_org_user ON cloud_organizer_batches(user_id, created_at DESC);

CREATE TABLE synced_activity_summaries (
    id                    UUID PRIMARY KEY,
    user_id               UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source_platform       TEXT NOT NULL CHECK (source_platform IN ('web', 'desktop')),
    device_id_hash        TEXT NULL,
    activity_type         TEXT NOT NULL, -- 'organize' | 'duplicate_review' | 'empty_cleanup' | 'conversion'
    item_count            INTEGER NOT NULL,
    bytes_processed       BIGINT NOT NULL DEFAULT 0,
    status                TEXT NOT NULL,
    occurred_at           TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_activity_user ON synced_activity_summaries(user_id, occurred_at DESC);
```

### 2.2 Local Windows Desktop SQLite Ownership Model

Existing databases remain intact and non-destructively upgraded via additive `ALTER TABLE`:

1. **`backend/organizer/taskpilot_history.db`:**
   - `ALTER TABLE organization_sessions ADD COLUMN user_id TEXT NULL;`
   - `ALTER TABLE execution_jobs ADD COLUMN user_id TEXT NULL;`
   - `CREATE INDEX IF NOT EXISTS idx_org_sessions_user_id ON organization_sessions(user_id, created_at DESC);`
   - `CREATE INDEX IF NOT EXISTS idx_exec_jobs_user_id ON execution_jobs(user_id, created_at DESC);`
   - `operation_records` inherits `user_id` via `JOIN organization_sessions` on `session_id` (avoiding expensive `ALTER` rewrites on `65,472` rows while strictly isolating all queries through `organization_sessions.user_id = ?`).
   - `execution_jobs.request_fingerprint` includes `user_id` inside `compute_request_fingerprint(...)` so User A's batch never suppresses User B's identical folder run.

2. **`backend/conversion/taskpilot_conversions.db`:**
   - `ALTER TABLE conversion_jobs ADD COLUMN user_id TEXT NULL;`
   - `ALTER TABLE conversion_history ADD COLUMN user_id TEXT NULL;`
   - `CREATE INDEX IF NOT EXISTS idx_conv_jobs_user_id ON conversion_jobs(user_id, created_at DESC);`
   - `CREATE INDEX IF NOT EXISTS idx_conv_hist_user_id ON conversion_history(user_id, id DESC);`

3. **In-Memory Job Caches (`_SCAN_JOBS`, `_EXEC_JOBS`, `_CONV_JOBS`):**
   - Every job record stores `user_id: str`. Status, resume, cancel, and preview endpoints assert `job["user_id"] == current_user.id` (returning `404` or `403` on mismatch).

4. **Local User State & Legacy Claim Policy:**
   - Lightweight `backend/auth/local_auth_cache.db` (or JSON inside Electron `userData` + SQLite `legacy_claim_events`): stores cached Cloud JWKS public keys and audited legacy-claim timestamps—**no passwords, no OTPs, no Cloud private keys**.
   - **Unclaimed Legacy Rule:** Pre-existing records have `user_id IS NULL`. Normal queries execute `WHERE user_id = ?` (so legacy records remain **hidden/unclaimed** across all accounts). An authenticated user on the local desktop may explicitly click **"Claim Legacy Local History (N sessions, M conversions)"**, executing an atomic transaction updating `WHERE user_id IS NULL` -> `current_user.id` and writing an audit event both locally and to Cloud `auth_audit_events`.

---

## 3. Authentication Flows for Both Platforms

### 3.1 Web Authentication (Vercel React + Same-Origin `/api/*` + Cloud FastAPI)

#### Why Same-Origin Routing Matters
If Vercel serves `https://app.taskpilot.dev` and Render serves `https://taskpilot-api.onrender.com`, `.vercel.app` and `.onrender.com` are on the Public Suffix List -> browsers treat them as **cross-site**, blocking `SameSite=Lax` cookies and rejecting third-party `SameSite=None` cookies in Safari/strict Chrome.
- **Selected Architecture:** Configure **Vercel Rewrites** (`vercel.json` forwarding `/api/(.*)` -> Cloud FastAPI backend URL with a shared internal proxy header or custom subdomain `api.taskpilot.<domain>` sharing apex site with `app.taskpilot.<domain>`).
- **Local Web Dev:** Configure Vite `server.proxy` in [vite.config.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/vite.config.js) so `/api` proxies cleanly to `http://127.0.0.1:8000` on the same origin (`http://localhost:5173|5174/api/...`).
- **Result:** All web `fetch()` calls, `<img>` previews, and `<iframe>` document viewers use relative `/api/...` URLs with **host-only `HttpOnly; Secure; SameSite=Lax` cookies** (in prod HTTPS; `Secure` omitted only on loopback HTTP in local dev).

#### Flow A: Web Registration (Mandatory Email Verification + Terms + Welcome Email)
1. User enters **Full Name**, **Email**, optional **Phone Number**, and checks **"I accept Terms of Service & Privacy Policy"** (submit disabled unless checked).
2. `POST /api/auth/register/start` -> Backend validates inputs, rejects if Terms/Privacy unchecked (`400`), checks email rate limits, generates 6-digit CSPRNG OTP, stores `otp_hmac` + `pending_profile_json` in `email_otp_challenges(purpose='register')`, sends verification email via Resend (or mock sink in dev/test).
3. User enters 6-digit OTP -> `POST /api/auth/otp/verify` -> Backend atomically verifies `otp_hmac`, checks expiration/attempts (`<=5`), creates `users` + `auth_identities(provider='email_otp')` + `user_preferences` + `auth_sessions(platform='web')`, triggers **Welcome Email** via Resend background task, and returns `Set-Cookie: tp_web_session=<token>; HttpOnly; Secure; SameSite=Lax; Path=/` + `X-CSRF-Token` value.
4. Frontend loads user into `AuthContext` and routes to Dashboard/Onboarding.

#### Flow B: Web Passwordless Login
1. User enters email -> `POST /api/auth/otp/request`.
2. Backend checks rate limits; if an active verified `users` record exists, creates `email_otp_challenges(purpose='login')` and emails OTP via Resend; **always returns HTTP `200` with a uniform generic response** (`"If an account exists for this email, a verification code has been sent."`) to prevent email enumeration.
3. User submits OTP -> `POST /api/auth/otp/verify` -> Sets `tp_web_session` cookie + rotates CSRF token -> opens Workspace.

#### Flow C: Web Google OAuth / OIDC
1. User clicks **Continue with Google** (on Login, or after checking Terms on Registration; new Google users shown a one-click Terms acceptance confirmation step before account finalization).
2. Browser navigates to `GET /api/auth/google/start?platform=web&intent=login|register`.
3. Backend generates high-entropy `state`, `nonce`, and PKCE `code_verifier`/`code_challenge`, persists `oauth_transactions`, sets short-lived `HttpOnly` cookie `tp_oauth_tx`, and redirects `302` to Google's OAuth 2.0 endpoint (`response_type=code`, `scope=openid email profile`, `code_challenge_method=S256`).
4. Google redirects to `/api/auth/google/callback?code=...&state=...`.
5. Backend verifies `tp_oauth_tx` matches `state` + unconsumed `oauth_transactions`, exchanges code with `code_verifier` + `GOOGLE_OAUTH_CLIENT_SECRET`, verifies Google ID Token via `google.oauth2.id_token.verify_oauth2_token(...)` (`iss`, `aud`, `exp`, `nonce`, and `email_verified == True`), resolves/links or creates `users` + `auth_identities(provider='google', provider_subject=sub)`, sends Welcome Email if newly registered, creates `auth_sessions`, sets `tp_web_session` cookie, and redirects to `/`.

#### Flow D: Web Session Renewal, CSRF & Logout
- **Session Sliding Check:** `GET /api/auth/me` returns `{ user, preferences, csrf_token }`; sliding idle expiration (e.g. 7 days idle, 30 days hard max) extends `expires_at` when >50% elapsed.
- **CSRF Defense:** Every mutating `/api/*` request (`POST/PUT/PATCH/DELETE`) must pass: (1) `Origin`/`Referer` allowlist match, (2) `SameSite=Lax` cookie, AND (3) `X-CSRF-Token` header matching `HMAC(AUTH_SECRET, session_id)`.
- **Logout:** `POST /api/auth/logout` sets `revoked_at = NOW()` on the session row and clears `tp_web_session` cookie (`Max-Age=0`). `POST /api/auth/sessions/{id}/revoke` or `logout-all` revokes other devices immediately.

---

### 3.2 Windows Desktop Authentication (Electron + System Browser PKCE + Local FastAPI)

Cookies are **not** relied upon across Electron (`file://`/`app://` renderer -> `http://127.0.0.1:8000` Local FastAPI -> `https://api.taskpilot.dev` Cloud Auth). Instead, Desktop uses **OS-level system browser OAuth + PKCE + DPAPI-encrypted refresh tokens + dual-token Local FastAPI security**.

#### Flow A: Desktop Google OAuth (System Browser + Loopback PKCE)
```text
Electron Renderer      Electron Main (IPC)        System Browser       Cloud Auth API      Local FastAPI
       |                       |                        |                    |                   |
       |-- startGoogleAuth --->|                        |                    |                   |
       |                       |-- bind 127.0.0.1:0 --->|                    |                   |
       |                       |-- gen PKCE + state     |                    |                   |
       |                       |-- shell.openExternal ----------------------->| /google/start     |
       |                       |                        |-- Google Login --->|                   |
       |                       |                        |<-- redirect /callback?code=...&state=... |
       |                       |<-- GET 127.0.0.1:<p>/callback?code&state ---|                   |
       |                       |-- close loopback port  |                    |                   |
       |                       |-- POST /api/auth/desktop/exchange --------->| (code + verifier) |
       |                       |<-- access_jwt (EdDSA) + refresh_token ------|                   |
       |                       |-- safeStorage.encrypt(refresh_token)        |                   |
       |<-- authSuccess(user) -|                                             |                   |
       |-- set local session ------------------------------------------------------------------->|
```
1. Electron Renderer triggers `window.taskpilotDesktop.auth.loginWithGoogle()`.
2. Electron Main binds an **ephemeral single-use HTTP server on `127.0.0.1:<random_port>`** (timeout 180s), generates PKCE `(code_verifier, code_challenge)` + `state`, and opens the system browser (`shell.openExternal`) to Cloud `https://api.taskpilot.<domain>/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:<port>/callback&code_challenge=<S256>&state=<state>`.
3. User completes Google sign-in (+ Terms acceptance if new account) inside their real OS browser (respecting Google's prohibition on embedded WebViews and allowing existing Google sessions/passkeys).
4. Cloud Auth validates Google OIDC token, stores a **60-second single-use `desktop_auth_codes`** row bound to `code_challenge`, and redirects browser to `http://127.0.0.1:<port>/callback?code=...&state=...`.
5. Electron Main validates `state`, serves a minimal "Sign-in complete — return to TaskPilot" HTML page, **immediately shuts down the loopback listener**, and calls Cloud `POST /api/auth/desktop/exchange` with `(code, code_verifier)` over HTTPS.
6. Cloud verifies `SHA-256(code_verifier) == code_challenge`, marks code consumed, creates `auth_sessions(platform='desktop')`, and returns `{ access_jwt (15m TTL, EdDSA), refresh_token (30d TTL, opaque), user, preferences }`.

#### Flow B: Desktop Email OTP (Registration & Login)
1. Renderer collects email (+ name/phone/Terms for registration) and delegates via IPC (or direct HTTPS to Cloud Auth API).
2. `POST https://api.taskpilot.<domain>/api/auth/otp/request` (or `/register/start`) -> Resend delivers OTP.
3. User enters 6-digit OTP -> `POST https://api.taskpilot.<domain>/api/auth/desktop/otp/verify` -> Cloud verifies OTP, creates `auth_sessions(platform='desktop')`, sends Welcome Email if registration, and returns `{ access_jwt, refresh_token, user, preferences }` JSON.

#### Flow C: Desktop Session Storage, Refresh & Local FastAPI Security
- **Secure Persistence:** Electron Main encrypts `refresh_token` via `safeStorage.encryptString(...)` (Windows **DPAPI**, locked to the current Windows user OS logon) and stores the ciphertext in `%APPDATA%\TaskPilot\auth_session.enc`. `access_jwt` is held **only in memory**.
- **Dual-Guard Protection on Local FastAPI (`127.0.0.1:<port>`):**
  1. **`X-TaskPilot-Local-Secret` (`_LOCAL_BRIDGE_SECRET`):**
     - In packaged Electron: Electron Main generates a 256-bit random secret on app launch and passes it to the spawned Python FastAPI subprocess via **environment variable (`TASKPILOT_LOCAL_SECRET`)** (never command-line flags), and passes the secret only to the trusted Renderer/Main IPC bridge. **`GET /organizer/auth-token` is disabled in packaged mode** so arbitrary local processes/tabs cannot harvest the capability token!
     - In local Vite dev (`npm run dev` without Electron wrapper): dev runtime may continue guarded loopback handshake restricted strictly to authenticated sessions + allowlisted localhost origin, keeping existing batch3 dev tests passing cleanly.
  2. **`Authorization: Bearer <access_jwt>`:**
     - Every Local FastAPI endpoint verifies the EdDSA JWT signature against the cached Cloud JWKS public key (`exp`, `iss`, `aud="taskpilot-desktop"`), extracting `current_user.id = payload["sub"]` to enforce per-user SQLite & filesystem job isolation.
     - For `<img>` / `<iframe>` previews (`/conversion/pdf-page`, `/conversion/file`), Desktop either fetches via `authorizedFetch()` -> Blob URL (preferred, zero query-string token leakage!) **or** exchanges `Bearer` for a 30-second single-use preview ticket bound to `(user_id, artifact_id)`.
- **Desktop Logout & Revocation:**
  1. Calls Cloud `POST /api/auth/desktop/logout` (with `refresh_token`) -> marks `auth_sessions.revoked_at = NOW()`.
  2. Calls Local FastAPI `POST /local/auth/logout` -> clears in-memory session state and cancels/forbids user job polling.
  3. Deletes `%APPDATA%\TaskPilot\auth_session.enc`, clears `sessionStorage.removeItem('taskpilot_active_exec_job')` + active React state, and renders Login gate.

---

## 4. File Processing Architecture (Web vs. Desktop)

| Capability | Web Platform (`TASKPILOT_RUNTIME_MODE=cloud`) | Windows Desktop (`TASKPILOT_RUNTIME_MODE=desktop`) |
|---|---|---|
| **File Discovery & Selection** | Browser `<input type="file" multiple>`, drag-and-drop, or File System Access API (`showOpenFilePicker` / `showDirectoryPicker`). **No server-side `tkinter` dialogs (`dialog.py`) or host folder browsing.** | Native Windows `tkinter.filedialog` / Electron `dialog.showOpenDialog` + quick-access OS folders (`Desktop`, `Downloads`, `Documents`). |
| **File Converter** | Browser uploads source files to `/api/conversion/jobs` (size-capped, MIME/magic-byte & executable-extension blocked). Cloud FastAPI converts inside isolated `/tmp/tp_jobs/<user_id>/<job_id>/` using containerized LibreOffice/PyMuPDF/Pillow, serves authenticated previews/downloads (`/api/conversion/jobs/{job_id}/files/{item_id}`), and purges files after TTL (e.g. 2 hours) or user delete. | Direct local conversion via Local FastAPI reading/writing user-selected Windows directories (`taskpilot_conversions.db`, `user_id` scoped), supporting native `Open Folder` & `Save As`. |
| **File Organizer / Duplicate Review / Empty Review** | **Operates only on browser-selected/uploaded batch:** Web Worker computes SHA-256 hashes locally in browser where supported (or analyzes uploaded files/ZIP in cloud sandbox), builds preview plan & duplicate/empty report, and exports an **organized `.zip` archive** for download (never touches host filesystem directly). | **Full existing Desktop behavior preserved:** Direct local folder scan, SHA-256 deduplication, move/quarantine execution, empty folder/0-byte cleanup, durable `taskpilot_history.db` rollback & recovery—now strictly scoped by `user_id`. |
| **Scan History & Quarantine Recovery** | Cloud workspace shows recent web organizer/conversion jobs (`cloud_organizer_batches`, `cloud_conversion_jobs`) + optional opt-in aggregate summaries synced from desktop. Web **does not** execute OS rollbacks on remote PCs. | Full local `taskpilot_history.db` session inspection, rollback jobs, and quarantine recovery filtered by `user_id`. |
| **AI Code Optimizer** | `POST /api/optimize` authenticated via Web session + per-user rate limit. | `POST /optimize` authenticated via Desktop `Bearer` JWT + `X-TaskPilot-Local-Secret` (calls Cloud proxy or local configured `GEMINI_API_KEY`). |

---

## 5. Complete API Endpoint Inventory

### 5.1 Shared Cloud Auth & Account Endpoints (`/api/auth/*`, `/api/preferences`)
| Method & Path | Auth Required | Purpose |
|---|---|---|
| `GET /api/auth/jwks` | Public | Exposes EdDSA/RS256 public keys (`Cache-Control`) for Desktop Local FastAPI JWT verification |
| `POST /api/auth/register/start` | Public (Rate-limited) | Validates `full_name`, `email`, optional `phone_number`, mandatory Terms/Privacy; sends Resend OTP |
| `POST /api/auth/otp/request` | Public (Rate-limited) | Passwordless login OTP request (uniform anti-enumeration `200` response) |
| `POST /api/auth/otp/verify` | Public (Attempt-limited) | Web OTP verify -> creates user (if register) + sets `HttpOnly` cookie + CSRF + triggers Welcome Email |
| `POST /api/auth/desktop/otp/verify` | Public (Attempt-limited) | Desktop OTP verify -> returns `{ access_jwt, refresh_token, user, preferences }` |
| `GET /api/auth/google/start` | Public | Starts OAuth 2.0 + PKCE + `state` + `nonce` (`platform=web\|desktop`) |
| `GET /api/auth/google/callback` | Public (`state` + `tp_oauth_tx`) | Verifies Google ID token (`google-auth`), sets Web cookie OR issues 60s `desktop_auth_code` |
| `POST /api/auth/google/complete-registration` | Short-lived onboarding token | Finalizes new Google signup after explicit Terms/Privacy acceptance & sends Welcome Email |
| `POST /api/auth/desktop/exchange` | Public (`code` + PKCE `verifier`) | Exchanges single-use `desktop_auth_code` for `{ access_jwt, refresh_token, user }` |
| `POST /api/auth/desktop/refresh` | `refresh_token` | Rotates refresh token & issues fresh 15m `access_jwt` (checks session not revoked) |
| `GET /api/auth/me` | Web Session / Bearer JWT | Returns current user profile, preferences, active session info, and CSRF token |
| `POST /api/auth/logout` | Web Session + CSRF | Revokes current Web session in PostgreSQL & clears cookies |
| `POST /api/auth/desktop/logout` | `refresh_token` or Bearer JWT | Revokes Desktop session in PostgreSQL |
| `GET /api/auth/sessions` | Session | Lists active/recent Web & Desktop sessions for user's account |
| `POST /api/auth/sessions/{session_id}/revoke` | Session + CSRF | Remotely revokes any Web or Desktop session owned by `current_user.id` |
| `GET / PUT /api/preferences` | Session (+ CSRF on PUT) | Reads/updates synced profile (`full_name`, `bio`) & cloud preferences |
| `POST /api/activity-summary` | Desktop Bearer JWT | Optional opt-in endpoint receiving privacy-safe aggregate stats (no paths) |

### 5.2 Feature Endpoint Matrix (Desktop Local vs. Cloud Web)

| Feature Group & Endpoints | Current Protection | Target Desktop Protection | Target Cloud Web Behavior & Protection |
|---|---|---|---|
| `GET /`, `GET /health` | Public | Public (`TASKPILOT_RUNTIME_MODE`, version) | Public (`TASKPILOT_RUNTIME_MODE=cloud`) |
| `GET /organizer/auth-token` | Open | Disabled (`404`) in packaged Electron; dev-only loopback check | Disabled (`404`) in Cloud mode |
| `POST /optimize` | Open | `LocalSecret` + `Bearer JWT` | `Web Session` + `CSRF` + per-user rate limit |
| `POST /organizer/select-folder`, `GET /organizer/quick-folders`, `POST /conversion/select-files`, `POST /conversion/select-destination`, `POST /conversion/clipboard-files`, `POST /conversion/open-folder` | Open (`open-folder`: `verify_auth_token`) | `LocalSecret` + `Bearer JWT` | **Disabled (`501`/`404`) in Cloud mode** (Browser uses native file input / File System Access API) |
| `POST /organizer/scan`, `POST /organizer/scan-jobs`, `GET /organizer/scan-jobs/{job_id}`, `POST /organizer/duplicates`, `POST /organizer/preview-plan` | Open | `LocalSecret` + `Bearer JWT` + `job.user_id == current_user.id` | `Web Session` + `CSRF` operating strictly on uploaded/browser batch IDs (`cloud_organizer_batches`) |
| `POST /organizer/execute`, `/review-duplicates/execute`, `/review-empty/execute`, `/execute-jobs/*`, `.../resume`, `/rollback`, `/rollback-jobs` | `verify_auth_token` | `LocalSecret` + `Bearer JWT` + `session/job.user_id == current_user.id` | **Web Equivalent:** `POST /api/cloud-organizer/batches/{id}/export-zip` (`Web Session` + `CSRF` + `user_id` check) |
| `GET /organizer/execute-jobs*`, `/sessions*`, `POST /quarantine-recovery/preview` | Open | `LocalSecret` + `Bearer JWT` + SQL `WHERE user_id = ?` | Cloud batch status endpoints (`WHERE user_id = ?`) |
| `GET /conversion/capabilities` | Open | `LocalSecret` + `Bearer JWT` | `Web Session` (returns cloud-installed converters, **never** server OS paths) |
| `POST /conversion/inspect`, `POST /conversion/jobs`, `/cancel`, `/save-as`, `GET /conversion/jobs/{id}`, `/history` | Mix of Open & `verify_auth_token` | `LocalSecret` + `Bearer JWT` + SQL/Job `user_id` ownership | `Web Session` + `CSRF` + multipart upload + `cloud_conversion_jobs.user_id == current_user.id` |
| `GET /conversion/preview`, `/conversion/pdf-page`, `/conversion/file` | **Unauthenticated arbitrary path read!** | `LocalSecret` + `Bearer JWT` (via `fetch`->Blob or 30s signed `ticket`) + **must resolve to a job/history record owned by `current_user.id`** | `Web Session` + opaque `job_id`/`item_id` lookup (never raw server filesystem `?path=...`) |

---

## 6. Security Design Summary

1. **OTP Hardening:**
   - 6-digit `secrets.randbelow(10**6)` (zero-padded); stored exclusively as `HMAC-SHA256(TASKPILOT_OTP_PEPPER, challenge_id || salt || otp)`.
   - `10`-minute expiration, atomic single-use (`UPDATE ... SET consumed_at = NOW() WHERE id = $1 AND consumed_at IS NULL AND expires_at > NOW()`), max `5` failed verifications before challenge lockout.
   - Rate limits: `60s` resend cooldown + max `5` OTP sends/hour per email + max `15` requests/15min per IP.
2. **OAuth 2.0 / OIDC Hardening:**
   - Mandatory PKCE (`S256`), `state`, and ID Token `nonce` verification; server-side ID Token signature/audience/issuer/expiry checks via `google-auth`.
   - `email_verified == true` mandatory before account creation or identity linking.
   - Desktop loopback listener strictly binds `127.0.0.1` on an ephemeral port, rejects mismatched `state`, and closes immediately after receiving the single callback.
3. **Preview & Local File Access Hardening (Closes Phase 0 Critical Finding):**
   - `/conversion/preview`, `/conversion/pdf-page`, `/conversion/file`, and `/conversion/save-as` stop accepting arbitrary filesystem `?path=` strings outside user ownership: the backend verifies the requested path exists in `conversion_jobs` or `conversion_history` **for `current_user.id`** (or a user-authorized active conversion session token) in addition to existing executable/symlink/system-path blocks.
4. **Secret Hygiene:**
   - Cloud secrets (`RESEND_API_KEY`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `TASKPILOT_JWT_PRIVATE_KEY`, `TASKPILOT_OTP_PEPPER`, `TASKPILOT_CSRF_SECRET`, `DATABASE_URL`, `GEMINI_API_KEY`) stored strictly in Render/Railway/Vercel env secrets and gitignored `backend/.env`.
   - Distributed Electron Windows installer contains **zero** provider secrets—only public endpoints and public JWKS URL.
5. **Backup & Recovery Procedures:**
   - Cloud PostgreSQL: automated daily snapshots + Point-In-Time Recovery (PITR); additive, backwards-compatible SQL migrations tested on staging before production.
   - Desktop SQLite: automated verified `sqlite3.Connection.backup()` snapshot created in `backend/backups/` **prior** to running Phase 2A `ALTER TABLE ... ADD COLUMN user_id` migrations, preserving Phase 0 snapshot ([phase0_20261205_143504](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/backups/phase0_20261205_143504/backup_manifest.json)) untouched as cold recovery baseline.

---

## 7. Deployment Architecture Plan

| Component | Development | Staging | Production |
|---|---|---|---|
| **Web Frontend** | Vite (`localhost:5173/5174`) with `/api` proxy -> local FastAPI | Vercel Preview (`staging.taskpilot.<domain>`) + `/api` rewrite | Vercel Production (`app.taskpilot.<domain>`) + `/api` rewrite |
| **Cloud Backend** | `uvicorn main:app` (`TASKPILOT_RUNTIME_MODE=cloud` toggleable) | Render/Railway Staging Docker container (with LibreOffice + PyMuPDF) | Render/Railway Production (HTTPS, HSTS, non-root container) |
| **Cloud Database** | Local PostgreSQL (Docker) or SQLite auth test DB | Staging Managed PostgreSQL | Production Managed PostgreSQL (TLS + PITR backups) |
| **Email Provider** | `MockEmailProvider` (writes OTP to console/test sink; zero external calls) | Resend Staging API key (restricted test domain/recipients) | Resend Production API key + verified custom domain (SPF/DKIM/DMARC) |
| **Google OAuth** | Dev OAuth Client (`localhost` + `127.0.0.1` loopback redirects) | Staging OAuth Client | Production OAuth Client (`app.taskpilot.<domain>` + desktop loopback policy) |
| **Windows Desktop** | Electron dev window (`VITE_DEV_SERVER_URL`) + local Python `venv` | Signed/test NSIS build pointing to Staging Cloud Auth URL | `electron-builder` Windows NSIS/MSI installer bundling PyInstaller/embedded Python backend, distributed via **GitHub Releases** + website download link |

---

## 8. Phased Implementation Roadmap (Preserving All Existing Features)

Each batch is independently testable without breaking File Organizer, Duplicate Review, Empty Section, Scan History & Rollback, File Converter, or AI Code Optimizer:

1. **Phase 1B — Core Auth Service, Database Layer & Mock Email Provider:**
   - Implement `backend/auth/` (PostgreSQL + SQLite-compatible repository for unit tests, OTP HMAC/rate-limiting, Google OIDC verifier, EdDSA JWT signer + JWKS, `EmailProvider` interface with `MockEmailProvider` and `ResendEmailProvider`).
   - *Verification:* Full unit & mocked-Resend/mocked-Google test suite in `backend/test_auth_core.py`.
2. **Phase 1C — Web Auth Endpoints, CSRF, Same-Origin Proxy & Login/Registration UI:**
   - Mount `/api/auth/*` and `/api/preferences` routes; configure Vite `/api` dev proxy & `vercel.json` rewrite template.
   - Build Registration (Full Name, Email, optional Phone, mandatory Terms/Privacy), OTP Verification, Login, Google Sign-In, Session List/Logout, and `AuthContext` gate wrapping [WorkspaceRouter](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/App.jsx#L12-L44).
   - *Verification:* Auth flow integration tests + `oxlint` + `vite build`.
3. **Phase 1D — Electron Main Auth Bridge, DPAPI Storage & Dual-Token Local FastAPI:**
   - Add Electron `main` / `preload` (`contextBridge`), system-browser PKCE loopback handler, `safeStorage` DPAPI persistence, and `TASKPILOT_LOCAL_SECRET` + `Bearer <JWT>` JWKS verification in Local FastAPI.
   - *Verification:* Desktop auth E2E tests (mocked Google loopback + DPAPI token refresh/revocation) + existing `test_security_hardening_batch3.py`.
4. **Phase 2A — Pre-Migration SQLite Backup & Additive Ownership Migration:**
   - Execute automatic `sqlite3.Connection.backup()` -> add `user_id` columns & indexes on `taskpilot_history.db` and `taskpilot_conversions.db` -> add explicit opt-in `"Claim Legacy Local History"` flow.
   - *Verification:* Migration idempotency tests + full pass of all 18 existing `backend/test_*.py` suites in isolated temp DBs.
5. **Phase 2B — Full User Isolation Across Organizer, Converter, Optimizer & Previews:**
   - Enforce `current_user.id` across every organizer session, `_SCAN_JOBS`, `_EXEC_JOBS` (`request_fingerprint`), rollback, conversion job/history, `/conversion/preview` | `/pdf-page` | `/file`, and user-keyed `localStorage`/`sessionStorage`.
   - *Verification:* Cross-user isolation tests (`User A` cannot access `User B` sessions, jobs, or file previews) + full regression of Organizer, Duplicate Review, Empty Section, Rollback, Converter, and Optimizer.
6. **Phase 3 — Cloud Mode Web Processing (`TASKPILOT_RUNTIME_MODE=cloud`) & Sync:**
   - Disable desktop-only OS dialogs/paths in Cloud mode; implement browser-uploaded Cloud Converter & Virtual Organizer -> ZIP export with temp-file TTL cleanup, plus Cloud `user_preferences` & opt-in `synced_activity_summaries`.
7. **Phase 4 — Windows Packaging & Multi-Environment Production Rollout:**
   - Package Electron + Python backend (`electron-builder`), deploy Vercel + Render/Railway + Managed Postgres + Resend DNS + Google OAuth Prod, publish Windows installer on GitHub Releases, and run smoke tests.

---

## 9. Risks & Unresolved Decisions Requiring Approval

1. **Web Same-Origin Routing Choice (Vercel -> Render/Railway):**
   - Using **Vercel Rewrites** (`/api/*` -> Cloud FastAPI) gives true single-origin cookies with zero CORS complexity, **but** note Vercel Serverless/Edge proxy limits (request payload upload size limit ~`4.5 MB` on Vercel Hobby/Pro rewrites and streaming/SSE timeouts!).
   - **Alternative:** Host frontend at `app.<domain>` (Vercel) and API at `api.<domain>` (Render/Railway) sharing the same root domain (`Domain=.<domain>; SameSite=Lax`) -> removes Vercel's `4.5 MB` proxy body cap for large File Converter uploads while preserving `SameSite=Lax` HttpOnly cookies! **(Recommended if a custom domain is available.)**
2. **Offline Grace Window on Windows Desktop:**
   - `access_jwt` expires in ~15 minutes. If the Windows laptop temporarily loses internet connectivity, should Local FastAPI reject local file organization after 15 minutes until online refresh succeeds, **or** honor a bounded DPAPI-signed local offline-session grace period (e.g., up to 24–72 hours for an already-logged-in local user)?
3. **Web File Organizer Scope & Upload Limits:**
   - On Web, large multi-gigabyte folders (like a `50 GB` Windows `Downloads` folder) cannot practically be uploaded to a cloud server. Confirm whether Web Organizer should intentionally be scoped to bounded batches/ZIPs (e.g., max `100–250 MB` per web upload, or client-side SHA-256 duplicate scanning via File System Access API) while directing bulk local disk organization to the Windows Desktop app.
4. **Google OAuth New-User Terms Acceptance UX:**
   - Since Registration requires explicit acceptance of Terms & Privacy Policy, confirm whether first-time Google Sign-In users should: (A) click "Continue with Google" on a page with an explicit Terms/Privacy checkbox/notice, or (B) land on a lightweight 1-click "Complete Account Setup & Accept Terms" step before their account is finalized.
5. **Custom Domain & Cloud Host Preference:**
   - Confirm preferred cloud API host (**Render** vs **Railway**), PostgreSQL provider, and whether you already own a custom domain for `app.<domain>` / `api.<domain>` and Resend DNS verification.
