# TaskPilot Authentication — Phase 0: Safe Pre-Implementation Audit

- **Audit Date (UTC):** `2026-12-05T09:05:05Z` (`2026-12-05T14:35:05+05:30` local)
- **Scope:** Phase 0 Backup, Read-Only System & Database Verification, and Security/Isolation Audit (No application source code or production databases modified)
- **Selected Target Auth Architecture:**
  - **Email Provider:** Resend
  - **Login Methods:** Passwordless Email OTP + Google OAuth 2.0 / OpenID Connect

---

## 1. Existing System Inventory

### Backend Runtime & Architecture
- **Entrypoint:** [main.py](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/main.py) (`FastAPI`)
- **Middleware Stack:**
  - `TrustedHostMiddleware`: `allowed_hosts=["localhost", "127.0.0.1", "::1", "[::1]", "testserver"]`
  - `CORSMiddleware`:
    - `allow_origins`: `["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:5174", "http://127.0.0.1:5174"]`
    - `allow_credentials`: `True`
    - `allow_methods`: `["GET", "POST", "PUT", "DELETE", "OPTIONS"]`
    - `allow_headers`: `["Content-Type", "X-TaskPilot-Token", "Authorization"]`
- **Mounted Modules & Services:**
  - Organizer module (`backend/organizer/`): folder picker, quick folders, synchronous & background folder scan (`scan_jobs.py`), duplicate detection, preview planning, approval-based execution & durable resume (`execution.py`, `execution_jobs.py`), quarantine recovery, rollback (`rollback.py`), SQLite transaction history (`history.py`), ephemeral local auth (`auth.py`), FastAPI router (`router.py`).
  - Conversion module (`backend/conversion/`): capability inspection, file/folder picker & clipboard intake, single & batch background conversions, PDF merge, SQLite conversion job & history persistence, safe output preview / PDF page rasterization / file serving / Save As (`conversion_service.py`, `conversion_routes.py`).
  - Optimizer service (`backend/optimizer_service.py`): mounted at `POST /optimize`.
- **Virtual Environment (`backend/venv`) Observed Auth/HTTP Packages:**
  - `fastapi` `0.165.0`, `uvicorn` `0.54.0`, `pydantic` `2.14.4`
  - `cryptography` `50.0.2`
  - `google-auth` `2.63.1`
  - `requests` `2.34.2`, `httpx2` `2.16.2`
  - *(Note: `resend` SDK is not yet installed; HTTP integration can also use `httpx`/`requests` or add `resend` in Phase 1.)*
- **Environment Variable Keys Present in `backend/.env` (values redacted/never inspected):**
  - `GEMINI_API_KEY`
  - `GEMINI_MODEL`
  - *(No Resend, Google OAuth, JWT/session secret, or database encryption keys exist yet.)*

### Frontend Runtime & Architecture
- **Stack ([package.json](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/package.json)):** React `19.3.1`, Vite `8.3.6`, Tailwind CSS `4.3.5`, `lucide-react` `1.78.0`, `docx-preview` `0.4.1`, `oxlint` `1.90.0`.
- **API Clients:**
  - [organizerApi.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/services/organizerApi.js): central `API_BASE_URL` (`VITE_API_BASE_URL` or `http://127.0.0.1:8000`), `getAuthToken()`, `invalidateAuthToken()`, and `authorizedFetch()`.
  - [conversionApi.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/services/conversionApi.js): delegates protected calls to `authorizedFetch()` and builds direct URLs for preview/file endpoints.
  - [optimizerApi.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/services/optimizerApi.js): targets `${API_BASE_URL}/optimize`.
- **State & Persistence:** [WorkspaceContext.jsx](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/context/WorkspaceContext.jsx) and [workspaceStore.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/context/workspaceStore.js) manage local browser storage and active execution job state.
- **Test Suite Inventory (`backend/test_*.py`, 18 files):**
  - `test_critical_remediation_batch1.py`, `test_duplicate_quarantine_rollback_workflow.py`, `test_duplicate_review_folder.py`, `test_duplicate_zero_byte.py`, `test_empty_section.py`, `test_execution_jobs_and_recovery.py`, `test_file_converter.py`, `test_file_organizer.py`, `test_file_organizer_phase2.py`, `test_file_organizer_phase3.py`, `test_large_scale_benchmarks.py`, `test_large_scale_independent_duplicates.py`, `test_pre_downloads_safety_batch4.py`, `test_real_downloads_scan.py`, `test_rollback_jobs_and_recovery.py`, `test_safety_remediation_batch2.py`, `test_scan_performance_optimization.py`, `test_security_hardening_batch3.py`.
