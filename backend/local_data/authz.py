"""
Phase 2B — per-user authorization for the local desktop API.

Enforcement is switched on by the process that launches the backend, never by a request:
the Electron backend supervisor starts it with ``TASKPILOT_LOCAL_AUTHZ=enforce``. A
backend started by hand for web development (``uvicorn main:app``) keeps the previous,
unisolated behaviour.

When enforcing:

- Every /organizer and /conversion endpoint (except the X-TaskPilot-Token bootstrap at
  /organizer/auth-token) needs a verified desktop identity: the access token or the
  verified offline lease that the Electron main process attaches (see identity.py).
  Without one the answer is 401. The X-TaskPilot-Token is still required where it was;
  it never stands in for an identity.
- The user is taken only from that verified credential. Nothing in the request body,
  query or path can name a user.
- Records are visible only to their owner. Legacy records (user_id IS NULL) are visible
  to nobody until they are claimed explicitly (/local-data/legacy/claim).
- A record that is missing and a record owned by someone else get the same 404.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Optional, Tuple

from fastapi import HTTPException, Request, status

from .identity import current_local_identity, current_local_user_id

ENFORCE_ENV = "TASKPILOT_LOCAL_AUTHZ"
ENFORCE_VALUE = "enforce"

# Paths under the protected prefixes that need no identity
_EXEMPT_PATHS = frozenset({"/organizer/auth-token"})


def enforcement_enabled() -> bool:
    return (os.environ.get(ENFORCE_ENV) or "").strip().lower() == ENFORCE_VALUE


@dataclass(frozen=True)
class OwnerScope:
    """Which records the caller may see. `enforced=False` means no filtering (web/dev)."""

    enforced: bool
    user_id: Optional[str]

    def allows(self, owner: Any) -> bool:
        if not self.enforced:
            return True
        return self.user_id is not None and owner is not None and owner == self.user_id

    def sql(self, column: str = "user_id") -> Tuple[str, Tuple[Any, ...]]:
        """An ' AND ...' clause (plus parameters) restricting `column` to the owner."""
        if not self.enforced:
            return "", ()
        if self.user_id is None:
            return " AND 0", ()  # fail closed
        return f" AND {column} = ?", (self.user_id,)


UNSCOPED = OwnerScope(enforced=False, user_id=None)


def current_scope() -> OwnerScope:
    """The scope of the request being served (request thread only)."""
    if not enforcement_enabled():
        return UNSCOPED
    return OwnerScope(enforced=True, user_id=current_local_user_id())


def require_desktop_user(request: Request) -> Optional[str]:
    """Router dependency: 401 without a verified desktop identity (when enforcing)."""
    if not enforcement_enabled() or request.url.path in _EXEMPT_PATHS:
        return None
    ident = current_local_identity()
    if ident is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to TaskPilot to use this feature.",
        )
    return ident.user_id


def not_found(kind: str) -> HTTPException:
    """The single answer for 'missing' and 'not yours' (no existence oracle)."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{kind} not found.")
