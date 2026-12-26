"""
TaskPilot Email Provider Abstraction
-----------------------------------
Providers: Gmail SMTP (TASKPILOT_EMAIL_MODE=gmail), Resend (=resend), Brevo's HTTPS API
(=brevo), and an in-memory mock for automated tests only (=mock with TASKPILOT_ENV=test).
Never logs OTP codes, API keys, app passwords, recipient addresses or email content.
"""

from __future__ import annotations

import html as html_lib
import logging
import re
import smtplib
import socket
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import List, Optional, Protocol

import requests

from .config import AuthSettings

logger = logging.getLogger("taskpilot.auth.email")


@dataclass(frozen=True)
class EmailContent:
    subject: str
    text: str
    html: str


def build_otp_email(*, full_name: str, otp_code: str, purpose: str, ttl_minutes: int) -> EmailContent:
    """The TaskPilot OTP email, shared by every real provider."""
    greeting = f"Hi {full_name}," if full_name else "Hello,"
    # The name is user-supplied: escape it for the HTML part so it can't inject markup.
    html_greeting = f"Hi {html_lib.escape(full_name)}," if full_name else "Hello,"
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
        f"<p>{html_greeting}</p>"
        f"<p>{action_line}</p>"
        f"<p style=\"font-size:24px;font-weight:bold;letter-spacing:4px;\">{otp_code}</p>"
        f"<p>This code expires in {ttl_minutes} minutes and can only be used once.</p>"
        "<p>If you did not request this code, you can safely ignore this email.</p>"
    )
    return EmailContent(subject=subject, text=text, html=html)


def build_welcome_email(*, full_name: str) -> EmailContent:
    greeting = f"Welcome to TaskPilot, {full_name}!" if full_name else "Welcome to TaskPilot!"
    html_greeting = f"Welcome to TaskPilot, {html_lib.escape(full_name)}!" if full_name else "Welcome to TaskPilot!"
    text = (
        f"{greeting}\n\n"
        "Your TaskPilot account is now verified and active.\n"
        "You can access TaskPilot on the web and connect your Windows Desktop workspace.\n"
    )
    html = (
        f"<h2>{html_greeting}</h2>"
        "<p>Your TaskPilot account is now verified and active.</p>"
        "<p>You can access TaskPilot on the web and connect your Windows Desktop workspace.</p>"
    )
    return EmailContent(subject="Welcome to TaskPilot", text=text, html=html)


@dataclass(frozen=True)
class SentEmailRecord:
    to_email: str
    subject: str
    kind: str  # 'otp' | 'welcome'
    otp_code: Optional[str] = None