- **Source Baseline Check:** `97` tracked source/config files across `backend/` and `frontend/src/` (`source_digest`: `0da730cd637f14d208928ac6e4d3ef65647e19fe525f3ab63e89ffe72fb9464e`).

---

## 2. Database Inventory and Integrity Results

An exhaustive scan of the workspace located three SQLite database files (plus WAL/SHM companion files where active) and confirmed `backend/taskpilot_auth.db` does **not** exist yet.

| Database | Relative Path | Size (Bytes) | Modified (UTC) | Journal Mode | WAL/SHM on Disk | `PRAGMA integrity_check` | Tables & Row Counts |
|---|---|---:|---|---|---|---|---|
| Primary Organizer History DB | [taskpilot_history.db](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/organizer/taskpilot_history.db) | `49,561,600` | `2026-12-03T19:58:07.822611+00:00` | `wal` | `-wal` (`0` B), `-shm` (`32,768` B) | `ok` | `organization_sessions`: `27`<br>`operation_records`: `65,472`<br>`execution_jobs`: `6`<br>`sqlite_sequence`: `1` |
| Historical Organizer Snapshot | [taskpilot_history_pre_batch5b_backup.db](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/organizer/taskpilot_history_pre_batch5b_backup.db) | `28,672` | `2026-11-29T15:00:05.623017+00:00` | `wal` | `-wal` (`0` B), `-shm` (`32,768` B) | `ok` | `organization_sessions`: `11`<br>`operation_records`: `22`<br>`sqlite_sequence`: `1` |
| File Converter Production DB | [taskpilot_conversions.db](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/conversion/taskpilot_conversions.db) | `32,768` | `2026-12-05T08:45:37.287892+00:00` | `wal` | `-wal` (`0` B), `-shm` (`32,768` B) | `ok` | `conversion_history`: `8`<br>`conversion_jobs`: `8`<br>`sqlite_sequence`: `1` |
| Auth DB (Planned) | `backend/taskpilot_auth.db` | N/A | N/A | N/A | Does not exist | N/A | Not created in Phase 0 |

### Observed Schema Summary (Read-Only `sqlite_master` Inspection)
- **`taskpilot_history.db`:**
  - `organization_sessions(session_id PK, root_path, created_at, status, total_requested, completed_count, skipped_count, failed_count, rolled_back_count, summary_json)`
  - `operation_records(id PK, session_id FK -> organization_sessions, timestamp, original_path, destination_path, operation_type, file_size_bytes, sha256_hash, status, error_message, rolled_back)` + index `idx_operation_records_session_id`
  - `execution_jobs(job_id PK, job_type, request_fingerprint, session_id, root_path, status, phase, phase_label, total_requested, completed_count, skipped_count, failed_count, created_at, updated_at, payload_json, error_message)` + index `idx_execution_jobs_fingerprint`
- **`taskpilot_history_pre_batch5b_backup.db`:**
  - Contains `organization_sessions` and `operation_records` (no `execution_jobs` table).
- **`taskpilot_conversions.db`:**
  - `conversion_history(id PK, job_id, original_filename, original_path, source_format, target_format, converted_at, status, output_path, output_dir, error_message)` + index `idx_conv_hist_date`
  - `conversion_jobs(job_id PK, status, target_format, destination_dir, total_files, completed_count, failed_count, cancelled_count, progress_pct, phase_label, created_at, updated_at, items_json, error_message)`

*Privacy Note:* No filenames, filesystem paths, or record payloads from any database rows were exported or printed during this audit.

---

## 3. Verified Backup Locations and Manifest

All three existing SQLite databases were backed up into a dedicated, non-overwriting timestamped directory using Python's SQLite Online Backup API (`sqlite3.Connection.backup()`) via read-only source handles (`?immutable=1` where no WAL/SHM files existed; `?mode=ro` + `PRAGMA query_only = ON` otherwise).

- **Backup Directory:** `c:\Users\S Sathvik\OneDrive\Documents\Desktop\taskpilot\backend\backups\phase0_20261205_143504`
- **Manifest File:** [backup_manifest.json](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/backups/phase0_20261205_143504/backup_manifest.json)
- **Verification Summary:** `all_verified: true` (`PRAGMA integrity_check == ["ok"]`, 100% table & row-count match, and 100% original file SHA-256 & `mtime_ns` invariance post-backup).

