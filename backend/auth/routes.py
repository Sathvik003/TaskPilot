"""
TaskPilot Cloud Authentication API Router (/api/auth/*)
-------------------------------------------------------
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse

from .crypto import compute_csrf_token
from .dependencies import (
    AuthenticatedPrincipal,
    get_auth_service,
    get_client_ip,
    get_current_principal,
    require_csrf,
)
from .email_service import EmailDeliveryError, UnconfiguredEmailProvider
from .google_oidc import GoogleOAuthError, validate_desktop_loopback_redirect
from .rate_limit import RateLimitExceededError
from .schemas import (
    AuthCapabilitiesResponse,
    DesktopAuthResponse,
    DesktopCodeExchangeRequest,
    DesktopLogoutRequest,
    DesktopRefreshRequest,
    GenericMessageResponse,
    GoogleCompleteRegistrationRequest,
    GoogleOnboardingResponse,
    OtpLoginRequest,
    OtpVerifyRequest,
    RegisterStartRequest,
    SessionListResponse,
    WebAuthResponse,
)
from .service import AuthService, AuthValidationError, AuthenticationFailedError, DesktopOAuthRedirectError

router = APIRouter()
logger = logging.getLogger("taskpilot.auth")


def _retire_previous_web_session(request: Request, svc: AuthService, new_raw_cookie: str) -> None:
    """Revoke the session this browser was signed in with before this sign-in (account
    switch or re-login). Best effort: a failure here must never block the new sign-in."""
    try:
        svc.revoke_replaced_web_session(
            previous_raw_token=request.cookies.get(svc.settings.cookie_name),
            new_raw_token=new_raw_cookie,
            ip_address=get_client_ip(request),
        )
    except Exception as exc:  # noqa: BLE001 - logged by class name only, never token values
        logger.warning("Could not revoke the previous web session (%s).", type(exc).__name__)


def _set_web_session_cookie(response: Response, svc: AuthService, raw_cookie: str) -> None:
    response.set_cookie(
        key=svc.settings.cookie_name,
        value=raw_cookie,
        max_age=svc.settings.web_session_idle_seconds,
        httponly=True,
        secure=svc.settings.cookie_secure,
        samesite=svc.settings.cookie_samesite,  # type: ignore[arg-type]
        domain=svc.settings.cookie_domain,
        path="/",
    )


def _clear_web_session_cookie(response: Response, svc: AuthService) -> None:
    # Same attributes as _set_web_session_cookie. Browsers ignore a deletion that lacks
    # Secure for a __Host-/__Secure- cookie, and some match on SameSite/HttpOnly too.
    response.delete_cookie(
        key=svc.settings.cookie_name,
        path="/",
        domain=svc.settings.cookie_domain,
        secure=svc.settings.cookie_secure,
        httponly=True,
        samesite=svc.settings.cookie_samesite,  # type: ignore[arg-type]
    )


OAUTH_TX_COOKIE = "tp_oauth_tx"
OAUTH_TX_COOKIE_PATH = "/api/auth/google"


def _clear_oauth_tx_cookie(response: Response, svc: AuthService) -> None:
    """Deletes tp_oauth_tx with the attributes it was set with (see google_oauth_start)."""
    response.delete_cookie(
        key=OAUTH_TX_COOKIE,
        path=OAUTH_TX_COOKIE_PATH,
        domain=svc.settings.cookie_domain,
        secure=svc.settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def _google_configured(svc: AuthService) -> bool:
    try:
        svc.settings.validate_google_configured()
    except RuntimeError:
        return False
    return True


# Seconds the client should wait before offering "send code" again after a failed send.
EMAIL_RETRY_AFTER_TRANSIENT = 30
EMAIL_RETRY_AFTER_PERMANENT = 120


def _email_unavailable(err: EmailDeliveryError) -> HTTPException:
    # The message is user-safe (see EmailDeliveryError); details are in the server log.
    # X-TaskPilot-Auth-Error lets the web app tell "email sign-in is unavailable, use
    # Google" (permanent) from "try again shortly" (transient) without parsing text.
    permanent = bool(getattr(err, "permanent", False))
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=str(err),
        headers={
            "Retry-After": str(EMAIL_RETRY_AFTER_PERMANENT if permanent else EMAIL_RETRY_AFTER_TRANSIENT),
            "X-TaskPilot-Auth-Error": "email_unavailable" if permanent else "email_send_failed",
        },
    )


@router.get("/capabilities", response_model=AuthCapabilitiesResponse)
def auth_capabilities(svc: AuthService = Depends(get_auth_service)):
    return AuthCapabilitiesResponse(
        runtime_mode=svc.settings.runtime_mode,
        env=svc.settings.env,
        email_mode=svc.settings.email_mode,
        email_delivery_ready=not isinstance(svc.email_provider, UnconfiguredEmailProvider),
        google_oauth_enabled=_google_configured(svc),
        web_max_file_bytes=svc.settings.web_max_file_bytes,
        web_max_batch_bytes=svc.settings.web_max_batch_bytes,
        desktop_offline_grace_hours=max(1, svc.settings.desktop_offline_lease_ttl_seconds // 3600),
        current_terms_version=svc.settings.current_terms_version,
        current_privacy_version=svc.settings.current_privacy_version,
    )


@router.get("/jwks")
def get_jwks(svc: AuthService = Depends(get_auth_service)):
    return JSONResponse(
        content=svc.key_manager.jwks_document(),
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.post("/register/start", response_model=GenericMessageResponse)
def register_start(
    payload: RegisterStartRequest,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        msg = svc.start_registration(
            full_name=payload.full_name,
            email=payload.email,
            phone_number=payload.phone_number,
            accepted_terms=payload.accepted_terms,
            accepted_privacy=payload.accepted_privacy,
            terms_version=payload.terms_version,
            privacy_version=payload.privacy_version,
            ip_address=get_client_ip(request),
        )
        return GenericMessageResponse(message=msg)
    except AuthValidationError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err)) from val_err
    except EmailDeliveryError as mail_err:
        raise _email_unavailable(mail_err) from mail_err
    except RateLimitExceededError as rl_err:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(rl_err),
            headers={"Retry-After": str(rl_err.retry_after_seconds)},
        ) from rl_err


@router.post("/otp/request", response_model=GenericMessageResponse)
def otp_request(
    payload: OtpLoginRequest,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        msg = svc.request_login_otp(
            email=payload.email,
            ip_address=get_client_ip(request),
        )
        return GenericMessageResponse(message=msg)
    except EmailDeliveryError as mail_err:
        raise _email_unavailable(mail_err) from mail_err
    except RateLimitExceededError as rl_err:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(rl_err),
            headers={"Retry-After": str(rl_err.retry_after_seconds)},
        ) from rl_err


@router.post("/otp/verify", response_model=WebAuthResponse)
def otp_verify_web(
    payload: OtpVerifyRequest,
    request: Request,
    response: Response,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        raw_cookie, auth_resp = svc.verify_otp_for_web(
            email=payload.email,
            otp=payload.otp,
            purpose=payload.purpose,
            device_label=payload.device_label,
            user_agent=request.headers.get("user-agent"),
            ip_address=get_client_ip(request),
        )
        _retire_previous_web_session(request, svc, raw_cookie)
        _set_web_session_cookie(response, svc, raw_cookie)
        return auth_resp
    except AuthenticationFailedError as auth_err:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(auth_err)) from auth_err


@router.post("/desktop/otp/verify", response_model=DesktopAuthResponse)
def otp_verify_desktop(
    payload: OtpVerifyRequest,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        return svc.verify_otp_for_desktop(
            email=payload.email,
            otp=payload.otp,
            purpose=payload.purpose,
            device_label=payload.device_label,
            user_agent=request.headers.get("user-agent"),
            ip_address=get_client_ip(request),
        )
    except AuthenticationFailedError as auth_err:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(auth_err)) from auth_err


@router.get("/google/start")
def google_oauth_start(
    platform: str = Query("web"),
    redirect_uri: Optional[str] = Query(None),
    code_challenge: Optional[str] = Query(None),
    client_state: Optional[str] = Query(None, alias="state", max_length=128),
    svc: AuthService = Depends(get_auth_service),
):
    # Desktop: `state` is generated by the desktop app and echoed back to its loopback
    # listener, which rejects any callback whose state differs. The Google-facing state
    # (and its PKCE verifier and nonce) stays server-side. Web flows ignore `state`.
    try:
        state, auth_url = svc.start_google_oauth(
            platform=platform,
            desktop_redirect_uri=redirect_uri,
            desktop_code_challenge=code_challenge,
            desktop_client_state=client_state if platform == "desktop" else None,
        )
        resp = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
        if platform == "web":
            resp.set_cookie(
                key=OAUTH_TX_COOKIE,
                value=state,
                max_age=svc.settings.oauth_tx_ttl_seconds,
                httponly=True,
                secure=svc.settings.cookie_secure,
                samesite="lax",
                domain=svc.settings.cookie_domain,
                path=OAUTH_TX_COOKIE_PATH,
            )
        return resp
    except (AuthValidationError, GoogleOAuthError) as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err)) from val_err
    except RuntimeError as cfg_err:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(cfg_err)) from cfg_err


_OAUTH_ERROR_CODE_RE = re.compile(r"^[a-z_]{1,40}$")


def _safe_oauth_error_code(value: Optional[str]) -> str:
    """Google's ?error= value is attacker-controllable: log it only if it looks like a code."""
    if not value:
        return ""
    return value if _OAUTH_ERROR_CODE_RE.match(value) else "(unrecognised)"


