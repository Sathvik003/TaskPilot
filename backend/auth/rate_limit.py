"""
TaskPilot OTP & Auth Abuse Rate Limiter
---------------------------------------
Enforces:
- Per-email resend cooldown (e.g. 60 seconds)
- Per-email hourly send cap (e.g. 5 sends/hour)
- Per-IP sliding window limit (e.g. 15 sends/15 minutes)
- Failed deliveries in separate buckets with the same ceilings (they never use up the
  normal allowance, but are capped so a failing provider cannot be hammered)
Records buckets strictly against the requested email string (never checking user existence first)
so rate-limit enforcement preserves anti-enumeration guarantees.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from .config import AuthSettings
from .db import AuthRepository


class RateLimitExceededError(Exception):
    """Raised when an OTP/auth request exceeds configured abuse limits."""

    def __init__(self, message: str, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class AuthRateLimiter:
    def __init__(self, repo: AuthRepository, settings: AuthSettings) -> None:
        self._repo = repo
        self._settings = settings

    # Failed deliveries are counted in separate buckets: a send that never reached the user
    # must not use up the user's normal allowance, but it must not be free either (a broken
    # or rejecting provider could otherwise be hammered). Same ceilings as the normal
    # buckets, plus a short per-address pause between failed attempts.
    FAILED_DELIVERY_COOLDOWN_SECONDS = 15

    def check_otp_request(
        self,
        *,
        email_normalized: str,
        ip_address: Optional[str],
        now: datetime,
    ) -> None:
        """Raises RateLimitExceededError if a new OTP send is not allowed. Records nothing."""
        email_bucket = f"otp_email:{email_normalized}"
        latest = self._repo.get_latest_rate_event_time(bucket_key=email_bucket)
        if latest is not None:
            elapsed = (now - latest).total_seconds()
            if elapsed < self._settings.otp_cooldown_seconds:
                retry_after = int(self._settings.otp_cooldown_seconds - elapsed) + 1
                raise RateLimitExceededError(
                    "Please wait before requesting another verification code.",
                    retry_after_seconds=retry_after,
                )

        hourly_since = now - timedelta(hours=1)
        hourly_count = self._repo.count_rate_events_since(bucket_key=email_bucket, since=hourly_since)
        if hourly_count >= self._settings.otp_hourly_email_limit:
            raise RateLimitExceededError(
                "Hourly verification code limit reached. Please try again later.",
                retry_after_seconds=3600,
            )

        ip_key = f"otp_ip:{ip_address or 'unknown'}"
        ip_since = now - timedelta(seconds=self._settings.otp_ip_window_seconds)
        ip_count = self._repo.count_rate_events_since(bucket_key=ip_key, since=ip_since)
        if ip_count >= self._settings.otp_ip_window_limit:
            raise RateLimitExceededError(
                "Too many authentication requests from this network. Please try again later.",
                retry_after_seconds=self._settings.otp_ip_window_seconds,
            )

        fail_email = f"otp_fail_email:{email_normalized}"
        latest_fail = self._repo.get_latest_rate_event_time(bucket_key=fail_email)
        if latest_fail is not None:
            elapsed = (now - latest_fail).total_seconds()
            if elapsed < self.FAILED_DELIVERY_COOLDOWN_SECONDS:
                raise RateLimitExceededError(
                    "Please wait a moment before trying to send another code.",
                    retry_after_seconds=int(self.FAILED_DELIVERY_COOLDOWN_SECONDS - elapsed) + 1,
                )
        if self._repo.count_rate_events_since(bucket_key=fail_email, since=hourly_since) >= self._settings.otp_hourly_email_limit:
            raise RateLimitExceededError(
                "We could not deliver email to this address several times. Please try again later or continue with Google.",
                retry_after_seconds=3600,
            )
        fail_ip = f"otp_fail_ip:{ip_address or 'unknown'}"
        if self._repo.count_rate_events_since(bucket_key=fail_ip, since=ip_since) >= self._settings.otp_ip_window_limit:
            raise RateLimitExceededError(
                "Email sign-in is temporarily unavailable. Please try again later or continue with Google.",
                retry_after_seconds=self._settings.otp_ip_window_seconds,
            )

    def record_otp_request(self, *, email_normalized: str, ip_address: Optional[str], now: datetime) -> None:
        """Records one completed OTP request (a delivery the provider accepted)."""
        self._repo.record_rate_event(bucket_key=f"otp_email:{email_normalized}", now=now)
        self._repo.record_rate_event(bucket_key=f"otp_ip:{ip_address or 'unknown'}", now=now)

    def record_failed_delivery(self, *, email_normalized: str, ip_address: Optional[str], now: datetime) -> None:
        """Records one OTP request whose email the provider did not accept."""
        self._repo.record_rate_event(bucket_key=f"otp_fail_email:{email_normalized}", now=now)
        self._repo.record_rate_event(bucket_key=f"otp_fail_ip:{ip_address or 'unknown'}", now=now)

    def check_and_record_otp_request(
        self,
        *,
        email_normalized: str,
        ip_address: Optional[str],
        now: datetime,
    ) -> None:
        """Check, then record immediately (kept for callers without a delivery step)."""
        self.check_otp_request(email_normalized=email_normalized, ip_address=ip_address, now=now)
        self.record_otp_request(email_normalized=email_normalized, ip_address=ip_address, now=now)
