"""Password and key hashing primitives.

JWT issuance, API-key authentication and secret encryption are added in the governance
step; this module owns the low-level hashing used by both the seed script and auth.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from passlib.context import CryptContext

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    """Return a bcrypt hash suitable for ``users.password_hash``."""
    return _pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _pwd_context.verify(password, password_hash)
    except ValueError:
        # Malformed hash — treat as a failed login rather than a 500.
        return False


def generate_api_key(prefix: str = "af_") -> str:
    """Return a fresh opaque API key. Only its hash is ever persisted."""
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_api_key(raw_key: str) -> str:
    """Stable, fast hash for API-key lookup (keys are high-entropy, so SHA-256 is fine)."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)
