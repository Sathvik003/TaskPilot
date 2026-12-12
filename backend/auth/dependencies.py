"""
TaskPilot Cloud Authentication FastAPI Dependencies
---------------------------------------------------
Provides runtime container wiring, cookie/Bearer session resolution,
and strict CSRF Origin/Header enforcement for web cookie sessions.
"""

from __future__ import annotations

import threading
import urllib.parse
from dataclasses import dataclass
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, Request, status

from .config import AuthSettings, load_auth_settings
from .crypto import CLOUD_UPLOAD_AUDIENCE, EdDSAKeyManager, verify_csrf_token
from .db import AuthRepository, PostgresAuthRepository, SQLiteAuthRepository
from .email_service import EmailProvider, build_email_provider
from .google_oidc import DefaultGoogleOIDCVerifier, GoogleOIDCVerifier
from .service import AuthService, AuthenticationFailedError

_RUNTIME_LOCK = threading.Lock()
_DEFAULT_AUTH_SERVICE: Optional[AuthService] = None


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    user: dict
    session_id: str
    auth_scheme: str  # 'web_cookie' | 'bearer_jwt' | 'cloud_upload'


def build_auth_service(
    *,
    settings: Optional[AuthSettings] = None,
    repo: Optional[AuthRepository] = None,
    email_provider: Optional[EmailProvider] = None,
    google_verifier: Optional[GoogleOIDCVerifier] = None,
) -> AuthService:
    from . import desktop_verify

    cfg = settings or load_auth_settings()
    if cfg.runtime_mode != "cloud" and desktop_verify.verify_only_enabled():
        # Phase 4 production desktop: this backend never issues tokens, so it never builds
        # the auth service (and never creates or loads a signing key).
        raise RuntimeError("Local sign-in is disabled: this desktop backend only verifies TaskPilot tokens.")
    cfg.validate_for_startup()

    if repo is None:
        # Phase 4: in a deployment the schema is migrated once, either by an operator before
        # the deploy (TASKPILOT_DB_MIGRATIONS=external) or by the single instance at start-up
        # under an advisory lock (=startup, Render Free); the service then checks it.
        # Default (auto, desktop/local) unchanged.
        import db_migrations

        # external: check only; startup: apply under the migration lock, then check.
        external = db_migrations.prepare_schema(cfg.database_url, (db_migrations.AUTH_VERSION,))
        if cfg.database_url:
            repo = PostgresAuthRepository(cfg.database_url)
        else:
            repo = SQLiteAuthRepository(cfg.resolve_sqlite_auth_path())
        if not external:
            repo.apply_migrations()

    email_impl = email_provider or build_email_provider(cfg)
    key_mgr = EdDSAKeyManager(cfg)
    google_impl = google_verifier or DefaultGoogleOIDCVerifier(cfg)
    return AuthService(
        settings=cfg,
        repo=repo,
        email_provider=email_impl,
        key_manager=key_mgr,
        google_verifier=google_impl,
    )


def get_auth_service() -> AuthService:
    global _DEFAULT_AUTH_SERVICE
    with _RUNTIME_LOCK:
        if _DEFAULT_AUTH_SERVICE is None:
            _DEFAULT_AUTH_SERVICE = build_auth_service()
        return _DEFAULT_AUTH_SERVICE


def set_auth_service_for_testing(svc: Optional[AuthService]) -> None:
    global _DEFAULT_AUTH_SERVICE
    with _RUNTIME_LOCK:
        _DEFAULT_AUTH_SERVICE = svc


def resolve_client_ip(
    forwarded_for: Optional[str],
    peer_host: Optional[str],
    trusted_proxy_hops: int,
) -> Optional[str]:
    """
    Determine the client IP used for rate limiting and audit logs.

    X-Forwarded-For is client-controllable: anyone can send a forged value.
    Each proxy APPENDS the address it received the request from, so only the
    rightmost entries (added by our own trusted proxies) can be believed.

    - trusted_proxy_hops == 0 (default, local/desktop): ignore the header and
      use the direct TCP peer address.
    - trusted_proxy_hops == N: take the Nth entry from the right, i.e. the
      address recorded by the outermost trusted proxy. If the header has fewer
      entries than expected, fall back to the direct peer address.
    """
    if trusted_proxy_hops > 0 and forwarded_for:
        entries = [e.strip() for e in forwarded_for.split(",") if e.strip()]
        if len(entries) >= trusted_proxy_hops:
            return entries[-trusted_proxy_hops]
    return peer_host


