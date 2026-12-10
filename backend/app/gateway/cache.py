"""Exact-match LLM response cache.

Cache failures must never break a model call, so Redis errors are logged and treated as a
miss. The key is a digest of the alias + messages + decoding parameters, making identical
requests hit deterministically (the DoD requires ``X-Cache: HIT`` on the second call).

Semantic (embedding-similarity) caching is Phase 2 and not enabled here.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from app.core.logging import get_logger
from app.gateway.providers.base import ChatMessage, CompletionResult, Usage

logger = get_logger("gateway.cache")


class ExactCache:
    def __init__(self, redis: Any, *, ttl_s: int, namespace: str = "llm:exact") -> None:
        self._redis = redis
        self._ttl_s = ttl_s
        self._namespace = namespace

    @staticmethod
    def build_key(
        alias: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float,
        max_tokens: int | None,
    ) -> str:
        payload = {
            "alias": alias,
            "messages": [m.to_wire() for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return digest

    def _full_key(self, key: str) -> str:
        return f"{self._namespace}:{key}"

    async def get(self, key: str) -> CompletionResult | None:
        try:
            raw = await self._redis.get(self._full_key(key))
        except Exception:
            logger.warning("llm cache read failed", exc_info=True, extra={"cache_key": key})
            return None
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("llm cache payload was not valid json", extra={"cache_key": key})
            return None
        return CompletionResult(
            text=data.get("text", ""),
            model=data.get("model", ""),
            usage=Usage(
                prompt_tokens=int(data.get("prompt_tokens") or 0),
                completion_tokens=int(data.get("completion_tokens") or 0),
            ),
            finish_reason=data.get("finish_reason"),
        )

    async def set(self, key: str, result: CompletionResult) -> None:
        payload = json.dumps(
            {
                "text": result.text,
                "model": result.model,
                "prompt_tokens": result.usage.prompt_tokens,
                "completion_tokens": result.usage.completion_tokens,
                "finish_reason": result.finish_reason,
            },
            ensure_ascii=False,
        )
        try:
            await self._redis.set(self._full_key(key), payload, ex=self._ttl_s)
        except Exception:
            logger.warning("llm cache write failed", exc_info=True, extra={"cache_key": key})
