"""
TaskPilot Cloud Authentication Configuration
--------------------------------------------
Loads environment-driven authentication settings safely without exposing secrets
or requiring production credentials during local mock-email development or tests.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlsplit
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
# The checkout root (backend/..). In the Docker image the backend sits directly below the
# filesystem root (/app), so the backend folder itself is the protected tree there.
REPO_ROOT = BACKEND_DIR.parent if BACKEND_DIR.parent != Path(BACKEND_DIR.anchor) else BACKEND_DIR
# Phase 4: the packaged desktop backend (PyInstaller, sys.frozen) never reads a .env file;
# its whole configuration comes from the Electron supervisor.
if not getattr(sys, "frozen", False):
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


EMAIL_MODES: Tuple[str, ...] = ("gmail", "resend", "brevo", "mock")
REAL_EMAIL_MODES: Tuple[str, ...] = ("gmail", "resend", "brevo")
_GMAIL_USER_PLACEHOLDER = "yourgmail@gmail.com"
# Brevo issues SMTP keys ("xsmtpsib-...") and API keys; only an API key works with its HTTPS API.
_BREVO_SMTP_KEY_PREFIX = "xsmtpsib-"
_BREVO_SENDER_NAME_MAX = 70


DEFAULT_DEV_ORIGINS: Tuple[str, ...] = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
)

# Development-only "iss" label; production must configure TASKPILOT_TOKEN_ISSUER.
DEFAULT_TOKEN_ISSUER = "https://api.taskpilot.com"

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
    # Brevo transactional email over HTTPS (TASKPILOT_EMAIL_MODE=brevo). The API key is
    # excluded from repr(); the sender address must be verified in the Brevo account.
    brevo_api_key: Optional[str] = field(default=None, repr=False)
    brevo_sender_email: Optional[str] = None
    brevo_sender_name: str = "TaskPilot"
    # Development only: where the persistent per-user Ed25519 signing key lives when no
    # TASKPILOT_JWT_PRIVATE_KEY_PEM/PATH is configured (always outside the repository).
    jwt_dev_key_path: Optional[str] = None
    # Phase 4: where TASKPILOT_JWT_PRIVATE_KEY_PATH pointed (None when the PEM came from the
    # environment). Used only to refuse a development key in staging/production.
    jwt_private_key_path: Optional[str] = None
    # False when TASKPILOT_OAUTH_STATE_SECRET was missing and the OTP pepper was reused
    # (acceptable in development only).
    oauth_state_secret_configured: bool = field(default=True, repr=False)
    # The "iss" claim of every token this server signs and verifies (desktop access tokens,
    # offline leases, cloud upload tokens). Production sets TASKPILOT_TOKEN_ISSUER to the
    # public API origin (the host desktop clients fetch /api/auth/jwks from); the default
    # is a development-only label.
    token_issuer: str = DEFAULT_TOKEN_ISSUER
    token_issuer_configured: bool = False
    # Lifetime of the job-scoped token that lets the web app upload straight to the API
    # host (bypassing the same-origin proxy and its request-size limits).
    cloud_upload_token_ttl_seconds: int = 600
    # Set where the host blocks outbound SMTP (Render Free blocks ports 25, 465 and 587):
    # Gmail SMTP mode can never deliver there, so it is refused up front.
    outbound_smtp_blocked: bool = False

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
                f"Unsupported TASKPILOT_EMAIL_MODE: {self.email_mode} (use one of: gmail, resend, brevo; mock is tests-only)"
            )

        # Outside production a missing/invalid email setup does NOT stop the backend
        # (file organizer, converter etc. keep working). Instead the email provider
        # refuses every send with a clear error - see build_email_provider().
        if self.is_production:
            missing = self.production_problems()
            if missing:
                raise RuntimeError(
                    "Missing required production auth configuration: " + ", ".join(missing)
                )

    def production_problems(self) -> List[str]:
        """Everything that makes this configuration unsafe for staging/production.

        Each entry names the setting and the rule; secret values are never included.
        """
        problems: List[str] = []
        if _is_placeholder(self.database_url):
            problems.append("DATABASE_URL")
        elif not str(self.database_url).startswith(("postgresql://", "postgres://")):
            problems.append("DATABASE_URL must be a PostgreSQL URL")
        elif not _database_tls_ok(str(self.database_url)):
            problems.append(
                "DATABASE_URL for a database reached over the internet must require TLS "
                "(sslmode=require or verify-full)"
            )

        # Secrets: present, not development fallbacks, long enough and distinct.
        if self.test_ephemeral_secrets:
            problems.extend(["TASKPILOT_OTP_PEPPER", "TASKPILOT_CSRF_SECRET"])
        if not self.oauth_state_secret_configured:
            problems.append("TASKPILOT_OAUTH_STATE_SECRET")
        secrets_by_name = {
            "TASKPILOT_OTP_PEPPER": self.otp_pepper,
            "TASKPILOT_CSRF_SECRET": self.csrf_secret,
            "TASKPILOT_OAUTH_STATE_SECRET": self.oauth_state_secret,
        }
        for name, value in secrets_by_name.items():
            if value and len(value) < MIN_SECRET_LENGTH and name not in problems:
                problems.append(f"{name} must be at least {MIN_SECRET_LENGTH} characters")
            if value and "do-not-use-in-prod" in value and name not in problems:
                problems.append(name)
        values = [v for v in secrets_by_name.values() if v]
        if len(set(values)) != len(values):
            problems.append("TASKPILOT_OTP_PEPPER, TASKPILOT_CSRF_SECRET and TASKPILOT_OAUTH_STATE_SECRET must all differ")

        # Signing key: configured, and never the per-user development key.
        if _is_placeholder(self.jwt_private_key_pem):
            problems.append("TASKPILOT_JWT_PRIVATE_KEY_PEM or TASKPILOT_JWT_PRIVATE_KEY_PATH")
        if self.jwt_private_key_path and _looks_like_dev_key_path(self.jwt_private_key_path):
            problems.append("TASKPILOT_JWT_PRIVATE_KEY_PATH must not be the development signing key")
        if self.jwt_key_id.startswith(DEV_KEY_ID_PREFIX):
            problems.append("TASKPILOT_JWT_KEY_ID must not use the development key id prefix")

        # Email: a real provider that is ready to send.
        if self.email_mode not in REAL_EMAIL_MODES or self.email_delivery_problem():
            problems.append(
                "TASKPILOT_EMAIL_MODE=gmail (GMAIL_SMTP_USER, GMAIL_APP_PASSWORD) "
                "or TASKPILOT_EMAIL_MODE=resend (RESEND_API_KEY, RESEND_FROM_EMAIL) "
                "or TASKPILOT_EMAIL_MODE=brevo (BREVO_API_KEY, BREVO_SENDER_EMAIL)"
            )

        # Google sign-in: real credentials and an https callback on a trusted API host.
        if _is_placeholder(self.google_client_id) or not str(self.google_client_id).endswith(".apps.googleusercontent.com"):
            problems.append("GOOGLE_OAUTH_CLIENT_ID")
        if _is_placeholder(self.google_client_secret):
            problems.append("GOOGLE_OAUTH_CLIENT_SECRET")
        # The callback is served either directly by a trusted API host or, when the web app
        # proxies /api/* to the API (free *.vercel.app + *.onrender.com deployment), by the
        # web origin itself so the sign-in cookies stay first-party.
        redirect = urlsplit(self.google_redirect_uri or "")
        web = urlsplit(self.web_app_base_url or "")
        redirect_origin = f"{redirect.scheme}://{redirect.netloc}"
        if (
            redirect.scheme != "https"
            or not redirect.hostname
            or not (redirect.hostname in self.trusted_hosts
                    or (redirect_origin == self.web_app_base_url and _is_public_https_origin(self.web_app_base_url)))
            or redirect.path != "/api/auth/google/callback"
            or redirect.query
            or redirect.fragment
        ):
            problems.append(
                "GOOGLE_OAUTH_REDIRECT_URI must be https://<trusted API host or WEB_APP_BASE_URL host>"
                "/api/auth/google/callback"
            )

        # Token issuer: explicit, and the https origin of a trusted API host (desktop clients
        # verify "iss" and fetch the JWKS from that origin).
        issuer = urlsplit(self.token_issuer or "")
        if not self.token_issuer_configured:
            problems.append("TASKPILOT_TOKEN_ISSUER")
        elif (
            issuer.scheme != "https"
            or not issuer.hostname
            or issuer.hostname not in self.trusted_hosts
            or issuer.path not in ("",)
            or issuer.query
            or issuer.fragment
            or issuer.username
        ):
            problems.append("TASKPILOT_TOKEN_ISSUER must be https://<trusted API host> (an origin, no path)")

        # Browser-facing origins and hosts: explicit, https only, never local.
        if not self.cors_allowed_origins:
            problems.append("CORS_ALLOWED_ORIGINS")
        for origin in self.cors_allowed_origins:
            if not _is_public_https_origin(origin):
                problems.append("CORS_ALLOWED_ORIGINS must contain only https origins of public hosts")
                break
        if not _is_public_https_origin(self.web_app_base_url):
            problems.append("WEB_APP_BASE_URL must be an https origin")
        elif self.web_app_base_url not in self.cors_allowed_origins:
            problems.append("WEB_APP_BASE_URL must be listed in CORS_ALLOWED_ORIGINS")
        if not self.trusted_hosts:
            problems.append("TRUSTED_HOSTS")
        for host in self.trusted_hosts:
            if host in _LOCAL_HOSTS or "*" in host or "." not in host:
                problems.append("TRUSTED_HOSTS must list explicit public host names (no wildcards or local hosts)")
                break

        # Cookies
        if not self.cookie_secure:
            problems.append("TASKPILOT_COOKIE_SECURE=true")
        if self.cookie_samesite.lower() not in ("lax", "strict"):
            problems.append("session cookie SameSite must be Lax or Strict")
        if self.cookie_domain:
            domain = self.cookie_domain.lstrip(".").lower()
            web_host = (web.hostname or "").lower()
            if (
                "." not in domain
                or domain in SHARED_HOSTING_SUFFIXES
                or not any(h == domain or h.endswith("." + domain) for h in self.trusted_hosts)
                or not (web_host == domain or web_host.endswith("." + domain))
            ):
                problems.append(
                    "TASKPILOT_COOKIE_DOMAIN must be a registrable parent domain of both the web app "
                    "and a trusted API host (leave it empty when the web app proxies /api)"
                )
        if self.cookie_name.startswith("__Host-") and (self.cookie_domain or not self.cookie_secure):
            problems.append("a __Host- session cookie must be Secure and have no TASKPILOT_COOKIE_DOMAIN")
        return problems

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
        if self.email_mode == "brevo":
            return self._brevo_problem()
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

    def _brevo_problem(self) -> Optional[str]:
        key = (self.brevo_api_key or "").strip()
        if _is_placeholder(key):
            return "BREVO_API_KEY is not set (a Brevo API key from SMTP & API > API keys)."
        if key.startswith(_BREVO_SMTP_KEY_PREFIX):
            return "BREVO_API_KEY is a Brevo SMTP key; TaskPilot uses Brevo's HTTPS API and needs an API key."
        if any(ch.isspace() for ch in key):
            return "BREVO_API_KEY must not contain spaces or line breaks."
        sender = (self.brevo_sender_email or "").strip()
        if _is_placeholder(sender):
            return "BREVO_SENDER_EMAIL is not set (a sender address verified in your Brevo account)."
        local, _, domain = sender.partition("@")
        if not local or "." not in domain or any(ch.isspace() or ch in "<>\"," for ch in sender):
            return "BREVO_SENDER_EMAIL must be a plain email address, e.g. taskpilot.sender@gmail.com."
        name = self.brevo_sender_name
        if not name.strip() or len(name) > _BREVO_SENDER_NAME_MAX or any(ch in name for ch in "\r\n"):
            return f"BREVO_SENDER_NAME must be 1-{_BREVO_SENDER_NAME_MAX} characters on one line."
        return None

    def _gmail_problem(self) -> Optional[str]:
        if self.outbound_smtp_blocked:
            return (
                "Gmail SMTP cannot be used here: this host blocks outbound SMTP "
                "(TASKPILOT_OUTBOUND_SMTP_BLOCKED). Use TASKPILOT_EMAIL_MODE=resend (HTTPS API)."
            )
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
# Public-suffix hosting domains: every customer gets its own site under them, so a cookie
# can never be shared across them (browsers reject Domain=vercel.app / onrender.com).
SHARED_HOSTING_SUFFIXES = frozenset({"vercel.app", "onrender.com"})
# Covers auth.crypto.DEV_KEY_ID_PREFIX ("tp-dev-ed25519-"); kept here to avoid an import cycle.
DEV_KEY_ID_PREFIX = "tp-dev-"
MIN_SECRET_LENGTH = 32
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0", "testserver"})


def _is_public_https_origin(origin: Optional[str]) -> bool:
    parts = urlsplit(origin or "")
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.hostname not in _LOCAL_HOSTS
        and "." in (parts.hostname or "")
        and "*" not in (origin or "")
        and parts.path in ("", "/")
        and not parts.query
        and not parts.username
    )


def _database_tls_ok(database_url: str) -> bool:
    """A host name with a dot is reached over public DNS (for example Neon); it must use
    TLS. Private-network host names (Render internal: no dot; *.internal, *.local) and local
    hosts are exempt."""
    from urllib.parse import parse_qs

    try:
        parts = urlsplit(database_url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if not host or "." not in host or host in _LOCAL_HOSTS or host.endswith((".internal", ".local")):
        return True
    mode = (parse_qs(parts.query).get("sslmode") or [""])[-1].lower()
    return mode in ("require", "verify-ca", "verify-full")


def _looks_like_dev_key_path(path: str) -> bool:
    p = Path(path)
    if p.name.lower() == DEV_JWT_KEY_FILENAME:
        return True
    try:
        return _is_inside(p.resolve(), default_dev_jwt_key_path().parent.resolve())
    except OSError:
        return False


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
    # Real delivery is the default; "gmail", "resend" or "brevo" select the provider and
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
    oauth_configured = not _is_placeholder(oauth_secret)
    if not oauth_configured:
        oauth_secret = otp_pepper

    jwt_priv = _read_pem_from_env_or_path("TASKPILOT_JWT_PRIVATE_KEY_PEM", "TASKPILOT_JWT_PRIVATE_KEY_PATH")
    jwt_pub = _read_pem_from_env_or_path("TASKPILOT_JWT_PUBLIC_KEY_PEM", "TASKPILOT_JWT_PUBLIC_KEY_PATH")
    raw_key_path = (os.getenv("TASKPILOT_JWT_PRIVATE_KEY_PATH") or "").strip()
    key_path = raw_key_path if raw_key_path and not _is_placeholder(raw_key_path) and not (
        os.getenv("TASKPILOT_JWT_PRIVATE_KEY_PEM") and not _is_placeholder(os.getenv("TASKPILOT_JWT_PRIVATE_KEY_PEM"))
    ) else None

    cookie_domain = (os.getenv("TASKPILOT_COOKIE_DOMAIN") or "").strip() or None
    default_secure = env in ("staging", "production")
    cookie_secure = _parse_bool(os.getenv("TASKPILOT_COOKIE_SECURE"), default_secure)

    # Staging/production list origins and hosts explicitly; the local development
    # defaults are never added there.
    production_like = env in ("staging", "production")
    origins = _parse_csv(os.getenv("CORS_ALLOWED_ORIGINS"), () if production_like else DEFAULT_DEV_ORIGINS)
    hosts = _parse_csv(os.getenv("TRUSTED_HOSTS"), () if production_like else DEFAULT_TRUSTED_HOSTS)

    raw_issuer = (os.getenv("TASKPILOT_TOKEN_ISSUER") or "").strip().rstrip("/")
    issuer_configured = bool(raw_issuer) and not _is_placeholder(raw_issuer)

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
        brevo_api_key=(os.getenv("BREVO_API_KEY") or "").strip() or None,
        brevo_sender_email=(os.getenv("BREVO_SENDER_EMAIL") or "").strip() or None,
        brevo_sender_name=(os.getenv("BREVO_SENDER_NAME") or "TaskPilot").strip(),
        jwt_dev_key_path=resolve_dev_jwt_key_path(env, bool(jwt_priv)),
        jwt_private_key_path=key_path,
        oauth_state_secret_configured=oauth_configured,
        token_issuer=raw_issuer if issuer_configured else DEFAULT_TOKEN_ISSUER,
        token_issuer_configured=issuer_configured,
        cloud_upload_token_ttl_seconds=int(os.getenv("TASKPILOT_CLOUD_UPLOAD_TOKEN_TTL_SECONDS") or "600"),
        outbound_smtp_blocked=_parse_bool(os.getenv("TASKPILOT_OUTBOUND_SMTP_BLOCKED"), False),
    )
    return settings