def _log_google_callback_failure(reason: str, *, is_web_flow: bool, detail: str = "") -> None:
    """Server-side diagnostics for a failed Google callback. Never logs the authorization
    code, state, tokens, cookies or email addresses; only a reason and a fixed message."""
    logger.warning(
        "Google sign-in callback failed: reason=%s flow=%s%s",
        reason,
        "web" if is_web_flow else "desktop-or-no-state-cookie",
        f" detail={detail}" if detail else "",
    )


def _web_oauth_error_redirect(svc: AuthService, reason: str) -> RedirectResponse:
    # Only a short fixed reason code is passed to the web app, never internal details.
    # The tp_oauth_tx cookie is intentionally NOT cleared here: a forged callback must
    # not be able to cancel a legitimate in-progress sign-in (it expires on its own).
    params = urllib.parse.urlencode({"auth_error": reason})
    return RedirectResponse(url=f"{svc.settings.web_app_base_url}/?{params}", status_code=status.HTTP_302_FOUND)


def _desktop_loopback_redirect(redirect_uri: str, params: dict) -> RedirectResponse:
    """Redirects to the desktop app's loopback listener. redirect_uri was validated as
    http://127.0.0.1:<port>/callback when the transaction was created; re-validated here."""
    safe_uri = validate_desktop_loopback_redirect(redirect_uri)
    resp = RedirectResponse(
        url=f"{safe_uri}?{urllib.parse.urlencode(params)}", status_code=status.HTTP_302_FOUND
    )
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@router.get("/google/callback")
def google_oauth_callback(
    request: Request,
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    svc: AuthService = Depends(get_auth_service),
):
    # A browser that started a *web* sign-in carries the tp_oauth_tx cookie. For those
    # users, failures are sent back to the app UI instead of showing raw JSON errors.
    # Desktop (loopback/PKCE) flows keep JSON errors until the Phase 1D bridge exists.
    is_web_flow = bool(request.cookies.get(OAUTH_TX_COOKIE))

    if error or not code or not state:
        _log_google_callback_failure(
            "provider_error" if error else "incomplete_response",
            is_web_flow=is_web_flow,
            detail=_safe_oauth_error_code(error),
        )
        if is_web_flow:
            return _web_oauth_error_redirect(svc, "google_cancelled" if error else "google_failed")
        if error and state:
            # Desktop: tell the waiting app right away (consumes only desktop transactions).
            aborted = svc.abort_desktop_google_oauth(state=state)
            if aborted:
                return _desktop_loopback_redirect(aborted[0], {"error": "access_denied", "state": aborted[1]})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google sign-in was cancelled or returned an incomplete response.",
        )

    try:
        result = svc.handle_google_callback(
            code=code,
            state=state,
            expected_web_state=request.cookies.get(OAUTH_TX_COOKIE),
            device_label=None,
            user_agent=request.headers.get("user-agent"),
            ip_address=get_client_ip(request),
        )
    except DesktopOAuthRedirectError as desk_err:
        # Only a fixed error code and the app's own state go back to the loopback listener.
        return _desktop_loopback_redirect(
            desk_err.redirect_uri, {"error": desk_err.error_code, "state": desk_err.client_state}
        )
    except (AuthenticationFailedError, GoogleOAuthError) as auth_err:
        # The messages of these two errors are fixed strings (no tokens, codes or emails).
        _log_google_callback_failure(type(auth_err).__name__, is_web_flow=is_web_flow, detail=str(auth_err))
        if is_web_flow:
            return _web_oauth_error_redirect(svc, "google_failed")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(auth_err)) from auth_err

    outcome = result["outcome"]
    if outcome == "web_authenticated":
        redirect = RedirectResponse(url=f"{svc.settings.web_app_base_url}/", status_code=status.HTTP_302_FOUND)
        _clear_oauth_tx_cookie(redirect, svc)
        _retire_previous_web_session(request, svc, result["session_cookie"])
        _set_web_session_cookie(redirect, svc, result["session_cookie"])
        return redirect

    if outcome == "desktop_code":
        return _desktop_loopback_redirect(result["redirect_uri"], {"code": result["code"], "state": result["state"]})

    # onboarding_required -> send user to Terms/Privacy consent screen before account creation
    if result["platform"] == "web":
        params = urllib.parse.urlencode({"onboarding_token": result["onboarding_token"]})
        redirect = RedirectResponse(
            url=f"{svc.settings.web_app_base_url}/auth/consent?{params}",
            status_code=status.HTTP_302_FOUND,
        )
        _clear_oauth_tx_cookie(redirect, svc)
        return redirect

    return _desktop_loopback_redirect(
        result["redirect_uri"], {"onboarding_token": result["onboarding_token"], "state": result["state"]}
    )


