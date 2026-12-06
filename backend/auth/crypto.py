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
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import AuthSettings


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

