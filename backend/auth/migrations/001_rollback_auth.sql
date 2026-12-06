-- TaskPilot Phase 1B: Rollback Script for Auth Tables ONLY
-- NEVER execute against production without verified snapshots; affects auth tables only.

DROP TABLE IF EXISTS user_preferences CASCADE;
DROP TABLE IF EXISTS auth_audit_events CASCADE;
DROP TABLE IF EXISTS auth_sessions CASCADE;
DROP TABLE IF EXISTS desktop_auth_codes CASCADE;
DROP TABLE IF EXISTS oauth_onboarding_tokens CASCADE;
DROP TABLE IF EXISTS oauth_transactions CASCADE;
DROP TABLE IF EXISTS otp_rate_events CASCADE;
DROP TABLE IF EXISTS email_otp_challenges CASCADE;
DROP TABLE IF EXISTS auth_identities CASCADE;
DROP TABLE IF EXISTS users CASCADE;
-- Idempotent: safe to run even if 001 was never applied (schema_migrations absent).
DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        DELETE FROM schema_migrations WHERE version = '001_initial_auth';
    END IF;
END $$;

