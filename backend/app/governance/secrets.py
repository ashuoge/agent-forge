"""Symmetric encryption for provider credentials (Fernet).

Secrets are stored encrypted and referenced by name; they are never written to logs or
traces. The key comes from ``AGENTFORGE_FERNET_KEY``.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.exceptions import AgentForgeError


class SecretsNotConfigured(AgentForgeError):
    code = "secrets_not_configured"
    http_status = 500
    message = "Secret encryption key is not configured"


def _fernet() -> Fernet:
    settings = get_settings()
    key = settings.fernet_key
    if not key:
        if settings.is_production:
            raise SecretsNotConfigured()
        # Deterministic, non-secret dev key so local development works without setup.
        digest = hashlib.sha256(f"dev::{settings.jwt_secret or 'agentforge'}".encode()).digest()
        key = base64.urlsafe_b64encode(digest).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(plaintext: str) -> str:
    """Return an opaque, decryptable token for storage."""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str) -> str:
    """Reverse :func:`encrypt_secret`; raises on tampering."""
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise AgentForgeError(
            "Stored secret could not be decrypted", code="secret_invalid"
        ) from exc
