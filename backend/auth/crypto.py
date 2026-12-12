"""
TaskPilot Authentication Cryptographic Primitives
------------------------------------------------
- CSPRNG 6-digit OTP generation
- Salted HMAC-SHA256 OTP verifier hashing + constant-time verification
- SHA-256 hashing for opaque session/refresh/code/onboarding tokens
- Session-bound CSRF HMAC tokens
- Encrypted OAuth PKCE code_verifier envelope (AES-256-GCM / HKDF-SHA256)
- Ed25519 (EdDSA) JWT signing, verification, and JWKS publication for Desktop/Cloud
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import AuthSettings, validate_dev_jwt_key_path
from .key_file_security import create_private_temp, ensure_owner_only, publish_no_replace, remove_quietly


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def generate_numeric_otp(length: int = 6) -> str:
    """Generates a cryptographically random numeric OTP string."""
    if length < 6 or length > 10:
        raise ValueError("OTP length must be between 6 and 10 digits.")
    upper = 10 ** length
    return f"{secrets.randbelow(upper):0{length}d}"


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_opaque_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_otp(pepper: str, challenge_id: str, salt: str, otp: str) -> str:
    """Computes salted HMAC-SHA256 verifier for an OTP challenge."""
    msg = f"{challenge_id}:{salt}:{otp.strip()}".encode("utf-8")
    return hmac.new(pepper.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_otp_hmac(pepper: str, challenge_id: str, salt: str, otp: str, expected_hex: str) -> bool:
    computed = hash_otp(pepper, challenge_id, salt, otp)
    return hmac.compare_digest(computed, expected_hex)


def compute_csrf_token(csrf_secret: str, session_id: str) -> str:
    """Computes deterministic session-bound CSRF HMAC token."""
    mac = hmac.new(
        csrf_secret.encode("utf-8"),
        f"csrf:{session_id}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


def verify_csrf_token(csrf_secret: str, session_id: str, presented: Optional[str]) -> bool:
    if not presented or not isinstance(presented, str):
        return False
    expected = compute_csrf_token(csrf_secret, session_id)
    return hmac.compare_digest(expected, presented.strip())


def _derive_aead_key(secret: str, info: bytes) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"taskpilot-auth-v1",
        info=info,
    )
    return hkdf.derive(secret.encode("utf-8"))


def encrypt_secret_blob(secret: str, plaintext: str, context: bytes = b"oauth-verifier") -> str:
    key = _derive_aead_key(secret, context)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), context)
    return base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def decrypt_secret_blob(secret: str, token: str, context: bytes = b"oauth-verifier") -> str:
    key = _derive_aead_key(secret, context)
    raw = base64.urlsafe_b64decode(token.encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(key).decrypt(nonce, ct, context).decode("utf-8")


def pkce_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def verify_pkce_s256(code_verifier: str, expected_challenge: str) -> bool:
    if not code_verifier or len(code_verifier) < 43 or len(code_verifier) > 128:
        return False
    computed = pkce_s256_challenge(code_verifier)
    return hmac.compare_digest(computed, expected_challenge)


CLOUD_UPLOAD_AUDIENCE = "taskpilot-cloud-upload"
CLOUD_UPLOAD_TOKEN_USE = "cloud_upload"

_PKCE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_CLIENT_STATE_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def is_valid_s256_challenge(challenge: Optional[str]) -> bool:
    """An S256 PKCE challenge is exactly 43 base64url characters (SHA-256, unpadded)."""
    return isinstance(challenge, str) and bool(_PKCE_CHALLENGE_RE.match(challenge))


def is_valid_client_state(state: Optional[str]) -> bool:
    """Client-generated OAuth state: 32-128 base64url characters (>= 192 bits of randomness)."""
    return isinstance(state, str) and bool(_CLIENT_STATE_RE.match(state))


# ── OAuth transaction envelope ─────────────────────────────────────────
# The oauth_transactions.code_verifier_enc column holds an AES-GCM envelope. Version 2
# also carries the desktop client's own state value, so no schema change is needed.
_TX_ENVELOPE_V2 = "v2:"


def seal_oauth_transaction_secret(secret: str, *, code_verifier: str, client_state: Optional[str]) -> str:
    if client_state is None:
        return encrypt_secret_blob(secret, code_verifier)
    body = json.dumps({"v": code_verifier, "cs": client_state}, separators=(",", ":"))
    return encrypt_secret_blob(secret, _TX_ENVELOPE_V2 + body)


def open_oauth_transaction_secret(secret: str, sealed: str) -> Tuple[str, Optional[str]]:
    """Returns (code_verifier, client_state or None). Legacy envelopes hold only the verifier
    (a base64url token, which can never start with 'v2:')."""
    plain = decrypt_secret_blob(secret, sealed)
    if not plain.startswith(_TX_ENVELOPE_V2):
        return plain, None
    data = json.loads(plain[len(_TX_ENVELOPE_V2):])
    return str(data["v"]), str(data["cs"])


# ── Self-identifying desktop refresh tokens (replay detection) ─────────
# Format: rt1.<session_id>.<random>.<mac>. The MAC (HMAC-SHA256 with a key derived from the
# server secret) proves the server issued the token, so a token that carries a valid MAC
# but no longer matches the session's current token hash must be an already-rotated token
# being presented again: a replay. A forger who only knows a session id cannot produce a
# valid MAC and therefore cannot get someone else's session revoked.
_REFRESH_PREFIX = "rt1"


def _refresh_mac_key(secret: str) -> bytes:
    return _derive_aead_key(secret, b"desktop-refresh-token-mac")


def _refresh_mac(secret: str, session_id: str, rand: str) -> str:
    mac = hmac.new(_refresh_mac_key(secret), f"{_REFRESH_PREFIX}:{session_id}:{rand}".encode("utf-8"), hashlib.sha256)
    return base64.urlsafe_b64encode(mac.digest()).decode("ascii").rstrip("=")


def mint_desktop_refresh_token(secret: str, session_id: str) -> str:
    rand = secrets.token_urlsafe(32)
    return f"{_REFRESH_PREFIX}.{session_id}.{rand}.{_refresh_mac(secret, session_id, rand)}"


def parse_desktop_refresh_token(secret: str, token: str) -> Optional[str]:
    """Returns the session id when the token is a well-formed, server-issued refresh token
    (valid MAC), else None. Does NOT say whether the token is still current."""
    if not isinstance(token, str) or len(token) > 512:
        return None
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != _REFRESH_PREFIX:
        return None
    _, session_id, rand, mac = parts
    if not session_id or not rand or not mac:
        return None
    if not hmac.compare_digest(_refresh_mac(secret, session_id, rand), mac):
        return None
    return session_id


# ── Persistent development signing key ─────────────────────────────────
def load_or_create_dev_signing_key(path: str) -> ed25519.Ed25519PrivateKey:
    """Loads the per-user development Ed25519 key, creating it on first use.

    Development only: it lets desktop offline leases and cached JWKS survive backend
    restarts. The file lives outside the repository (config refuses repository paths)
    and its contents are never logged.

    - A new key is written to an owner-only temporary file (Windows: explicit protected
      DACL for the current user, no inherited permissions; elsewhere: mode 0600),
      flushed to disk, then published with a no-replace rename. The key file is
      therefore either absent or complete, and an existing key is never overwritten:
      when several backends start at once, exactly one key wins and all load it.
    - An existing key is never rewritten or regenerated. Its permissions are made
      owner-only (verified afterwards); if that is impossible, loading fails with
      recovery steps instead of using a key other accounts can read.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        key = ed25519.Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        tmp, fh = create_private_temp(target.parent, target.name)
        try:
            with fh:
                fh.write(pem)
                fh.flush()
                os.fsync(fh.fileno())
            published = publish_no_replace(tmp, target)
        except BaseException:
            remove_quietly(tmp)
            raise
        if published:
            ensure_owner_only(target)  # verifies the permissions the file was created with
            return key
        # Another backend process published its key first: load that one below.
    ensure_owner_only(target)
    try:
        loaded = serialization.load_pem_private_key(target.read_bytes(), password=None)
    except (ValueError, TypeError):
        raise RuntimeError(
            "The development signing key file could not be read as a private key (it may be empty "
            f"or damaged). TaskPilot will not replace it automatically. Move {target} out of the "
            "folder (keep it if you may need it) and restart; a new development key will be created."
        ) from None
    if not isinstance(loaded, ed25519.Ed25519PrivateKey):
        raise RuntimeError("The development signing key file is not an Ed25519 private key.")
    return loaded


