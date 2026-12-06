"""
TaskPilot File Organizer - Local API Authorization
--------------------------------------------------
Defense-in-depth authorization token for local TaskPilot API mutating endpoints.

Threat Model & Security Design:
- Threat Model:
  Protects local filesystem-mutating operations (/organizer/execute and /organizer/rollback)
  from unauthorized browser-based requests, Cross-Site Request Forgery (CSRF), and drive-by
  web page scripts running in the user's browser tabs.
  When combined with strict origin restriction in CORS (http://localhost:5173, http://127.0.0.1:5173),
  unrelated websites cannot read the token endpoint or trigger destructive file operations.

- Limitations:
  A local API token does NOT protect against other native applications or malicious processes
  running on the same host operating system under the same user privileges, as any local process
  sharing the user account can inspect memory, loopback sockets, or local processes.

- Token Lifecycle:
  - Generated cryptographically at backend startup using `secrets.token_hex(32)`.
  - Kept in memory only (never written to disk, database, or console logs).
  - Validated using constant-time string comparison (`secrets.compare_digest`).
  - Never echoed or formatted in error messages or logs.
"""

import secrets
from typing import Optional
from fastapi import Header, HTTPException, status

# Cryptographically random, ephemeral token generated in-memory on backend startup
_EPHEMERAL_AUTH_TOKEN: str = secrets.token_hex(32)


def get_auth_token() -> str:
    """
    Returns the active in-memory ephemeral authorization token.
    Called by the authorized local frontend handshake endpoint.
    """
    return _EPHEMERAL_AUTH_TOKEN


def verify_auth_token(
    x_taskpilot_token: Optional[str] = Header(
        None,
        alias="X-TaskPilot-Token",
        description="Ephemeral local API authorization token header",
    )
) -> str:
    """
    FastAPI dependency that enforces ephemeral token authorization on protected endpoints.
    Uses constant-time comparison to prevent timing side-channel attacks.
    Sanitizes all error messages to ensure token values are never leaked.
    """
    if not x_taskpilot_token or not x_taskpilot_token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: missing authorization token.",
        )

    # Constant-time comparison against current ephemeral token
    if not secrets.compare_digest(x_taskpilot_token.strip(), _EPHEMERAL_AUTH_TOKEN):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: invalid authorization token.",
        )

    return _EPHEMERAL_AUTH_TOKEN


# --- Testing Helpers ---

def _reset_auth_token_for_testing() -> str:
    """Test utility to generate a fresh random token during unit tests."""
    global _EPHEMERAL_AUTH_TOKEN
    _EPHEMERAL_AUTH_TOKEN = secrets.token_hex(32)
    return _EPHEMERAL_AUTH_TOKEN
