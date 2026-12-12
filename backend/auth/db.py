"""
TaskPilot Cloud Authentication Database & Migration Layer
---------------------------------------------------------
Provides:
- Idempotent PostgreSQL forward/rollback migration runner (001_initial_auth.sql)
- PostgresAuthRepository backed by psycopg + psycopg_pool for production & disposable Postgres tests
- SQLiteAuthRepository implementing the identical repository contract for fast offline unit tests
  (strictly isolated from production organizer/converter SQLite databases)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Protocol

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _to_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _parse_iso(val: Any) -> Optional[datetime]:
    if val is None or isinstance(val, datetime):
        if isinstance(val, datetime) and val.tzinfo is None:
            return val.replace(tzinfo=timezone.utc)
        return val
    dt = datetime.fromisoformat(str(val))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class DuplicateAccountError(ValueError):
    """Raised on unique constraint conflicts (e.g. duplicate email or identity)."""


class AuthRepository(Protocol):
    def apply_migrations(self) -> List[str]: ...
    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]: ...
    def get_user_by_email(self, email_normalized: str) -> Optional[Dict[str, Any]]: ...
    def get_user_by_identity(self, provider: str, provider_subject: str) -> Optional[Dict[str, Any]]: ...
    def create_user_with_identity(
        self,
        *,
        email: str,
        email_normalized: str,
        full_name: str,
        phone_number: Optional[str],
        avatar_url: Optional[str],
        terms_version: str,
        privacy_version: str,
        provider: str,
        provider_subject: str,
        email_verified: bool,
        now: datetime,
    ) -> Dict[str, Any]: ...
    def upsert_identity_link(
        self,
        *,
        user_id: str,
        provider: str,
        provider_subject: str,
        provider_email: str,
        email_verified: bool,
        now: datetime,
    ) -> None: ...
    def create_otp_challenge(
        self,
        *,
        challenge_id: str,
        email_normalized: str,
        purpose: str,
        otp_hmac: str,
        salt: str,
        pending_profile: Optional[Dict[str, Any]],
        max_attempts: int,
        expires_at: datetime,
        request_ip: Optional[str],
        now: datetime,
    ) -> None: ...
    def verify_and_consume_otp(
        self,
        *,
        email_normalized: str,
        purpose: str,
        now: datetime,
        verify_fn: Any,
    ) -> Dict[str, Any]: ...
    def record_rate_event(self, *, bucket_key: str, now: datetime) -> None: ...
    def count_rate_events_since(self, *, bucket_key: str, since: datetime) -> int: ...
    def get_latest_rate_event_time(self, *, bucket_key: str) -> Optional[datetime]: ...
    def save_oauth_transaction(
        self,
        *,
        state: str,
        nonce: str,
        code_verifier_enc: str,
        platform: str,
        desktop_redirect_uri: Optional[str],
        desktop_code_challenge: Optional[str],
        expires_at: datetime,
        now: datetime,
    ) -> None: ...
    def consume_oauth_transaction(
        self, *, state: str, now: datetime, platform: Optional[str] = None
    ) -> Optional[Dict[str, Any]]: ...
    def create_onboarding_token(
        self,
        *,
        token_hash: str,
        provider: str,
        provider_subject: str,
        email: str,
        email_normalized: str,
        full_name: str,
        avatar_url: Optional[str],
        email_verified: bool,
        platform: str,
        desktop_code_challenge: Optional[str],
        desktop_redirect_uri: Optional[str],
        expires_at: datetime,
        now: datetime,
    ) -> None: ...
    def consume_onboarding_token(self, *, token_hash: str, now: datetime) -> Optional[Dict[str, Any]]: ...
    def create_desktop_auth_code(
        self,
        *,
        code_hash: str,
        user_id: str,
        code_challenge: str,
        expires_at: datetime,
        now: datetime,
    ) -> None: ...
    def consume_desktop_auth_code(self, *, code_hash: str, now: datetime) -> Optional[Dict[str, Any]]: ...
    def create_session(
        self,
        *,
        session_id: str,
        user_id: str,
        platform: str,
        token_hash: str,
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        idle_expires_at: datetime,
        max_expires_at: datetime,
        now: datetime,
    ) -> Dict[str, Any]: ...
    def get_session_by_token_hash(self, token_hash: str) -> Optional[Dict[str, Any]]: ...
    def get_session_by_id(self, session_id: str) -> Optional[Dict[str, Any]]: ...
    def touch_session(self, *, session_id: str, now: datetime, new_idle_expires_at: datetime) -> None: ...
    def rotate_session_token(
        self,
        *,
        session_id: str,
        old_token_hash: str,
        new_token_hash: str,
        now: datetime,
        new_idle_expires_at: datetime,
    ) -> bool: ...
    def revoke_session(self, *, session_id: str, user_id: str, now: datetime) -> bool: ...
    def revoke_all_user_sessions(self, *, user_id: str, now: datetime) -> int: ...
    def list_user_sessions(self, user_id: str) -> List[Dict[str, Any]]: ...
    def get_preferences(self, user_id: str) -> Optional[Dict[str, Any]]: ...
    def log_audit_event(
        self,
        *,
        user_id: Optional[str],
        event_type: str,
        platform: str,
        ip_address: Optional[str],
        metadata: Optional[Dict[str, Any]],
        now: datetime,
    ) -> None: ...
    def close(self) -> None: ...


def pool_sizes() -> tuple:
    """(min, max) connections per PostgreSQL pool. The service holds two pools (auth and
    cloud jobs). TASKPILOT_DB_POOL_MIN_SIZE=0 lets idle connections close (after psycopg's
    10-minute max_idle), so a scale-to-zero database such as Neon Free can suspend."""
    def read(name: str, default: int, minimum: int) -> int:
        raw = (os.getenv(name) or "").strip()
        try:
            return max(minimum, int(raw)) if raw else default
        except ValueError:
            return default

    min_size = read("TASKPILOT_DB_POOL_MIN_SIZE", 1, 0)
    max_size = max(1, min_size, read("TASKPILOT_DB_POOL_MAX_SIZE", 8, 1))
    return min_size, max_size


class PostgresAuthRepository:
    """PostgreSQL implementation backed by psycopg ConnectionPool."""

    def __init__(self, database_url: str, min_size: Optional[int] = None, max_size: Optional[int] = None) -> None:
        if min_size is None or max_size is None:
            env_min, env_max = pool_sizes()
            min_size = env_min if min_size is None else min_size
            max_size = env_max if max_size is None else max_size
        self._database_url = database_url
        self._pool = ConnectionPool(
            conninfo=database_url,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row},
            open=True,
        )

    def close(self) -> None:
        self._pool.close()

    def apply_migrations(self) -> List[str]:
        migration_file = MIGRATIONS_DIR / "001_initial_auth.sql"
        sql_text = migration_file.read_text(encoding="utf-8")
        applied: List[str] = []
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql_text)
                existing = conn.execute(
                    "SELECT version FROM schema_migrations WHERE version = %s",
                    ("001_initial_auth",),
                ).fetchone()
                if not existing:
                    conn.execute(
                        "INSERT INTO schema_migrations (version) VALUES (%s)",
                        ("001_initial_auth",),
                    )
                    applied.append("001_initial_auth")
        return applied

    def run_rollback_001_for_testing(self) -> None:
        """Executes rollback SQL strictly on disposable test databases."""
        rollback_file = MIGRATIONS_DIR / "001_rollback_auth.sql"
        sql_text = rollback_file.read_text(encoding="utf-8")
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql_text)

    @staticmethod
    def _normalize_user_row(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        out = dict(row)
        out["id"] = str(out["id"])
        return out

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
            return self._normalize_user_row(row)

    def get_user_by_email(self, email_normalized: str) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE email_normalized = %s",
                (email_normalized,),
            ).fetchone()
            return self._normalize_user_row(row)

    def get_user_by_identity(self, provider: str, provider_subject: str) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT u.* FROM users u
                JOIN auth_identities ai ON ai.user_id = u.id
                WHERE ai.provider = %s AND ai.provider_subject = %s
                """,
                (provider, provider_subject),
            ).fetchone()
            return self._normalize_user_row(row)

    def create_user_with_identity(
        self,
        *,
        email: str,
        email_normalized: str,
        full_name: str,
        phone_number: Optional[str],
        avatar_url: Optional[str],
        terms_version: str,
        privacy_version: str,
        provider: str,
        provider_subject: str,
        email_verified: bool,
        now: datetime,
    ) -> Dict[str, Any]:
        user_id = str(uuid.uuid4())
        identity_id = str(uuid.uuid4())
        try:
            with self._pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(
                        """
                        INSERT INTO users (
                            id, email, email_normalized, full_name, phone_number, avatar_url,
                            email_verified_at, terms_version, terms_accepted_at,
                            privacy_version, privacy_accepted_at, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING *
                        """,
                        (
                            user_id,
                            email,
                            email_normalized,
                            full_name,
                            phone_number,
                            avatar_url,
                            now,
                            terms_version,
                            now,
                            privacy_version,
                            now,
                            now,
                            now,
                        ),
                    ).fetchone()
                    conn.execute(
                        """
                        INSERT INTO auth_identities (
                            id, user_id, provider, provider_subject, provider_email,
                            email_verified, last_login_at, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            identity_id,
                            user_id,
                            provider,
                            provider_subject,
                            email_normalized,
                            email_verified,
                            now,
                            now,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO user_preferences (user_id, updated_at) VALUES (%s, %s)",
                        (user_id, now),
                    )
                    return self._normalize_user_row(row)  # type: ignore[return-value]
        except psycopg.errors.UniqueViolation as exc:
            raise DuplicateAccountError("An account with this email or identity already exists.") from exc

    def upsert_identity_link(
        self,
        *,
        user_id: str,
        provider: str,
        provider_subject: str,
        provider_email: str,
        email_verified: bool,
        now: datetime,
    ) -> None:
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO auth_identities (
                        id, user_id, provider, provider_subject, provider_email,
                        email_verified, last_login_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (provider, provider_subject) DO UPDATE SET
                        last_login_at = EXCLUDED.last_login_at,
                        provider_email = EXCLUDED.provider_email,
                        email_verified = auth_identities.email_verified OR EXCLUDED.email_verified
                    """,
                    (
                        str(uuid.uuid4()),
                        user_id,
                        provider,
                        provider_subject,
                        provider_email,
                        email_verified,
                        now,
                        now,
                    ),
                )

    def create_otp_challenge(
        self,
        *,
        challenge_id: str,
        email_normalized: str,
        purpose: str,
        otp_hmac: str,
        salt: str,
        pending_profile: Optional[Dict[str, Any]],
        max_attempts: int,
        expires_at: datetime,
        request_ip: Optional[str],
        now: datetime,
    ) -> None:
        payload = json.dumps(pending_profile) if pending_profile is not None else None
        with self._pool.connection() as conn:
            with conn.transaction():
                # Invalidate any prior unconsumed challenge for same email + purpose
                conn.execute(
                    """
                    UPDATE email_otp_challenges
                    SET consumed_at = %s
                    WHERE email_normalized = %s AND purpose = %s AND consumed_at IS NULL
                    """,
                    (now, email_normalized, purpose),
                )
                conn.execute(
                    """
                    INSERT INTO email_otp_challenges (
                        id, email_normalized, purpose, otp_hmac, salt, pending_profile_json,
                        attempts, max_attempts, expires_at, request_ip, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, 0, %s, %s, %s, %s)
                    """,
                    (
                        challenge_id,
                        email_normalized,
                        purpose,
                        otp_hmac,
                        salt,
                        payload,
                        max_attempts,
                        expires_at,
                        request_ip,
                        now,
                    ),
                )

    def verify_and_consume_otp(
        self,
        *,
        email_normalized: str,
        purpose: str,
        now: datetime,
        verify_fn: Any,
    ) -> Dict[str, Any]:
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    SELECT * FROM email_otp_challenges
                    WHERE email_normalized = %s AND purpose = %s AND consumed_at IS NULL
                    ORDER BY created_at DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (email_normalized, purpose),
                ).fetchone()
                if not row:
                    return {"status": "missing"}
                expires_at = _parse_iso(row["expires_at"])
                if expires_at is not None and expires_at <= now:
                    conn.execute(
                        "UPDATE email_otp_challenges SET consumed_at = %s WHERE id = %s AND consumed_at IS NULL",
                        (now, row["id"]),
                    )
                    return {"status": "expired"}
                if int(row["attempts"]) >= int(row["max_attempts"]):
                    conn.execute(
                        "UPDATE email_otp_challenges SET consumed_at = %s WHERE id = %s AND consumed_at IS NULL",
                        (now, row["id"]),
                    )
                    return {"status": "locked"}

                is_match = bool(verify_fn(str(row["id"]), str(row["salt"]), str(row["otp_hmac"])))
                if not is_match:
                    new_attempts = int(row["attempts"]) + 1
                    locked = new_attempts >= int(row["max_attempts"])
                    conn.execute(
                        """
                        UPDATE email_otp_challenges
                        SET attempts = %s,
                            consumed_at = CASE WHEN %s THEN %s ELSE consumed_at END
                        WHERE id = %s AND consumed_at IS NULL
                        """,
                        (new_attempts, locked, now, row["id"]),
                    )
                    return {
                        "status": "locked" if locked else "invalid",
                        "attempts": new_attempts,
                        "max_attempts": int(row["max_attempts"]),
                    }

                consumed = conn.execute(
                    """
                    UPDATE email_otp_challenges
                    SET consumed_at = %s
                    WHERE id = %s AND consumed_at IS NULL AND expires_at > %s AND attempts < max_attempts
                    RETURNING *
                    """,
                    (now, row["id"], now),
                ).fetchone()
                if not consumed:
                    return {"status": "missing"}
                return {
                    "status": "ok",
                    "challenge_id": str(consumed["id"]),
                    "pending_profile": consumed.get("pending_profile_json"),
                }

    def record_rate_event(self, *, bucket_key: str, now: datetime) -> None:
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO otp_rate_events (bucket_key, created_at) VALUES (%s, %s)",
                    (bucket_key, now),
                )

    def count_rate_events_since(self, *, bucket_key: str, since: datetime) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM otp_rate_events WHERE bucket_key = %s AND created_at >= %s",
                (bucket_key, since),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_latest_rate_event_time(self, *, bucket_key: str) -> Optional[datetime]:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT created_at FROM otp_rate_events WHERE bucket_key = %s ORDER BY created_at DESC LIMIT 1",
                (bucket_key,),
            ).fetchone()
            return _parse_iso(row["created_at"]) if row else None

    def save_oauth_transaction(
        self,
        *,
        state: str,
        nonce: str,
        code_verifier_enc: str,
        platform: str,
        desktop_redirect_uri: Optional[str],
        desktop_code_challenge: Optional[str],
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO oauth_transactions (
                        state, nonce, code_verifier_enc, platform, desktop_redirect_uri,
                        desktop_code_challenge, expires_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        state,
                        nonce,
                        code_verifier_enc,
                        platform,
                        desktop_redirect_uri,
                        desktop_code_challenge,
                        expires_at,
                        now,
                    ),
                )

    def consume_oauth_transaction(
        self, *, state: str, now: datetime, platform: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        # platform, when given, restricts consumption to transactions of that platform
        # (so a desktop-only abort can never consume a web sign-in transaction).
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    UPDATE oauth_transactions
                    SET consumed_at = %s
                    WHERE state = %s AND consumed_at IS NULL AND expires_at > %s
                      AND (%s::text IS NULL OR platform = %s::text)
                    RETURNING *
                    """,
                    (now, state, now, platform, platform),
                ).fetchone()
                return dict(row) if row else None

    def create_onboarding_token(
        self,
        *,
        token_hash: str,
        provider: str,
        provider_subject: str,
        email: str,
        email_normalized: str,
        full_name: str,
        avatar_url: Optional[str],
        email_verified: bool,
        platform: str,
        desktop_code_challenge: Optional[str],
        desktop_redirect_uri: Optional[str],
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO oauth_onboarding_tokens (
                        token_hash, provider, provider_subject, email, email_normalized,
                        full_name, avatar_url, email_verified, platform,
                        desktop_code_challenge, desktop_redirect_uri, expires_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        token_hash,
                        provider,
                        provider_subject,
                        email,
                        email_normalized,
                        full_name,
                        avatar_url,
                        email_verified,
                        platform,
                        desktop_code_challenge,
                        desktop_redirect_uri,
                        expires_at,
                        now,
                    ),
                )

    def consume_onboarding_token(self, *, token_hash: str, now: datetime) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    UPDATE oauth_onboarding_tokens
                    SET consumed_at = %s
                    WHERE token_hash = %s AND consumed_at IS NULL AND expires_at > %s
                    RETURNING *
                    """,
                    (now, token_hash, now),
                ).fetchone()
                return dict(row) if row else None

    def create_desktop_auth_code(
        self,
        *,
        code_hash: str,
        user_id: str,
        code_challenge: str,
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO desktop_auth_codes (
                        code_hash, user_id, code_challenge, expires_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (code_hash, user_id, code_challenge, expires_at, now),
                )

    def consume_desktop_auth_code(self, *, code_hash: str, now: datetime) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    UPDATE desktop_auth_codes
                    SET consumed_at = %s
                    WHERE code_hash = %s AND consumed_at IS NULL AND expires_at > %s
                    RETURNING *
                    """,
                    (now, code_hash, now),
                ).fetchone()
                if not row:
                    return None
                out = dict(row)
                out["user_id"] = str(out["user_id"])
                return out

    def create_session(
        self,
        *,
        session_id: str,
        user_id: str,
        platform: str,
        token_hash: str,
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        idle_expires_at: datetime,
        max_expires_at: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    INSERT INTO auth_sessions (
                        id, user_id, platform, token_hash, device_label, user_agent,
                        ip_address, created_at, last_seen_at, idle_expires_at, max_expires_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        session_id,
                        user_id,
                        platform,
                        token_hash,
                        device_label,
                        user_agent,
                        ip_address,
                        now,
                        now,
                        idle_expires_at,
                        max_expires_at,
                    ),
                ).fetchone()
                out = dict(row)
                out["id"] = str(out["id"])
                out["user_id"] = str(out["user_id"])
                return out

    def get_session_by_id(self, session_id: str) -> Optional[Dict[str, Any]]:
        try:
            uuid.UUID(str(session_id))
        except (ValueError, TypeError):
            return None
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM auth_sessions WHERE id = %s",
                (str(session_id),),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["id"] = str(out["id"])
            out["user_id"] = str(out["user_id"])
            return out

    def get_session_by_token_hash(self, token_hash: str) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM auth_sessions WHERE token_hash = %s",
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["id"] = str(out["id"])
            out["user_id"] = str(out["user_id"])
            return out

    def touch_session(self, *, session_id: str, now: datetime, new_idle_expires_at: datetime) -> None:
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE auth_sessions
                    SET last_seen_at = %s, idle_expires_at = %s
                    WHERE id = %s AND revoked_at IS NULL
                    """,
                    (now, new_idle_expires_at, session_id),
                )

    def rotate_session_token(
        self,
        *,
        session_id: str,
        old_token_hash: str,
        new_token_hash: str,
        now: datetime,
        new_idle_expires_at: datetime,
    ) -> bool:
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    UPDATE auth_sessions
                    SET token_hash = %s, last_seen_at = %s, idle_expires_at = %s
                    WHERE id = %s AND token_hash = %s AND revoked_at IS NULL
                      AND idle_expires_at > %s AND max_expires_at > %s
                    RETURNING id
                    """,
                    (new_token_hash, now, new_idle_expires_at, session_id, old_token_hash, now, now),
                ).fetchone()
                return row is not None

    def revoke_session(self, *, session_id: str, user_id: str, now: datetime) -> bool:
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    UPDATE auth_sessions
                    SET revoked_at = %s
                    WHERE id = %s AND user_id = %s AND revoked_at IS NULL
                    RETURNING id
                    """,
                    (now, session_id, user_id),
                ).fetchone()
                return row is not None

    def revoke_all_user_sessions(self, *, user_id: str, now: datetime) -> int:
        with self._pool.connection() as conn:
            with conn.transaction():
                rows = conn.execute(
                    """
                    UPDATE auth_sessions
                    SET revoked_at = %s
                    WHERE user_id = %s AND revoked_at IS NULL
                    RETURNING id
                    """,
                    (now, user_id),
                ).fetchall()
                return len(rows)

    def list_user_sessions(self, user_id: str) -> List[Dict[str, Any]]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, platform, device_label, created_at, last_seen_at,
                       idle_expires_at, max_expires_at, revoked_at
                FROM auth_sessions
                WHERE user_id = %s
                ORDER BY created_at DESC
                """,
                (user_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["id"] = str(d["id"])
                d["user_id"] = str(d["user_id"])
                out.append(d)
            return out

    def get_preferences(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM user_preferences WHERE user_id = %s",
                (user_id,),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["user_id"] = str(out["user_id"])
            return out

    def log_audit_event(
        self,
        *,
        user_id: Optional[str],
        event_type: str,
        platform: str,
        ip_address: Optional[str],
        metadata: Optional[Dict[str, Any]],
        now: datetime,
    ) -> None:
        payload = json.dumps(metadata or {})
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO auth_audit_events (
                        user_id, event_type, platform, ip_address, metadata_json, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s)
                    """,
                    (user_id, event_type, platform, ip_address, payload, now),
                )


