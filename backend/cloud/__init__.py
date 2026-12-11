"""
Phase 3 — cloud (web) file processing.

Only mounted when the backend runs with TASKPILOT_RUNTIME_MODE=cloud. Browser users
upload explicitly selected files into a private, per-user, per-job temporary folder;
the cloud organizer (analysis + organized ZIP export) and converter work only on those
copies. Job metadata lives in PostgreSQL (SQLite in development); files expire and are
deleted automatically. Nothing here touches the desktop's local SQLite or filesystem.
"""