class EmailDeliveryError(RuntimeError):
    """Raised when an upstream email provider fails to send a required message.

    Its message is safe to show to end users (no secrets, no recipient details).

    ``permanent`` is True when retrying cannot help: the provider rejected the request
    itself (bad key, unverified sender/domain, testing-mode recipient restriction,
    invalid recipient) or delivery is not configured. It is False for transient
    failures (network, timeouts, provider rate limits, provider 5xx).
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


EMAIL_SEND_FAILED_MESSAGE = "We couldn't send your verification email. Please try again in a few minutes."
EMAIL_NOT_CONFIGURED_MESSAGE = (
    "Email sign-in is unavailable because email delivery is not configured on the server."
)
EMAIL_UNAVAILABLE_MESSAGE = (
    "Email sign-in is unavailable right now. Please continue with Google, or try again later."
)


def build_account_notice_email(*, kind: str) -> EmailContent:
    """Sent INSTEAD of a code when an OTP request needs no code, so that every OTP request
    for an address results in exactly one delivery attempt to that address. Whether the
    request succeeds or fails then depends only on the address, never on whether an
    account exists (anti-enumeration)."""
    if kind == "register_existing":
        subject = "You already have a TaskPilot account"
        body = [
            "Someone asked to create a TaskPilot account with this email address, but an account already exists.",
            "If this was you, just sign in to TaskPilot with this email address or with Google. No new account was created.",
        ]
    else:  # "login_unknown"
        subject = "TaskPilot sign-in request"
        body = [
            "Someone asked to sign in to TaskPilot with this email address, but there is no active TaskPilot account for it.",
            "If this was you, you can create an account on the TaskPilot sign-in page.",
        ]
    ignore = "If you did not make this request, you can safely ignore this email."
    text = "Hello,\n\n" + "\n\n".join(body) + f"\n\n{ignore}"
    html = "<p>Hello,</p>" + "".join(f"<p>{html_lib.escape(line)}</p>" for line in body) + f"<p>{ignore}</p>"
    return EmailContent(subject=subject, text=text, html=html)

# Operator hints for common Resend rejections (server log only, never sent to users).
_RESEND_HINTS = {
    401: " Hint: RESEND_API_KEY is missing, invalid or was deleted in Resend.",
    403: (
        " Hint: the testing sender onboarding@resend.dev only delivers to the email address"
        " of your Resend account, and other senders need a domain verified in Resend."
    ),
    422: " Hint: check RESEND_FROM_EMAIL, e.g. TaskPilot <onboarding@resend.dev>.",
    429: " Hint: Resend rate or daily sending limit reached.",
}


class EmailProvider(Protocol):
    def send_otp_email(self, *, to_email: str, full_name: str, otp_code: str, purpose: str, ttl_minutes: int) -> None:
        ...

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        ...

    def send_account_notice_email(self, *, to_email: str, kind: str) -> None:
        ...


class MockEmailProvider:
    """In-memory email provider for AUTOMATED TESTS ONLY.

    It is only selected when TASKPILOT_EMAIL_MODE=mock AND TASKPILOT_ENV=test (or when a
    test injects it directly). It never prints or logs OTP codes; tests read them from
    ``sent_messages`` in memory.
    """

    def __init__(self) -> None:
        self.sent_messages: List[SentEmailRecord] = []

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

    def send_account_notice_email(self, *, to_email: str, kind: str) -> None:
        self.sent_messages.append(
            SentEmailRecord(
                to_email=to_email,
                subject=build_account_notice_email(kind=kind).subject,
                kind="notice",
                otp_code=None,
            )
        )
        logger.info("[MOCK EMAIL] queued account notice")


# Resend statuses that retrying cannot fix (the request itself was rejected).
_RESEND_PERMANENT_STATUSES = frozenset({400, 401, 403, 404, 405, 422})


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
            logger.error("Resend could not be reached (%s). The email was NOT sent.", type(exc).__name__)
            raise EmailDeliveryError(EMAIL_SEND_FAILED_MESSAGE) from exc

        if resp.status_code >= 400:
            # Log only the status and Resend's short error type. Resend's error *message*
            # can contain the recipient address, so it is deliberately never logged.
            error_type = ""
            try:
                body = resp.json()
                if isinstance(body, dict):
                    error_type = str(body.get("name") or "")[:60]
            except ValueError:
                pass
            logger.error(
                "Resend rejected the email (HTTP %s%s). The email was NOT sent.%s",
                resp.status_code,
                f" {error_type}" if error_type else "",
                _RESEND_HINTS.get(resp.status_code, ""),
            )
            if resp.status_code in _RESEND_PERMANENT_STATUSES:
                raise EmailDeliveryError(EMAIL_UNAVAILABLE_MESSAGE, permanent=True)
            raise EmailDeliveryError(EMAIL_SEND_FAILED_MESSAGE)

    def send_otp_email(
        self,
        *,
        to_email: str,
        full_name: str,
        otp_code: str,
        purpose: str,
        ttl_minutes: int,
    ) -> None:
        content = build_otp_email(full_name=full_name, otp_code=otp_code, purpose=purpose, ttl_minutes=ttl_minutes)
        self._post_email(to_email=to_email, subject=content.subject, html=content.html, text=content.text)

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        content = build_welcome_email(full_name=full_name)
        self._post_email(to_email=to_email, subject=content.subject, html=content.html, text=content.text)

    def send_account_notice_email(self, *, to_email: str, kind: str) -> None:
        content = build_account_notice_email(kind=kind)
        self._post_email(to_email=to_email, subject=content.subject, html=content.html, text=content.text)


# Operator hints for common Brevo rejections (server log only, never sent to users).
_BREVO_HINTS = {
    400: (
        " Hint: check that BREVO_SENDER_EMAIL is a sender verified in Brevo"
        " (Senders, Domains & Dedicated IPs)."
    ),
    401: (
        " Hint: BREVO_API_KEY is missing, invalid or deleted, or Brevo's 'Authorised IPs'"
        " protection is rejecting this server's address."
    ),
    402: " Hint: the Brevo account has no sending credits left (free plan daily limit).",
    403: " Hint: Brevo refused the request; the account may not be activated or may be suspended.",
    429: " Hint: Brevo rate limit reached.",
}
# Brevo statuses that retrying cannot fix (the request or the account was rejected).
_BREVO_PERMANENT_STATUSES = frozenset({400, 401, 402, 403, 404, 405, 422})
_BREVO_ERROR_CODE = re.compile(r"[A-Za-z0-9_.\-]{1,60}")


class BrevoEmailProvider:
    """Sends TaskPilot emails through Brevo's transactional email API over HTTPS (port 443).

    Logs only the HTTP status and Brevo's short error code - never the API key, the
    recipient, the sender, the code or Brevo's error message (which can quote addresses).
    Redirects are not followed, so the api-key header is only ever sent to api.brevo.com.
    """

    BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"

    def __init__(
        self,
        *,
        api_key: str,
        sender_email: str,
        sender_name: str = "TaskPilot",
        timeout_seconds: float = 10.0,
    ) -> None:
        self._api_key = api_key
        self._sender_email = sender_email
        self._sender_name = sender_name
        self._timeout = timeout_seconds

    def __repr__(self) -> str:  # never expose the API key via repr()
        return "BrevoEmailProvider()"

    @staticmethod
    def _error_code(resp: requests.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            return ""
        code = str(body.get("code") or "") if isinstance(body, dict) else ""
        return code if _BREVO_ERROR_CODE.fullmatch(code) else ""

    def _post_email(self, *, to_email: str, content: "EmailContent") -> None:
        try:
            resp = requests.post(
                self.BREVO_API_URL,
                headers={
                    "api-key": self._api_key,
                    "accept": "application/json",
                    "content-type": "application/json",
                },
                json={
                    "sender": {"name": self._sender_name, "email": self._sender_email},
                    "to": [{"email": to_email}],
                    "subject": content.subject,
                    "htmlContent": content.html,
                    "textContent": content.text,
                },
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            logger.error("Brevo could not be reached (%s). The email was NOT sent.", type(exc).__name__)
            raise EmailDeliveryError(EMAIL_SEND_FAILED_MESSAGE) from None

        status = resp.status_code
        if 200 <= status < 300:
            return
        error_code = self._error_code(resp) if status >= 400 else ""
        logger.error(
            "Brevo rejected the email (HTTP %s%s). The email was NOT sent.%s",
            status,
            f" {error_code}" if error_code else "",
            _BREVO_HINTS.get(status, ""),
        )
        if status in _BREVO_PERMANENT_STATUSES:
            raise EmailDeliveryError(EMAIL_UNAVAILABLE_MESSAGE, permanent=True)
        raise EmailDeliveryError(EMAIL_SEND_FAILED_MESSAGE)

    def send_otp_email(
        self,
        *,
        to_email: str,
        full_name: str,
        otp_code: str,
        purpose: str,
        ttl_minutes: int,
    ) -> None:
        content = build_otp_email(full_name=full_name, otp_code=otp_code, purpose=purpose, ttl_minutes=ttl_minutes)
        self._post_email(to_email=to_email, content=content)

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        self._post_email(to_email=to_email, content=build_welcome_email(full_name=full_name))

    def send_account_notice_email(self, *, to_email: str, kind: str) -> None:
        self._post_email(to_email=to_email, content=build_account_notice_email(kind=kind))


class GmailSMTPEmailProvider:
    """Sends TaskPilot emails through Gmail's SMTP server with a Google App Password.

    Connects to smtp.gmail.com:587, upgrades the connection with STARTTLS (certificate
    verified) BEFORE logging in, so the App Password never travels unencrypted.
    Logs only SMTP status codes and exception class names - never the password,
    recipient, sender, code or message content (Gmail's SMTP replies can quote
    addresses, so their text is never logged either).
    """

    def __init__(
        self,
        *,
        username: str,
        app_password: str,
        host: str = "smtp.gmail.com",
        port: int = 587,
        timeout_seconds: float = 15.0,
        sender_name: str = "TaskPilot",
    ) -> None:
        self._username = username
        self._app_password = app_password
        self._host = host
        self._port = port
        self._timeout = timeout_seconds
        self._sender_name = sender_name

    def __repr__(self) -> str:  # never expose credentials via repr()
        return f"GmailSMTPEmailProvider(host={self._host!r}, port={self._port})"

    def _build_message(self, *, to_email: str, content: "EmailContent") -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = content.subject
        msg["From"] = formataddr((self._sender_name, self._username))
        msg["To"] = to_email
        msg["Date"] = formatdate(localtime=True)
        domain = self._username.rsplit("@", 1)[-1] or None
        msg["Message-ID"] = make_msgid(domain=domain)
        msg.set_content(content.text)
        msg.add_alternative(content.html, subtype="html")
        return msg

    def _send(self, *, to_email: str, content: "EmailContent") -> None:
        msg = self._build_message(to_email=to_email, content=content)
        tls_context = ssl.create_default_context()
        logging_in = False  # lets a disconnect during login be reported as a credentials problem
        try:
            with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as smtp:
                smtp.ehlo()
                smtp.starttls(context=tls_context)
                smtp.ehlo()
                # One explicit AUTH PLAIN attempt instead of smtp.login(): login() retries with
                # AUTH LOGIN after a 535, but Gmail has already hung up by then, so the real
                # "credentials rejected" error was hidden behind SMTPServerDisconnected.
                logging_in = True
                smtp.user, smtp.password = self._username, self._app_password
                smtp.auth("PLAIN", smtp.auth_plain, initial_response_ok=True)
                logging_in = False
                refused = smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            self._fail_permanent(
                "Gmail rejected the SMTP login (SMTP %s). Hint: GMAIL_APP_PASSWORD must be a 16-character"
                " Google App Password for GMAIL_SMTP_USER (2-Step Verification must be on); a normal Gmail"
                " password does not work, and a deleted App Password stops working.",
                exc.smtp_code,
            )
        except smtplib.SMTPRecipientsRefused as exc:
            codes = sorted({code for code, _ in exc.recipients.values()})
            (self._fail_permanent if codes and min(codes) >= 500 else self._fail)("Gmail refused the recipient address (SMTP %s).", codes)
        except smtplib.SMTPSenderRefused as exc:
            self._fail_permanent("Gmail refused the sender address (SMTP %s). Check GMAIL_SMTP_USER.", exc.smtp_code)
        except smtplib.SMTPDataError as exc:
            self._fail(
                "Gmail refused the message (SMTP %s). Hint: Gmail may have hit its daily sending limit"
                " or flagged the message; try again later.",
                exc.smtp_code,
            )
        except smtplib.SMTPNotSupportedError as exc:
            self._fail_permanent("The SMTP server does not support STARTTLS; refusing to send credentials.")
        except smtplib.SMTPResponseException as exc:
            self._fail("Gmail SMTP returned an error (SMTP %s).", exc.smtp_code)
        except smtplib.SMTPServerDisconnected as exc:
            if logging_in:
                self._fail_permanent(
                    "Gmail closed the connection during SMTP login - this almost always means the"
                    " credentials were rejected. Hint: check GMAIL_SMTP_USER and GMAIL_APP_PASSWORD"
                    " (a 16-character App Password created for that same Google account)."
                )
            self._fail("Gmail SMTP closed the connection unexpectedly.")
        except smtplib.SMTPException as exc:
            self._fail("Gmail SMTP failed (%s).", type(exc).__name__)
        except (TimeoutError, socket.timeout) as exc:
            self._fail("Gmail SMTP timed out after %ss.", self._timeout)
        except ssl.SSLError as exc:
            self._fail("TLS negotiation with Gmail SMTP failed (%s).", type(exc).__name__)
        except OSError as exc:
            self._fail(
                "Could not connect to Gmail SMTP at %s:%s (%s). Check your internet connection or firewall.",
                self._host,
                self._port,
                type(exc).__name__,
            )
        if refused:
            codes = sorted({code for code, _ in refused.values()})
            (self._fail_permanent if codes and min(codes) >= 500 else self._fail)("Gmail refused the recipient address (SMTP %s).", codes)

    @staticmethod
    def _fail(message: str, *args: object) -> None:
        logger.error(message + " The email was NOT sent.", *args)
        # "from None" drops the raw SMTP exception (which can quote addresses) from
        # any traceback; the safe summary above is all that is recorded.
        raise EmailDeliveryError(EMAIL_SEND_FAILED_MESSAGE) from None

    @staticmethod
    def _fail_permanent(message: str, *args: object) -> None:
        """Like _fail, for errors that retrying cannot fix (credentials, sender, recipient)."""
        logger.error(message + " The email was NOT sent.", *args)
        raise EmailDeliveryError(EMAIL_UNAVAILABLE_MESSAGE, permanent=True) from None

    def send_otp_email(
        self,
        *,
        to_email: str,
        full_name: str,
        otp_code: str,
        purpose: str,
        ttl_minutes: int,
    ) -> None:
        content = build_otp_email(full_name=full_name, otp_code=otp_code, purpose=purpose, ttl_minutes=ttl_minutes)
        self._send(to_email=to_email, content=content)

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        self._send(to_email=to_email, content=build_welcome_email(full_name=full_name))

    def send_account_notice_email(self, *, to_email: str, kind: str) -> None:
        self._send(to_email=to_email, content=build_account_notice_email(kind=kind))


class UnconfiguredEmailProvider:
    """Used when real email delivery is not configured.

    Every send fails loudly. There is deliberately NO fallback to mock delivery, so a
    user is never told a code was sent when it was not.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def _refuse(self) -> None:
        logger.error("Email delivery is not configured: %s The email was NOT sent.", self.reason)
        raise EmailDeliveryError(EMAIL_NOT_CONFIGURED_MESSAGE, permanent=True)

    def send_otp_email(self, *, to_email: str, full_name: str, otp_code: str, purpose: str, ttl_minutes: int) -> None:
        self._refuse()

    def send_welcome_email(self, *, to_email: str, full_name: str) -> None:
        self._refuse()

    def send_account_notice_email(self, *, to_email: str, kind: str) -> None:
        self._refuse()


def build_email_provider(settings: AuthSettings) -> EmailProvider:
    if settings.email_mode == "mock" and settings.env == "test":
        return MockEmailProvider()
    problem = settings.email_delivery_problem()
    if problem:
        logger.error("Email delivery is not configured: %s No emails will be sent until this is fixed.", problem)
        return UnconfiguredEmailProvider(problem)
    if settings.email_mode == "gmail":
        return GmailSMTPEmailProvider(
            username=str(settings.gmail_smtp_user),
            app_password=str(settings.gmail_app_password),
            host=settings.gmail_smtp_host,
            port=settings.gmail_smtp_port,
        )
    if settings.email_mode == "brevo":
        return BrevoEmailProvider(
            api_key=str(settings.brevo_api_key).strip(),
            sender_email=str(settings.brevo_sender_email).strip(),
            sender_name=settings.brevo_sender_name.strip(),
        )
    return ResendEmailProvider(
        api_key=str(settings.resend_api_key),
        from_email=str(settings.resend_from_email),
    )

