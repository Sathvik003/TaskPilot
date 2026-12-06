"""
TaskPilot Email Provider Abstraction (Resend + Mock Dev/Test Mode)
------------------------------------------------------------------
Never logs plaintext OTP codes outside explicit redacted mock testing hooks.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional, Protocol

import requests

from .config import AuthSettings

logger = logging.getLogger("taskpilot.auth.email")


@dataclass(frozen=True)
class SentEmailRecord:
    to_email: str
    subject: str
    kind: str  # 'otp' | 'welcome'
    otp_code: Optional[str] = None


class EmailDeliveryError(RuntimeError):
    """Raised when an upstream email provider fails to send a required message."""


class EmailProvider(Protocol):
    def send_otp_email(self, *, to_email: str, full_name: str, otp_code: str, purpose: str, ttl_minutes: int) -> None:
        ...

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        ...


class MockEmailProvider:
    """In-memory email provider for local development and automated testing."""

    def __init__(self, log_to_console: bool = False) -> None:
        self.sent_messages: List[SentEmailRecord] = []
        self.log_to_console = log_to_console

    def send_otp_email(
        self,
        *,
        to_email: str,
        full_name: str,
        otp_code: str,
        purpose: str,
        ttl_minutes: int,
    ) -> None:
        subject = "Verify your TaskPilot account" if purpose == "register" else "Your TaskPilot sign-in code"
        self.sent_messages.append(
            SentEmailRecord(
                to_email=to_email,
                subject=subject,
                kind="otp",
                otp_code=otp_code,
            )
        )
        if self.log_to_console:
            logger.info(
                "[MOCK EMAIL OTP] to=%s purpose=%s ttl=%sm code=%s",
                to_email,
                purpose,
                ttl_minutes,
                otp_code,
            )
        else:
            logger.info("[MOCK EMAIL] queued OTP message purpose=%s", purpose)

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        self.sent_messages.append(
            SentEmailRecord(
                to_email=to_email,
                subject="Welcome to TaskPilot",
                kind="welcome",
                otp_code=None,
            )
        )
        logger.info("[MOCK EMAIL] queued welcome message")


class ResendEmailProvider:
    """Production Resend REST API email provider."""

    RESEND_API_URL = "https://api.resend.com/emails"

    def __init__(self, *, api_key: str, from_email: str, timeout_seconds: float = 10.0) -> None:
        self._api_key = api_key
        self._from_email = from_email
        self._timeout = timeout_seconds

    def _post_email(self, *, to_email: str, subject: str, html: str, text: str) -> None:
        try:
            resp = requests.post(
                self.RESEND_API_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": self._from_email,
                    "to": [to_email],
                    "subject": subject,
                    "html": html,
                    "text": text,
                },
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            logger.error("Resend network failure during email dispatch.")
            raise EmailDeliveryError("Email service temporarily unavailable.") from exc

        if resp.status_code >= 400:
            logger.error("Resend API returned HTTP %s during email dispatch.", resp.status_code)
            raise EmailDeliveryError("Failed to deliver verification email.")

    def send_otp_email(
        self,
        *,
        to_email: str,
        full_name: str,
        otp_code: str,
        purpose: str,
        ttl_minutes: int,
    ) -> None:
        greeting = f"Hi {full_name}," if full_name else "Hello,"
        if purpose == "register":
            subject = "Verify your email to create your TaskPilot account"
            action_line = "Use this verification code to complete your TaskPilot registration:"
        else:
            subject = "Your TaskPilot sign-in verification code"
            action_line = "Use this one-time code to sign in to TaskPilot:"

        text = (
            f"{greeting}\n\n"
            f"{action_line}\n\n"
            f"{otp_code}\n\n"
            f"This code expires in {ttl_minutes} minutes and can only be used once.\n"
            "If you did not request this code, you can safely ignore this email."
        )
        html = (
            f"<p>{greeting}</p>"
            f"<p>{action_line}</p>"
            f"<p style=\"font-size:24px;font-weight:bold;letter-spacing:4px;\">{otp_code}</p>"
            f"<p>This code expires in {ttl_minutes} minutes and can only be used once.</p>"
            "<p>If you did not request this code, you can safely ignore this email.</p>"
        )
        self._post_email(to_email=to_email, subject=subject, html=html, text=text)

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        greeting = f"Welcome to TaskPilot, {full_name}!" if full_name else "Welcome to TaskPilot!"
        text = (
            f"{greeting}\n\n"
            "Your TaskPilot account is now verified and active.\n"
            "You can access TaskPilot on the web and connect your Windows Desktop workspace.\n"
        )
        html = (
            f"<h2>{greeting}</h2>"
            "<p>Your TaskPilot account is now verified and active.</p>"
            "<p>You can access TaskPilot on the web and connect your Windows Desktop workspace.</p>"
        )
        self._post_email(to_email=to_email, subject="Welcome to TaskPilot", html=html, text=text)


def build_email_provider(settings: AuthSettings) -> EmailProvider:
    if settings.email_mode == "resend":
        if not settings.resend_api_key or not settings.resend_from_email:
            raise RuntimeError("Resend email provider requires RESEND_API_KEY and RESEND_FROM_EMAIL.")
        return ResendEmailProvider(
            api_key=settings.resend_api_key,
            from_email=settings.resend_from_email,
        )
    return MockEmailProvider(log_to_console=(settings.env == "development"))