| Database | Original Size | Backup Size | Original SHA-256 | Backup SHA-256 | Integrity | Row Match | Original Unchanged |
|---|---:|---:|---|---|---|---|---|
| `taskpilot_history.db` | `49,561,600` B | `49,561,600` B | `7b42f9753c710e26854c5e90380e7a3ce1155505c1ce703ae30d0838847e33f2` | `359c03b549ad4165819551271cdbf42c3d3b82fef0738f8dc94a8df2bc43d560` | `ok` | `True` (all 4 tables) | `True` |
| `taskpilot_history_pre_batch5b_backup.db` | `28,672` B | `28,672` B | `43650c9de7727bfbdb1e9187cae73e4b6bcfea8ad6580ea42823626e0b4b7b71` | `43650c9de7727bfbdb1e9187cae73e4b6bcfea8ad6580ea42823626e0b4b7b71` | `ok` | `True` (all 3 tables) | `True` |
| `taskpilot_conversions.db` | `32,768` B | `32,768` B | `1fd20105ce149073c533079419b9e9df5d6faa064cf9bdadd04daee9080164ef` | `bb03fed41603def42390bd4254d99fa4d9fc9d38d33f31d255517ba53c41d4a2` | `ok` | `True` (all 3 tables) | `True` |

*(Note: Online `sqlite3.Connection.backup()` normalizes header metadata/page counters on live WAL databases, which accounts for the different SHA-256 on the newly written backups while preserving exact schema and row parity. Companion `-wal` (`0` B) and `-shm` (`32,768` B) files were initialized only inside the backup directory during read-only WAL verification.)*

---

## 4. Existing Authentication Architecture

TaskPilot currently has **no user accounts, no user sessions, and no multi-user identity layer**. Its existing security mechanism is strictly a **single-process local capability token** designed to guard mutating desktop endpoints against arbitrary unauthenticated cross-origin scripts:

1. **Backend Token Generation ([auth.py](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/organizer/auth.py)):**
   - `_EPHEMERAL_AUTH_TOKEN = secrets.token_hex(32)` is generated per Python process startup in memory.
   - `get_auth_token()` returns `_EPHEMERAL_AUTH_TOKEN`.
   - `verify_auth_token()` extracts `X-TaskPilot-Token` via `APIKeyHeader(name="X-TaskPilot-Token", auto_error=False)` and validates it with `secrets.compare_digest()`. Missing/invalid tokens return `401 Unauthorized` (`"Unauthorized: invalid authorization token."`).
   - `GET /organizer/auth-token` exposes the ephemeral token without authentication to any allowed origin/host.
2. **Frontend Token Acquisition & Retry ([organizerApi.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/services/organizerApi.js)):**
   - `getAuthToken(forceRefresh)` caches the token in module memory, fetching from `GET /organizer/auth-token` (with in-flight deduplication).
   - `authorizedFetch(url, options)` injects `X-TaskPilot-Token` on protected requests and automatically refreshes once on HTTP `401` (`invalidateAuthToken()` -> retry), handling backend restarts seamlessly.
   - Both [conversionApi.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/services/conversionApi.js) and Organizer API functions use this shared helper for mutating endpoints.
3. **Existing Security Tests:** Verified in [test_security_hardening_batch3.py](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/test_security_hardening_batch3.py), which asserts `401` enforcement on `/organizer/execute`, `/organizer/review-duplicates/execute`, `/organizer/review-empty/execute`, and `/organizer/rollback` without a valid `X-TaskPilot-Token`.

---

## 5. API Route Protection Inventory

Every route currently registered in `backend/main.py`, `backend/organizer/router.py`, and `backend/conversion/conversion_routes.py` is inventoried below (39 routes total).

### Core Routes (`main.py`)
| Method & Path | Current Protection | Data / Action Sensitivity | Recommended Future Protection |
|---|---|---|---|
| `GET /` | None | Low (service status banner) | Public |
| `GET /health` | None | Low (liveness check) | Public |
| `POST /optimize` | None | Medium (invokes Gemini optimizer service / consumes API quota) | **User Session** (+ optional rate limit) |

