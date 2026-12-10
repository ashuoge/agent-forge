"""Provider factory.

Maps the ``provider`` recorded on a model registry row to a concrete provider instance,
using settings for connectivity. Kept in one place so the gateway never imports a
specific provider directly.
"""

from __future__ import annotations

import os

from app.core.config import Settings
from app.gateway.providers.base import ModelProvider
from app.gateway.providers.bedrock import BedrockProvider
from app.gateway.providers.ollama import OllamaProvider
from app.gateway.providers.openai_compatible import OpenAICompatibleProvider

__all__ = [
    "BedrockProvider",
    "ModelProvider",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "build_provider",
]

_OPENAI_LIKE = {"openai", "openai_compatible", "azure", "azure_openai", "vllm"}


def build_provider(name: str, settings: Settings) -> ModelProvider:
    """Build the provider for ``name``; raises ``ValueError`` for unknown providers."""
    key = name.strip().lower()
    timeout = float(settings.models__request_timeout_s)
    if key == "ollama":
        return OllamaProvider(base_url=settings.models__ollama_base_url, timeout_s=timeout)
    if key in _OPENAI_LIKE:
        return OpenAICompatibleProvider(
            base_url=settings.models__openai_base_url,
            api_key=settings.models__openai_api_key,
            timeout_s=timeout,
        )
    if key == "bedrock":
        return BedrockProvider(
            region=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION", ""),
            access_key_id=os.getenv("AWS_ACCESS_KEY_ID", ""),
            secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", ""),
            session_token=os.getenv("AWS_SESSION_TOKEN", ""),
            timeout_s=timeout,
        )
    raise ValueError(f"Unknown model provider: {name!r}")
