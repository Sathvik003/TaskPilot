"""
Phase 2A: local SQLite data ownership.

- migrations: verified backup, then additive `user_id` columns (never destructive)
- identity:   which signed-in desktop user a local API request comes from (attribution only)
- ownership:  explicit, transactional claiming of legacy (user_id IS NULL) records
- routes:     /local-data/legacy summary and claim endpoints
"""