DEV_KEY_ID_PREFIX = "tp-dev-ed25519-"


def dev_key_id(public_key: ed25519.Ed25519PublicKey) -> str:
    """Stable key id for the development key, distinct from configured keys' ids.

    Derived from the RFC 7638 JWK thumbprint, so it never changes for the same key and
    a different developer key (or a regenerated one) automatically gets a different id.
    """
    x = _b64url_uint(public_key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw))
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"), sort_keys=True)
    thumb = base64.urlsafe_b64encode(hashlib.sha256(canonical.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return DEV_KEY_ID_PREFIX + thumb[:16]


def _b64url_uint(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class EdDSAKeyManager:
    """Manages Ed25519 asymmetric keys for signing cloud JWTs and exporting JWKS."""

    def __init__(self, settings: AuthSettings) -> None:
        self.key_id = settings.jwt_key_id
        if settings.jwt_private_key_pem:
            loaded = serialization.load_pem_private_key(
                settings.jwt_private_key_pem.encode("utf-8"),
                password=None,
            )
            if not isinstance(loaded, ed25519.Ed25519PrivateKey):
                raise ValueError("TASKPILOT_JWT_PRIVATE_KEY_PEM must be an Ed25519 private key.")
            self._private_key = loaded
            self._public_key = loaded.public_key()
            self.ephemeral = False
        elif settings.is_production:
            raise RuntimeError("Ed25519 private key is required in staging/production.")
        elif settings.env == "development" and settings.jwt_dev_key_path:
            # Persistent per-user development key (outside the repository), so desktop
            # offline leases and cached JWKS stay valid across backend restarts.
            self._private_key = load_or_create_dev_signing_key(validate_dev_jwt_key_path(settings.jwt_dev_key_path))
            self._public_key = self._private_key.public_key()
            self.ephemeral = False
            # Own key id, so development tokens can never be mistaken for ones signed by
            # a configured (staging/production) key. Server-side verification uses the
            # key itself, not the kid, so tokens issued earlier under the old shared id
            # stay valid until they expire; clients pick up the new id on next refresh.
            self.key_id = dev_key_id(self._public_key)
        else:
            # Development/test ephemeral keypair only (never persisted or logged)
            self._private_key = ed25519.Ed25519PrivateKey.generate()
            self._public_key = self._private_key.public_key()
            self.ephemeral = True

    @property
    def private_key(self) -> ed25519.Ed25519PrivateKey:
        return self._private_key

    @property
    def public_key(self) -> ed25519.Ed25519PublicKey:
        return self._public_key

    def public_jwk(self) -> Dict[str, Any]:
        raw_pub = self._public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return {
            "kty": "OKP",
            "crv": "Ed25519",
            "use": "sig",
            "alg": "EdDSA",
            "kid": self.key_id,
            "x": _b64url_uint(raw_pub),
        }

    def jwks_document(self) -> Dict[str, Any]:
        return {"keys": [self.public_jwk()]}

    def issue_desktop_access_jwt(
        self,
        *,
        user_id: str,
        email: str,
        session_id: str,
        ttl_seconds: int,
        issuer: str = "https://api.taskpilot.com",
    ) -> str:
        now = utcnow()
        payload = {
            "iss": issuer,
            "aud": "taskpilot-api",
            "sub": user_id,
            "email": email,
            "sid": session_id,
            "token_use": "desktop_access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
            "jti": secrets.token_hex(16),
        }
        return jwt.encode(
            payload,
            self._private_key,
            algorithm="EdDSA",
            headers={"kid": self.key_id, "typ": "JWT"},
        )

    def issue_cloud_upload_token(
        self,
        *,
        user_id: str,
        session_id: str,
        job_id: str,
        ttl_seconds: int,
        issuer: str,
    ) -> str:
        """Short-lived token that authorizes uploads into ONE cloud job of ONE web session.

        Its own audience keeps it out of every other check: the API's bearer authentication
        (aud taskpilot-api) and the desktop offline verifier both reject it."""
        now = utcnow()
        payload = {
            "iss": issuer,
            "aud": CLOUD_UPLOAD_AUDIENCE,
            "sub": user_id,
            "sid": session_id,
            "job": job_id,
            "token_use": CLOUD_UPLOAD_TOKEN_USE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
            "jti": secrets.token_hex(16),
        }
        return jwt.encode(
            payload,
            self._private_key,
            algorithm="EdDSA",
            headers={"kid": self.key_id, "typ": "JWT"},
        )

    def issue_desktop_offline_lease(
        self,
        *,
        user_id: str,
        email: str,
        session_id: str,
        ttl_seconds: int,
        issuer: str = "https://api.taskpilot.com",
    ) -> str:
        now = utcnow()
        payload = {
            "iss": issuer,
            "aud": "taskpilot-desktop-offline",
            "sub": user_id,
            "email": email,
            "sid": session_id,
            "token_use": "desktop_offline_lease",
            "scope": "local_desktop_only",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
            "jti": secrets.token_hex(16),
        }
        return jwt.encode(
            payload,
            self._private_key,
            algorithm="EdDSA",
            headers={"kid": self.key_id, "typ": "JWT"},
        )

    def verify_jwt(
        self,
        token: str,
        *,
        audience: str,
        issuer: str = "https://api.taskpilot.com",
    ) -> Dict[str, Any]:
        return jwt.decode(
            token,
            self._public_key,
            algorithms=["EdDSA"],
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "iat", "sub", "iss", "aud", "sid"]},
        )

    @staticmethod
    def verify_jwt_with_jwks(
        token: str,
        jwks: Dict[str, Any],
        *,
        audience: str,
        issuer: str = "https://api.taskpilot.com",
    ) -> Dict[str, Any]:
        """Verifies a signed JWT solely from a published JWKS JSON dictionary."""
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")
        matching = [k for k in jwks.get("keys", []) if not kid or k.get("kid") == kid]
        if not matching:
            raise jwt.InvalidKeyError("No matching JWK key ID found.")
        jwk_json = json.dumps(matching[0])
        py_jwk = jwt.PyJWK.from_json(jwk_json)
        return jwt.decode(
            token,
            py_jwk.key,
            algorithms=["EdDSA"],
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "iat", "sub", "iss", "aud", "sid"]},
        )