### Organizer Routes (`/organizer/*`, `backend/organizer/router.py`)
| Method & Path | Current Protection | Data / Action Sensitivity | Recommended Future Protection |
|---|---|---|---|
| `GET /organizer/auth-token` | None | **Critical once multi-user exists** (hands out local mutation token) | Deprecate or restrict strictly to authenticated local desktop / authenticated session |
| `POST /organizer/select-folder` | None | Medium (spawns native OS dialog on host machine) | **User Session** (and local-desktop check) |
| `GET /organizer/quick-folders` | None | Medium (discloses OS user paths: Desktop/Downloads/Documents) | **User Session** |
| `POST /organizer/scan` | None | **High** (reads arbitrary local filesystem metadata & sizes) | **User Session** + user-scoped path policy |
| `POST /organizer/scan-jobs` | None | **High** (starts background filesystem scan) | **User Session** |
| `GET /organizer/scan-jobs/{job_id}` | None | **High** (exposes scanned filenames/paths/duplicate groups) | **User Session + Owner Check** (`job.user_id == current_user.id`) |
| `POST /organizer/duplicates` | None | **High** (computes SHA-256 hashes & returns file paths) | **User Session** |
| `POST /organizer/preview-plan` | None | Medium-High (exposes folder structure & proposed moves) | **User Session** |
| `POST /organizer/execute` | `verify_auth_token` | **Critical** (moves/renames files on disk, writes DB session) | **User Session + `X-TaskPilot-Token`** |
| `POST /organizer/review-duplicates/preview` | None | **High** (exposes duplicate file paths) | **User Session** |
| `POST /organizer/review-duplicates/execute` | `verify_auth_token` | **Critical** (quarantines files to central duplicates folder) | **User Session + `X-TaskPilot-Token`** |
| `POST /organizer/review-empty/preview` | None | **High** (exposes zero-byte files & empty dirs) | **User Session** |
| `POST /organizer/review-empty/execute` | `verify_auth_token` | **Critical** (deletes empty dirs / moves zero-byte files) | **User Session + `X-TaskPilot-Token`** |
| `POST /organizer/execute-jobs/organization` | `verify_auth_token` | **Critical** (starts background file move batch) | **User Session + `X-TaskPilot-Token`** |
| `POST /organizer/execute-jobs/duplicate-review` | `verify_auth_token` | **Critical** (starts background quarantine batch) | **User Session + `X-TaskPilot-Token`** |
| `GET /organizer/execute-jobs` | None | **High** (lists jobs, root paths, counts, errors across all runs) | **User Session + Owner Filter** (`WHERE user_id = ?`) |
| `GET /organizer/execute-jobs/{job_id}` | None | **High** (leaks job status, paths, errors by ID) | **User Session + Owner Check** |
| `POST /organizer/execute-jobs/{job_id}/resume` | `verify_auth_token` | **Critical** (resumes filesystem mutations) | **User Session + Owner Check + `X-TaskPilot-Token`** |
| `POST /organizer/quarantine-recovery/preview` | None | **High** (exposes quarantined filenames & recovery plan) | **User Session + Owner Check** |
| `POST /organizer/rollback-jobs` | `verify_auth_token` | **Critical** (restores moved/quarantined files asynchronously) | **User Session + Owner Check + `X-TaskPilot-Token`** |
| `POST /organizer/rollback` | `verify_auth_token` | **Critical** (restores moved/quarantined files synchronously) | **User Session + Owner Check + `X-TaskPilot-Token`** |
| `GET /organizer/sessions` | None | **High** (lists all `organization_sessions` including root paths) | **User Session + Owner Filter** |
| `GET /organizer/sessions/{session_id}` | None | **High** (returns up to tens of thousands of `operation_records` paths/hashes) | **User Session + Owner Check** |

### Conversion Routes (`/conversion/*`, `backend/conversion/conversion_routes.py`)
| Method & Path | Current Protection | Data / Action Sensitivity | Recommended Future Protection |
|---|---|---|---|
| `GET /conversion/capabilities` | None | Low-Medium (reports installed tools & Desktop path!) | **User Session** (or omit user path if public) |
| `POST /conversion/select-files` | None | Medium (spawns native file picker) | **User Session** |
| `POST /conversion/select-destination` | None | Medium (spawns native folder picker) | **User Session** |
| `POST /conversion/clipboard-files` | None | Medium (reads OS clipboard paths) | **User Session** |
| `POST /conversion/inspect` | None | **High** (reads & parses local input files) | **User Session** |
| `POST /conversion/jobs` | `verify_auth_token` | **Critical** (reads/converts files & writes outputs to disk) | **User Session + `X-TaskPilot-Token`** |
| `GET /conversion/jobs/{job_id}` | None | **High** (returns input/output paths & job status) | **User Session + Owner Check** |
| `POST /conversion/jobs/{job_id}/cancel` | `verify_auth_token` | **High** (cancels active conversion job) | **User Session + Owner Check + `X-TaskPilot-Token`** |
| `GET /conversion/history` | None | **High** (lists all converted file paths & history) | **User Session + Owner Filter** |
| `POST /conversion/open-folder` | `verify_auth_token` | Medium-High (opens Explorer window on host) | **User Session + Owner/Path Check + `X-TaskPilot-Token`** |
| `GET /conversion/preview` | None | **Critical** (reads arbitrary non-system file via `?path=...`) | **User Session + Conversion/Workspace Ownership Check** |
| `GET /conversion/pdf-page` | None | **Critical** (renders arbitrary PDF page via `?path=...`) | **User Session + Conversion/Workspace Ownership Check** |
| `GET /conversion/file` | None | **Critical** (streams/downloads arbitrary non-system file via `?path=...`) | **User Session + Conversion/Workspace Ownership Check** |
| `POST /conversion/save-as` | `verify_auth_token` | **Critical** (copies output file to arbitrary user-chosen target) | **User Session + Owner Check + `X-TaskPilot-Token`** |

