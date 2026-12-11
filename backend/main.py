from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field
from typing import List
from optimizer_service import optimize_code as run_optimizer
from organizer.router import router as organizer_router
from conversion.conversion_routes import router as conversion_router
from auth.config import load_auth_settings
from auth.routes import router as auth_router
from local_data.authz import require_desktop_user
from local_data.identity import LocalIdentityMiddleware
from local_data.routes import router as local_data_router

_AUTH_SETTINGS = load_auth_settings()

app = FastAPI(
    title="TaskPilot API",
    description="Backend API for TaskPilot AI Desktop Automation & Code Optimizer",
    version="1.0.0"
)

# Phase 2A: makes the signed-in desktop user (credential attached by the Electron main
# process) available for record ownership. The middleware itself never rejects a request;
# Phase 2B enforcement is the `require_desktop_user` router dependency below.
# Added first, so it runs innermost (after host and CORS checks).
app.add_middleware(LocalIdentityMiddleware)

# Host header protection:
# Reject DNS rebinding and host-header injection attacks by restricting Host headers
# strictly to local loopback addresses and development testing environments.
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=list(_AUTH_SETTINGS.trusted_hosts),
)

# Strict CORS configuration:
# Restrict access strictly to allowlisted TaskPilot frontend origins.
# Wildcard origins ('*') are strictly disallowed to prevent drive-by cross-origin filesystem access.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_AUTH_SETTINGS.cors_allowed_origins),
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


@app.get("/")
def home():
    return {
        "message": "TaskPilot backend is running!"
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy"
    }


@app.post("/optimize", response_model=OptimizeResponse)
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


# Phase 2B: when the Electron-launched backend enforces per-user isolation
# (TASKPILOT_LOCAL_AUTHZ=enforce), every organizer and converter endpoint except the
# /organizer/auth-token bootstrap needs a verified desktop identity (401 otherwise).
_DESKTOP_USER = [Depends(require_desktop_user)]

# Mount File Organizer Router
app.include_router(organizer_router, prefix="/organizer", tags=["File Organizer"], dependencies=_DESKTOP_USER)

# Mount Isolated File Converter Router
app.include_router(conversion_router, dependencies=_DESKTOP_USER)

# Mount Cloud Authentication Router
app.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])

# Phase 2A: explicit legacy local history claim (desktop)
app.include_router(local_data_router)

