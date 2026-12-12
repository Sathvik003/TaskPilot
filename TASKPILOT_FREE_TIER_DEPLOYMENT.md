# TaskPilot zero-cost deployment (₹0)

This guide deploys the TaskPilot cloud version without spending money and without a domain:

| Part | Service | Plan | Address |
|---|---|---|---|
| Web app | Vercel | Hobby (free) | `https://<project>.vercel.app` |
| API | Render | Free web service | `https://<service>.onrender.com` |
| Database | Neon | Free PostgreSQL | direct (non-pooler) connection string |
| Sign-in email | Resend (HTTPS API) | Free | test sender, see "Email and sign-in" |
| AI optimizer | Google Gemini API | Free tier | API key |

The desktop app is unchanged: it is a local app and only uses the Render API to sign in and
to run the AI optimizer.

## 1. Staying at ₹0

- **Render**
  - Do not add a payment method to the Render workspace. With no card on file:
    - using up free bandwidth suspends the service rather than billing;
    - using up build minutes disables builds rather than billing.
  - Keep `plan: free` in `render.yaml`. Without it Render picks a **paid** instance size. A test (`test_zero_cost_blueprint`) fails if it is removed.
  - The Blueprint creates exactly one free web service. It does not create:
    - a Render database or disk;
    - a pre-deploy command;
    - previews or extra instances.
  - Do not click "Upgrade" on the service or the workspace. An upgrade does not lift Free-service limits, and it is billed.
  - `autoDeployTrigger: "off"`: you deploy manually (Dashboard → Manual Deploy), so pushes do not use up build minutes.
- **Neon**
  - Create a Free project and do not add a card.
  - The Free plan stops at its limits (compute pauses) rather than billing.
- **Vercel**
  - Hobby is free but for **personal, non-commercial use only**.
  - If TaskPilot is used commercially, Vercel's terms require the Pro plan (paid).
- **Gemini and Resend**
  - Use free-tier keys.
  - Do not enable billing on the Google Cloud project that owns the Gemini key.

## 2. Migrations without a pre-deploy step

Render Free has no pre-deploy command and no one-off jobs or shell. The Blueprint therefore
sets `TASKPILOT_DB_MIGRATIONS=startup`.

**What happens at start-up:**
1. Before the instance accepts traffic, it applies pending migrations from `db_migrations.py` inside one transaction per version. This runs under a PostgreSQL advisory lock, so two processes can never migrate at the same time.
2. It then checks that every required version is present.
3. If either step fails, the process exits. The new deploy never becomes healthy, and Render keeps the previous version serving.
4. Applied versions are recorded in `schema_migrations`. A restart or a wake from sleep finds nothing to apply, so the check costs one query.

**Rules that keep this safe on a single instance:**
- **Migrations must be additive and backwards compatible**, because the old version keeps serving while the new one starts. Allowed: new tables, new nullable columns, new indexes. Not allowed: dropping or renaming something the running version uses.
- `DATABASE_URL` must be Neon's **direct** connection string (host without `-pooler`):
  - Advisory locks need a real session, which the pooler (transaction mode) does not provide.
  - `apply_all` refuses a `-pooler` host.
- The URL must contain `sslmode=require` (or `verify-full`). The service refuses to start in production with a database reached over the internet without TLS.

**Alternative (`external` mode, also free):**
1. Set `TASKPILOT_DB_MIGRATIONS=external`.
2. From a trusted computer, run `python db_migrations.py --check`, then `python db_migrations.py`, with `DATABASE_URL` set to the Neon direct URL in that shell only.
3. Then deploy. In this mode the service only checks the schema.

Use this mode if you want a person to review each schema change before it reaches the database.

**Before any migration:**
- Take a manual `pg_dump` as a backup. Neon's own point-in-time restore window on Free is short, so do not rely on it alone.
- To try a migration first, create a Neon branch (free), point a local run at it, and migrate there.

## 3. Addresses without a domain

Run this once both services have their free addresses:

```
cd frontend
node scripts/configure-deployment.mjs --web https://<project>.vercel.app --api https://<service>.onrender.com
```

- It writes `frontend/deployment.config.json` and the Vercel proxy target in `vercel.json`.
- It prints the values for the five Render settings marked `address` in `render.yaml`:
  - `WEB_APP_BASE_URL`
  - `CORS_ALLOWED_ORIGINS`
  - `GOOGLE_OAUTH_REDIRECT_URI`
  - `TRUSTED_HOSTS`
  - `TASKPILOT_TOKEN_ISSUER`
- `--check` verifies that the files agree with each other.
- Desktop builds bake in the API address from the same file.

**Why it works without a domain:**
- The browser only talks to the `vercel.app` origin. Vercel proxies `/api/*` to Render, so these are all first-party:
  - the session cookie (`__Host-tp_web_session`);
  - CSRF checks;
  - Google OAuth callbacks.
- Only file **uploads** go straight to `onrender.com`. That avoids Vercel's request size and time limits. Uploads carry a short-lived token limited to one job, and the Render endpoint accepts no cookies.
- Authentication, CSRF, per-user isolation and desktop token verification are unchanged.

## 4. Email and sign-in without a sender domain

- **Gmail SMTP does not work on Render Free.**
  - Outbound ports 25, 465 and 587 are blocked.
  - The Blueprint sets `TASKPILOT_OUTBOUND_SMTP_BLOCKED=true`, so the service refuses `TASKPILOT_EMAIL_MODE=gmail` at start-up instead of failing on every sign-in.