class SQLiteAuthRepository:
    """
    SQLite test/dev fallback implementing the identical AuthRepository contract.
    Used ONLY for fast local unit tests or dev mode when DATABASE_URL is unset;
    never points to production organizer/conversion SQLite databases.
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def apply_migrations(self) -> List[str]:
        with self._tx() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL,
                    email_normalized TEXT NOT NULL UNIQUE,
                    full_name TEXT NOT NULL,
                    phone_number TEXT NULL,
                    avatar_url TEXT NULL,
                    bio TEXT NOT NULL DEFAULT '',
                    email_verified_at TEXT NOT NULL,
                    terms_version TEXT NOT NULL,
                    terms_accepted_at TEXT NOT NULL,
                    privacy_version TEXT NOT NULL,
                    privacy_accepted_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_identities (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    provider_subject TEXT NOT NULL,
                    provider_email TEXT NOT NULL,
                    email_verified INTEGER NOT NULL DEFAULT 0,
                    last_login_at TEXT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (provider, provider_subject)
                );
                CREATE TABLE IF NOT EXISTS email_otp_challenges (
                    id TEXT PRIMARY KEY,
                    email_normalized TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    otp_hmac TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    pending_profile_json TEXT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT NULL,
                    request_ip TEXT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS otp_rate_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bucket_key TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS oauth_transactions (
                    state TEXT PRIMARY KEY,
                    nonce TEXT NOT NULL,
                    code_verifier_enc TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    desktop_redirect_uri TEXT NULL,
                    desktop_code_challenge TEXT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS oauth_onboarding_tokens (
                    token_hash TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    provider_subject TEXT NOT NULL,
                    email TEXT NOT NULL,
                    email_normalized TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    avatar_url TEXT NULL,
                    email_verified INTEGER NOT NULL,
                    platform TEXT NOT NULL,
                    desktop_code_challenge TEXT NULL,
                    desktop_redirect_uri TEXT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS desktop_auth_codes (
                    code_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    code_challenge TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    device_label TEXT NULL,
                    user_agent TEXT NULL,
                    ip_address TEXT NULL,
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    idle_expires_at TEXT NOT NULL,
                    max_expires_at TEXT NOT NULL,
                    revoked_at TEXT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NULL,
                    event_type TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    ip_address TEXT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    reduced_motion INTEGER NOT NULL DEFAULT 0,
                    default_nav TEXT NOT NULL DEFAULT 'dashboard',
                    converter_shortcut TEXT NOT NULL DEFAULT 'Ctrl+Shift+Space',
                    sync_summary_enabled INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                """
            )
            cur = conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?",
                ("001_initial_auth",),
            ).fetchone()
            if not cur:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    ("001_initial_auth", _to_iso(datetime.now(timezone.utc))),
                )
                return ["001_initial_auth"]
        return []

    @staticmethod
    def _row_to_user(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        d = dict(row)
        for ts_col in (
            "email_verified_at",
            "terms_accepted_at",
            "privacy_accepted_at",
            "created_at",
            "updated_at",
        ):
            d[ts_col] = _parse_iso(d[ts_col])
        return d

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row)

    def get_user_by_email(self, email_normalized: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE email_normalized = ?",
                (email_normalized,),
            ).fetchone()
            return self._row_to_user(row)

    def get_user_by_identity(self, provider: str, provider_subject: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT u.* FROM users u
                JOIN auth_identities ai ON ai.user_id = u.id
                WHERE ai.provider = ? AND ai.provider_subject = ?
                """,
                (provider, provider_subject),
            ).fetchone()
            return self._row_to_user(row)

    def create_user_with_identity(
        self,
        *,
        email: str,
        email_normalized: str,
        full_name: str,
        phone_number: Optional[str],
        avatar_url: Optional[str],
        terms_version: str,
        privacy_version: str,
        provider: str,
        provider_subject: str,
        email_verified: bool,
        now: datetime,
    ) -> Dict[str, Any]:
        user_id = str(uuid.uuid4())
        identity_id = str(uuid.uuid4())
        now_s = _to_iso(now)
        try:
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO users (
                        id, email, email_normalized, full_name, phone_number, avatar_url,
                        email_verified_at, terms_version, terms_accepted_at,
                        privacy_version, privacy_accepted_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        email,
                        email_normalized,
                        full_name,
                        phone_number,
                        avatar_url,
                        now_s,
                        terms_version,
                        now_s,
                        privacy_version,
                        now_s,
                        now_s,
                        now_s,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO auth_identities (
                        id, user_id, provider, provider_subject, provider_email,
                        email_verified, last_login_at, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        identity_id,
                        user_id,
                        provider,
                        provider_subject,
                        email_normalized,
                        1 if email_verified else 0,
                        now_s,
                        now_s,
                    ),
                )
                conn.execute(
                    "INSERT INTO user_preferences (user_id, updated_at) VALUES (?, ?)",
                    (user_id, now_s),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                return self._row_to_user(row)  # type: ignore[return-value]
        except sqlite3.IntegrityError as exc:
            raise DuplicateAccountError("An account with this email or identity already exists.") from exc

    def upsert_identity_link(
        self,
        *,
        user_id: str,
        provider: str,
        provider_subject: str,
        provider_email: str,
        email_verified: bool,
        now: datetime,
    ) -> None:
        now_s = _to_iso(now)
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT id FROM auth_identities WHERE provider = ? AND provider_subject = ?",
                (provider, provider_subject),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE auth_identities
                    SET last_login_at = ?, provider_email = ?,
                        email_verified = CASE WHEN ? = 1 THEN 1 ELSE email_verified END
                    WHERE id = ?
                    """,
                    (now_s, provider_email, 1 if email_verified else 0, existing["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO auth_identities (
                        id, user_id, provider, provider_subject, provider_email,
                        email_verified, last_login_at, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        user_id,
                        provider,
                        provider_subject,
                        provider_email,
                        1 if email_verified else 0,
                        now_s,
                        now_s,
                    ),
                )

    def create_otp_challenge(
        self,
        *,
        challenge_id: str,
        email_normalized: str,
        purpose: str,
        otp_hmac: str,
        salt: str,
        pending_profile: Optional[Dict[str, Any]],
        max_attempts: int,
        expires_at: datetime,
        request_ip: Optional[str],
        now: datetime,
    ) -> None:
        now_s = _to_iso(now)
        exp_s = _to_iso(expires_at)
        payload = json.dumps(pending_profile) if pending_profile is not None else None
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE email_otp_challenges
                SET consumed_at = ?
                WHERE email_normalized = ? AND purpose = ? AND consumed_at IS NULL
                """,
                (now_s, email_normalized, purpose),
            )
            conn.execute(
                """
                INSERT INTO email_otp_challenges (
                    id, email_normalized, purpose, otp_hmac, salt, pending_profile_json,
                    attempts, max_attempts, expires_at, request_ip, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    challenge_id,
                    email_normalized,
                    purpose,
                    otp_hmac,
                    salt,
                    payload,
                    max_attempts,
                    exp_s,
                    request_ip,
                    now_s,
                ),
            )

    def verify_and_consume_otp(
        self,
        *,
        email_normalized: str,
        purpose: str,
        now: datetime,
        verify_fn: Any,
    ) -> Dict[str, Any]:
        now_s = _to_iso(now)
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT * FROM email_otp_challenges
                WHERE email_normalized = ? AND purpose = ? AND consumed_at IS NULL
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (email_normalized, purpose),
            ).fetchone()
            if not row:
                return {"status": "missing"}
            expires_at = _parse_iso(row["expires_at"])
            if expires_at is not None and expires_at <= now:
                conn.execute(
                    "UPDATE email_otp_challenges SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
                    (now_s, row["id"]),
                )
                return {"status": "expired"}
            if int(row["attempts"]) >= int(row["max_attempts"]):
                conn.execute(
                    "UPDATE email_otp_challenges SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
                    (now_s, row["id"]),
                )
                return {"status": "locked"}

            is_match = bool(verify_fn(str(row["id"]), str(row["salt"]), str(row["otp_hmac"])))
            if not is_match:
                new_attempts = int(row["attempts"]) + 1
                locked = new_attempts >= int(row["max_attempts"])
                conn.execute(
                    """
                    UPDATE email_otp_challenges
                    SET attempts = ?,
                        consumed_at = CASE WHEN ? = 1 THEN ? ELSE consumed_at END
                    WHERE id = ? AND consumed_at IS NULL
                    """,
                    (new_attempts, 1 if locked else 0, now_s, row["id"]),
                )
                return {
                    "status": "locked" if locked else "invalid",
                    "attempts": new_attempts,
                    "max_attempts": int(row["max_attempts"]),
                }

            cur = conn.execute(
                """
                UPDATE email_otp_challenges
                SET consumed_at = ?
                WHERE id = ? AND consumed_at IS NULL AND attempts < max_attempts
                """,
                (now_s, row["id"]),
            )
            if cur.rowcount != 1:
                return {"status": "missing"}
            pending = json.loads(row["pending_profile_json"]) if row["pending_profile_json"] else None
            return {
                "status": "ok",
                "challenge_id": str(row["id"]),
                "pending_profile": pending,
            }

    def record_rate_event(self, *, bucket_key: str, now: datetime) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO otp_rate_events (bucket_key, created_at) VALUES (?, ?)",
                (bucket_key, _to_iso(now)),
            )

    def count_rate_events_since(self, *, bucket_key: str, since: datetime) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM otp_rate_events WHERE bucket_key = ? AND created_at >= ?",
                (bucket_key, _to_iso(since)),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_latest_rate_event_time(self, *, bucket_key: str) -> Optional[datetime]:
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at FROM otp_rate_events WHERE bucket_key = ? ORDER BY id DESC LIMIT 1",
                (bucket_key,),
            ).fetchone()
            return _parse_iso(row["created_at"]) if row else None

    def save_oauth_transaction(
        self,
        *,
        state: str,
        nonce: str,
        code_verifier_enc: str,
        platform: str,
        desktop_redirect_uri: Optional[str],
        desktop_code_challenge: Optional[str],
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO oauth_transactions (
                    state, nonce, code_verifier_enc, platform, desktop_redirect_uri,
                    desktop_code_challenge, expires_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state,
                    nonce,
                    code_verifier_enc,
                    platform,
                    desktop_redirect_uri,
                    desktop_code_challenge,
                    _to_iso(expires_at),
                    _to_iso(now),
                ),
            )

    def consume_oauth_transaction(
        self, *, state: str, now: datetime, platform: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM oauth_transactions WHERE state = ? AND consumed_at IS NULL",
                (state,),
            ).fetchone()
            if not row:
                return None
            if platform is not None and row["platform"] != platform:
                return None
            exp = _parse_iso(row["expires_at"])
            if exp is not None and exp <= now:
                return None
            cur = conn.execute(
                "UPDATE oauth_transactions SET consumed_at = ? WHERE state = ? AND consumed_at IS NULL",
                (_to_iso(now), state),
            )
            if cur.rowcount != 1:
                return None
            return dict(row)

    def create_onboarding_token(
        self,
        *,
        token_hash: str,
        provider: str,
        provider_subject: str,
        email: str,
        email_normalized: str,
        full_name: str,
        avatar_url: Optional[str],
        email_verified: bool,
        platform: str,
        desktop_code_challenge: Optional[str],
        desktop_redirect_uri: Optional[str],
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO oauth_onboarding_tokens (
                    token_hash, provider, provider_subject, email, email_normalized,
                    full_name, avatar_url, email_verified, platform,
                    desktop_code_challenge, desktop_redirect_uri, expires_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    token_hash,
                    provider,
                    provider_subject,
                    email,
                    email_normalized,
                    full_name,
                    avatar_url,
                    1 if email_verified else 0,
                    platform,
                    desktop_code_challenge,
                    desktop_redirect_uri,
                    _to_iso(expires_at),
                    _to_iso(now),
                ),
            )

    def consume_onboarding_token(self, *, token_hash: str, now: datetime) -> Optional[Dict[str, Any]]:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM oauth_onboarding_tokens WHERE token_hash = ? AND consumed_at IS NULL",
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            exp = _parse_iso(row["expires_at"])
            if exp is not None and exp <= now:
                return None
            cur = conn.execute(
                "UPDATE oauth_onboarding_tokens SET consumed_at = ? WHERE token_hash = ? AND consumed_at IS NULL",
                (_to_iso(now), token_hash),
            )
            if cur.rowcount != 1:
                return None
            d = dict(row)
            d["email_verified"] = bool(d["email_verified"])
            return d

    def create_desktop_auth_code(
        self,
        *,
        code_hash: str,
        user_id: str,
        code_challenge: str,
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO desktop_auth_codes (
                    code_hash, user_id, code_challenge, expires_at, created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (code_hash, user_id, code_challenge, _to_iso(expires_at), _to_iso(now)),
            )

    def consume_desktop_auth_code(self, *, code_hash: str, now: datetime) -> Optional[Dict[str, Any]]:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM desktop_auth_codes WHERE code_hash = ? AND consumed_at IS NULL",
                (code_hash,),
            ).fetchone()
            if not row:
                return None
            exp = _parse_iso(row["expires_at"])
            if exp is not None and exp <= now:
                return None
            cur = conn.execute(
                "UPDATE desktop_auth_codes SET consumed_at = ? WHERE code_hash = ? AND consumed_at IS NULL",
                (_to_iso(now), code_hash),
            )
            if cur.rowcount != 1:
                return None
            return dict(row)

    @staticmethod
    def _row_to_session(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        d = dict(row)
        for col in ("created_at", "last_seen_at", "idle_expires_at", "max_expires_at", "revoked_at"):
            if col in d:
                d[col] = _parse_iso(d[col])
        return d

    def create_session(
        self,
        *,
        session_id: str,
        user_id: str,
        platform: str,
        token_hash: str,
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        idle_expires_at: datetime,
        max_expires_at: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        now_s = _to_iso(now)
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO auth_sessions (
                    id, user_id, platform, token_hash, device_label, user_agent,
                    ip_address, created_at, last_seen_at, idle_expires_at, max_expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    user_id,
                    platform,
                    token_hash,
                    device_label,
                    user_agent,
                    ip_address,
                    now_s,
                    now_s,
                    _to_iso(idle_expires_at),
                    _to_iso(max_expires_at),
                ),
            )
            row = conn.execute("SELECT * FROM auth_sessions WHERE id = ?", (session_id,)).fetchone()
            return self._row_to_session(row)  # type: ignore[return-value]

    def get_session_by_id(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM auth_sessions WHERE id = ?",
                (str(session_id),),
            ).fetchone()
            return self._row_to_session(row)

    def get_session_by_token_hash(self, token_hash: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM auth_sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
            return self._row_to_session(row)

    def touch_session(self, *, session_id: str, now: datetime, new_idle_expires_at: datetime) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE auth_sessions
                SET last_seen_at = ?, idle_expires_at = ?
                WHERE id = ? AND revoked_at IS NULL
                """,
                (_to_iso(now), _to_iso(new_idle_expires_at), session_id),
            )

    def rotate_session_token(
        self,
        *,
        session_id: str,
        old_token_hash: str,
        new_token_hash: str,
        now: datetime,
        new_idle_expires_at: datetime,
    ) -> bool:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT idle_expires_at, max_expires_at FROM auth_sessions WHERE id = ? AND token_hash = ? AND revoked_at IS NULL",
                (session_id, old_token_hash),
            ).fetchone()
            if not row:
                return False
            idle_exp = _parse_iso(row["idle_expires_at"])
            max_exp = _parse_iso(row["max_expires_at"])
            if (idle_exp and idle_exp <= now) or (max_exp and max_exp <= now):
                return False
            cur = conn.execute(
                """
                UPDATE auth_sessions
                SET token_hash = ?, last_seen_at = ?, idle_expires_at = ?
                WHERE id = ? AND token_hash = ? AND revoked_at IS NULL
                """,
                (new_token_hash, _to_iso(now), _to_iso(new_idle_expires_at), session_id, old_token_hash),
            )
            return cur.rowcount == 1

    def revoke_session(self, *, session_id: str, user_id: str, now: datetime) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                (_to_iso(now), session_id, user_id),
            )
            return cur.rowcount == 1

    def revoke_all_user_sessions(self, *, user_id: str, now: datetime) -> int:
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (_to_iso(now), user_id),
            )
            return cur.rowcount

    def list_user_sessions(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, user_id, platform, device_label, created_at, last_seen_at,
                       idle_expires_at, max_expires_at, revoked_at
                FROM auth_sessions
                WHERE user_id = ?
                ORDER BY created_at DESC
                """,
                (user_id,),
            ).fetchall()
            return [self._row_to_session(r) for r in rows if r is not None]  # type: ignore[misc]

    def get_preferences(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["reduced_motion"] = bool(d["reduced_motion"])
            d["sync_summary_enabled"] = bool(d["sync_summary_enabled"])
            d["updated_at"] = _parse_iso(d["updated_at"])
            return d

    def log_audit_event(
        self,
        *,
        user_id: Optional[str],
        event_type: str,
        platform: str,
        ip_address: Optional[str],
        metadata: Optional[Dict[str, Any]],
        now: datetime,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO auth_audit_events (
                    user_id, event_type, platform, ip_address, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, event_type, platform, ip_address, json.dumps(metadata or {}), _to_iso(now)),
            )