---

## 6. Multi-User Isolation Risks

If multiple user accounts are introduced without tenant/owner scoping, the following seven state and resource domains are globally shared or exposed:

1. **`organization_sessions` (`taskpilot_history.db`):**
   - No `user_id` column exists. `GET /organizer/sessions` and `GET /organizer/sessions/{session_id}` return every session regardless of caller, and rollback routes allow any caller with the local token to revert any session by `session_id`.
2. **`operation_records` (`taskpilot_history.db`):**
   - Stores `65,472` granular records containing full `original_path`, `destination_path`, `file_size_bytes`, and `sha256_hash`. Anyone calling `GET /organizer/sessions/{session_id}` or quarantine recovery preview can enumerate other users' files unless ownership is enforced on the parent session (and optionally cached on the record).
3. **`execution_jobs` (SQLite table + in-memory `_EXEC_JOBS` in [execution_jobs.py](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/organizer/execution_jobs.py)):**
   - Currently global: `list_execution_jobs()`, `get_execution_job_status(job_id)`, and `resume_execution_job(job_id)` have no `user_id` check.
   - **Subtle Bug Risk:** `compute_request_fingerprint(job_type, folder_path, items_keys)` does **not** include `user_id`. Under multi-user execution, one user's active/completed job fingerprint could collide with and suppress another user's submission (`already_exists=True`)! `user_id` must be hashed into `request_fingerprint`.
4. **`conversion_history` & `conversion_jobs` (`taskpilot_conversions.db` + in-memory job cache in [conversion_service.py](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/conversion/conversion_service.py)):**
   - Neither table has `user_id`. `GET /conversion/history`, `GET /conversion/jobs/{job_id}`, and `POST /conversion/jobs/{job_id}/cancel` are globally accessible across all records.
5. **Scan Results / In-Memory Background Jobs (`_SCAN_JOBS` in [scan_jobs.py](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/backend/organizer/scan_jobs.py)):**
   - `_SCAN_JOBS` is a process-wide dict (`_MAX_RETAINED_JOBS = 10`) storing full directory scan results (files, sizes, duplicate candidates) without `user_id`. Furthermore, an unauthenticated user or another user polling `/organizer/scan-jobs/{job_id}` could read another user's live scan tree, or flood `_SCAN_JOBS` to evict another user's job (`10`-job global cap).
6. **File Preview & File Access Endpoints (`/conversion/preview`, `/conversion/pdf-page`, `/conversion/file`, `/conversion/save-as`, `/organizer/scan`, `/organizer/quick-folders`):**
   - In `conversion_service.py`, `validate_existing_output_file(raw_path)` blocks executables/scripts, UNC/device paths, symlinks/junctions, and OS system directories, **but allows reading/downloading/rendering any regular non-system file on the machine whose path is passed in `?path=...`**, with **zero authentication and zero verification that the path originated from a job/history record owned by the caller**. Notice `<img src="/conversion/pdf-page?...">` and `<iframe src="/conversion/file?...">` also must authenticate cleanly without leaking paths across users.
