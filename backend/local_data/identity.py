"""
Phase 2A — which signed-in desktop user a local API request comes from.

In the desktop app the Electron main process attaches the user's credential to the
renderer's requests to this local backend (`Authorization: Bearer <token>`); the page
itself never sees the token. The credential is either:

- the 15-minute desktop access token (online): verified with the auth service's
  `authenticate_bearer_jwt` (signature, audience, token type, session not revoked or
  expired, account active); or
- the offline lease (offline mode): signature, audience `taskpilot-desktop-offline`,
  token type, `local_desktop_only` scope and expiry.

This is ATTRIBUTION ONLY (Phase 2A): a missing or invalid credential never rejects a
request; records are then created with user_id NULL. Enforcing per-user access on local
routes is Phase 2B. Operations that must be restricted to the signed-in user (the legacy
claim) check `require_online_identity` explicitly.

Verification is lazy: the token is only checked when a record is actually created (or a
claim is made), once per request, so status polling adds no auth-database lookups.
Tokens are never logged or stored.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator, Optional

ACCESS = "access"
OFFLINE_LEASE = "offline_lease"

_AUTH_API_PREFIX = "/api/auth"
_MAX_TOKEN_LEN = 4096


@dataclass(frozen=True)
class LocalIdentity:
    user_id: str
    method: str  # ACCESS | OFFLINE_LEASE


class _PendingCredential:
    """Holds the raw credential of one request and resolves it at most once."""

    __slots__ = ("_token", "_done", "_value", "_lock")

    def __init__(self, token: str) -> None:
        self._token = token
        self._done = False
        self._value: Optional[LocalIdentity] = None
        self._lock = threading.Lock()

    def resolve(self) -> Optional[LocalIdentity]:
        with self._lock:
            if not self._done:
                self._value = resolve_credential(self._token)
                self._token = ""  # drop the raw token once checked
                self._done = True
            return self._value


class _FixedIdentity:
    __slots__ = ("_value",)

    def __init__(self, value: Optional[LocalIdentity]) -> None:
        self._value = value

    def resolve(self) -> Optional[LocalIdentity]:
        return self._value


_CURRENT: ContextVar[Optional[object]] = ContextVar("taskpilot_local_identity", default=None)


def resolve_credential(token: str) -> Optional[LocalIdentity]:
    """Verifies a desktop access token or offline lease. Never raises."""
    if not token or len(token) > _MAX_TOKEN_LEN:
        return None
    try:
        from auth import desktop_verify

        verify_only = desktop_verify.verify_only_enabled()
    except Exception:
        return None  # an invalid auth mode never grants an identity
    if verify_only:
        return _resolve_with_remote_keys(token)
    try:
        from auth.dependencies import get_auth_service

        svc = get_auth_service()
    except Exception:
        return None
    try:
        user_row, _session_id = svc.authenticate_bearer_jwt(token)
        if user_row and user_row.get("id"):
            return LocalIdentity(str(user_row["id"]), ACCESS)
    except Exception:
        pass
    try:
        claims = svc.key_manager.verify_jwt(token, audience="taskpilot-desktop-offline")
        if (
            claims.get("token_use") == "desktop_offline_lease"
            and claims.get("scope") == "local_desktop_only"
            and claims.get("sub")
        ):
            return LocalIdentity(str(claims["sub"]), OFFLINE_LEASE)
    except Exception:
        pass
    return None


def _resolve_with_remote_keys(token: str) -> Optional[LocalIdentity]:
    """Phase 4 production desktop: verify-only against the cloud API's public JWKS.
    No local auth service, database or signing key is involved. Fails closed."""
    try:
        from auth.desktop_verify import TokenRejected, get_desktop_verifier

        verifier = get_desktop_verifier()
    except Exception:
        return None
    for verify, method in ((verifier.verify_access, ACCESS), (verifier.verify_lease, OFFLINE_LEASE)):
        try:
            claims = verify(token)
        except TokenRejected:
            continue
        except Exception:
            return None
        return LocalIdentity(str(claims["sub"]), method)
    return None


def current_local_identity() -> Optional[LocalIdentity]:
    holder = _CURRENT.get()
    return holder.resolve() if holder is not None else None  # type: ignore[attr-defined]


def current_local_user_id() -> Optional[str]:
    ident = current_local_identity()
    return ident.user_id if ident else None


def _bearer_from_scope(scope) -> Optional[str]:
    for name, value in scope.get("headers") or ():
        if name.lower() == b"authorization":
            try:
                text = value.decode("latin-1").strip()
            except Exception:
                return None
            if text[:7].lower() == "bearer ":
                token = text[7:].strip()
                return token or None
            return None
    return None


class LocalIdentityMiddleware:
    """Pure ASGI middleware: makes the request's (unverified) credential available to
    `current_local_identity()` for the duration of the request. Auth API routes are
    skipped (they authenticate on their own)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or str(scope.get("path", "")).startswith(_AUTH_API_PREFIX):
            await self.app(scope, receive, send)
            return
        token = _bearer_from_scope(scope)
        reset = _CURRENT.set(_PendingCredential(token) if token else None)
        try:
            await self.app(scope, receive, send)
        finally:
            _CURRENT.reset(reset)


@contextmanager
def local_identity_override(identity: Optional[LocalIdentity]) -> Iterator[None]:
    """Sets the current identity explicitly (tests and internal callers)."""
    reset = _CURRENT.set(_FixedIdentity(identity))
    try:
        yield
    finally:
        _CURRENT.reset(reset)
