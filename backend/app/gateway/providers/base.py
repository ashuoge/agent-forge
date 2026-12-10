"""Provider contract shared by every model provider.

A provider knows how to reach one concrete backend (Ollama, an OpenAI-compatible
endpoint, Bedrock, ...). It never sees tenant/alias/budget concerns — the gateway
owns those. All calls carry a timeout; failures surface as ``ProviderError`` so the
gateway can retry and fall back.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ChatMessage:
    """A single chat turn, provider-agnostic."""

    role: Role
    content: str
    name: str | None = None

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.name:
            payload["name"] = self.name
        return payload


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class CompletionRequest:
    """Provider-level request. ``model_ref`` is the concrete provider model id."""

    model_ref: str
    messages: Sequence[ChatMessage]
    temperature: float = 0.2
    max_tokens: int | None = None
    stop: Sequence[str] | None = None
    tools: Sequence[dict[str, Any]] | None = None


@dataclass
class CompletionResult:
    text: str
    model: str
    usage: Usage
    finish_reason: str | None = None


@dataclass
class StreamChunk:
    delta: str = ""
    finish_reason: str | None = None
    usage: Usage | None = None


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]
    model: str


class ProviderError(Exception):
    """A provider call failed in a way that permits retry / fallback."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ProviderUnavailable(ProviderError):
    """The provider cannot be used at all (missing config / credentials)."""


class ModelProvider(ABC):
    """Base class for concrete providers."""

    name: str = "provider"

    def __init__(self, *, timeout_s: float) -> None:
        self._timeout_s = timeout_s

    @property
    def available(self) -> bool:
        """Whether the provider is configured well enough to be attempted."""
        return True

    @abstractmethod
    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """Run a non-streaming completion."""

    @abstractmethod
    def stream(self, request: CompletionRequest) -> AsyncIterator[StreamChunk]:
        """Run a streaming completion, yielding incremental chunks."""

    @abstractmethod
    async def embed(self, texts: Sequence[str], model_ref: str) -> EmbeddingResult:
        """Return one embedding vector per input text."""

    async def health(self) -> bool:
        """Best-effort liveness probe; never raises."""
        return self.available


def raise_for_status(status: int, body: str, provider: str) -> None:
    """Translate a non-2xx provider response into a ``ProviderError``."""
    from app.core.logging import get_logger

    get_logger("gateway.providers").warning(
        "provider returned an error", extra={"provider": provider, "status": status}
    )
    raise ProviderError(f"{provider} responded {status}: {body[:200]}", status=status)
