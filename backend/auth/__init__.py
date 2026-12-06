"""TaskPilot Cloud & Authentication Package (Phase 1B)."""

from .config import AuthSettings, load_auth_settings
from .dependencies import (
    AuthenticatedPrincipal,
    build_auth_service,
    get_auth_service,
    get_current_principal,
    require_csrf,
    set_auth_service_for_testing,
)
from .routes import router as auth_router
from .service import AuthService

__all__ = [
    "AuthService",
    "AuthSettings",
    "AuthenticatedPrincipal",
    "auth_router",
    "build_auth_service",
    "get_auth_service",
    "get_current_principal",
    "load_auth_settings",
    "require_csrf",
    "set_auth_service_for_testing",
]

