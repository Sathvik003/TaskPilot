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
REPO_ROOT = BACKEND_DIR.parent
load_dotenv(dotenv_path=BACKEND_DIR / ".env")

AUTH_SQLITE_FILENAME = "taskpilot_auth.sqlite3"


def default_auth_sqlite_path() -> Path:
    """Per-user location for the local development auth database (outside the repository):
    %LOCALAPPDATA%\\TaskPilot\\auth\\taskpilot_auth.sqlite3."""
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "TaskPilot" / "auth" / AUTH_SQLITE_FILENAME


def _is_inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
        return True
    except ValueError:
        return False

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


def _parse_port(raw: Optional[str], default: int) -> int:
    """Invalid values become 0 so email_delivery_problem() can report them clearly
    instead of crashing every auth request at settings load."""
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return 0


def _normalize_app_password(raw: Optional[str]) -> Optional[str]:
    # Google shows App Passwords as "abcd efgh ijkl mnop"; the spaces are not part of it.
    if raw is None:
        return None
    cleaned = "".join(raw.split())
    return cleaned or None


EMAIL_MODES: Tuple[str, ...] = ("gmail", "resend", "mock")
REAL_EMAIL_MODES: Tuple[str, ...] = ("gmail", "resend")
_GMAIL_USER_PLACEHOLDER = "yourgmail@gmail.com"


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
    # Gmail SMTP provider (TASKPILOT_EMAIL_MODE=gmail). The app password is excluded
    # from repr() so it can never end up in a log line or traceback by accident.
    gmail_smtp_user: Optional[str] = None
    gmail_app_password: Optional[str] = field(default=None, repr=False)
    gmail_smtp_host: str = "smtp.gmail.com"
    gmail_smtp_port: int = 587
    # Development only: where the persistent per-user Ed25519 signing key lives when no
    # TASKPILOT_JWT_PRIVATE_KEY_PEM/PATH is configured (always outside the repository).
    jwt_dev_key_path: Optional[str] = None

    @property
    def is_production(self) -> bool:
        return self.env in ("production", "staging")

    def validate_for_startup(self) -> None:
        """Fail fast on missing secrets when running in staging or production."""
        if self.env not in ("development", "test", "staging", "production"):
            raise ValueError(f"Unsupported TASKPILOT_ENV: {self.env}")
        if self.runtime_mode not in ("desktop", "cloud"):
            raise ValueError(f"Unsupported TASKPILOT_RUNTIME_MODE: {self.runtime_mode}")
        if self.email_mode not in EMAIL_MODES:
            raise ValueError(
                f"Unsupported TASKPILOT_EMAIL_MODE: {self.email_mode} (use one of: gmail, resend; mock is tests-only)"
            )

        # Outside production a missing/invalid email setup does NOT stop the backend
        # (file organizer, converter etc. keep working). Instead the email provider
        # refuses every send with a clear error - see build_email_provider().
        if self.is_production:
            missing = []
            if _is_placeholder(self.database_url):
                missing.append("DATABASE_URL")
            if self.test_ephemeral_secrets:
                missing.extend(["TASKPILOT_OTP_PEPPER", "TASKPILOT_CSRF_SECRET"])
            if _is_placeholder(self.jwt_private_key_pem):
                missing.append("TASKPILOT_JWT_PRIVATE_KEY_PEM or TASKPILOT_JWT_PRIVATE_KEY_PATH")
            if self.email_mode not in REAL_EMAIL_MODES or self.email_delivery_problem():
                missing.append(
                    "TASKPILOT_EMAIL_MODE=gmail (GMAIL_SMTP_USER, GMAIL_APP_PASSWORD) "
                    "or TASKPILOT_EMAIL_MODE=resend (RESEND_API_KEY, RESEND_FROM_EMAIL)"
                )
            if not self.cookie_secure:
                missing.append("TASKPILOT_COOKIE_SECURE=true")
            if missing:
                raise RuntimeError(
                    "Missing required production auth configuration: " + ", ".join(missing)
                )

    def email_delivery_problem(self) -> Optional[str]:
        """Returns why real email delivery is unavailable, or None when it is ready.

        Never includes secret values in the returned text.
        """
        if self.email_mode == "mock":
            if self.env == "test":
                return None
            return (
                "TASKPILOT_EMAIL_MODE=mock is only allowed for automated tests (TASKPILOT_ENV=test). "
                "Set TASKPILOT_EMAIL_MODE=resend in backend/.env."
            )
        if self.email_mode == "gmail":
            return self._gmail_problem()
        if self.email_mode != "resend":
            return f"Unsupported TASKPILOT_EMAIL_MODE: {self.email_mode}"
        if _is_placeholder(self.resend_api_key):
            return "RESEND_API_KEY is not set in backend/.env."
        if not str(self.resend_api_key).startswith("re_"):
            return "RESEND_API_KEY does not look like a Resend API key (it should start with 're_')."
        if _is_placeholder(self.resend_from_email):
            return "RESEND_FROM_EMAIL is not set in backend/.env."
        if "@" not in str(self.resend_from_email):
            return "RESEND_FROM_EMAIL must be a sender address, e.g. TaskPilot <onboarding@resend.dev>."
        return None

    def _gmail_problem(self) -> Optional[str]:
        user = (self.gmail_smtp_user or "").strip()
        if _is_placeholder(user) or user.lower() == _GMAIL_USER_PLACEHOLDER:
            return "GMAIL_SMTP_USER is not set in backend/.env (the Gmail address that sends the emails)."
        if "@" not in user or " " in user:
            return "GMAIL_SMTP_USER must be a full email address, e.g. taskpilot.sender@gmail.com."
        if _is_placeholder(self.gmail_app_password):
            return "GMAIL_APP_PASSWORD is not set in backend/.env."
        if len(self.gmail_app_password or "") != 16:
            return (
                "GMAIL_APP_PASSWORD must be the 16-character Google App Password "
                "(not your normal Gmail password)."
            )
        if not self.gmail_smtp_host.strip():
            return "GMAIL_SMTP_HOST is empty (use smtp.gmail.com)."
        if self.gmail_smtp_port != 587:
            return "GMAIL_SMTP_PORT must be 587 (TaskPilot connects with STARTTLS)."
        return None

    def resolve_sqlite_auth_path(self) -> str:
        """Where the SQLite auth repository lives when DATABASE_URL is not set.

        - TASKPILOT_AUTH_SQLITE_PATH, if set (":memory:" is allowed)
        - automated tests (TASKPILOT_ENV=test): an in-memory database
        - otherwise: default_auth_sqlite_path(), so accounts survive backend restarts
        A file path inside the repository is refused, so account data can never be committed.
        """
        configured = (self.sqlite_auth_db_path or "").strip()
        if configured == ":memory:":
            return configured
        if not configured:
            if self.env == "test":
                return ":memory:"
            target = default_auth_sqlite_path()
        else:
            target = Path(configured).expanduser()
        resolved = target.resolve()
        if _is_inside(resolved, REPO_ROOT.resolve()):
            raise RuntimeError(
                "TASKPILOT_AUTH_SQLITE_PATH must point outside the TaskPilot repository "
                "(account data must never be stored where it could be committed)."
            )
        return str(resolved)

    def validate_google_configured(self) -> None:
        if _is_placeholder(self.google_client_id) or _is_placeholder(self.google_client_secret):
            raise RuntimeError(
                "Google OAuth credentials (GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET) are not configured."
            )


