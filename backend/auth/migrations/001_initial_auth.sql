-- TaskPilot Phase 1B: Initial Cloud PostgreSQL Authentication Schema
-- Forward migration: creates core identity, OTP, OAuth, session, audit, and preference tables.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    id                   UUID PRIMARY KEY,
    email                TEXT NOT NULL,
    email_normalized     TEXT NOT NULL UNIQUE,
    full_name            TEXT NOT NULL,
    phone_number         TEXT NULL,
    avatar_url           TEXT NULL,
    bio                  TEXT NOT NULL DEFAULT '',
    email_verified_at    TIMESTAMPTZ NOT NULL,
    terms_version        TEXT NOT NULL,
    terms_accepted_at    TIMESTAMPTZ NOT NULL,
    privacy_version      TEXT NOT NULL,
    privacy_accepted_at  TIMESTAMPTZ NOT NULL,
    status               TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'deleted')),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS auth_identities (
    id                UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider          TEXT NOT NULL CHECK (provider IN ('email_otp', 'google')),
    provider_subject  TEXT NOT NULL,
    provider_email    TEXT NOT NULL,
    email_verified    BOOLEAN NOT NULL DEFAULT FALSE,
    last_login_at     TIMESTAMPTZ NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (provider, provider_subject)
);
CREATE INDEX IF NOT EXISTS idx_auth_identities_user ON auth_identities(user_id);

CREATE TABLE IF NOT EXISTS email_otp_challenges (
    id                    UUID PRIMARY KEY,
    email_normalized      TEXT NOT NULL,
    purpose               TEXT NOT NULL CHECK (purpose IN ('register', 'login')),
    otp_hmac              TEXT NOT NULL,
    salt                  TEXT NOT NULL,
    pending_profile_json  JSONB NULL,
    attempts              INTEGER NOT NULL DEFAULT 0,
    max_attempts          INTEGER NOT NULL DEFAULT 5,
    expires_at            TIMESTAMPTZ NOT NULL,
    consumed_at           TIMESTAMPTZ NULL,
    request_ip            TEXT NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_otp_email_created ON email_otp_challenges(email_normalized, created_at DESC);

CREATE TABLE IF NOT EXISTS otp_rate_events (
    id                BIGSERIAL PRIMARY KEY,
    bucket_key        TEXT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_otp_rate_bucket_time ON otp_rate_events(bucket_key, created_at DESC);

CREATE TABLE IF NOT EXISTS oauth_transactions (
    state                 TEXT PRIMARY KEY,
    nonce                 TEXT NOT NULL,
    code_verifier_enc     TEXT NOT NULL,
    platform              TEXT NOT NULL CHECK (platform IN ('web', 'desktop')),
    desktop_redirect_uri  TEXT NULL,
    desktop_code_challenge TEXT NULL,
    expires_at            TIMESTAMPTZ NOT NULL,
    consumed_at           TIMESTAMPTZ NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS oauth_onboarding_tokens (
    token_hash            TEXT PRIMARY KEY,
    provider              TEXT NOT NULL DEFAULT 'google',
    provider_subject      TEXT NOT NULL,
    email                 TEXT NOT NULL,
    email_normalized      TEXT NOT NULL,
    full_name             TEXT NOT NULL,
    avatar_url            TEXT NULL,
    email_verified        BOOLEAN NOT NULL,
    platform              TEXT NOT NULL CHECK (platform IN ('web', 'desktop')),
    desktop_code_challenge TEXT NULL,
    desktop_redirect_uri  TEXT NULL,
    expires_at            TIMESTAMPTZ NOT NULL,
    consumed_at           TIMESTAMPTZ NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS desktop_auth_codes (
    code_hash       TEXT PRIMARY KEY,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_challenge  TEXT NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    consumed_at     TIMESTAMPTZ NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    id                UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    platform          TEXT NOT NULL CHECK (platform IN ('web', 'desktop')),
    token_hash        TEXT NOT NULL UNIQUE,
    device_label      TEXT NULL,
    user_agent        TEXT NULL,
    ip_address        TEXT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    idle_expires_at   TIMESTAMPTZ NOT NULL,
    max_expires_at    TIMESTAMPTZ NOT NULL,
    revoked_at        TIMESTAMPTZ NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id, revoked_at);

CREATE TABLE IF NOT EXISTS auth_audit_events (
    id             BIGSERIAL PRIMARY KEY,
    user_id        UUID NULL REFERENCES users(id) ON DELETE SET NULL,
    event_type     TEXT NOT NULL,
    platform       TEXT NOT NULL,
    ip_address     TEXT NULL,
    metadata_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_audit_user_time ON auth_audit_events(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS user_preferences (
    user_id               UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    reduced_motion        BOOLEAN NOT NULL DEFAULT FALSE,
    default_nav           TEXT NOT NULL DEFAULT 'dashboard',
    converter_shortcut    TEXT NOT NULL DEFAULT 'Ctrl+Shift+Space',
    sync_summary_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

