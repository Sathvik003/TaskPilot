"""
Phase 4 — security headers for the cloud API (pure ASGI, so streamed uploads and
downloads are never buffered).

Headers a route already set (for example the download routes' `Content-Security-Policy:
sandbox` and `Cache-Control: no-store`) are kept; these are defaults only. CORS, CSRF and
cookie behaviour are untouched.

`Cache-Control: no-store` is a default too: API answers are per-user, and the web host's
same-origin proxy (Vercel rewrite) must never cache one. Routes that may be cached (the
public JWKS) set their own value.
"""

from __future__ import annotations

from typing import Iterable, List, Tuple

HSTS_VALUE = "max-age=31536000; includeSubDomains"

BASE_HEADERS: Tuple[Tuple[str, str], ...] = (
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "no-referrer"),
    # The API returns data, never pages: nothing may load from it or frame it.
    ("content-security-policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
    ("cross-origin-opener-policy", "same-origin"),
    # Browsers load previews and downloads through the web app's same-origin /api proxy,
    # so this never blocks TaskPilot itself; other sites cannot embed API responses.
    ("cross-origin-resource-policy", "same-site"),
    ("cache-control", "no-store"),
    ("permissions-policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
    ("x-permitted-cross-domain-policies", "none"),
)


def build_header_list(*, hsts: bool) -> List[Tuple[bytes, bytes]]:
    headers = list(BASE_HEADERS)
    if hsts:
        headers.append(("strict-transport-security", HSTS_VALUE))
    return [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers]


class SecurityHeadersMiddleware:
    def __init__(self, app, *, hsts: bool) -> None:
        self.app = app
        self._defaults = build_header_list(hsts=hsts)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                existing = {k.lower() for k, _ in message.get("headers", [])}
                extra: Iterable[Tuple[bytes, bytes]] = [(k, v) for k, v in self._defaults if k not in existing]
                message = {**message, "headers": list(message.get("headers", [])) + list(extra)}
            await send(message)

        await self.app(scope, receive, send_with_headers)
