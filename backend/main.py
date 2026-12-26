from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field
from typing import List
from optimizer_service import optimize_code as run_optimizer
from organizer.router import router as organizer_router
from conversion.conversion_routes import router as conversion_router
from auth import desktop_verify
from auth.config import load_auth_settings
from auth.routes import router as auth_router
from local_data.authz import require_desktop_user
from local_data.identity import LocalIdentityMiddleware
from local_data.routes import router as local_data_router
from security_headers import SecurityHeadersMiddleware, install_access_log_redaction

_AUTH_SETTINGS = load_auth_settings()


def build_app(settings=_AUTH_SETTINGS) -> FastAPI:
    """Phase 3: the route set depends on TASKPILOT_RUNTIME_MODE.

    desktop (default): local organizer/converter/local-data routes, exactly as before.
    cloud: authentication, /api/cloud (uploaded-file processing) and /api/optimize only;
           no route can reach the server's own filesystem paths.
    """
    install_access_log_redaction()  # no OAuth codes/state in access logs
    if desktop_verify.packaged_build() and settings.runtime_mode != "desktop":
        raise RuntimeError("The packaged TaskPilot backend runs only in desktop mode.")
    if settings.runtime_mode == "cloud":
        return _build_cloud_app(settings)
    return _build_desktop_app(settings)


def _base_app(settings, **kwargs) -> FastAPI:
    if settings.is_production or (settings.runtime_mode != "cloud" and desktop_verify.verify_only_enabled()):
        # Phase 4: no interactive API docs or schema on a public deployment.
        kwargs.update(docs_url=None, redoc_url=None, openapi_url=None)
    application = FastAPI(
        title="TaskPilot API",
        description="Backend API for TaskPilot AI Desktop Automation & Code Optimizer",
        version="1.0.0",
        **kwargs,
    )
    _add_security_middleware(application, settings)
    if settings.runtime_mode == "cloud":
        # Added last, so it is outermost: host/CORS rejections get the headers too.
        # HSTS only where the API is served over https (staging/production).
        application.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)
    application.get("/")(home)
    application.get("/health")(health_check)
    return application


def _add_security_middleware(application: FastAPI, settings) -> None:
    if settings.runtime_mode != "cloud":
        _add_desktop_identity(application)
    _add_host_and_cors(application, settings)


def _add_desktop_identity(application: FastAPI) -> None:
    # Phase 2A: makes the signed-in desktop user (credential attached by the Electron main
    # process) available for record ownership. The middleware itself never rejects a request;
    # Phase 2B enforcement is the `require_desktop_user` router dependency below.
    # Added first, so it runs innermost (after host and CORS checks).
    application.add_middleware(LocalIdentityMiddleware)


def _add_host_and_cors(application: FastAPI, settings) -> None:
    # Host header protection:
    # Reject DNS rebinding and host-header injection attacks by restricting Host headers
    # strictly to local loopback addresses and development testing environments.
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(settings.trusted_hosts),
    )

    # Strict CORS configuration:
    # Restrict access strictly to allowlisted TaskPilot frontend origins.
    # Wildcard origins ('*') are strictly disallowed to prevent drive-by cross-origin filesystem access.
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-TaskPilot-Token", "X-CSRF-Token", "Authorization"],
    )


# Request structure for code optimization with validation
class OptimizeRequest(BaseModel):
    code: str = Field(..., description="Source code to analyze and optimize")
    language: str = Field(default="Auto Detect", description="Programming language name")
    context: str = Field(default="", description="Optional context describing project needs")


class OptimizeResponse(BaseModel):
    message: str = Field(default="Code optimized successfully by TaskPilot backend.")
    language: str = Field(default="Auto Detect")
    original_code: str
    context: str = Field(default="")
    optimized_code: str
    changes: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    summary: str = Field(default="")


def home():
    return {
        "message": "TaskPilot backend is running!"
    }


def health_check():
    return {
        "status": "healthy"
    }


def optimize_code(request: OptimizeRequest):
    # Validate that code is not empty or just whitespace
    if not request.code or not request.code.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Code cannot be empty. Please provide source code to optimize."
        )

    clean_language = request.language.strip() if request.language and request.language.strip() else "Auto Detect"
    clean_context = request.context.strip() if request.context else ""

    try:
        # Call the optimizer service
        result = run_optimizer(
            code=request.code,
            language=clean_language,
            context=clean_context
        )

        return {
            "message": "Code optimized successfully by TaskPilot backend.",
            "language": clean_language,
            "original_code": request.code,
            "context": clean_context,
            "optimized_code": result["optimized_code"],
            "changes": result.get("changes", []),
            "warnings": result.get("warnings", []),
            "summary": result.get("summary", ""),
        }
    except ValueError as ve:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve)
        )
    except RuntimeError as re_err:
        err_msg = str(re_err)
        status_code = status.HTTP_503_SERVICE_UNAVAILABLE if "503" in err_msg else status.HTTP_500_INTERNAL_SERVER_ERROR
        raise HTTPException(
            status_code=status_code,
            detail=err_msg
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An unexpected error occurred while processing code: {str(exc)}"
        )


def _build_desktop_app(settings) -> FastAPI:
    # Phase 4: the installed (production) desktop app signs in against the cloud API. Its
    # local backend only VERIFIES tokens with the cloud's public keys: no local sign-in
    # routes, no signing key, and no local AI optimizer (the app calls the cloud
    # /api/optimize from the Electron main process instead).
    verify_only = desktop_verify.verify_only_enabled()
    if verify_only:
        from local_data.authz import enforcement_enabled

        if not enforcement_enabled():
            raise RuntimeError("verify_only desktop mode requires TASKPILOT_LOCAL_AUTHZ=enforce.")
        desktop_verify.get_desktop_verifier()  # validates the issuer / JWKS settings at startup
    application = _base_app(settings)
    if not verify_only:
        application.post("/optimize", response_model=OptimizeResponse)(optimize_code)

    # Phase 2B: when the Electron-launched backend enforces per-user isolation
    # (TASKPILOT_LOCAL_AUTHZ=enforce), every organizer and converter endpoint except the
    # /organizer/auth-token bootstrap needs a verified desktop identity (401 otherwise).
    desktop_user = [Depends(require_desktop_user)]

    # Mount File Organizer Router
    application.include_router(organizer_router, prefix="/organizer", tags=["File Organizer"], dependencies=desktop_user)

    # Mount Isolated File Converter Router
    application.include_router(conversion_router, dependencies=desktop_user)

    # Mount Cloud Authentication Router (development desktop only: it issues tokens)
    if not verify_only:
        application.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])

    # Phase 2A: explicit legacy local history claim (desktop)
    application.include_router(local_data_router)
    return application


def _build_cloud_app(settings) -> FastAPI:
    from contextlib import asynccontextmanager

    from auth.dependencies import require_csrf
    from cloud import service as cloud_service
    from cloud.routes import router as cloud_router

    @asynccontextmanager
    async def lifespan(_app):
        svc = cloud_service.get_cloud_service()  # migrations, startup sweep, periodic sweeper
        try:
            yield
        finally:
            svc.stop()

    application = _base_app(settings, lifespan=lifespan)
    # The optimizer only transforms submitted text; in cloud mode it needs a signed-in web session.
    application.post("/api/optimize", response_model=OptimizeResponse,
                     dependencies=[Depends(require_csrf)])(optimize_code)
    application.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])
    application.include_router(cloud_router)
    return application


app = build_app()
