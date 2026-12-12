"""
Phase 4 — verify-only authentication for the production desktop app.

The installed desktop app signs in against the TaskPilot cloud API. Its bundled local
backend never issues tokens and holds no signing key: it only checks the credential the
Electron main process attaches to the window's requests, using the cloud API's PUBLIC
JWKS.

Mode (TASKPILOT_DESKTOP_AUTH_MODE, set by the Electron backend supervisor):
  local        (default) development: the local backend runs its own auth service.
  verify_only  production desktop: tokens are verified against
               TASKPILOT_AUTH_JWKS_URL (published keys of TASKPILOT_AUTH_ISSUER).

What is verified, for every token:
  - header: alg EdDSA only, a kid that names an Ed25519 key in the JWKS;
  - signature with that key;
  - iss == the configured issuer, aud == the expected audience;
  - exp / iat (60 s leeway), required claims sub, sid, jti, and token_use;
  - a lifetime (exp - iat) no longer than the issuer ever grants for that token type;
  - offline leases: scope == local_desktop_only.

Keys: fetched over https (http only on this computer, for development), no redirects,
size-capped, only well-formed Ed25519 public keys kept. Cached in memory and in a small
file (public keys only) so an offline restart can still check the offline lease.
  - fresh (< refresh_after): used as is; an unknown kid triggers one re-fetch (rate
    limited), which is how key rotation is picked up;
  - older: re-fetched; if that fails the cached keys stay usable until max_stale;
  - beyond max_stale, or nothing cached and no fetch possible: every token is rejected
    (fail closed).

Session revocation and account status are NOT visible here (they live in the cloud
database). They take effect when the Electron main process next refreshes (access tokens
live 15 minutes); see the Phase 4 report.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

import jwt

MODE_ENV = "TASKPILOT_DESKTOP_AUTH_MODE"
ISSUER_ENV = "TASKPILOT_AUTH_ISSUER"
JWKS_URL_ENV = "TASKPILOT_AUTH_JWKS_URL"
MODE_LOCAL = "local"
MODE_VERIFY_ONLY = "verify_only"
_MODES = (MODE_LOCAL, MODE_VERIFY_ONLY)

ACCESS_AUDIENCE = "taskpilot-api"
ACCESS_TOKEN_USE = "desktop_access"
LEASE_AUDIENCE = "taskpilot-desktop-offline"
LEASE_TOKEN_USE = "desktop_offline_lease"
LEASE_SCOPE = "local_desktop_only"

REQUIRED_CLAIMS = ["exp", "iat", "sub", "iss", "aud", "sid", "jti"]
LEEWAY_SECONDS = 60
MAX_LIFETIME_SECONDS = {ACCESS_TOKEN_USE: 3600, LEASE_TOKEN_USE: 7 * 24 * 3600}
MAX_TOKEN_LENGTH = 4096

REFRESH_AFTER_SECONDS = 3600
MAX_STALE_SECONDS = 7 * 24 * 3600
MIN_REFETCH_INTERVAL_SECONDS = 60
FETCH_TIMEOUT_SECONDS = 5.0
MAX_JWKS_BYTES = 64 * 1024
MAX_KEYS = 10
_CLOCK_SKEW_SECONDS = 300
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class TokenRejected(Exception):
    """The token is not valid (signature, claims, unknown key...). Message has no token data."""


class VerificationUnavailable(TokenRejected):
    """No usable keys: verification cannot be established, so the token is rejected."""


def packaged_build() -> bool:
    """True in the PyInstaller-built backend of the installed app."""
    return bool(getattr(sys, "frozen", False))


def desktop_auth_mode() -> str:
    if packaged_build():
        # The installed app never issues tokens: verify-only cannot be switched off.
        return MODE_VERIFY_ONLY
    mode = (os.environ.get(MODE_ENV) or MODE_LOCAL).strip().lower()
    if mode not in _MODES:
        raise RuntimeError(f"{MODE_ENV} must be one of: {', '.join(_MODES)}.")
    return mode


def verify_only_enabled() -> bool:
    return desktop_auth_mode() == MODE_VERIFY_ONLY


def _validate_issuer(issuer: str) -> str:
    parts = urlsplit(str(issuer or "").strip())
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.username:
        raise RuntimeError(f"{ISSUER_ENV} must be an https origin such as https://api.taskpilot.com.")
    return f"https://{parts.netloc}"


def _validate_jwks_url(url: str) -> str:
    parts = urlsplit(str(url or "").strip())
    loopback = parts.hostname in _LOOPBACK_HOSTS
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise RuntimeError(f"{JWKS_URL_ENV} must be a plain https URL.")
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise RuntimeError(f"{JWKS_URL_ENV} must use https (http only on this computer, for development).")
    return parts.geturl()


def default_cache_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(base) / "TaskPilot" / "auth" / "remote_jwks_cache.json"


def _sanitize_jwks(doc: Any) -> Dict[str, Dict[str, str]]:
    """kid -> public JWK, keeping only well-formed Ed25519 signing keys."""
    keys: Dict[str, Dict[str, str]] = {}
    if not isinstance(doc, dict) or not isinstance(doc.get("keys"), list):
        return keys
    for k in doc["keys"][:MAX_KEYS]:
        if not isinstance(k, dict):
            continue
        kid, x = k.get("kid"), k.get("x")
        if k.get("kty") != "OKP" or k.get("crv") != "Ed25519" or not isinstance(kid, str) or not isinstance(x, str):
            continue
        if k.get("alg") not in (None, "EdDSA") or k.get("use") not in (None, "sig"):
            continue
        if not (1 <= len(kid) <= 128) or len(x) != 43:  # 32 bytes, unpadded base64url
            continue
        keys[kid] = {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": kid, "alg": "EdDSA", "use": "sig"}
    return keys


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - never follow redirects
        return None


def fetch_jwks(url: str, timeout: float = FETCH_TIMEOUT_SECONDS) -> Any:
    """GET the JWKS document. Raises on any failure; never follows redirects."""
    opener = urllib.request.build_opener(_NoRedirect())
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TaskPilot-Desktop-Backend"})
    with opener.open(req, timeout=timeout) as resp:  # noqa: S310 - scheme validated in _validate_jwks_url
        if resp.status != 200:
            raise urllib.error.HTTPError(url, resp.status, "unexpected status", resp.headers, None)
        body = resp.read(MAX_JWKS_BYTES + 1)
    if len(body) > MAX_JWKS_BYTES:
        raise ValueError("JWKS document too large")
    return json.loads(body.decode("utf-8"))


class RemoteJwksVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        jwks_url: str,
        cache_path: Optional[Path] = None,
        fetcher: Optional[Callable[[str], Any]] = None,
        clock: Callable[[], float] = time.time,
        refresh_after: float = REFRESH_AFTER_SECONDS,
        max_stale: float = MAX_STALE_SECONDS,
        min_refetch_interval: float = MIN_REFETCH_INTERVAL_SECONDS,
    ) -> None:
        self.issuer = _validate_issuer(issuer)
        self.jwks_url = _validate_jwks_url(jwks_url)
        self._cache_path = Path(cache_path) if cache_path else None
        self._fetch = fetcher or fetch_jwks
        self._clock = clock
        self._refresh_after = refresh_after
        self._max_stale = max_stale
        self._min_refetch = min_refetch_interval
        self._lock = threading.Lock()
        self._keys: Dict[str, Dict[str, str]] = {}
        self._fetched_at: Optional[float] = None
        self._last_attempt: Optional[float] = None
        self._load_cache()

    # ── key cache ──
    def _age(self) -> Optional[float]:
        if self._fetched_at is None:
            return None
        age = self._clock() - self._fetched_at
        return None if age < -_CLOCK_SKEW_SECONDS else max(age, 0.0)  # fetched "in the future": untrusted

    def _load_cache(self) -> None:
        if not self._cache_path or not self._cache_path.is_file():
            return
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
            if data.get("issuer") != self.issuer or data.get("jwks_url") != self.jwks_url:
                return
            keys = _sanitize_jwks({"keys": data.get("keys")})
            fetched_at = float(data["fetched_at"])
        except Exception:
            return  # unreadable cache: ignored, never trusted partially
        if keys:
            self._keys, self._fetched_at = keys, fetched_at

    def _save_cache(self) -> None:
        if not self._cache_path:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            doc = {"issuer": self.issuer, "jwks_url": self.jwks_url, "fetched_at": self._fetched_at,
                   "keys": list(self._keys.values())}
            fd, tmp = tempfile.mkstemp(prefix=".jwks-", dir=str(self._cache_path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            os.replace(tmp, self._cache_path)
        except Exception:
            pass  # the cache is an optimisation for offline restarts; memory copy still works

    def _refresh_locked(self, *, force: bool) -> bool:
        now = self._clock()
        if not force and self._last_attempt is not None and 0 <= now - self._last_attempt < self._min_refetch:
            return False
        self._last_attempt = now
        try:
            keys = _sanitize_jwks(self._fetch(self.jwks_url))
        except Exception:
            return False
        if not keys:
            return False  # an empty or malformed answer never replaces known keys
        self._keys, self._fetched_at = keys, now
        self._save_cache()
        return True

    def _key_for(self, kid: str) -> Dict[str, str]:
        with self._lock:
            age = self._age()
            if age is None or age > self._refresh_after:
                self._refresh_locked(force=False)
            age = self._age()
            if age is None or age > self._max_stale:
                raise VerificationUnavailable("Signing keys are unavailable.")
            if kid not in self._keys:
                # Possibly a rotated key: one rate-limited re-fetch.
                self._refresh_locked(force=False)
            jwk = self._keys.get(kid)
        if jwk is None:
            raise TokenRejected("Unknown signing key.")
        return jwk

    def refresh(self) -> bool:
        with self._lock:
            return self._refresh_locked(force=True)

    def has_keys(self) -> bool:
        with self._lock:
            age = self._age()
            return bool(self._keys) and age is not None and age <= self._max_stale

    # ── verification ──
    def verify(self, token: str, *, audience: str, token_use: str, scope: Optional[str] = None) -> Dict[str, Any]:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise TokenRejected("Malformed token.")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise TokenRejected("Malformed token.") from None
        kid = header.get("kid")
        if header.get("alg") != "EdDSA" or not isinstance(kid, str) or not kid:
            raise TokenRejected("Unsupported token header.")
        jwk = self._key_for(kid)
        try:
            key = jwt.PyJWK.from_dict(jwk).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["EdDSA"],
                audience=audience,
                issuer=self.issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise TokenRejected(f"Token rejected ({type(exc).__name__}).") from None
        if claims.get("token_use") != token_use:
            raise TokenRejected("Wrong token type.")
        if scope is not None and claims.get("scope") != scope:
            raise TokenRejected("Wrong token scope.")
        if not isinstance(claims.get("sub"), str) or not claims["sub"] or not isinstance(claims.get("sid"), str):
            raise TokenRejected("Missing subject.")
        try:
            issued_at, expires_at = int(claims["iat"]), int(claims["exp"])
        except (TypeError, ValueError):
            raise TokenRejected("Invalid token times.") from None
        if issued_at > time.time() + LEEWAY_SECONDS:
            raise TokenRejected("Token issued in the future.")
        lifetime = expires_at - issued_at
        if lifetime <= 0 or lifetime > MAX_LIFETIME_SECONDS[token_use]:
            raise TokenRejected("Token lifetime is not allowed.")
        return claims

    def verify_access(self, token: str) -> Dict[str, Any]:
        return self.verify(token, audience=ACCESS_AUDIENCE, token_use=ACCESS_TOKEN_USE)

    def verify_lease(self, token: str) -> Dict[str, Any]:
        return self.verify(token, audience=LEASE_AUDIENCE, token_use=LEASE_TOKEN_USE, scope=LEASE_SCOPE)


_VERIFIER: Optional[RemoteJwksVerifier] = None
_VERIFIER_LOCK = threading.Lock()


def get_desktop_verifier() -> RemoteJwksVerifier:
    """The process-wide verifier (verify_only mode). Raises if the configuration is invalid."""
    global _VERIFIER
    with _VERIFIER_LOCK:
        if _VERIFIER is None:
            if not verify_only_enabled():
                raise RuntimeError("The remote desktop verifier is only used in verify_only mode.")
            issuer = os.environ.get(ISSUER_ENV)
            jwks_url = os.environ.get(JWKS_URL_ENV)
            if not issuer or not jwks_url:
                raise RuntimeError(f"{MODE_ENV}=verify_only requires {ISSUER_ENV} and {JWKS_URL_ENV}.")
            _VERIFIER = RemoteJwksVerifier(issuer=issuer, jwks_url=jwks_url, cache_path=default_cache_path())
        return _VERIFIER


def set_desktop_verifier_for_testing(verifier: Optional[RemoteJwksVerifier]) -> None:
    global _VERIFIER
    with _VERIFIER_LOCK:
        _VERIFIER = verifier