7. **User Preferences & Client Browser Storage ([workspaceStore.js](file:///c:/Users/S%20Sathvik/OneDrive/Documents/Desktop/taskpilot/frontend/src/context/workspaceStore.js), `WorkspaceContext.jsx`, `conversionShortcuts.js`):**
   - `localStorage` keys are currently global per browser origin (`http://localhost:5173` / `5174`), not keyed by `user_id`:
     - `taskpilot_user_profile` (currently holds locally edited display name, initials, username, email, description — risks leaking User A's profile badge/metadata to User B on a shared browser, and can get out of sync with authenticated DB identity)
     - `taskpilot_converter_default_dest`
     - `taskpilot_converter_shortcut` (default `'Ctrl+Shift+Space'`)
     - `taskpilot_dismissed_rollback_notifications`
   - `sessionStorage` key:
     - `taskpilot_active_exec_job` (could attempt to resume/poll User A's job ID after logout/login as User B unless cleared on logout and scoped by `user_id`).

---

## 7. Recommended Migration Strategy

To preserve 100% of TaskPilot's existing `65,472` operation records, `27` organizer sessions, `6` execution jobs, and `8` conversion history/job rows safely and reversibly:

1. **Dedicated Authentication Database (`backend/auth/taskpilot_auth.db`):**
   - Keep authentication tables (`users`, `auth_identities`, `email_otp_challenges`, `user_sessions`, `auth_audit_events`) in a separate SQLite WAL database (`backend/auth/taskpilot_auth.db`) rather than modifying the existing WAL files unnecessarily during auth-only operations.
   - Maintain clear schema versioning (`schema_migrations` table) and store normalized `user_id` UUIDs as stable primary keys.
2. **Non-Destructive Additive Migrations for Existing Production Databases:**
   - **Never** drop, recreate, or truncate existing tables.
   - Use idempotent, additive `ALTER TABLE ... ADD COLUMN` migrations gated by `PRAGMA table_info(...)` checks:
     - In `taskpilot_history.db`: add `user_id TEXT NULL` to `organization_sessions` and `execution_jobs`, plus indexes on `user_id`. (`operation_records` inherits ownership via `session_id` FK; optionally cache `user_id` if needed).
     - In `taskpilot_conversions.db`: add `user_id TEXT NULL` to `conversion_jobs` and `conversion_history`, plus indexes on `user_id`.
   - **Reversibility:** Before running any Phase 2 `ALTER TABLE`, take a verified `sqlite3.Connection.backup()` snapshot (just like Phase 0). Because new columns are nullable and existing columns/rows remain untouched, rolling back application binaries leaves existing `NOT NULL` code paths fully compatible.
3. **Legacy Data Policy (Unclaimed by Default, Opt-In Claim):**
   - **Do NOT auto-assign existing legacy records (`user_id IS NULL`) to the first user who registers.** Auto-claiming creates severe privacy hazards if a shared/test account registers first.
   - Keep pre-auth records with `user_id IS NULL` unclaimed (`owner = legacy/local`).
   - Provide an explicit, authenticated **opt-in claim** action (or controlled "Legacy Local Workspace" view/import) once a verified user explicitly chooses to claim unclaimed legacy records on their local machine (audited in `auth_audit_events`).

---

## 8. Security Risks and Mitigations (Resend + Email OTP + Google OAuth)

| Area | Risk | Mitigation |
|---|---|---|
| **Loopback Origin vs Site Boundary (`localhost` vs `127.0.0.1`)** | Frontend runs on `http://localhost:5174` (or `5173`) while backend defaults to `http://127.0.0.1:8000`. In Chromium/Electron, `localhost` and `127.0.0.1` are **cross-site** (`SameSite=Lax` cookies are NOT sent on `fetch` across cross-site origins; `SameSite=None` requires `Secure` HTTPS, which breaks plain `http://`!). Additionally, `<img>`/`<iframe>` previews (`/conversion/pdf-page`, `/conversion/file`) cannot attach custom `Authorization: Bearer` headers. | Align frontend and backend hostname (`http://127.0.0.1:5174` <-> `http://127.0.0.1:8000` or `http://localhost:5174` <-> `http://localhost:8000`) **OR** proxy `/api` via Vite dev server / serve SPA from same origin, **OR** use short-lived scoped preview tokens + Bearer/session architecture carefully tested across both `<img>` previews and `fetch()`. |
| **Passwordless Email OTP Brute-Force & Replay** | 6-digit OTPs have only `10^6` combinations; guessing, replay, or timing leaks allow account takeover. | Generate via `secrets.randbelow(10**6)` (or alphanumeric/8-digit option); store **only** HMAC-SHA256 hash (`hmac(server_pepper, challenge_id + otp)`) + random salt; compare with `hmac.compare_digest`; enforce 10-minute max TTL, single-use atomic `UPDATE ... WHERE consumed_at IS NULL`, max `5` failed attempts before invalidating challenge, and per-email + per-IP cooldown/rate limits. |
| **Account Enumeration via OTP / Login** | Returning `"email not found"` vs `"OTP sent"` leaks registered user emails. | Return uniform generic responses (`"If eligible, a verification code has been sent"`) on OTP request/resend; distinguish registration vs login securely via clear UX without leaking existence to anonymous probes where inappropriate. |
| **Resend Deliverability & Sandbox Limits** | Using Resend's onboarding test sender restricts recipients to the account owner's email; unverified DNS causes spam/bounces; API key exposure compromises sender reputation. | Verify a production domain with SPF + DKIM + DMARC records in Resend before real multi-user rollout; store `RESEND_API_KEY` only in server `backend/.env` (never frontend/logs); wrap Resend client with timeouts, non-blocking error handling, and audit logs that **never** store plaintext OTP codes. |
| **Google OAuth 2.0 / OIDC Vulnerabilities** | Missing `state`/`nonce`/PKCE enables CSRF login injection or replay; trusting unverified email claims enables cross-provider account takeover. | Enforce server-generated high-entropy `state`, `nonce`, and PKCE (`S256`) stored short-lived on server/HttpOnly state cookie; verify Google ID token server-side using installed `google-auth` (`google.oauth2.id_token.verify_oauth2_token`) validating signature, `iss`, `aud`, `exp`, and requiring `email_verified == True`. Link to existing email accounts **only** when `email_verified == True` (and record provider linkage explicitly in `auth_identities`). |
| **Legacy `GET /organizer/auth-token` Exposure** | Currently unauthenticated; any allowed origin or local script can fetch `X-TaskPilot-Token`. | Once user auth is live, bind local mutation authorization to the authenticated user session (or require valid user session before issuing/using `X-TaskPilot-Token`, keeping CSRF protection active on state-changing routes). |
| **CSRF on Cookie Sessions** | `CORSMiddleware` currently sets `allow_credentials=True`. If session auth uses cookies, `POST`/`PUT`/`DELETE` requests could be vulnerable to CSRF without defense-in-depth. | Enforce strict origin/Referer validation against explicit allowlist (`localhost`/`127.0.0.1`), `SameSite=Lax` on aligned same-site origin, and a double-submit or `X-TaskPilot-Token` / custom header requirement on all mutating endpoints. |
| **Arbitrary Local File Read via Preview Endpoints** | `GET /conversion/preview`, `/conversion/pdf-page`, `/conversion/file` accept any non-system local path string. | Require authenticated user session AND validate that the requested `path` matches a `conversion_history` / `conversion_jobs` output owned by `current_user.id` (or an explicitly user-authorized local workspace session in single-user desktop mode). |

---

## 9. Regression Testing Plan

### Existing Non-Auth Baseline Verification (Run in Isolated Temp Directories Only)
1. **Backend Isolated Suites (all 18 `backend/test_*.py` files):**
   - Continue using `TASKPILOT_DB_PATH` / temp-directory isolation (`tempfile.TemporaryDirectory`) so tests never touch production DBs (`taskpilot_history.db`, `taskpilot_conversions.db`).
   - Critical existing suites that must stay green throughout Phases 1–3:
     - `test_security_hardening_batch3.py` (existing `401` / `X-TaskPilot-Token` & path-traversal defenses)
     - `test_critical_remediation_batch1.py`, `test_safety_remediation_batch2.py`, `test_pre_downloads_safety_batch4.py`
     - `test_file_organizer.py`, `test_file_organizer_phase2.py`, `test_file_organizer_phase3.py`
     - `test_execution_jobs_and_recovery.py`, `test_rollback_jobs_and_recovery.py`, `test_duplicate_quarantine_rollback_workflow.py`
     - `test_duplicate_review_folder.py`, `test_duplicate_zero_byte.py`, `test_empty_section.py`
     - `test_file_converter.py`
2. **Frontend Static & Build Checks:**
   - `npm run lint` (`oxlint`: expect `0` warnings, `0` errors)
   - `npm run build` (`vite build`: clean bundle)
3. **New Auth & Multi-User Isolation Tests to Add in Phase 1+:**
   - OTP challenge lifecycle: generation, HMAC verification, expiration, 5-attempt lockout, single-use replay rejection, rate-limit enforcement, mocked Resend transport failure handling.
   - Google OAuth callback & ID token verification (mocked Google JWKS / `verify_oauth2_token`): valid flow, expired token, wrong `aud`, `email_verified=false` rejection, `state`/`nonce` mismatch rejection.
   - Session management: cookie/token creation, expiration, revocation on logout, logout clears `sessionStorage`/`localStorage` active user state.
   - Cross-user isolation (`User A` vs `User B`): `403`/`404` on accessing each other's `organization_sessions`, `execution_jobs`, `_SCAN_JOBS`, `conversion_jobs`, `conversion_history`, and `/conversion/preview` / `/conversion/file` / `/conversion/pdf-page`.
   - Legacy `NULL` `user_id` protection: verify legacy rows are NOT exposed to random newly created accounts without explicit claim.

---

## 10. Phase 1 Implementation Prerequisites

Before writing any Phase 1 authentication code, ensure the following prerequisites are satisfied:

1. **Resend Setup:**
   - Resend API key provisioned and placed strictly in `backend/.env` as `RESEND_API_KEY`.
   - Verified sending domain configured in Resend (DNS SPF/DKIM/DMARC) **or** explicit confirmation that initial testing uses Resend's sandbox sender restricted to the developer's verified test address.
2. **Google Cloud OAuth Setup:**
   - Google OAuth 2.0 Web Client ID (+ Client Secret if using Authorization Code + PKCE flow) provisioned in `backend/.env` (`GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, redirect URI).
   - Authorized JavaScript origins & redirect URIs registered (`http://localhost:5173`, `http://localhost:5174`, `http://127.0.0.1:8000` callback or aligned origin).
3. **Server Session Signing Secret:**
   - Explicit `TASKPILOT_AUTH_SECRET` configured in `backend/.env` (CSPRNG 32+ bytes) for HMAC-SHA256 OTP hashing & session signing.
4. **Origin & Session Transport Architecture Locked:**
   - Resolve the `localhost` vs `127.0.0.1` cross-site cookie issue described in Section 8 (e.g., unify Vite & FastAPI to `localhost` or `127.0.0.1`, or adopt Vite `/api` proxy / Bearer token + short-lived preview ticket).
5. **Phase 1 Scope Boundary:**
   - Build `backend/auth/` (`taskpilot_auth.db`, Resend email OTP, Google OAuth, session login/logout/me, Terms acceptance & welcome email) + Frontend Login/Registration screens while keeping Phase 2 (`user_id` isolation migrations on organizer/converter DBs) cleanly staged behind Phase 1 verification.

---

## 11. Unresolved Issues Requiring User Decision

Please confirm the following design decisions before authorizing **Phase 1** implementation:

1. **Origin Alignment & Session Transport (`localhost` vs `127.0.0.1`):**
   - Currently Vite serves `http://localhost:5174` (or `5173`) while FastAPI runs on `http://127.0.0.1:8000` (which browsers treat as cross-site for `SameSite=Lax` HttpOnly cookies, and `<img>`/`<iframe>` previews cannot send custom `Authorization` headers).
   - **Decision Needed:** Do you prefer (A) aligning frontend & backend URLs on the same host (`127.0.0.1` or `localhost` / Vite dev proxy) so HttpOnly `SameSite=Lax` cookies work cleanly across `fetch`, `<img>`, and `<iframe>`, **or** (B) Bearer session tokens in `Authorization` headers paired with short-lived single-use query tickets for `/conversion/pdf-page` and `/conversion/file`?
2. **Guest / Local-Only Desktop Mode vs Mandatory Login:**
   - Should TaskPilot allow an optional unauthenticated "Local Desktop Mode" (preserving immediate single-user local usage without signing in), **or** require mandatory login (Email OTP or Google OAuth) before accessing Organizer, Converter, Dashboard, and Optimizer?
3. **Legacy Data Ownership Policy (`65,472` operation records, `27` sessions, `8` conversions):**
   - Confirm whether existing unowned rows (`user_id IS NULL`) should remain hidden/unclaimed until an explicit **"Claim Legacy Local History"** opt-in action in Settings/Profile after login (recommended), rather than automatic assignment.
4. **Resend Domain & Google OAuth Readiness for Phase 1:**
   - Confirm whether you already have a Resend verified sender domain (`RESEND_FROM_EMAIL`) and Google Cloud OAuth credentials ready for `.env`, or whether Phase 1 should start with configurable `.env` placeholders + dry-run/sandbox email adapter for local automated testing first.
5. **Registration Terms & Profile Sync:**
   - Should the User Profile screen read name/email/avatar strictly from the authenticated server account (disabling arbitrary client-side `localStorage` email overrides), while allowing editable `displayName`/`description` persisted server-side per `user_id`?