DEV_JWT_KEY_FILENAME = "dev_jwt_ed25519.pem"


def default_dev_jwt_key_path() -> Path:
    """%LOCALAPPDATA%\\TaskPilot\\auth\\dev_jwt_ed25519.pem (next to the dev auth database)."""
    return default_auth_sqlite_path().parent / DEV_JWT_KEY_FILENAME


def resolve_dev_jwt_key_path(env: str, has_configured_key: bool) -> Optional[str]:
    """Development-only persistent signing key location; None for test/staging/production
    or when a real key is configured. Never raises: settings are loaded when main.py is
    imported, and a bad auth path must not stop the file organizer. The location is
    validated (validate_dev_jwt_key_path) only when the key is actually loaded."""
    if env != "development" or has_configured_key:
        return None
    configured = (os.getenv("TASKPILOT_JWT_DEV_KEY_PATH") or "").strip()
    target = Path(configured).expanduser() if configured else default_dev_jwt_key_path()
    return str(target.resolve())


def validate_dev_jwt_key_path(path: str) -> str:
    """Refuses a signing-key location inside the repository (it could be committed)."""
    resolved = Path(path).resolve()
    if _is_inside(resolved, REPO_ROOT.resolve()):
        raise RuntimeError(
            "TASKPILOT_JWT_DEV_KEY_PATH must point outside the TaskPilot repository "
            "(signing keys must never be stored where they could be committed)."
        )
    return str(resolved)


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
    # Real delivery is the default; "gmail" or "resend" select the provider and
    # "mock" is accepted only together with TASKPILOT_ENV=test.
    email_mode = (os.getenv("TASKPILOT_EMAIL_MODE") or "resend").strip().lower()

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
        gmail_smtp_user=(os.getenv("GMAIL_SMTP_USER") or "").strip() or None,
        gmail_app_password=_normalize_app_password(os.getenv("GMAIL_APP_PASSWORD")),
        gmail_smtp_host=(os.getenv("GMAIL_SMTP_HOST") or "smtp.gmail.com").strip(),
        gmail_smtp_port=_parse_port(os.getenv("GMAIL_SMTP_PORT"), 587),
        jwt_dev_key_path=resolve_dev_jwt_key_path(env, bool(jwt_priv)),
    )
    return settings

