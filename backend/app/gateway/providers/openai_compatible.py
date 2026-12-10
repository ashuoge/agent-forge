"""OpenAI-compatible provider.

Covers OpenAI itself as well as any drop-in compatible endpoint (Azure OpenAI,
vLLM, SGLang, third-party gateways) by pointing ``models.openai_base_url`` at it.
When no base url is configured the provider reports itself unavailable so the
gateway can fall back instead of failing.
"""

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
    ProviderUnavailable,
    StreamChunk,
    Usage,
    raise_for_status,
)


class OpenAICompatibleProvider(ModelProvider):
    name = "openai"

    def __init__(self, *, base_url: str, api_key: str, timeout_s: float) -> None:
        super().__init__(timeout_s=timeout_s)
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    @property
    def available(self) -> bool:
        return bool(self._base_url)

    def _client(self) -> httpx.AsyncClient:
        if not self._base_url:
            raise ProviderUnavailable("openai-compatible base url is not configured")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout_s, headers=headers)

    @staticmethod
    def _payload(request: CompletionRequest, *, stream: bool) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": request.model_ref,
            "messages": [m.to_wire() for m in request.messages],
            "temperature": request.temperature,
            "stream": stream,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.stop:
            payload["stop"] = list(request.stop)
        if request.tools:
            payload["tools"] = list(request.tools)
        return payload

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        async with self._client() as client:
            response = await client.post(
                "/chat/completions", json=self._payload(request, stream=False)
            )
        if response.status_code >= 400:
            raise_for_status(response.status_code, response.text, self.name)
        data = response.json()
        choice = (data.get("choices") or [{}])[0]
        usage = data.get("usage") or {}
        return CompletionResult(
            text=(choice.get("message") or {}).get("content", "") or "",
            model=data.get("model", request.model_ref),
            usage=Usage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
            ),
            finish_reason=choice.get("finish_reason"),
        )

    async def stream(self, request: CompletionRequest) -> AsyncIterator[StreamChunk]:
        async with (
            self._client() as client,
            client.stream(
                "POST", "/chat/completions", json=self._payload(request, stream=True)
            ) as response,
        ):
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", "replace")
                raise_for_status(response.status_code, body, self.name)
            async for line in response.aiter_lines():
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if data == "[DONE]":
                    break
                event = json.loads(data)
                choice = (event.get("choices") or [{}])[0]
                delta = (choice.get("delta") or {}).get("content") or ""
                usage_raw = event.get("usage")
                usage = None
                if usage_raw:
                    usage = Usage(
                        prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
                        completion_tokens=int(usage_raw.get("completion_tokens") or 0),
                    )
                if delta or choice.get("finish_reason") or usage:
                    yield StreamChunk(
                        delta=delta,
                        finish_reason=choice.get("finish_reason"),
                        usage=usage,
                    )

    async def embed(self, texts: Sequence[str], model_ref: str) -> EmbeddingResult:
        async with self._client() as client:
            response = await client.post(
                "/embeddings", json={"model": model_ref, "input": list(texts)}
            )
        if response.status_code >= 400:
            raise_for_status(response.status_code, response.text, self.name)
        data = response.json()
        rows = data.get("data") or []
        vectors = [row.get("embedding") for row in rows]
        if len(vectors) != len(texts) or any(v is None for v in vectors):
            raise ProviderError("openai-compatible embed returned malformed data", status=502)
        return EmbeddingResult(vectors=vectors, model=data.get("model", model_ref))