def get_client_ip(request: Request, trusted_proxy_hops: Optional[int] = None) -> Optional[str]:
    if trusted_proxy_hops is None:
        trusted_proxy_hops = get_auth_service().settings.trusted_proxy_hops
    peer = request.client.host if request.client else None
    return resolve_client_ip(request.headers.get("x-forwarded-for"), peer, trusted_proxy_hops)


def _origin_matches_allowlist(origin_or_referer: str, allowed_origins: tuple[str, ...]) -> bool:
    parsed = urllib.parse.urlparse(origin_or_referer.strip())
    if not parsed.scheme or not parsed.netloc:
        return False
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return normalized in {o.lower().rstrip("/") for o in allowed_origins}


def get_current_principal(
    request: Request,
    svc: AuthService = Depends(get_auth_service),
) -> AuthenticatedPrincipal:
    # 1. Check Authorization: Bearer <JWT>
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        try:
            user_row, session_id = svc.authenticate_bearer_jwt(token)
            return AuthenticatedPrincipal(
                user=user_row,
                session_id=session_id,
                auth_scheme="bearer_jwt",
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: invalid or expired bearer token.",
            ) from exc

    # 2. Check HttpOnly Web session cookie
    raw_cookie = request.cookies.get(svc.settings.cookie_name)
    if raw_cookie:
        try:
            user_row, sess = svc.authenticate_web_cookie(raw_cookie)
            return AuthenticatedPrincipal(
                user=user_row,
                session_id=str(sess["id"]),
                auth_scheme="web_cookie",
            )
        except AuthenticationFailedError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
    )


def require_csrf(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    svc: AuthService = Depends(get_auth_service),
) -> AuthenticatedPrincipal:
    """
    Enforces CSRF checks on state-changing requests authenticated by Web Cookie.
    Checks Origin/Referer when supplied AND requires valid session-bound X-CSRF-Token.
    """
    if principal.auth_scheme == "bearer_jwt":
        return principal

    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    if origin:
        if not _origin_matches_allowlist(origin, svc.settings.cors_allowed_origins):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF protection: origin not allowed.",
            )
    elif referer:
        if not _origin_matches_allowlist(referer, svc.settings.cors_allowed_origins):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF protection: referer origin not allowed.",
            )

    presented = request.headers.get("x-csrf-token")
    if not verify_csrf_token(svc.settings.csrf_secret, principal.session_id, presented):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF protection: invalid or missing X-CSRF-Token.",
        )
    return principal


def _unverified_audience(token: str) -> Optional[str]:
    """Routing hint only: which verifier a bearer token is meant for. The token is then
    fully verified (signature, issuer, audience, expiry) by that verifier."""
    try:
        aud = jwt.decode(token, options={"verify_signature": False}).get("aud")
    except Exception:
        return None
    return aud if isinstance(aud, str) else None


def require_cloud_upload_auth(
    job_id: str,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
) -> AuthenticatedPrincipal:
    """Authentication for PUT /api/cloud/jobs/{job_id}/files.

    Either a job-scoped upload token (the web app uploads straight to the API host, so
    large files never pass through the web host's proxy) or the normal session checks:
    desktop bearer token, or web cookie + exact Origin + session-bound CSRF token.

    An upload token is not an ambient credential (the browser never attaches it on its
    own), so it needs no CSRF token; a present Origin must still be an allowed origin.
    """
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if _unverified_audience(token) == CLOUD_UPLOAD_AUDIENCE:
            origin = request.headers.get("origin")
            if origin and not _origin_matches_allowlist(origin, svc.settings.cors_allowed_origins):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Origin not allowed.")
            try:
                user_row, session_id = svc.authenticate_cloud_upload_token(token, job_id=job_id)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Unauthorized: invalid or expired upload token.",
                ) from exc
            return AuthenticatedPrincipal(user=user_row, session_id=session_id, auth_scheme="cloud_upload")
    principal = get_current_principal(request, svc)
    return require_csrf(request, principal, svc)