@router.post("/google/complete-registration")
def google_complete_registration(
    payload: GoogleCompleteRegistrationRequest,
    request: Request,
    response: Response,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        result = svc.complete_google_registration(
            onboarding_token=payload.onboarding_token,
            accepted_terms=payload.accepted_terms,
            accepted_privacy=payload.accepted_privacy,
            terms_version=payload.terms_version,
            privacy_version=payload.privacy_version,
            phone_number=payload.phone_number,
            device_label=payload.device_label,
            user_agent=request.headers.get("user-agent"),
            ip_address=get_client_ip(request),
            code_verifier=payload.code_verifier,
        )
    except AuthValidationError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err)) from val_err
    except AuthenticationFailedError as auth_err:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(auth_err)) from auth_err

    if result["outcome"] == "web_authenticated":
        _retire_previous_web_session(request, svc, result["session_cookie"])
        _set_web_session_cookie(response, svc, result["session_cookie"])
        return result["response"]

    return GoogleOnboardingResponse(
        onboarding_required=False,
        platform="desktop",
        code=result["code"],
        redirect_uri=result.get("redirect_uri"),
    )


@router.post("/desktop/exchange", response_model=DesktopAuthResponse)
def desktop_exchange(
    payload: DesktopCodeExchangeRequest,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        return svc.exchange_desktop_auth_code(
            code=payload.code,
            code_verifier=payload.code_verifier,
            device_label=payload.device_label,
            user_agent=request.headers.get("user-agent"),
            ip_address=get_client_ip(request),
        )
    except AuthenticationFailedError as auth_err:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(auth_err)) from auth_err


