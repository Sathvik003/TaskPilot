"""
TaskPilot OTP & Auth Abuse Rate Limiter
---------------------------------------
Enforces:
- Per-email resend cooldown (e.g. 60 seconds)
- Per-email hourly send cap (e.g. 5 sends/hour)
- Per-IP sliding window limit (e.g. 15 sends/15 minutes)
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

    def check_and_record_otp_request(
        self,
        *,
        email_normalized: str,
        ip_address: Optional[str],
        now: datetime,
    ) -> None:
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

        self._repo.record_rate_event(bucket_key=email_bucket, now=now)
        self._repo.record_rate_event(bucket_key=ip_key, now=now)

