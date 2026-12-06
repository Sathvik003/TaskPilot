"""
TaskPilot Cloud Authentication Configuration
--------------------------------------------
Loads environment-driven authentication settings safely without exposing secrets
or requiring production credentials during local mock-email development or tests.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=BACKEND_DIR / ".env")

_PLACEHOLDER_PREFIXES = ("CHANGE_ME", "YOUR_", "REPLACE_", "<")


def _is_placeholder(val: Optional[str]) -> bool:
    if not val:
        return True
    cleaned = val.strip()
    if not cleaned:
        return True
    upper = cleaned.upper()
    return any(upper.startswith(p) for p in _PLACEHOLDER_PREFIXES)


def _parse_bool(raw: Optional[str], default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_csv(raw: Optional[str], defaults: Tuple[str, ...]) -> Tuple[str, ...]:
    items: List[str] = list(defaults)
    if raw:
        for part in raw.split(","):
            cleaned = part.strip().rstrip("/")
            if cleaned and cleaned not in items:
                items.append(cleaned)
    return tuple(items)


def _parse_proxy_hops(raw: Optional[str]) -> int:
    if raw is None or not raw.strip():
        return 0
    value = int(raw.strip())
    if value < 0 or value > 5:
        raise ValueError("TASKPILOT_TRUSTED_PROXY_HOPS must be between 0 and 5.")
    return value


DEFAULT_DEV_ORIGINS: Tuple[str, ...] = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
)

DEFAULT_TRUSTED_HOSTS: Tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "::1",
    "[::1]",
    "testserver",
)


@dataclass(frozen=True)
class AuthSettings:
    """Validated runtime settings for TaskPilot Cloud & Auth services."""

    env: str
    runtime_mode: str
    database_url: Optional[str]
    sqlite_auth_db_path: Optional[str]
    email_mode: str
    resend_api_key: Optional[str]
    resend_from_email: Optional[str]
    google_client_id: Optional[str]
    google_client_secret: Optional[str]
    google_redirect_uri: str
    jwt_private_key_pem: Optional[str]
    jwt_public_key_pem: Optional[str]
    jwt_key_id: str
    otp_pepper: str
    csrf_secret: str
    oauth_state_secret: str
    cookie_name: str
    cookie_domain: Optional[str]
    cookie_secure: bool
    cookie_samesite: str
    cors_allowed_origins: Tuple[str, ...]
    trusted_hosts: Tuple[str, ...]
    web_app_base_url: str
    otp_ttl_seconds: int
    otp_max_attempts: int
    otp_cooldown_seconds: int
    otp_hourly_email_limit: int
    otp_ip_window_seconds: int
    otp_ip_window_limit: int
    web_session_idle_seconds: int
    web_session_max_seconds: int
    desktop_access_ttl_seconds: int
    desktop_refresh_ttl_seconds: int
    desktop_offline_lease_ttl_seconds: int
    onboarding_token_ttl_seconds: int
    oauth_tx_ttl_seconds: int
    desktop_code_ttl_seconds: int
    current_terms_version: str
    current_privacy_version: str
    web_max_file_bytes: int
    web_max_batch_bytes: int
    test_ephemeral_secrets: bool = field(default=False, repr=False)
    # Number of trusted reverse proxies in front of the API (0 = trust none,
    # ignore X-Forwarded-For). Must be confirmed for the real Render setup.
    trusted_proxy_hops: int = 0

    @property
    def is_production(self) -> bool:
        return self.env in ("production", "staging")

    def validate_for_startup(self) -> None:
        """Fail fast on missing secrets when running in staging or production."""
        if self.env not in ("development", "test", "staging", "production"):
            raise ValueError(f"Unsupported TASKPILOT_ENV: {self.env}")
        if self.runtime_mode not in ("desktop", "cloud"):
            raise ValueError(f"Unsupported TASKPILOT_RUNTIME_MODE: {self.runtime_mode}")
        if self.email_mode not in ("mock", "resend"):
            raise ValueError(f"Unsupported TASKPILOT_EMAIL_MODE: {self.email_mode}")

        if self.email_mode == "resend":
            if _is_placeholder(self.resend_api_key):
                raise RuntimeError("RESEND_API_KEY must be set when TASKPILOT_EMAIL_MODE=resend.")
            if _is_placeholder(self.resend_from_email):
                raise RuntimeError("RESEND_FROM_EMAIL must be set when TASKPILOT_EMAIL_MODE=resend.")

        if self.is_production:
            missing = []
            if _is_placeholder(self.database_url):
                missing.append("DATABASE_URL")
            if self.test_ephemeral_secrets:
                missing.extend(["TASKPILOT_OTP_PEPPER", "TASKPILOT_CSRF_SECRET"])
            if _is_placeholder(self.jwt_private_key_pem):
                missing.append("TASKPILOT_JWT_PRIVATE_KEY_PEM or TASKPILOT_JWT_PRIVATE_KEY_PATH")
            if self.email_mode != "resend":
                missing.append("TASKPILOT_EMAIL_MODE=resend")
            if not self.cookie_secure:
                missing.append("TASKPILOT_COOKIE_SECURE=true")
            if missing:
                raise RuntimeError(
                    "Missing required production auth configuration: " + ", ".join(missing)
                )

    def validate_google_configured(self) -> None:
        if _is_placeholder(self.google_client_id) or _is_placeholder(self.google_client_secret):
            raise RuntimeError(
                "Google OAuth credentials (GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET) are not configured."
            )


def _read_pem_from_env_or_path(pem_var: str, path_var: str) -> Optional[str]:
    raw_pem = os.getenv(pem_var)
    if raw_pem and not _is_placeholder(raw_pem):
        return raw_pem.replace("\\n", "\n").strip()
    raw_path = os.getenv(path_var)
    if raw_path and not _is_placeholder(raw_path):
        p = Path(raw_path.strip())
        if not p.is_file():
            raise RuntimeError(f"Configured key file path for {path_var} does not exist.")
        return p.read_text(encoding="utf-8").strip()
    return None


def load_auth_settings() -> AuthSettings:
    """Builds AuthSettings from current process environment."""
    env = (os.getenv("TASKPILOT_ENV") or "development").strip().lower()
    runtime_mode = (os.getenv("TASKPILOT_RUNTIME_MODE") or "desktop").strip().lower()
    email_mode = (os.getenv("TASKPILOT_EMAIL_MODE") or "mock").strip().lower()

    otp_pepper = os.getenv("TASKPILOT_OTP_PEPPER")
    csrf_secret = os.getenv("TASKPILOT_CSRF_SECRET")
    oauth_secret = os.getenv("TASKPILOT_OAUTH_STATE_SECRET")

    ephemeral = False
    if _is_placeholder(otp_pepper):
        otp_pepper = "dev-ephemeral-otp-pepper-do-not-use-in-prod"
        ephemeral = True
    if _is_placeholder(csrf_secret):
        csrf_secret = "dev-ephemeral-csrf-secret-do-not-use-in-prod"
        ephemeral = True
    if _is_placeholder(oauth_secret):
        oauth_secret = otp_pepper

    jwt_priv = _read_pem_from_env_or_path("TASKPILOT_JWT_PRIVATE_KEY_PEM", "TASKPILOT_JWT_PRIVATE_KEY_PATH")
    jwt_pub = _read_pem_from_env_or_path("TASKPILOT_JWT_PUBLIC_KEY_PEM", "TASKPILOT_JWT_PUBLIC_KEY_PATH")

    cookie_domain = (os.getenv("TASKPILOT_COOKIE_DOMAIN") or "").strip() or None
    default_secure = env in ("staging", "production")
    cookie_secure = _parse_bool(os.getenv("TASKPILOT_COOKIE_SECURE"), default_secure)

    origins = _parse_csv(os.getenv("CORS_ALLOWED_ORIGINS"), DEFAULT_DEV_ORIGINS)
    hosts = _parse_csv(os.getenv("TRUSTED_HOSTS"), DEFAULT_TRUSTED_HOSTS)

    db_url = (os.getenv("DATABASE_URL") or "").strip() or None
    sqlite_auth_db = (os.getenv("TASKPILOT_AUTH_SQLITE_PATH") or "").strip() or None

    settings = AuthSettings(
        env=env,
        runtime_mode=runtime_mode,
        database_url=db_url,
        sqlite_auth_db_path=sqlite_auth_db,
        email_mode=email_mode,
        resend_api_key=(os.getenv("RESEND_API_KEY") or "").strip() or None,
        resend_from_email=(os.getenv("RESEND_FROM_EMAIL") or "").strip() or None,
        google_client_id=(os.getenv("GOOGLE_OAUTH_CLIENT_ID") or "").strip() or None,
        google_client_secret=(os.getenv("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip() or None,
        google_redirect_uri=(
            os.getenv("GOOGLE_OAUTH_REDIRECT_URI") or "http://127.0.0.1:8000/api/auth/google/callback"
        ).strip(),
        jwt_private_key_pem=jwt_priv,
        jwt_public_key_pem=jwt_pub,
        jwt_key_id=(os.getenv("TASKPILOT_JWT_KEY_ID") or "tp-ed25519-1").strip(),
        otp_pepper=otp_pepper,
        csrf_secret=csrf_secret,
        oauth_state_secret=oauth_secret,
        cookie_name=(os.getenv("TASKPILOT_SESSION_COOKIE_NAME") or "tp_web_session").strip(),
        cookie_domain=cookie_domain,
        cookie_secure=cookie_secure,
        cookie_samesite="lax",
        cors_allowed_origins=origins,
        trusted_hosts=hosts,
        web_app_base_url=(os.getenv("WEB_APP_BASE_URL") or "http://localhost:5174").strip().rstrip("/"),
        otp_ttl_seconds=int(os.getenv("TASKPILOT_OTP_TTL_SECONDS") or "600"),
        otp_max_attempts=int(os.getenv("TASKPILOT_OTP_MAX_ATTEMPTS") or "5"),
        otp_cooldown_seconds=int(os.getenv("TASKPILOT_OTP_COOLDOWN_SECONDS") or "60"),
        otp_hourly_email_limit=int(os.getenv("TASKPILOT_OTP_HOURLY_LIMIT") or "5"),
        otp_ip_window_seconds=int(os.getenv("TASKPILOT_OTP_IP_WINDOW_SECONDS") or "900"),
        otp_ip_window_limit=int(os.getenv("TASKPILOT_OTP_IP_LIMIT") or "15"),
        web_session_idle_seconds=int(os.getenv("TASKPILOT_WEB_SESSION_IDLE_SECONDS") or str(7 * 24 * 3600)),
        web_session_max_seconds=int(os.getenv("TASKPILOT_WEB_SESSION_MAX_SECONDS") or str(30 * 24 * 3600)),
        desktop_access_ttl_seconds=int(os.getenv("TASKPILOT_DESKTOP_ACCESS_TTL_SECONDS") or "900"),
        desktop_refresh_ttl_seconds=int(os.getenv("TASKPILOT_DESKTOP_REFRESH_TTL_SECONDS") or str(30 * 24 * 3600)),
        desktop_offline_lease_ttl_seconds=int(
            os.getenv("TASKPILOT_DESKTOP_OFFLINE_LEASE_TTL_SECONDS") or str(72 * 3600)
        ),
        onboarding_token_ttl_seconds=int(os.getenv("TASKPILOT_ONBOARDING_TTL_SECONDS") or "900"),
        oauth_tx_ttl_seconds=int(os.getenv("TASKPILOT_OAUTH_TX_TTL_SECONDS") or "300"),
        desktop_code_ttl_seconds=int(os.getenv("TASKPILOT_DESKTOP_CODE_TTL_SECONDS") or "60"),
        current_terms_version=(os.getenv("CURRENT_TERMS_VERSION") or "2026-12-01").strip(),
        current_privacy_version=(os.getenv("CURRENT_PRIVACY_VERSION") or "2026-12-01").strip(),
        web_max_file_bytes=int(os.getenv("WEB_MAX_FILE_BYTES") or str(100 * 1024 * 1024)),
        web_max_batch_bytes=int(os.getenv("WEB_MAX_BATCH_BYTES") or str(250 * 1024 * 1024)),
        test_ephemeral_secrets=ephemeral,
        trusted_proxy_hops=_parse_proxy_hops(os.getenv("TASKPILOT_TRUSTED_PROXY_HOPS")),
    )
    return settings