@router.post("/desktop/refresh", response_model=DesktopAuthResponse)
def desktop_refresh(
    payload: DesktopRefreshRequest,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
):
    try:
        return svc.refresh_desktop_session(
            refresh_token=payload.refresh_token,
            ip_address=get_client_ip(request),
        )
    except AuthenticationFailedError as auth_err:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(auth_err)) from auth_err


@router.get("/me", response_model=WebAuthResponse)
def get_me(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    svc: AuthService = Depends(get_auth_service),
):
    return WebAuthResponse(
        user=svc._to_public_user(principal.user),
        preferences=svc._to_public_prefs(str(principal.user["id"])),
        csrf_token=compute_csrf_token(svc.settings.csrf_secret, principal.session_id),
        session_id=principal.session_id,
    )


@router.post("/logout", response_model=GenericMessageResponse)
def logout_web(
    request: Request,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_csrf),
    svc: AuthService = Depends(get_auth_service),
):
    svc.logout_session(
        session_id=principal.session_id,
        user_id=str(principal.user["id"]),
        platform="web",
        ip_address=get_client_ip(request),
    )
    _clear_web_session_cookie(response, svc)
    return GenericMessageResponse(message="Signed out successfully.")


@router.post("/desktop/logout", response_model=GenericMessageResponse)
def logout_desktop(
    payload: DesktopLogoutRequest,
    request: Request,
    svc: AuthService = Depends(get_auth_service),
):
    if payload.refresh_token:
        svc.logout_desktop_by_refresh(
            refresh_token=payload.refresh_token,
            ip_address=get_client_ip(request),
        )
        return GenericMessageResponse(message="Desktop session revoked.")

    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        try:
            user_row, session_id = svc.authenticate_bearer_jwt(auth_header[7:].strip())
            svc.logout_session(
                session_id=session_id,
                user_id=str(user_row["id"]),
                platform="desktop",
                ip_address=get_client_ip(request),
            )
            return GenericMessageResponse(message="Desktop session revoked.")
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token.") from exc

    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Refresh token or bearer JWT is required.")


