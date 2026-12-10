"""The model gateway.

Everything the platform does with a model flows through ``ModelGateway``: alias resolution,
budget enforcement, exact caching, strategy routing, retry-with-backoff, provider fallback
and cost metering. Business code depends on this class, never on a provider SDK.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import current_tenant_id
from app.core.exceptions import UpstreamError
from app.core.logging import get_logger
from app.gateway.alias import AliasResolver
from app.gateway.cache import ExactCache
from app.gateway.metering import MeteringService, compute_cost
from app.gateway.providers import ModelProvider, build_provider
from app.gateway.providers.base import (
    ChatMessage,
    CompletionRequest,
    CompletionResult,
    EmbeddingResult,
    ProviderError,
    ProviderUnavailable,
    StreamChunk,
    Usage,
)
from app.gateway.quota import QuotaService
from app.gateway.router import RouteDecision, Router, RouteStrategy

logger = get_logger("gateway")

_MAX_BACKOFF_S = 2.0


@dataclass
class ChatOutcome:
    """Result metadata for one completion — the four-dimensional cost attribution."""

    text: str
    alias: str
    model: str
    usage: Usage
    cost: Decimal
    latency_ms: int
    cache_hit: bool
    fallback_from: str | None
    finish_reason: str | None
    decision: RouteDecision


@dataclass
class StreamEvent:
    """A streaming event: either an incremental chunk or the terminal outcome."""

    chunk: StreamChunk | None = None
    outcome: ChatOutcome | None = None


class ModelGateway:
    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        redis: object | None = None,
        providers: dict[str, ModelProvider] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session = session
        self._resolver = AliasResolver(session)
        self._metering = MeteringService(session)
        self._quota = QuotaService(session, self._settings)
        self._providers: dict[str, ModelProvider] = dict(providers or {})
        self._cache = (
            ExactCache(redis, ttl_s=self._settings.cache__llm_exact_ttl_s)
            if redis is not None
            else None
        )

    def _provider(self, name: str) -> ModelProvider:
        if name not in self._providers:
            self._providers[name] = build_provider(name, self._settings)
        return self._providers[name]

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        alias: str | None = None,
        strategy: str | None = None,
        required_capabilities: Sequence[str] = (),
        tenant_id: uuid.UUID | str | None = None,
        agent_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
        artifact_hash: str | None = None,
        trace_id: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        use_cache: bool = True,
    ) -> ChatOutcome:
        alias = alias or self._settings.models__default_alias
        tenant = _as_uuid(tenant_id) or _as_uuid(current_tenant_id())
        await self._quota.check(tenant)

        resolution = await self._resolver.resolve(alias)
        candidates, decision = Router(RouteStrategy(strategy or RouteStrategy.FALLBACK)).order(
            resolution, tuple(required_capabilities)
        )

        cache_key = self._cache_key(alias, messages, temperature, max_tokens) if use_cache else None
        if cache_key is not None:
            cached = await self._cache.get(cache_key)  # type: ignore[union-attr]
            if cached is not None:
                await self._meter_call(
                    tenant,
                    alias,
                    cached.model,
                    cached.usage,
                    Decimal("0"),
                    0,
                    True,
                    None,
                    agent_id,
                    session_id,
                    artifact_hash,
                    trace_id,
                    finish_reason=cached.finish_reason,
                )
                return ChatOutcome(
                    text=cached.text,
                    alias=alias,
                    model=cached.model,
                    usage=cached.usage,
                    cost=Decimal("0"),
                    latency_ms=0,
                    cache_hit=True,
                    fallback_from=None,
                    finish_reason=cached.finish_reason,
                    decision=decision,
                )

        last_error: Exception | None = None
        fallback_from: str | None = None
        for option in candidates:
            provider = self._provider(option.provider)
            if not provider.available:
                last_error = ProviderUnavailable(f"provider {option.provider} is not configured")
                fallback_from = fallback_from or option.name
                continue
            start = time.perf_counter()
            try:
                result = await self._call_with_retry(
                    provider, option.model_ref, messages, temperature, max_tokens
                )
            except ProviderError as exc:
                last_error = exc
                fallback_from = fallback_from or option.name
                continue
            latency_ms = int((time.perf_counter() - start) * 1000)
            cost = compute_cost(result.usage, option.unit_price)
            await self._meter_call(
                tenant,
                alias,
                option.name,
                result.usage,
                option.unit_price,
                latency_ms,
                False,
                fallback_from,
                agent_id,
                session_id,
                artifact_hash,
                trace_id,
                finish_reason=result.finish_reason,
            )
            if cache_key is not None:
                await self._cache.set(cache_key, result)  # type: ignore[union-attr]
            return ChatOutcome(
                text=result.text,
                alias=alias,
                model=option.name,
                usage=result.usage,
                cost=cost,
                latency_ms=latency_ms,
                cache_hit=False,
                fallback_from=fallback_from,
                finish_reason=result.finish_reason,
                decision=decision,
            )

        raise UpstreamError(
            f"All model candidates failed for alias {alias!r}",
            details={"alias": alias, "error": str(last_error)},
        )

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        alias: str | None = None,
        strategy: str | None = None,
        required_capabilities: Sequence[str] = (),
        tenant_id: uuid.UUID | str | None = None,
        agent_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
        artifact_hash: str | None = None,
        trace_id: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        alias = alias or self._settings.models__default_alias
        tenant = _as_uuid(tenant_id) or _as_uuid(current_tenant_id())
        await self._quota.check(tenant)

        resolution = await self._resolver.resolve(alias)
        candidates, decision = Router(RouteStrategy(strategy or RouteStrategy.FALLBACK)).order(
            resolution, tuple(required_capabilities)
        )

        last_error: Exception | None = None
        fallback_from: str | None = None
        for option in candidates:
            provider = self._provider(option.provider)
            if not provider.available:
                last_error = ProviderUnavailable(f"provider {option.provider} is not configured")
                fallback_from = fallback_from or option.name
                continue

            request = CompletionRequest(
                model_ref=option.model_ref,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            chunks: list[str] = []
            usage = Usage()
            finish_reason: str | None = None
            start = time.perf_counter()
            try:
                async for chunk in provider.stream(request):
                    if chunk.delta:
                        chunks.append(chunk.delta)
                        yield StreamEvent(chunk=chunk)
                    if chunk.usage is not None:
                        usage = chunk.usage
                    if chunk.finish_reason is not None:
                        finish_reason = chunk.finish_reason
            except ProviderError as exc:
                last_error = exc
                if chunks:
                    # Mid-stream failure: the caller already saw tokens; surface the error.
                    raise
                fallback_from = fallback_from or option.name
                continue

            latency_ms = int((time.perf_counter() - start) * 1000)
            await self._meter_call(
                tenant,
                alias,
                option.name,
                usage,
                option.unit_price,
                latency_ms,
                False,
                fallback_from,
                agent_id,
                session_id,
                artifact_hash,
                trace_id,
                finish_reason=finish_reason,
            )
            yield StreamEvent(
                outcome=ChatOutcome(
                    text="".join(chunks),
                    alias=alias,
                    model=option.name,
                    usage=usage,
                    cost=compute_cost(usage, option.unit_price),
                    latency_ms=latency_ms,
                    cache_hit=False,
                    fallback_from=fallback_from,
                    finish_reason=finish_reason,
                    decision=decision,
                )
            )
            return

        raise UpstreamError(
            f"All model candidates failed for alias {alias!r}",
            details={"alias": alias, "error": str(last_error)},
        )

    async def embed(
        self,
        texts: Sequence[str],
        *,
        alias: str | None = None,
    ) -> EmbeddingResult:
        alias = alias or self._settings.models__default_alias
        resolution = await self._resolver.resolve(alias)
        option = resolution.primary
        provider = self._provider(option.provider)
        if not provider.available:
            raise UpstreamError(
                f"Provider {option.provider!r} is not configured",
                details={"alias": alias, "provider": option.provider},
            )
        return await provider.embed(texts, option.model_ref)

    def _cache_key(
        self,
        alias: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_tokens: int | None,
    ) -> str | None:
        if self._cache is None:
            return None
        return ExactCache.build_key(alias, messages, temperature=temperature, max_tokens=max_tokens)

    async def _call_with_retry(
        self,
        provider: ModelProvider,
        model_ref: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_tokens: int | None,
    ) -> CompletionResult:
        attempts = max(0, self._settings.models__max_retries) + 1
        attempt = 0
        while True:
            request = CompletionRequest(
                model_ref=model_ref,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            try:
                return await provider.complete(request)
            except ProviderUnavailable:
                raise
            except ProviderError:
                attempt += 1
                if attempt >= attempts:
                    raise
                delay = min(
                    self._settings.models__backoff_base_s * (2 ** (attempt - 1)), _MAX_BACKOFF_S
                )
                logger.info(
                    "retrying provider call",
                    extra={"provider": provider.name, "attempt": attempt, "delay_s": delay},
                )
                await asyncio.sleep(delay)

    async def _meter_call(
        self,
        tenant: uuid.UUID | None,
        alias: str,
        model: str,
        usage: Usage,
        unit_price: Decimal,
        latency_ms: int,
        cache_hit: bool,
        fallback_from: str | None,
        agent_id: uuid.UUID | None,
        session_id: uuid.UUID | None,
        artifact_hash: str | None,
        trace_id: str | None,
        finish_reason: str | None = None,
    ) -> None:
        await self._metering.record(
            alias=alias,
            model=model,
            usage=usage,
            unit_price=unit_price,
            latency_ms=latency_ms,
            cache_hit=cache_hit,
            fallback_from=fallback_from,
            tenant_id=tenant,
            agent_id=agent_id,
            session_id=session_id,
            artifact_hash=artifact_hash,
            trace_id=trace_id,
        )
        await self._record_span(
            tenant=tenant,
            alias=alias,
            model=model,
            usage=usage,
            unit_price=unit_price,
            latency_ms=latency_ms,
            cache_hit=cache_hit,
            fallback_from=fallback_from,
            agent_id=agent_id,
            session_id=session_id,
            artifact_hash=artifact_hash,
            trace_id=trace_id,
            finish_reason=finish_reason,
        )

    async def _record_span(
        self,
        *,
        tenant: uuid.UUID | None,
        alias: str,
        model: str,
        usage: Usage,
        unit_price: Decimal = Decimal("0"),
        latency_ms: int,
        cache_hit: bool,
        fallback_from: str | None,
        agent_id: uuid.UUID | None,
        session_id: uuid.UUID | None,
        artifact_hash: str | None,
        trace_id: str | None,
        finish_reason: str | None,
    ) -> None:
        """Best-effort GenAI span (DB + OTel) and Prometheus update for one model call."""
        from app.observability.metrics import observe_cost, observe_llm
        from app.observability.tracing import TraceRecorder, gen_ai_attributes

        observe_llm(
            alias=alias,
            model=model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            latency_ms=latency_ms,
            cache_hit=cache_hit,
        )
        observe_cost(alias=alias, model=model, cost=float(compute_cost(usage, unit_price)))
        if not trace_id:
            return
        attrs = gen_ai_attributes(
            operation="chat",
            model=model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            finish_reason=finish_reason,
        )
        attrs.update(
            {
                "agentforge.alias": alias,
                "agentforge.agent_id": str(agent_id) if agent_id else None,
                "agentforge.session_id": str(session_id) if session_id else None,
                "agentforge.artifact_hash": artifact_hash,
                "agentforge.cache_hit": cache_hit,
                "agentforge.fallback_from": fallback_from,
            }
        )
        try:
            await TraceRecorder(self._session).record(
                name=f"gen_ai.chat {alias}",
                kind="gen_ai",
                trace_id=trace_id,
                attributes=attrs,
                status="ok",
                duration_ms=latency_ms,
                tenant_id=tenant,
            )
        except Exception:  # pragma: no cover - best-effort
            pass


def _as_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
