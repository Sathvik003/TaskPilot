-- Phase 3: cloud (web) processing jobs and their files. Additive only.
-- Every row belongs to exactly one user; deleting the user deletes their jobs.
-- Files on disk are identified by storage keys relative to the server's private
-- storage root (never by client-supplied paths).

CREATE TABLE IF NOT EXISTS cloud_jobs (
    job_id            UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind              TEXT NOT NULL CHECK (kind IN ('organizer', 'converter')),
    status            TEXT NOT NULL,
    phase_label       TEXT NOT NULL DEFAULT '',
    progress_pct      INTEGER NOT NULL DEFAULT 0,
    file_count        INTEGER NOT NULL DEFAULT 0,
    total_bytes       BIGINT NOT NULL DEFAULT 0,
    params_json       TEXT NOT NULL DEFAULT '{}',
    result_json       TEXT NOT NULL DEFAULT '{}',
    error_message     TEXT NULL,
    expires_at        TIMESTAMPTZ NOT NULL,
    purged_at         TIMESTAMPTZ NULL,
    created_at        TIMESTAMPTZ NOT NULL,
    updated_at        TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cloud_jobs_user ON cloud_jobs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_cloud_jobs_expiry ON cloud_jobs(expires_at) WHERE purged_at IS NULL;

CREATE TABLE IF NOT EXISTS cloud_files (
    file_id           UUID PRIMARY KEY,
    job_id            UUID NOT NULL REFERENCES cloud_jobs(job_id) ON DELETE CASCADE,
    user_id           UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role              TEXT NOT NULL CHECK (role IN ('input', 'output')),
    display_name      TEXT NOT NULL,
    rel_path          TEXT NOT NULL,
    storage_key       TEXT NOT NULL,
    size_bytes        BIGINT NOT NULL,
    sha256            TEXT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL,
    UNIQUE (job_id, role, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_cloud_files_job ON cloud_files(job_id, role);