- **Resend** is used over HTTPS. Without a verified domain, the only sender is `onboarding@resend.dev`, and it delivers **only to the email address of the Resend account owner**. Email codes therefore work for the owner only.
- **For initial testing, use Google sign-in:**
  1. In Google Cloud Console, create an OAuth client (type: Web application). Leave the consent screen in **Testing** status.
  2. Add the testers' Google accounts as **test users** (up to 100). Only those accounts can sign in. That is a useful safety limit while testing.
  3. Set the authorised redirect URI to `https://<project>.vercel.app/api/auth/google/callback`. This is the same value as `GOOGLE_OAUTH_REDIRECT_URI`.
  4. Put the client ID and secret in the Render dashboard.
- **Later:** wide email sign-in needs a domain you control, verified in Resend. That is the only part of this plan that cannot be done at ₹0.

## 5. Measured fit in 512 MB RAM and 0.1 CPU

Test setup:
- The production image ran in Docker with `--memory 512m --memory-swap 512m --cpus 0.1`.
- It used the Blueprint's settings and a throw-away PostgreSQL.
- Workload: synthetic test files only.

| Measurement | Result |
|---|---|
| First start on an empty database, including migrations | healthy in ~35 s (restart: ~33 s, nothing re-applied) |
| Idle memory | ~92 MiB |
| Organizer, 154 files / 95 MB | direct upload 25 s; analysis 4 s; ZIP export 49 s; ZIP download 9 s |
| Conversions (all completed) | DOCX + XLSX + PPTX → PDF 123 s; 60-page PDF → DOCX 152 s; 24 MP PNG → JPG 36 s; PDF merge 16 s |
| Highest memory during the workload | 436 MiB in total, of which ~361 MiB application memory (the rest is reclaimable page cache) |
| Memory-limit events, out-of-memory kills, container restarts | none |

The image is about 1.8 GB (LibreOffice and fonts ~520 MB, Python packages ~650 MB). Image
size only affects build and start time, not RAM.

**Settings that make it fit (all in `render.yaml`, no feature removed):**
- **One heavy job at a time:** `TASKPILOT_CLOUD_MAX_CONCURRENT_JOBS=1`. Analysis, ZIP export and conversions queue behind each other rather than running in parallel.
- **Conversion sandbox:**
  - address-space cap of 2048 MB (`TASKPILOT_CONVERT_MAX_MEMORY_MB`);
  - 300 s limit;
  - native libraries in the conversion process run single-threaded. Without this, a container that reports many CPUs used up the cap before doing any work.
  - LibreOffice may use the whole 300 s limit, because the slow CPU needs more than the 120 s used on desktop.
- **Small database pool:** minimum 0 (Neon can scale to zero), maximum 4.
- **Storage limits:**
  - total cloud storage 2 GB;
  - 512 MB of uploads per user per day.

## 6. Operational limits to expect

- **Sleep**
  - The API sleeps after 15 minutes without requests. The first request after that waits about a minute.
  - Client time-outs were raised to allow for this: desktop sign-in 75 s; AI optimizer 110 s, which stays under Vercel's 120 s proxy limit.
- **Files are temporary**
  - The disk is wiped on every sleep, restart and deploy.
  - After a restart, jobs whose files are gone are marked expired, with a message asking the user to upload again, and their storage is released.
  - A conversion, analysis or ZIP that was running is marked interrupted and can be started again.
  - Download results soon after they finish.
- **Speed:** 0.1 CPU is slow. Large conversions take tens of seconds, and a second user's job waits for the first.
- **Monthly quotas**
  - 750 free instance hours per workspace. One service that sleeps when idle stays under this.
  - When the hours run out, every Free service is suspended until the next month.
  - Neon Free: 100 compute-hours and 1 GB of storage per project per month, plus limited data transfer (about 5 GB). Compute pauses after 5 idle minutes, and the first query after that takes a moment longer.
  - Vercel Hobby and Render Free both have bandwidth limits. Large ZIP downloads use Render bandwidth.
- **Restarts:** Render may restart Free services at any time. Effects are as under "Files are temporary".
- **Rate limits:** requests through the Vercel proxy are rate-limited per client IP using the `X-Forwarded-For` hop that Vercel adds (`TASKPILOT_TRUSTED_PROXY_HOPS=1`).
- **AI optimizer**
  - Uses the free Gemini tier, which has request limits.
  - Under Google's terms, free-tier prompts may be used to improve Google's products. Do not send confidential content while on the free tier.

## 7. First deployment, step by step

Nothing here needs a card.

1. **Neon**
   - Create a project in AWS Asia Pacific (Singapore).
   - Copy the **direct** connection string (not "Pooled connection") with `sslmode=require`.
2. **Production signing key**
   - On a trusted computer, create a new Ed25519 key and a key ID (for example `tp-ed25519-2027-01`).
   - Never reuse the development key.
   - Keep the private key only in the Render dashboard.
3. **Render**
   - New → Blueprint, and select this repository.
   - Check that it shows **one Free web service** and nothing else.
   - Enter the `sync: false` values: `DATABASE_URL`, signing key and ID, Google client ID and secret, Resend key and sender, Gemini key.
   - Leave the five address values for step 5.
4. **Vercel**
   - Import the repository with root directory `frontend`, on the Hobby plan.
5. **Addresses**
   - Run `configure-deployment.mjs` (section 3) and commit the two changed files.
   - Enter the five printed values in Render.
   - Add the redirect URI in Google Cloud Console.
6. **Deploy**
   - Render → Manual Deploy, and wait for `/health`. The first start applies migrations.
   - Then deploy Vercel.
7. **Check**
   - Sign in with Google as a test user.
   - Upload, organize and download a ZIP.
   - Run one conversion and one optimization.
   - Sign in from a desktop build made after step 5.
