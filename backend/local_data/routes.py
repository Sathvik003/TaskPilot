"""
Phase 2A — legacy local history endpoints (desktop).

GET  /local-data/legacy        counts of unclaimed records
POST /local-data/legacy/claim  explicit claim for the signed-in user

Both require the local API token (X-TaskPilot-Token, as every mutating local route) and
a signed-in desktop user (credential attached by the Electron main process). Claiming
additionally requires an ONLINE session: the access token is checked against the auth
service (not revoked or expired), so an offline lease can never claim data.
"""

from __future__ import annotations

from typing import Dict

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from organizer.auth import verify_auth_token

from .identity import ACCESS, LocalIdentity, current_local_identity
from .ownership import (
    COUNT_KEYS,
    ClaimConflict,
    ClaimInProgress,
    claim_legacy_data,
    legacy_summary,
    pending_claim_user,
)

router = APIRouter(prefix="/local-data", tags=["Local data ownership"])


def require_local_identity() -> LocalIdentity:
    ident = current_local_identity()
    if ident is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in to TaskPilot to manage local history.")
    return ident


def require_online_identity(ident: LocalIdentity = Depends(require_local_identity)) -> LocalIdentity:
    if ident.method != ACCESS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Claiming local history needs an internet connection. Reconnect and try again.",
        )
    return ident


class LegacyCounts(BaseModel):
    sessions: int = Field(..., ge=0)
    execution_jobs: int = Field(..., ge=0)
    conversion_jobs: int = Field(..., ge=0)
    conversion_history: int = Field(..., ge=0)


class LegacyClaimRequest(BaseModel):
    confirm: bool
    expected: LegacyCounts


def _public(counts: Dict[str, int]) -> Dict[str, int]:
    return {k: int(counts[k]) for k in ("sessions", "operation_records", *COUNT_KEYS[1:])}


@router.get("/legacy")
def get_legacy_summary(
    _token: str = Depends(verify_auth_token),
    ident: LocalIdentity = Depends(require_local_identity),
):
    counts = legacy_summary()
    pending_user = pending_claim_user()
    resume = pending_user is not None and pending_user == ident.user_id
    blocked = pending_user is not None and not resume  # never reveals who
    return {
        "unclaimed": _public(counts),
        # An unfinished claim of this user stays visible (even at zero) so it can be completed.
        "has_unclaimed": any(counts[k] for k in COUNT_KEYS) or resume,
        "can_claim": ident.method == ACCESS and not blocked,
        "resume_pending": resume,
        "claim_in_progress_elsewhere": blocked,
    }


@router.post("/legacy/claim")
def post_legacy_claim(
    payload: LegacyClaimRequest,
    _token: str = Depends(verify_auth_token),
    ident: LocalIdentity = Depends(require_online_identity),
):
    if payload.confirm is not True:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please confirm the claim.")
    try:
        result = claim_legacy_data(user_id=ident.user_id, expected=payload.expected.model_dump())
    except ClaimInProgress:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "claim_in_progress",
                "message": "Another account on this computer started adding this history and has not finished. "
                "Only that account can finish it.",
            },
        ) from None
    except ClaimConflict as conflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "counts_changed",
                "message": "Your local history changed since you reviewed it. Please review the counts again.",
                "unclaimed": _public(conflict.current),
            },
        ) from None
    return {
        "claimed": _public(result["claimed"]),
        "already_claimed": result["already_claimed"],
        "resumed": result["resumed"],
    }
