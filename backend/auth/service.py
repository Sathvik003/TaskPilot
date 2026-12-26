"""
TaskPilot Cloud Authentication Service
--------------------------------------
Orchestrates:
- Email OTP Registration (with Terms/Privacy versioning & Welcome Email)
- Passwordless Email OTP Login (anti-enumeration, rate limiting, attempt lockout)
- Google OAuth/OIDC + Post-OAuth Onboarding Consent before account creation
- Web Cookie Sessions + CSRF validation
- Cloud-issued Desktop EdDSA JWTs + 72h Offline Lease + Refresh Rotation + Revocation
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import AuthSettings
from .crypto import (
    CLOUD_UPLOAD_AUDIENCE,
    CLOUD_UPLOAD_TOKEN_USE,
    EdDSAKeyManager,
    compute_csrf_token,
    generate_numeric_otp,
    generate_opaque_token,
    hash_opaque_token,
    hash_otp,
    is_valid_client_state,
    is_valid_s256_challenge,
    mint_desktop_refresh_token,
    open_oauth_transaction_secret,
    parse_desktop_refresh_token,
    pkce_s256_challenge,
    seal_oauth_transaction_secret,
    utcnow,
    verify_otp_hmac,
    verify_pkce_s256,
)
from .db import AuthRepository, DuplicateAccountError
from .email_service import EmailDeliveryError, EmailProvider
from .google_oidc import (
    GoogleOIDCVerifier,
    GoogleOAuthError,
    VerifiedGoogleClaims,
    validate_desktop_loopback_redirect,
)
from .rate_limit import AuthRateLimiter
from .schemas import (
    DesktopAuthResponse,
    PublicUserPreferences,
    PublicUserProfile,
    SessionSummary,
    WebAuthResponse,
)


class AuthValidationError(ValueError):
    """400-level input or consent validation error."""


class AuthenticationFailedError(PermissionError):
    """401/403 authentication or verification failure."""


class DesktopOAuthRedirectError(AuthenticationFailedError):
    """A desktop Google sign-in failed after its transaction was identified.

    Carries the validated loopback redirect and the desktop client's own state so the
    callback can send the browser back to the waiting app with a short error code
    (instead of leaving it waiting until its timeout). Never carries secrets.
    """

    def __init__(self, message: str, *, redirect_uri: str, client_state: str, error_code: str) -> None:
        super().__init__(message)
        self.redirect_uri = redirect_uri
        self.client_state = client_state
        self.error_code = error_code


class AuthService:
    def __init__(
        self,
        *,
        settings: AuthSettings,
        repo: AuthRepository,
        email_provider: EmailProvider,
        key_manager: EdDSAKeyManager,
        google_verifier: GoogleOIDCVerifier,
        now_fn: Callable[[], datetime] = utcnow,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.email_provider = email_provider
        self.key_manager = key_manager
        self.google_verifier = google_verifier
        self.rate_limiter = AuthRateLimiter(repo, settings)
        self._now = now_fn

    def _to_public_user(self, row: Dict[str, Any]) -> PublicUserProfile:
        return PublicUserProfile(
            id=str(row["id"]),
            email=str(row["email"]),
            full_name=str(row["full_name"]),
            phone_number=row.get("phone_number"),
            avatar_url=row.get("avatar_url"),
            bio=str(row.get("bio") or ""),
            terms_version=str(row["terms_version"]),
            privacy_version=str(row["privacy_version"]),
            email_verified_at=row["email_verified_at"],
            terms_accepted_at=row["terms_accepted_at"],
            privacy_accepted_at=row["privacy_accepted_at"],
        )

    def _to_public_prefs(self, user_id: str) -> PublicUserPreferences:
        row = self.repo.get_preferences(user_id)
        if not row:
            return PublicUserPreferences()
        return PublicUserPreferences(
            reduced_motion=bool(row.get("reduced_motion", False)),
            default_nav=str(row.get("default_nav") or "dashboard"),
            converter_shortcut=str(row.get("converter_shortcut") or "Ctrl+Shift+Space"),
            sync_summary_enabled=bool(row.get("sync_summary_enabled", False)),
        )

    def _create_web_session_bundle(
        self,
        *,
        user_row: Dict[str, Any],
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        now: datetime,
    ) -> Tuple[str, WebAuthResponse]:
        session_id = str(uuid.uuid4())
        raw_token = generate_opaque_token(32)
        token_hash = hash_opaque_token(raw_token)
        idle_exp = now + timedelta(seconds=self.settings.web_session_idle_seconds)
        max_exp = now + timedelta(seconds=self.settings.web_session_max_seconds)
        self.repo.create_session(
            session_id=session_id,
            user_id=str(user_row["id"]),
            platform="web",
            token_hash=token_hash,
            device_label=device_label or "Web Browser",
            user_agent=user_agent,
            ip_address=ip_address,
            idle_expires_at=idle_exp,
            max_expires_at=max_exp,
            now=now,
        )
        csrf_token = compute_csrf_token(self.settings.csrf_secret, session_id)
        self.repo.log_audit_event(
            user_id=str(user_row["id"]),
            event_type="session_created",
            platform="web",
            ip_address=ip_address,
            metadata={"session_id": session_id},
            now=now,
        )
        return raw_token, WebAuthResponse(
            user=self._to_public_user(user_row),
            preferences=self._to_public_prefs(str(user_row["id"])),
            csrf_token=csrf_token,
            session_id=session_id,
        )

    def _create_desktop_session_bundle(
        self,
        *,
        user_row: Dict[str, Any],
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        now: datetime,
    ) -> DesktopAuthResponse:
        session_id = str(uuid.uuid4())
        refresh_token = mint_desktop_refresh_token(self.settings.oauth_state_secret, session_id)
        token_hash = hash_opaque_token(refresh_token)
        idle_exp = now + timedelta(seconds=self.settings.desktop_refresh_ttl_seconds)
        max_exp = now + timedelta(seconds=self.settings.desktop_refresh_ttl_seconds)
        self.repo.create_session(
            session_id=session_id,
            user_id=str(user_row["id"]),
            platform="desktop",
            token_hash=token_hash,
            device_label=device_label or "Windows Desktop",
            user_agent=user_agent,
            ip_address=ip_address,
            idle_expires_at=idle_exp,
            max_expires_at=max_exp,
            now=now,
        )
        access_jwt = self.key_manager.issue_desktop_access_jwt(
            user_id=str(user_row["id"]),
            email=str(user_row["email"]),
            session_id=session_id,
            ttl_seconds=self.settings.desktop_access_ttl_seconds,
            issuer=self.settings.token_issuer,
        )
        offline_lease = self.key_manager.issue_desktop_offline_lease(
            user_id=str(user_row["id"]),
            email=str(user_row["email"]),
            session_id=session_id,
            ttl_seconds=self.settings.desktop_offline_lease_ttl_seconds,
            issuer=self.settings.token_issuer,
        )
        self.repo.log_audit_event(
            user_id=str(user_row["id"]),
            event_type="session_created",
            platform="desktop",
            ip_address=ip_address,
            metadata={"session_id": session_id},
            now=now,
        )
        return DesktopAuthResponse(
            user=self._to_public_user(user_row),
            preferences=self._to_public_prefs(str(user_row["id"])),
            access_jwt=access_jwt,
            desktop_offline_lease=offline_lease,
            refresh_token=refresh_token,
            access_expires_in_seconds=self.settings.desktop_access_ttl_seconds,
            offline_lease_expires_in_seconds=self.settings.desktop_offline_lease_ttl_seconds,
            session_id=session_id,
        )

    # ------------------------------------------------------------------
    # Email OTP Registration & Passwordless Login
    # ------------------------------------------------------------------

    def _deliver_otp_email(
        self,
        send: Callable[[], None],
        *,
        email_norm: str,
        ip_address: Optional[str],
        now: datetime,
        purpose: str,
        user_id: Optional[str],
    ) -> None:
        """Runs one OTP-flow email send. On failure: counts it in the separate failed-delivery
        buckets, audits it (no address, no code) and re-raises; nothing else has changed yet."""
        try:
            send()
        except EmailDeliveryError as err:
            self.rate_limiter.record_failed_delivery(email_normalized=email_norm, ip_address=ip_address, now=now)
            self.repo.log_audit_event(
                user_id=user_id,
                event_type="otp_delivery_failed",
                platform="auth",
                ip_address=ip_address,
                metadata={"purpose": purpose, "permanent": bool(err.permanent)},
                now=now,
            )
            raise

    def start_registration(
        self,
        *,
        full_name: str,
        email: str,
        phone_number: Optional[str],
        accepted_terms: bool,
        accepted_privacy: bool,
        terms_version: Optional[str],
        privacy_version: Optional[str],
        ip_address: Optional[str],
    ) -> str:
        if not accepted_terms or not accepted_privacy:
            raise AuthValidationError(
                "You must accept both the Terms of Service and Privacy Policy to register."
            )
        t_ver = (terms_version or self.settings.current_terms_version).strip()
        p_ver = (privacy_version or self.settings.current_privacy_version).strip()
        if t_ver != self.settings.current_terms_version or p_ver != self.settings.current_privacy_version:
            raise AuthValidationError("Accepted Terms/Privacy version does not match current policy version.")

        now = self._now()
        email_clean = email.strip()
        email_norm = email_clean.lower()
        self.rate_limiter.check_otp_request(email_normalized=email_norm, ip_address=ip_address, now=now)

        # Anti-enumeration: do not reveal if account already exists. The address still gets
        # exactly one email (a notice instead of a code), so success, failure and timing
        # depend only on the address, never on whether an account exists.
        existing = self.repo.get_user_by_email(email_norm)
        if existing is not None:
            self._deliver_otp_email(
                lambda: self.email_provider.send_account_notice_email(to_email=email_clean, kind="register_existing"),
                email_norm=email_norm, ip_address=ip_address, now=now, purpose="register",
                user_id=str(existing["id"]),
            )
            self.rate_limiter.record_otp_request(email_normalized=email_norm, ip_address=ip_address, now=now)
            self.repo.log_audit_event(
                user_id=str(existing["id"]),
                event_type="register_existing_email_suppressed",
                platform="auth",
                ip_address=ip_address,
                metadata={},
                now=now,
            )
            return "If eligible, a verification code has been sent to your email."

        challenge_id = str(uuid.uuid4())
        salt = generate_opaque_token(16)
        otp_code = generate_numeric_otp(6)
        otp_digest = hash_otp(self.settings.otp_pepper, challenge_id, salt, otp_code)
        expires_at = now + timedelta(seconds=self.settings.otp_ttl_seconds)

        # Send first. Only after the provider accepted the email is the challenge stored
        # (which retires older codes) and the request counted: a failed send leaves the
        # user's previous code valid and does not use up their allowance.
        self._deliver_otp_email(
            lambda: self.email_provider.send_otp_email(
                to_email=email_clean,
                full_name=full_name.strip(),
                otp_code=otp_code,
                purpose="register",
                ttl_minutes=max(1, self.settings.otp_ttl_seconds // 60),
            ),
            email_norm=email_norm, ip_address=ip_address, now=now, purpose="register", user_id=None,
        )
        self.repo.create_otp_challenge(
            challenge_id=challenge_id,
            email_normalized=email_norm,
            purpose="register",
            otp_hmac=otp_digest,
            salt=salt,
            pending_profile={
                "email": email_clean,
                "full_name": full_name.strip(),
                "phone_number": phone_number,
                "terms_version": t_ver,
                "privacy_version": p_ver,
            },
            max_attempts=self.settings.otp_max_attempts,
            expires_at=expires_at,
            request_ip=ip_address,
            now=now,
        )
        self.rate_limiter.record_otp_request(email_normalized=email_norm, ip_address=ip_address, now=now)
        self.repo.log_audit_event(
            user_id=None,
            event_type="otp_requested",
            platform="auth",
            ip_address=ip_address,
            metadata={"purpose": "register"},
            now=now,
        )
        return "If eligible, a verification code has been sent to your email."

    def request_login_otp(self, *, email: str, ip_address: Optional[str]) -> str:
        now = self._now()
        email_clean = email.strip()
        email_norm = email_clean.lower()
        self.rate_limiter.check_otp_request(email_normalized=email_norm, ip_address=ip_address, now=now)

        user = self.repo.get_user_by_email(email_norm)
        if user is None or user.get("status") != "active":
            # Anti-enumeration: one email to the address either way (see start_registration).
            self._deliver_otp_email(
                lambda: self.email_provider.send_account_notice_email(to_email=email_clean, kind="login_unknown"),
                email_norm=email_norm, ip_address=ip_address, now=now, purpose="login",
                user_id=str(user["id"]) if user else None,
            )
            self.rate_limiter.record_otp_request(email_normalized=email_norm, ip_address=ip_address, now=now)
            self.repo.log_audit_event(
                user_id=None,
                event_type="otp_login_unknown_or_inactive",
                platform="auth",
                ip_address=ip_address,
                metadata={},
                now=now,
            )
            return "If an account exists for this email, a verification code has been sent."

        challenge_id = str(uuid.uuid4())
        salt = generate_opaque_token(16)
        otp_code = generate_numeric_otp(6)
        otp_digest = hash_otp(self.settings.otp_pepper, challenge_id, salt, otp_code)
        expires_at = now + timedelta(seconds=self.settings.otp_ttl_seconds)

        self._deliver_otp_email(
            lambda: self.email_provider.send_otp_email(
                to_email=str(user["email"]),
                full_name=str(user["full_name"]),
                otp_code=otp_code,
                purpose="login",
                ttl_minutes=max(1, self.settings.otp_ttl_seconds // 60),
            ),
            email_norm=email_norm, ip_address=ip_address, now=now, purpose="login", user_id=str(user["id"]),
        )
        self.repo.create_otp_challenge(
            challenge_id=challenge_id,
            email_normalized=email_norm,
            purpose="login",
            otp_hmac=otp_digest,
            salt=salt,
            pending_profile=None,
            max_attempts=self.settings.otp_max_attempts,
            expires_at=expires_at,
            request_ip=ip_address,
            now=now,
        )
        self.rate_limiter.record_otp_request(email_normalized=email_norm, ip_address=ip_address, now=now)
        self.repo.log_audit_event(
            user_id=str(user["id"]),
            event_type="otp_requested",
            platform="auth",
            ip_address=ip_address,
            metadata={"purpose": "login"},
            now=now,
        )
        return "If an account exists for this email, a verification code has been sent."

    def _verify_otp_identity(
        self,
        *,
        email: str,
        otp: str,
        purpose: str,
        ip_address: Optional[str],
    ) -> Dict[str, Any]:
        now = self._now()
        email_norm = email.strip().lower()

        result = self.repo.verify_and_consume_otp(
            email_normalized=email_norm,
            purpose=purpose,
            now=now,
            verify_fn=lambda cid, salt, expected: verify_otp_hmac(
                self.settings.otp_pepper, cid, salt, otp, expected
            ),
        )
        status_val = result["status"]
        if status_val == "missing":
            raise AuthenticationFailedError("Invalid or expired verification code.")
        if status_val == "expired":
            raise AuthenticationFailedError("Verification code has expired. Please request a new one.")
        if status_val == "locked":
            self.repo.log_audit_event(
                user_id=None,
                event_type="otp_locked",
                platform="auth",
                ip_address=ip_address,
                metadata={"purpose": purpose},
                now=now,
            )
            raise AuthenticationFailedError("Too many failed attempts. Please request a new verification code.")
        if status_val != "ok":
            self.repo.log_audit_event(
                user_id=None,
                event_type="otp_failed",
                platform="auth",
                ip_address=ip_address,
                metadata={"purpose": purpose},
                now=now,
            )
            raise AuthenticationFailedError("Invalid verification code.")

        if purpose == "register":
            pending = result.get("pending_profile") or {}
            try:
                user_row = self.repo.create_user_with_identity(
                    email=str(pending.get("email") or email.strip()),
                    email_normalized=email_norm,
                    full_name=str(pending.get("full_name") or email_norm.split("@", 1)[0]),
                    phone_number=pending.get("phone_number"),
                    avatar_url=None,
                    terms_version=str(pending.get("terms_version") or self.settings.current_terms_version),
                    privacy_version=str(pending.get("privacy_version") or self.settings.current_privacy_version),
                    provider="email_otp",
                    provider_subject=email_norm,
                    email_verified=True,
                    now=now,
                )
            except DuplicateAccountError as exc:
                raise AuthenticationFailedError("Account already exists. Please sign in.") from exc

            self.repo.log_audit_event(
                user_id=str(user_row["id"]),
                event_type="user_registered",
                platform="auth",
                ip_address=ip_address,
                metadata={
                    "provider": "email_otp",
                    "terms_version": user_row["terms_version"],
                    "privacy_version": user_row["privacy_version"],
                },
                now=now,
            )
            try:
                self.email_provider.send_welcome_email(
                    to_email=str(user_row["email"]),
                    full_name=str(user_row["full_name"]),
                )
            except Exception:
                # Account creation succeeds even if non-critical welcome mail fails
                pass
            return user_row

        # purpose == 'login'
        user_row = self.repo.get_user_by_email(email_norm)
        if not user_row or user_row.get("status") != "active":
            raise AuthenticationFailedError("Account is unavailable or suspended.")
        self.repo.upsert_identity_link(
            user_id=str(user_row["id"]),
            provider="email_otp",
            provider_subject=email_norm,
            provider_email=email_norm,
            email_verified=True,
            now=now,
        )
        self.repo.log_audit_event(
            user_id=str(user_row["id"]),
            event_type="otp_verified",
            platform="auth",
            ip_address=ip_address,
            metadata={"purpose": "login"},
            now=now,
        )
        return user_row

    def verify_otp_for_web(
        self,
        *,
        email: str,
        otp: str,
        purpose: str,
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
    ) -> Tuple[str, WebAuthResponse]:
        user_row = self._verify_otp_identity(email=email, otp=otp, purpose=purpose, ip_address=ip_address)
        return self._create_web_session_bundle(
            user_row=user_row,
            device_label=device_label,
            user_agent=user_agent,
            ip_address=ip_address,
            now=self._now(),
        )

    def verify_otp_for_desktop(
        self,
        *,
        email: str,
        otp: str,
        purpose: str,
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
    ) -> DesktopAuthResponse:
        user_row = self._verify_otp_identity(email=email, otp=otp, purpose=purpose, ip_address=ip_address)
        return self._create_desktop_session_bundle(
            user_row=user_row,
            device_label=device_label,
            user_agent=user_agent,
            ip_address=ip_address,
            now=self._now(),
        )

    # ------------------------------------------------------------------
    # Google OAuth / OIDC + Post-OAuth Onboarding Consent
    # ------------------------------------------------------------------

    def start_google_oauth(
        self,
        *,
        platform: str,
        desktop_redirect_uri: Optional[str] = None,
        desktop_code_challenge: Optional[str] = None,
        desktop_client_state: Optional[str] = None,
    ) -> Tuple[str, str]:
        if platform not in ("web", "desktop"):
            raise AuthValidationError("Platform must be 'web' or 'desktop'.")

        validated_redirect: Optional[str] = None
        client_state: Optional[str] = None
        if platform == "desktop":
            validated_redirect = validate_desktop_loopback_redirect(desktop_redirect_uri)
            if not is_valid_s256_challenge(desktop_code_challenge):
                raise AuthValidationError("Valid PKCE S256 code_challenge is required for desktop OAuth.")
            if not is_valid_client_state(desktop_client_state):
                raise AuthValidationError("A client-generated state value is required for desktop OAuth.")
            client_state = desktop_client_state

        now = self._now()
        state = generate_opaque_token(24)
        nonce = generate_opaque_token(24)
        code_verifier = generate_opaque_token(48)
        code_challenge = pkce_s256_challenge(code_verifier)
        verifier_enc = seal_oauth_transaction_secret(
            self.settings.oauth_state_secret,
            code_verifier=code_verifier,
            client_state=client_state,
        )

        self.repo.save_oauth_transaction(
            state=state,
            nonce=nonce,
            code_verifier_enc=verifier_enc,
            platform=platform,
            desktop_redirect_uri=validated_redirect,
            desktop_code_challenge=desktop_code_challenge,
            expires_at=now + timedelta(seconds=self.settings.oauth_tx_ttl_seconds),
            now=now,
        )
        auth_url = self.google_verifier.build_authorization_url(
            state=state,
            nonce=nonce,
            code_challenge=code_challenge,
        )
        return state, auth_url

    def handle_google_callback(
        self,
        *,
        code: str,
        state: str,
        expected_web_state: Optional[str],
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
    ) -> Dict[str, Any]:
        now = self._now()
        tx = self.repo.consume_oauth_transaction(state=state, now=now)
        if not tx:
            raise AuthenticationFailedError("Invalid, expired, or already used OAuth state.")

        platform = str(tx["platform"])
        if platform == "web":
            if not expected_web_state or expected_web_state != state:
                raise AuthenticationFailedError("OAuth browser state cookie mismatch.")

        code_verifier, client_state = open_oauth_transaction_secret(
            self.settings.oauth_state_secret, str(tx["code_verifier_enc"])
        )
        if platform == "desktop":
            if not client_state:
                # Transactions started before client state existed cannot be completed safely.
                raise AuthenticationFailedError("Desktop sign-in must be restarted from the TaskPilot app.")
            try:
                return self._handle_google_callback_inner(
                    tx=tx,
                    platform=platform,
                    code=code,
                    code_verifier=code_verifier,
                    client_state=client_state,
                    device_label=device_label,
                    user_agent=user_agent,
                    ip_address=ip_address,
                    now=now,
                )
            except (AuthenticationFailedError, GoogleOAuthError) as exc:
                if isinstance(exc, DesktopOAuthRedirectError):
                    raise
                raise DesktopOAuthRedirectError(
                    str(exc),
                    redirect_uri=str(tx["desktop_redirect_uri"]),
                    client_state=client_state,
                    error_code="server_error",
                ) from exc
        return self._handle_google_callback_inner(
            tx=tx,
            platform=platform,
            code=code,
            code_verifier=code_verifier,
            client_state=None,
            device_label=device_label,
            user_agent=user_agent,
            ip_address=ip_address,
            now=now,
        )

    def abort_desktop_google_oauth(self, *, state: str) -> Optional[Tuple[str, str]]:
        """Google reported an error (e.g. the user cancelled) for a desktop transaction.

        Consumes the transaction so it can never be completed later, and returns
        (loopback redirect_uri, client_state) so the waiting app can be told. Returns None
        for unknown/expired/web transactions; web transactions are left untouched.
        """
        now = self._now()
        tx = self.repo.consume_oauth_transaction(state=state, now=now, platform="desktop")
        if not tx:
            return None
        try:
            _verifier, client_state = open_oauth_transaction_secret(
                self.settings.oauth_state_secret, str(tx["code_verifier_enc"])
            )
        except Exception:
            return None
        if not client_state or not tx.get("desktop_redirect_uri"):
            return None
        return str(tx["desktop_redirect_uri"]), client_state

    def _handle_google_callback_inner(
        self,
        *,
        tx: Dict[str, Any],
        platform: str,
        code: str,
        code_verifier: str,
        client_state: Optional[str],
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        now: datetime,
    ) -> Dict[str, Any]:
        claims: VerifiedGoogleClaims = self.google_verifier.exchange_and_verify(
            code=code,
            code_verifier=code_verifier,
            expected_nonce=str(tx["nonce"]),
        )

        # Look up existing user by immutable Google subject first, then verified email
        user_row = self.repo.get_user_by_identity("google", claims.sub)
        if user_row is None:
            user_row = self.repo.get_user_by_email(claims.email_normalized)
            if user_row is not None:
                if user_row.get("status") != "active":
                    raise AuthenticationFailedError("Account is suspended or disabled.")
                self.repo.upsert_identity_link(
                    user_id=str(user_row["id"]),
                    provider="google",
                    provider_subject=claims.sub,
                    provider_email=claims.email_normalized,
                    email_verified=claims.email_verified,
                    now=now,
                )

        if user_row is not None:
            if user_row.get("status") != "active":
                raise AuthenticationFailedError("Account is suspended or disabled.")
            self.repo.log_audit_event(
                user_id=str(user_row["id"]),
                event_type="google_login",
                platform=platform,
                ip_address=ip_address,
                metadata={},
                now=now,
            )
            if platform == "web":
                raw_cookie, web_resp = self._create_web_session_bundle(
                    user_row=user_row,
                    device_label=device_label,
                    user_agent=user_agent,
                    ip_address=ip_address,
                    now=now,
                )
                return {
                    "outcome": "web_authenticated",
                    "session_cookie": raw_cookie,
                    "response": web_resp,
                }
            # Desktop existing user -> issue 60s PKCE-bound desktop_auth_code
            desktop_code = generate_opaque_token(32)
            self.repo.create_desktop_auth_code(
                code_hash=hash_opaque_token(desktop_code),
                user_id=str(user_row["id"]),
                code_challenge=str(tx["desktop_code_challenge"]),
                expires_at=now + timedelta(seconds=self.settings.desktop_code_ttl_seconds),
                now=now,
            )
            return {
                "outcome": "desktop_code",
                "code": desktop_code,
                "redirect_uri": tx["desktop_redirect_uri"],
                "state": client_state,
            }

        # Brand-new Google user -> DO NOT create users row yet; require post-OAuth onboarding consent
        raw_onboarding = generate_opaque_token(32)
        self.repo.create_onboarding_token(
            token_hash=hash_opaque_token(raw_onboarding),
            provider="google",
            provider_subject=claims.sub,
            email=claims.email,
            email_normalized=claims.email_normalized,
            full_name=claims.full_name,
            avatar_url=claims.avatar_url,
            email_verified=True,
            platform=platform,
            desktop_code_challenge=tx.get("desktop_code_challenge"),
            desktop_redirect_uri=tx.get("desktop_redirect_uri"),
            expires_at=now + timedelta(seconds=self.settings.onboarding_token_ttl_seconds),
            now=now,
        )
        self.repo.log_audit_event(
            user_id=None,
            event_type="google_onboarding_started",
            platform=platform,
            ip_address=ip_address,
            metadata={},
            now=now,
        )
        return {
            "outcome": "onboarding_required",
            "platform": platform,
            "onboarding_token": raw_onboarding,
            "email": claims.email,
            "full_name": claims.full_name,
            "state": client_state,
            "redirect_uri": tx.get("desktop_redirect_uri"),
        }

    def complete_google_registration(
        self,
        *,
        onboarding_token: str,
        accepted_terms: bool,
        accepted_privacy: bool,
        terms_version: Optional[str],
        privacy_version: Optional[str],
        phone_number: Optional[str],
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
        code_verifier: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not accepted_terms or not accepted_privacy:
            raise AuthValidationError(
                "You must accept both the Terms of Service and Privacy Policy to complete registration."
            )
        t_ver = (terms_version or self.settings.current_terms_version).strip()
        p_ver = (privacy_version or self.settings.current_privacy_version).strip()
        if t_ver != self.settings.current_terms_version or p_ver != self.settings.current_privacy_version:
            raise AuthValidationError("Accepted Terms/Privacy version does not match current policy version.")

        now = self._now()
        pending = self.repo.consume_onboarding_token(
            token_hash=hash_opaque_token(onboarding_token),
            now=now,
        )
        if not pending:
            raise AuthenticationFailedError("Onboarding token is invalid or has expired.")

        if str(pending["platform"]) == "desktop":
            # The onboarding token travels through the browser (loopback URL), so holding
            # it is not proof of being the app that started sign-in. Desktop sign-up must
            # also present the PKCE verifier for the challenge bound to this token. The
            # token is already consumed, so a missing or wrong proof cannot be retried.
            challenge = pending.get("desktop_code_challenge")
            if not challenge or not code_verifier or not verify_pkce_s256(code_verifier, str(challenge)):
                self.repo.log_audit_event(
                    user_id=None,
                    event_type="google_onboarding_pkce_failed",
                    platform="desktop",
                    ip_address=ip_address,
                    metadata={},
                    now=now,
                )
                raise AuthenticationFailedError(
                    "Desktop sign-up could not be verified. Please continue with Google again."
                )

        try:
            user_row = self.repo.create_user_with_identity(
                email=str(pending["email"]),
                email_normalized=str(pending["email_normalized"]),
                full_name=str(pending["full_name"]),
                phone_number=phone_number,
                avatar_url=pending.get("avatar_url"),
                terms_version=t_ver,
                privacy_version=p_ver,
                provider="google",
                provider_subject=str(pending["provider_subject"]),
                email_verified=bool(pending["email_verified"]),
                now=now,
            )
        except DuplicateAccountError as exc:
            raise AuthenticationFailedError("An account already exists for this identity or email.") from exc

        platform = str(pending["platform"])
        self.repo.log_audit_event(
            user_id=str(user_row["id"]),
            event_type="user_registered",
            platform=platform,
            ip_address=ip_address,
            metadata={
                "provider": "google",
                "terms_version": t_ver,
                "privacy_version": p_ver,
            },
            now=now,
        )
        try:
            self.email_provider.send_welcome_email(
                to_email=str(user_row["email"]),
                full_name=str(user_row["full_name"]),
            )
        except Exception:
            pass

        if platform == "web":
            raw_cookie, web_resp = self._create_web_session_bundle(
                user_row=user_row,
                device_label=device_label,
                user_agent=user_agent,
                ip_address=ip_address,
                now=now,
            )
            return {
                "outcome": "web_authenticated",
                "session_cookie": raw_cookie,
                "response": web_resp,
            }

        desktop_code = generate_opaque_token(32)
        self.repo.create_desktop_auth_code(
            code_hash=hash_opaque_token(desktop_code),
            user_id=str(user_row["id"]),
            code_challenge=str(pending["desktop_code_challenge"]),
            expires_at=now + timedelta(seconds=self.settings.desktop_code_ttl_seconds),
            now=now,
        )
        return {
            "outcome": "desktop_code",
            "code": desktop_code,
            "redirect_uri": pending.get("desktop_redirect_uri"),
        }

    # ------------------------------------------------------------------
    # Desktop Token Exchange, Refresh Rotation, Web Session & Revocation
    # ------------------------------------------------------------------

    def exchange_desktop_auth_code(
        self,
        *,
        code: str,
        code_verifier: str,
        device_label: Optional[str],
        user_agent: Optional[str],
        ip_address: Optional[str],
    ) -> DesktopAuthResponse:
        now = self._now()
        code_row = self.repo.consume_desktop_auth_code(
            code_hash=hash_opaque_token(code),
            now=now,
        )
        if not code_row:
            raise AuthenticationFailedError("Authorization code is invalid or expired.")
        if not verify_pkce_s256(code_verifier, str(code_row["code_challenge"])):
            raise AuthenticationFailedError("PKCE verification failed.")

        user_row = self.repo.get_user_by_id(str(code_row["user_id"]))
        if not user_row or user_row.get("status") != "active":
            raise AuthenticationFailedError("Account is inactive or missing.")

        return self._create_desktop_session_bundle(
            user_row=user_row,
            device_label=device_label,
            user_agent=user_agent,
            ip_address=ip_address,
            now=now,
        )

    def refresh_desktop_session(
        self,
        *,
        refresh_token: str,
        ip_address: Optional[str],
    ) -> DesktopAuthResponse:
        now = self._now()
        old_hash = hash_opaque_token(refresh_token)
        sess = self.repo.get_session_by_token_hash(old_hash)
        if not sess:
            self._revoke_on_refresh_replay(refresh_token, ip_address=ip_address)
            raise AuthenticationFailedError("Session is revoked or invalid.")
        if sess.get("platform") != "desktop" or sess.get("revoked_at") is not None:
            raise AuthenticationFailedError("Session is revoked or invalid.")
        if sess["idle_expires_at"] <= now or sess["max_expires_at"] <= now:
            raise AuthenticationFailedError("Session has expired. Please sign in again.")

        user_row = self.repo.get_user_by_id(str(sess["user_id"]))
        if not user_row or user_row.get("status") != "active":
            raise AuthenticationFailedError("Account is suspended or unavailable.")

        new_refresh = mint_desktop_refresh_token(self.settings.oauth_state_secret, str(sess["id"]))
        new_hash = hash_opaque_token(new_refresh)
        new_idle = min(
            now + timedelta(seconds=self.settings.desktop_refresh_ttl_seconds),
            sess["max_expires_at"],
        )
        rotated = self.repo.rotate_session_token(
            session_id=str(sess["id"]),
            old_token_hash=old_hash,
            new_token_hash=new_hash,
            now=now,
            new_idle_expires_at=new_idle,
        )
        if not rotated:
            # Lost a race with another refresh using the same token: that is token reuse too.
            self._revoke_on_refresh_replay(refresh_token, ip_address=ip_address)
            raise AuthenticationFailedError("Refresh token was already rotated or revoked.")

        access_jwt = self.key_manager.issue_desktop_access_jwt(
            user_id=str(user_row["id"]),
            email=str(user_row["email"]),
            session_id=str(sess["id"]),
            ttl_seconds=self.settings.desktop_access_ttl_seconds,
            issuer=self.settings.token_issuer,
        )
        offline_lease = self.key_manager.issue_desktop_offline_lease(
            user_id=str(user_row["id"]),
            email=str(user_row["email"]),
            session_id=str(sess["id"]),
            ttl_seconds=self.settings.desktop_offline_lease_ttl_seconds,
            issuer=self.settings.token_issuer,
        )
        self.repo.log_audit_event(
            user_id=str(user_row["id"]),
            event_type="session_rotated",
            platform="desktop",
            ip_address=ip_address,
            metadata={"session_id": str(sess["id"])},
            now=now,
        )
        return DesktopAuthResponse(
            user=self._to_public_user(user_row),
            preferences=self._to_public_prefs(str(user_row["id"])),
            access_jwt=access_jwt,
            desktop_offline_lease=offline_lease,
            refresh_token=new_refresh,
            access_expires_in_seconds=self.settings.desktop_access_ttl_seconds,
            offline_lease_expires_in_seconds=self.settings.desktop_offline_lease_ttl_seconds,
            session_id=str(sess["id"]),
        )

    def _revoke_on_refresh_replay(self, refresh_token: str, *, ip_address: Optional[str]) -> bool:
        """A server-issued refresh token that is no longer current was presented again.

        Either a stolen copy or a stale client is replaying an already-rotated token, so
        the whole session is revoked: both parties must sign in again (OAuth 2.0 Security
        BCP refresh-token reuse detection). Tokens without a valid server MAC are ignored,
        so guessing a session id cannot revoke anyone's session.
        """
        session_id = parse_desktop_refresh_token(self.settings.oauth_state_secret, refresh_token)
        if not session_id:
            return False
        sess = self.repo.get_session_by_id(session_id)
        if not sess or sess.get("platform") != "desktop" or sess.get("revoked_at") is not None:
            return False
        if sess.get("token_hash") == hash_opaque_token(refresh_token):
            return False  # still the current token: not a replay
        now = self._now()
        revoked = self.repo.revoke_session(session_id=str(sess["id"]), user_id=str(sess["user_id"]), now=now)
        if revoked:
            self.repo.log_audit_event(
                user_id=str(sess["user_id"]),
                event_type="refresh_token_reuse_detected",
                platform="desktop",
                ip_address=ip_address,
                metadata={"session_id": str(sess["id"])},
                now=now,
            )
        return revoked

    def authenticate_web_cookie(self, raw_session_token: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        now = self._now()
        sess = self.repo.get_session_by_token_hash(hash_opaque_token(raw_session_token))
        if not sess or sess.get("platform") != "web" or sess.get("revoked_at") is not None:
            raise AuthenticationFailedError("Invalid or revoked session.")
        if sess["idle_expires_at"] <= now or sess["max_expires_at"] <= now:
            raise AuthenticationFailedError("Session expired.")

        user_row = self.repo.get_user_by_id(str(sess["user_id"]))
        if not user_row or user_row.get("status") != "active":
            raise AuthenticationFailedError("Account unavailable.")

        # Sliding idle renewal when > 50% of idle window elapsed
        remaining = (sess["idle_expires_at"] - now).total_seconds()
        if remaining < (self.settings.web_session_idle_seconds * 0.5):
            new_idle = min(
                now + timedelta(seconds=self.settings.web_session_idle_seconds),
                sess["max_expires_at"],
            )
            self.repo.touch_session(session_id=str(sess["id"]), now=now, new_idle_expires_at=new_idle)
        return user_row, sess

    def authenticate_bearer_jwt(self, token: str) -> Tuple[Dict[str, Any], str]:
        claims = self.key_manager.verify_jwt(token, audience="taskpilot-api", issuer=self.settings.token_issuer)
        if claims.get("token_use") != "desktop_access":
            raise AuthenticationFailedError("Not a desktop access token.")
        # A revoked or expired session invalidates its access tokens immediately, not
        # only when the 15-minute JWT expires.
        now = self._now()
        sess = self.repo.get_session_by_id(str(claims["sid"]))
        if (
            not sess
            or sess.get("platform") != "desktop"
            or sess.get("revoked_at") is not None
            or str(sess.get("user_id")) != str(claims["sub"])
            or sess["idle_expires_at"] <= now
            or sess["max_expires_at"] <= now
        ):
            raise AuthenticationFailedError("Session is revoked or expired.")
        user_row = self.repo.get_user_by_id(str(claims["sub"]))
        if not user_row or user_row.get("status") != "active":
            raise AuthenticationFailedError("Account unavailable.")
        return user_row, str(claims["sid"])

    def issue_cloud_upload_token(self, *, user_id: str, session_id: str, job_id: str) -> Dict[str, Any]:
        """Job-scoped upload token for a signed-in web session (the caller has already
        authenticated the session, passed CSRF checks and confirmed the job is the user's)."""
        ttl = self.settings.cloud_upload_token_ttl_seconds
        token = self.key_manager.issue_cloud_upload_token(
            user_id=user_id, session_id=session_id, job_id=job_id, ttl_seconds=ttl,
            issuer=self.settings.token_issuer,
        )
        return {"upload_token": token, "expires_in": ttl}

    def authenticate_cloud_upload_token(self, token: str, *, job_id: str) -> Tuple[Dict[str, Any], str]:
        """Accepts an upload token only for its own job, while its web session is still
        valid and its user still active (logout or revocation stops uploads at once)."""
        claims = self.key_manager.verify_jwt(token, audience=CLOUD_UPLOAD_AUDIENCE, issuer=self.settings.token_issuer)
        if claims.get("token_use") != CLOUD_UPLOAD_TOKEN_USE or str(claims.get("job") or "") != str(job_id):
            raise AuthenticationFailedError("Upload token is not valid for this job.")
        now = self._now()
        sess = self.repo.get_session_by_id(str(claims["sid"]))
        if (
            not sess
            or sess.get("platform") != "web"
            or sess.get("revoked_at") is not None
            or str(sess.get("user_id")) != str(claims["sub"])
            or sess["idle_expires_at"] <= now
            or sess["max_expires_at"] <= now
        ):
            raise AuthenticationFailedError("Session is revoked or expired.")
        user_row = self.repo.get_user_by_id(str(claims["sub"]))
        if not user_row or user_row.get("status") != "active":
            raise AuthenticationFailedError("Account unavailable.")
        return user_row, str(claims["sid"])

    def logout_session(self, *, session_id: str, user_id: str, platform: str, ip_address: Optional[str]) -> bool:
        now = self._now()
        revoked = self.repo.revoke_session(session_id=session_id, user_id=user_id, now=now)
        if revoked:
            self.repo.log_audit_event(
                user_id=user_id,
                event_type="session_revoked",
                platform=platform,
                ip_address=ip_address,
                metadata={"session_id": session_id},
                now=now,
            )
        return revoked

    def revoke_replaced_web_session(
        self,
        *,
        previous_raw_token: Optional[str],
        new_raw_token: str,
        ip_address: Optional[str],
    ) -> bool:
        """After a successful web sign-in, revoke the session whose cookie this browser
        presented before (e.g. when switching accounts), because the new cookie replaces it.

        Only that one session is touched: it must be a web session, still unrevoked, and
        not the session just created. Other devices and desktop sessions are never affected.
        """
        if not previous_raw_token or previous_raw_token == new_raw_token:
            return False
        sess = self.repo.get_session_by_token_hash(hash_opaque_token(previous_raw_token))
        if not sess or sess.get("platform") != "web" or sess.get("revoked_at") is not None:
            return False
        now = self._now()
        session_id, user_id = str(sess["id"]), str(sess["user_id"])
        revoked = self.repo.revoke_session(session_id=session_id, user_id=user_id, now=now)
        if revoked:
            self.repo.log_audit_event(
                user_id=user_id,
                event_type="session_replaced",
                platform="web",
                ip_address=ip_address,
                metadata={"session_id": session_id},
                now=now,
            )
        return revoked

    def logout_desktop_by_refresh(self, *, refresh_token: str, ip_address: Optional[str]) -> bool:
        sess = self.repo.get_session_by_token_hash(hash_opaque_token(refresh_token))
        if not sess or sess.get("platform") != "desktop":
            return False
        return self.logout_session(
            session_id=str(sess["id"]),
            user_id=str(sess["user_id"]),
            platform="desktop",
            ip_address=ip_address,
        )

    def logout_all_sessions(self, *, user_id: str, platform: str, ip_address: Optional[str]) -> int:
        now = self._now()
        count = self.repo.revoke_all_user_sessions(user_id=user_id, now=now)
        self.repo.log_audit_event(
            user_id=user_id,
            event_type="logout_all",
            platform=platform,
            ip_address=ip_address,
            metadata={"revoked_count": count},
            now=now,
        )
        return count

    def list_sessions(self, user_id: str) -> List[SessionSummary]:
        now = self._now()
        rows = self.repo.list_user_sessions(user_id)
        out: List[SessionSummary] = []
        for r in rows:
            active = (
                r.get("revoked_at") is None
                and r["idle_expires_at"] > now
                and r["max_expires_at"] > now
            )
            out.append(
                SessionSummary(
                    id=str(r["id"]),
                    platform=str(r["platform"]),
                    device_label=r.get("device_label"),
                    created_at=r["created_at"],
                    last_seen_at=r["last_seen_at"],
                    idle_expires_at=r["idle_expires_at"],
                    max_expires_at=r["max_expires_at"],
                    revoked_at=r.get("revoked_at"),
                    is_active=active,
                )
            )
        return out

