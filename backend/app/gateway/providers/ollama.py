"""Ollama provider — the zero-cost default for local development."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence

import httpx

from app.gateway.providers.base import (
    CompletionRequest,
    CompletionResult,
    EmbeddingResult,
    ModelProvider,
    ProviderError,
    StreamChunk,
    Usage,
    raise_for_status,
)


class OllamaProvider(ModelProvider):
    name = "ollama"

    def __init__(self, *, base_url: str, timeout_s: float) -> None:
        super().__init__(timeout_s=timeout_s)
        self._base_url = base_url.rstrip("/")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout_s)

    @staticmethod
    def _options(request: CompletionRequest) -> dict[str, object]:
        options: dict[str, object] = {"temperature": request.temperature}
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if request.stop:
            options["stop"] = list(request.stop)
        return options

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        payload = {
            "model": request.model_ref,
            "messages": [m.to_wire() for m in request.messages],
            "stream": False,
            "options": self._options(request),
        }
        async with self._client() as client:
            response = await client.post("/api/chat", json=payload)
        if response.status_code >= 400:
            raise_for_status(response.status_code, response.text, self.name)
        data = response.json()
        message = data.get("message") or {}
        return CompletionResult(
            text=message.get("content", ""),
            model=data.get("model", request.model_ref),
            usage=Usage(
                prompt_tokens=int(data.get("prompt_eval_count") or 0),
                completion_tokens=int(data.get("eval_count") or 0),
            ),
            finish_reason=data.get("done_reason"),
        )

    async def stream(self, request: CompletionRequest) -> AsyncIterator[StreamChunk]:
        payload = {
            "model": request.model_ref,
            "messages": [m.to_wire() for m in request.messages],
            "stream": True,
            "options": self._options(request),
        }
        async with (
            self._client() as client,
            client.stream("POST", "/api/chat", json=payload) as response,
        ):
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", "replace")
                raise_for_status(response.status_code, body, self.name)
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                event = json.loads(line)
                message = event.get("message") or {}
                if event.get("done"):
                    yield StreamChunk(
                        finish_reason=event.get("done_reason", "stop"),
                        usage=Usage(
                            prompt_tokens=int(event.get("prompt_eval_count") or 0),
                            completion_tokens=int(event.get("eval_count") or 0),
                        ),
                    )
                elif message.get("content"):
                    yield StreamChunk(delta=message["content"])

    async def embed(self, texts: Sequence[str], model_ref: str) -> EmbeddingResult:
        payload = {"model": model_ref, "input": list(texts)}
        async with self._client() as client:
            response = await client.post("/api/embed", json=payload)
        if response.status_code >= 400:
            raise_for_status(response.status_code, response.text, self.name)
        data = response.json()
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise ProviderError(f"ollama embed returned {len(vectors or [])} vectors", status=502)
        return EmbeddingResult(vectors=vectors, model=data.get("model", model_ref))
