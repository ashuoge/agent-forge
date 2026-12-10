"""AWS Bedrock provider (optional).

Bedrock is enabled only when credentials *and* the optional ``botocore`` dependency are
present; otherwise the provider reports itself unavailable and the gateway silently
falls back — matching the spec's "no credentials => skip, don't error" requirement.

Calls use Bedrock's unified *Converse* API so a single request shape works across model
families. See ``docs/adr/0003-model-provider-abstraction.md``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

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


def _botocore_available() -> bool:
    try:
        import botocore.auth  # noqa: F401, PLC0415
        import botocore.awsrequest  # noqa: F401, PLC0415
        import botocore.credentials  # noqa: F401, PLC0415
    except ImportError:
        return False
    return True


class BedrockProvider(ModelProvider):
    name = "bedrock"

    def __init__(
        self,
        *,
        region: str,
        access_key_id: str,
        secret_access_key: str,
        session_token: str = "",
        timeout_s: float,
    ) -> None:
        super().__init__(timeout_s=timeout_s)
        self._region = region
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._session_token = session_token

    @property
    def available(self) -> bool:
        return bool(
            self._region
            and self._access_key_id
            and self._secret_access_key
            and _botocore_available()
        )

    def _endpoint(self, model_ref: str, operation: str) -> str:
        return f"https://bedrock-runtime.{self._region}.amazonaws.com/model/{model_ref}/{operation}"

    def _signed_headers(self, url: str, body: bytes) -> dict[str, str]:
        if not _botocore_available():
            raise ProviderUnavailable("botocore is not installed; cannot sign Bedrock requests")
        import botocore.auth  # noqa: PLC0415
        import botocore.awsrequest  # noqa: PLC0415
        import botocore.credentials  # noqa: PLC0415

        creds = botocore.credentials.Credentials(
            self._access_key_id, self._secret_access_key, self._session_token or None
        )
        aws_request = botocore.awsrequest.AWSRequest(method="POST", url=url, data=body)
        signer = botocore.auth.SigV4Auth(creds, "bedrock", self._region)
        signer.add_auth(aws_request)
        return dict(aws_request.headers)

    async def _post(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self.available:
            raise ProviderUnavailable("bedrock is not configured (missing credentials)")
        raw = json.dumps(body).encode("utf-8")
        headers = self._signed_headers(url, raw)
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            response = await client.post(url, content=raw, headers=headers)
        if response.status_code >= 400:
            raise_for_status(response.status_code, response.text, self.name)
        return response.json()

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        body = {
            "messages": [
                {"role": m.role, "content": [{"text": m.content}]} for m in request.messages
            ],
            "inferenceConfig": {"temperature": request.temperature},
        }
        if request.max_tokens is not None:
            body["inferenceConfig"]["maxTokens"] = request.max_tokens
        data = await self._post(self._endpoint(request.model_ref, "converse"), body)
        blocks = (data.get("output", {}).get("message", {}) or {}).get("content", []) or []
        text = "".join(block.get("text", "") for block in blocks)
        usage = data.get("usage") or {}
        return CompletionResult(
            text=text,
            model=request.model_ref,
            usage=Usage(
                prompt_tokens=int(usage.get("inputTokens") or 0),
                completion_tokens=int(usage.get("outputTokens") or 0),
            ),
            finish_reason=data.get("stopReason"),
        )

    async def stream(self, request: CompletionRequest) -> AsyncIterator[StreamChunk]:
        # The Converse *stream* API returns an AWS event stream, which httpx does not frame
        # natively. Streaming on Bedrock therefore runs as a single complete() call emitted
        # as one terminal chunk — correct results, no incremental tokens.
        result = await self.complete(request)
        yield StreamChunk(
            delta=result.text,
            finish_reason=result.finish_reason,
            usage=result.usage,
        )

    async def embed(self, texts: Sequence[str], model_ref: str) -> EmbeddingResult:
        body = {"inputTexts": list(texts)}
        data = await self._post(self._endpoint(model_ref, "invoke"), body)
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise ProviderError("bedrock invoke returned malformed embeddings", status=502)
        return EmbeddingResult(vectors=vectors, model=model_ref)
