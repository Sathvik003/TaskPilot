-- Rollback of 002_cloud_jobs.sql (disposable test databases only).
DROP TABLE IF EXISTS cloud_files;
DROP TABLE IF EXISTS cloud_jobs;
DELETE FROM schema_migrations WHERE version = '002_cloud_jobs';