@router.post("/logout-all", response_model=GenericMessageResponse)
def logout_all(
    request: Request,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_csrf),
    svc: AuthService = Depends(get_auth_service),
):
    count = svc.logout_all_sessions(
        user_id=str(principal.user["id"]),
        platform="web" if principal.auth_scheme == "web_cookie" else "desktop",
        ip_address=get_client_ip(request),
    )
    if principal.auth_scheme == "web_cookie":
        _clear_web_session_cookie(response, svc)
    return GenericMessageResponse(message=f"Revoked {count} active session(s).")


@router.get("/sessions", response_model=SessionListResponse)
def list_user_sessions(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    svc: AuthService = Depends(get_auth_service),
):
    return SessionListResponse(sessions=svc.list_sessions(str(principal.user["id"])))


@router.post("/sessions/{session_id}/revoke", response_model=GenericMessageResponse)
def revoke_specific_session(
    session_id: str,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_csrf),
    svc: AuthService = Depends(get_auth_service),
):
    revoked = svc.logout_session(
        session_id=session_id,
        user_id=str(principal.user["id"]),
        platform="web" if principal.auth_scheme == "web_cookie" else "desktop",
        ip_address=get_client_ip(request),
    )
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active session not found.")
    return GenericMessageResponse(message="Session revoked successfully.")

