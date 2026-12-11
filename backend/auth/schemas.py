"""
TaskPilot Cloud Authentication Pydantic Schemas
---------------------------------------------
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_OTP_RE = re.compile(r"^\d{6}$")


def _clean_email(raw: str) -> str:
    val = (raw or "").strip()
    if not val or len(val) > 254 or not _EMAIL_RE.match(val):
        raise ValueError("Please enter a valid email address.")
    return val


class RegisterStartRequest(BaseModel):
    full_name: str = Field(..., min_length=1, max_length=120)
    email: str = Field(..., min_length=3, max_length=254)
    phone_number: Optional[str] = Field(default=None, max_length=32)
    accepted_terms: bool = Field(...)
    accepted_privacy: bool = Field(...)
    terms_version: Optional[str] = Field(default=None, max_length=64)
    privacy_version: Optional[str] = Field(default=None, max_length=64)

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must be at least 2 characters.")
        return cleaned

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        return _clean_email(v)

    @field_validator("phone_number")
    @classmethod
    def _validate_phone(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        if not re.match(r"^[+\d\s().-]{6,32}$", cleaned):
            raise ValueError("Invalid phone number format.")
        return cleaned


class OtpLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        return _clean_email(v)


class OtpVerifyRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    otp: str = Field(..., min_length=6, max_length=6)
    purpose: str = Field(..., pattern="^(register|login)$")
    device_label: Optional[str] = Field(default=None, max_length=120)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        return _clean_email(v)

    @field_validator("otp")
    @classmethod
    def _validate_otp(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not _OTP_RE.match(cleaned):
            raise ValueError("Verification code must be 6 digits.")
        return cleaned


class GoogleCompleteRegistrationRequest(BaseModel):
    onboarding_token: str = Field(..., min_length=16, max_length=512)
    accepted_terms: bool = Field(...)
    accepted_privacy: bool = Field(...)
    terms_version: Optional[str] = Field(default=None, max_length=64)
    privacy_version: Optional[str] = Field(default=None, max_length=64)
    phone_number: Optional[str] = Field(default=None, max_length=32)
    device_label: Optional[str] = Field(default=None, max_length=120)
    # Desktop sign-up only: the PKCE verifier of the app that started Google sign-in.
    # Ignored for web sign-up (bound to the browser by the OAuth transaction cookie).
    code_verifier: Optional[str] = Field(default=None, min_length=43, max_length=128)


class DesktopCodeExchangeRequest(BaseModel):
    code: str = Field(..., min_length=16, max_length=512)
    code_verifier: str = Field(..., min_length=43, max_length=128)
    device_label: Optional[str] = Field(default=None, max_length=120)


class DesktopRefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=16, max_length=512)


class DesktopLogoutRequest(BaseModel):
    refresh_token: Optional[str] = Field(default=None, max_length=512)


class GenericMessageResponse(BaseModel):
    ok: bool = True
    message: str


class PublicUserProfile(BaseModel):
    id: str
    email: str
    full_name: str
    phone_number: Optional[str] = None
    avatar_url: Optional[str] = None
    bio: str = ""
    terms_version: str
    privacy_version: str
    email_verified_at: datetime
    terms_accepted_at: datetime
    privacy_accepted_at: datetime


class PublicUserPreferences(BaseModel):
    reduced_motion: bool = False
    default_nav: str = "dashboard"
    converter_shortcut: str = "Ctrl+Shift+Space"
    sync_summary_enabled: bool = False


class WebAuthResponse(BaseModel):
    authenticated: bool = True
    user: PublicUserProfile
    preferences: PublicUserPreferences
    csrf_token: str
    session_id: str


class DesktopAuthResponse(BaseModel):
    authenticated: bool = True
    user: PublicUserProfile
    preferences: PublicUserPreferences
    access_jwt: str
    desktop_offline_lease: str
    refresh_token: str
    token_type: str = "Bearer"
    access_expires_in_seconds: int
    offline_lease_expires_in_seconds: int
    session_id: str


class GoogleOnboardingResponse(BaseModel):
    onboarding_required: bool = True
    platform: str
    onboarding_token: Optional[str] = None
    code: Optional[str] = None
    redirect_uri: Optional[str] = None
    email: Optional[str] = None
    full_name: Optional[str] = None


class SessionSummary(BaseModel):
    id: str
    platform: str
    device_label: Optional[str] = None
    created_at: datetime
    last_seen_at: datetime
    idle_expires_at: datetime
    max_expires_at: datetime
    revoked_at: Optional[datetime] = None
    is_active: bool


class SessionListResponse(BaseModel):
    sessions: List[SessionSummary]


class AuthCapabilitiesResponse(BaseModel):
    runtime_mode: str
    env: str
    email_mode: str
    email_delivery_ready: bool = True
    google_oauth_enabled: bool
    web_max_file_bytes: int
    web_max_batch_bytes: int
    desktop_offline_grace_hours: int
    current_terms_version: str
    current_privacy_version: str

