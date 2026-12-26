"""
TaskPilot Google OAuth 2.0 / OIDC Integration
---------------------------------------------
Implements:
- PKCE (S256) + CSRF state + OIDC nonce generation
- Strict desktop loopback redirect validation (http://127.0.0.1:<port>/callback only)
- Authorization code -> token exchange
- Server-side Google ID token signature, issuer, audience, expiry, nonce, and email_verified checks
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, Optional, Protocol

import requests
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from .config import AuthSettings


GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
ALLOWED_GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")


@dataclass(frozen=True)
class VerifiedGoogleClaims:
    sub: str
    email: str
    email_normalized: str
    email_verified: bool
    full_name: str
    avatar_url: Optional[str]


# Tolerance for small clock differences between this server and Google when checking the
# ID token's iat/exp/nbf. Signature, issuer, audience, nonce and expiry are all still
# enforced; a token is accepted at most this many seconds outside its validity window.
ID_TOKEN_CLOCK_SKEW_SECONDS = 10


def _id_token_failure_reason(exc: BaseException) -> str:
    """Maps a google-auth verification error to a short, token-free reason code."""
    text = str(exc).lower()
    if "too early" in text:
        return "token_used_too_early"
    if "expired" in text:
        return "token_expired"
    if "audience" in text:
        return "wrong_audience"
    if "signature" in text or "certificate" in text:
        return "bad_signature"
    if "segment" in text or "decode" in text:
        return "malformed_token"
    return type(exc).__name__


class GoogleOAuthError(ValueError):
    """Raised when Google OAuth state, code exchange, or ID token verification fails."""


class GoogleOIDCVerifier(Protocol):
    def build_authorization_url(
        self,
        *,
        state: str,
        nonce: str,
        code_challenge: str,
    ) -> str: ...

    def exchange_and_verify(
        self,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str,
    ) -> VerifiedGoogleClaims: ...


def validate_desktop_loopback_redirect(raw_uri: Optional[str]) -> str:
    """Restricts desktop OAuth callbacks strictly to loopback 127.0.0.1:<port>/callback."""
    if not raw_uri or not isinstance(raw_uri, str):
        raise GoogleOAuthError("Desktop redirect URI is required.")
    parsed = urllib.parse.urlparse(raw_uri.strip())
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
        raise GoogleOAuthError("Invalid desktop loopback redirect URI.")
    if parsed.path != "/callback":
        raise GoogleOAuthError("Desktop redirect URI path must be /callback.")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise GoogleOAuthError("Desktop redirect URI cannot include query or fragment.")
    return f"http://127.0.0.1:{parsed.port}/callback"


class DefaultGoogleOIDCVerifier:
    """Production Google OIDC client using google-auth ID token verification."""

    def __init__(self, settings: AuthSettings) -> None:
        self._settings = settings

    def build_authorization_url(
        self,
        *,
        state: str,
        nonce: str,
        code_challenge: str,
    ) -> str:
        self._settings.validate_google_configured()
        params = {
            "client_id": self._settings.google_client_id,
            "redirect_uri": self._settings.google_redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"

    def exchange_and_verify(
        self,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str,
    ) -> VerifiedGoogleClaims:
        self._settings.validate_google_configured()
        try:
            token_resp = requests.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self._settings.google_client_id,
                    "client_secret": self._settings.google_client_secret,
                    "redirect_uri": self._settings.google_redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": code_verifier,
                },
                timeout=10.0,
            )
        except requests.RequestException as exc:
            raise GoogleOAuthError("Failed to contact Google token endpoint.") from exc

        if token_resp.status_code >= 400:
            raise GoogleOAuthError("Google authorization code exchange failed.")

        payload = token_resp.json()
        raw_id_token = payload.get("id_token")
        if not raw_id_token:
            raise GoogleOAuthError("Google response did not include an ID token.")

        return self.verify_raw_id_token(raw_id_token, expected_nonce=expected_nonce)

    def verify_raw_id_token(
        self,
        raw_id_token: str,
        *,
        expected_nonce: str,
        id_token_module: Any = google_id_token,
        transport_request: Any = None,
    ) -> VerifiedGoogleClaims:
        self._settings.validate_google_configured()
        req = transport_request or google_requests.Request()
        try:
            claims = id_token_module.verify_oauth2_token(
                raw_id_token,
                req,
                audience=self._settings.google_client_id,
                clock_skew_in_seconds=ID_TOKEN_CLOCK_SKEW_SECONDS,
            )
        except Exception as exc:
            # Fixed message + reason code only: the library's own message can quote parts
            # of the token, and this text reaches logs and (desktop) error responses.
            raise GoogleOAuthError(f"Invalid Google ID token ({_id_token_failure_reason(exc)}).") from None

        iss = claims.get("iss")
        if iss not in ALLOWED_GOOGLE_ISSUERS:
            raise GoogleOAuthError("Untrusted Google ID token issuer.")

        aud = claims.get("aud")
        if aud != self._settings.google_client_id:
            raise GoogleOAuthError("Google ID token audience mismatch.")

        nonce = claims.get("nonce")
        if not nonce or nonce != expected_nonce:
            raise GoogleOAuthError("Google ID token nonce mismatch.")

        email_verified = claims.get("email_verified")
        if email_verified is not True:
            raise GoogleOAuthError("Google account email is not verified.")

        sub = str(claims.get("sub") or "").strip()
        email = str(claims.get("email") or "").strip()
        if not sub or not email:
            raise GoogleOAuthError("Google ID token missing subject or email.")

        full_name = str(claims.get("name") or email.split("@", 1)[0]).strip()
        avatar_url = str(claims.get("picture") or "").strip() or None

        return VerifiedGoogleClaims(
            sub=sub,
            email=email,
            email_normalized=email.lower(),
            email_verified=True,
            full_name=full_name,
            avatar_url=avatar_url,
        )

