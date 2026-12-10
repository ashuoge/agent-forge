"""M1 model gateway tests: alias routing, retry/fallback, cache, quota and metering.

Providers are exercised through real HTTP code paths; ``respx`` intercepts the requests so
no external service is needed, and an in-memory fake stands in for Redis.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from app.core.config import Settings
from app.core.exceptions import NotFoundError, QuotaExceeded
from app.gateway import ModelGateway
from app.gateway.alias import AliasResolution, ModelOption
from app.gateway.providers.base import ChatMessage
from app.gateway.router import Router, RouteStrategy
from app.models import Base, LlmCall, ModelAlias, ModelRegistry, Tenant
from app.models.base import SKIP_TENANT_FILTER
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OLLAMA_CHAT = "http://ollama.test/api/chat"
OPENAI_CHAT = "http://openai.test/chat/completions"


class FakeRedis:
    """Minimal async stand-in for the Redis client used by ``ExactCache``."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:  # noqa: ARG002
        self.store[key] = value


def _settings(**overrides) -> Settings:
    base = {
        "models__ollama_base_url": "http://ollama.test",
        "models__openai_base_url": "",
        "models__openai_api_key": "test-key",
        "models__max_retries": 0,
        "models__backoff_base_s": 0.0,
        "quota__enabled": False,
        "cache__llm_exact_ttl_s": 60,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture()
async def session_factory() -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _seed(factory, *, budget_daily: Decimal = Decimal("100")) -> uuid.UUID:
    async with factory() as s:
        tenant = Tenant(
            id=uuid.uuid4(),
            name=f"tenant-{uuid.uuid4().hex[:8]}",
            plan="pro",
            budget_daily=budget_daily,
            budget_monthly=Decimal("1000"),
        )
        s.add(tenant)
        await s.flush()
        models = {
            "qwen2.5-3b-local": ModelRegistry(
                name="qwen2.5-3b-local",
                provider="ollama",
                model_ref="qwen2.5:3b-instruct",
                context_window=32768,
                unit_price=Decimal("0"),
                capability_tags_json=["chat", "fast"],
                status="production",
            ),
            "qwen2.5-7b-local": ModelRegistry(
                name="qwen2.5-7b-local",
                provider="ollama",
                model_ref="qwen2.5:7b-instruct",
                context_window=32768,
                unit_price=Decimal("0"),
                capability_tags_json=["chat", "reasoning", "tools"],
                status="production",
            ),
            "gpt-4o-mini": ModelRegistry(
                name="gpt-4o-mini",
                provider="openai",
                model_ref="gpt-4o-mini",
                context_window=128000,
                unit_price=Decimal("0.000150"),
                capability_tags_json=["chat", "tools", "long_context"],
                status="production",
            ),
        }
        s.add_all(models.values())
        await s.flush()
        s.add_all(
            [
                ModelAlias(name="cheap", provider="ollama", model_id=models["qwen2.5-3b-local"].id),
                ModelAlias(
                    name="balanced",
                    provider="ollama",
                    model_id=models["qwen2.5-7b-local"].id,
                    fallback_model_id=models["qwen2.5-3b-local"].id,
                ),
                ModelAlias(
                    name="powerful",
                    provider="openai",
                    model_id=models["gpt-4o-mini"].id,
                    fallback_model_id=models["qwen2.5-7b-local"].id,
                ),
            ]
        )
        await s.commit()
        return tenant.id


def _ollama_response(
    text: str = "hello world", *, prompt: int = 10, completion: int = 5
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "qwen2.5:7b-instruct",
            "message": {"role": "assistant", "content": text},
            "prompt_eval_count": prompt,
            "eval_count": completion,
            "done_reason": "stop",
        },
    )


async def _llm_calls(factory) -> Sequence[LlmCall]:
    async with factory() as s:
        rows = await s.execute(
            select(LlmCall)
            .order_by(LlmCall.created_at)
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
        return list(rows.scalars().all())


@respx.mock
async def test_complete_resolves_alias_and_meters(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    respx.post(OLLAMA_CHAT).mock(return_value=_ollama_response())

    async with session_factory() as session:
        gateway = ModelGateway(session, settings=_settings())
        outcome = await gateway.complete(
            [ChatMessage(role="user", content="hi")], alias="balanced", tenant_id=tenant_id
        )
        await session.commit()

    assert outcome.text == "hello world"
    assert outcome.model == "qwen2.5-7b-local"  # registry name, not the provider ref
    assert outcome.usage.total_tokens == 15
    assert outcome.cache_hit is False
    assert outcome.decision.alias == "balanced"

    calls = await _llm_calls(session_factory)
    assert len(calls) == 1
    assert calls[0].alias == "balanced"
    assert calls[0].prompt_tokens == 10
    assert calls[0].completion_tokens == 5


@respx.mock
async def test_exact_cache_hit_skips_second_provider_call(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    route = respx.post(OLLAMA_CHAT).mock(return_value=_ollama_response())

    async with session_factory() as session:
        gateway = ModelGateway(session, settings=_settings(), redis=FakeRedis())
        messages = [ChatMessage(role="user", content="same prompt")]
        first = await gateway.complete(messages, alias="balanced", tenant_id=tenant_id)
        second = await gateway.complete(messages, alias="balanced", tenant_id=tenant_id)
        await session.commit()

    assert first.cache_hit is False
    assert second.cache_hit is True
    assert route.call_count == 1

    calls = await _llm_calls(session_factory)
    assert [c.cache_hit for c in calls] == [False, True]
    assert calls[1].cost == Decimal("0")


@respx.mock
async def test_falls_back_when_primary_provider_unconfigured(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    respx.post(OLLAMA_CHAT).mock(
        return_value=_ollama_response(text="from fallback"),
    )

    async with session_factory() as session:
        # `powerful` is openai-primary; with no base url the provider is unavailable.
        gateway = ModelGateway(session, settings=_settings(models__openai_base_url=""))
        outcome = await gateway.complete(
            [ChatMessage(role="user", content="hi")], alias="powerful", tenant_id=tenant_id
        )
        await session.commit()

    assert outcome.model == "qwen2.5-7b-local"
    assert outcome.fallback_from == "gpt-4o-mini"


@respx.mock
async def test_falls_back_after_primary_error(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    respx.post(OPENAI_CHAT).mock(return_value=httpx.Response(500, text="boom"))
    respx.post(OLLAMA_CHAT).mock(return_value=_ollama_response(text="recovered"))

    async with session_factory() as session:
        gateway = ModelGateway(
            session, settings=_settings(models__openai_base_url="http://openai.test")
        )
        outcome = await gateway.complete(
            [ChatMessage(role="user", content="hi")], alias="powerful", tenant_id=tenant_id
        )
        await session.commit()

    assert outcome.text == "recovered"
    assert outcome.model == "qwen2.5-7b-local"
    assert outcome.fallback_from == "gpt-4o-mini"


@respx.mock
async def test_cost_matches_hand_calculation(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    respx.post(OPENAI_CHAT).mock(
        return_value=httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 900},
            },
        )
    )

    async with session_factory() as session:
        gateway = ModelGateway(
            session, settings=_settings(models__openai_base_url="http://openai.test")
        )
        outcome = await gateway.complete(
            [ChatMessage(role="user", content="hi")], alias="powerful", tenant_id=tenant_id
        )
        await session.commit()

    # 1000 tokens / 1000 * 0.000150 = 0.000150
    assert abs(outcome.cost - Decimal("0.000150")) < Decimal("0.000001")


async def test_zero_daily_budget_blocks_with_429(session_factory) -> None:
    tenant_id = await _seed(session_factory, budget_daily=Decimal("0"))

    async with session_factory() as session:
        gateway = ModelGateway(session, settings=_settings(quota__enabled=True))
        with pytest.raises(QuotaExceeded) as excinfo:
            await gateway.complete(
                [ChatMessage(role="user", content="hi")], alias="cheap", tenant_id=tenant_id
            )

    assert excinfo.value.http_status == 429
    assert excinfo.value.code == "quota_exceeded"
    assert excinfo.value.details["scope"] == "daily"


async def test_spend_over_budget_blocks(session_factory) -> None:
    tenant_id = await _seed(session_factory, budget_daily=Decimal("1"))

    async with session_factory() as session:
        session.add(
            LlmCall(
                tenant_id=tenant_id,
                alias="balanced",
                model="qwen2.5-7b-local",
                prompt_tokens=1,
                completion_tokens=1,
                cost=Decimal("2"),
                latency_ms=1,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()

    async with session_factory() as session:
        gateway = ModelGateway(session, settings=_settings(quota__enabled=True))
        with pytest.raises(QuotaExceeded):
            await gateway.complete(
                [ChatMessage(role="user", content="hi")], alias="cheap", tenant_id=tenant_id
            )


async def test_unknown_alias_is_rejected(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    async with session_factory() as session:
        gateway = ModelGateway(session, settings=_settings())
        with pytest.raises(NotFoundError):
            await gateway.complete(
                [ChatMessage(role="user", content="hi")],
                alias="does-not-exist",
                tenant_id=tenant_id,
            )


@respx.mock
async def test_streaming_yields_deltas_and_outcome(session_factory) -> None:
    tenant_id = await _seed(session_factory)
    body = "\n".join(
        [
            '{"model":"qwen2.5:7b-instruct","message":{"content":"Hel"},"done":false}',
            '{"model":"qwen2.5:7b-instruct","message":{"content":"lo"},"done":false}',
            '{"model":"qwen2.5:7b-instruct","message":{"content":""},"done":true,'
            '"done_reason":"stop","prompt_eval_count":3,"eval_count":2}',
        ]
    )
    respx.post(OLLAMA_CHAT).mock(return_value=httpx.Response(200, text=body))

    async with session_factory() as session:
        gateway = ModelGateway(session, settings=_settings())
        deltas: list[str] = []
        outcome = None
        async for event in gateway.stream(
            [ChatMessage(role="user", content="hi")], alias="balanced", tenant_id=tenant_id
        ):
            if event.chunk and event.chunk.delta:
                deltas.append(event.chunk.delta)
            if event.outcome:
                outcome = event.outcome
        await session.commit()

    assert "".join(deltas) == "Hello"
    assert outcome is not None
    assert outcome.text == "Hello"
    assert outcome.usage.prompt_tokens == 3
    assert outcome.usage.completion_tokens == 2


def test_router_capability_filters_candidates() -> None:
    options = (
        ModelOption("small", "ollama", "ref-small", 8192, Decimal("0"), ("chat", "fast")),
        ModelOption("big", "openai", "ref-big", 128000, Decimal("0.5"), ("chat", "tools")),
    )
    resolution = AliasResolution(alias="x", options=options)
    ordered, decision = Router(RouteStrategy.CAPABILITY).order(resolution, ("tools",))
    assert decision.chosen == "big"
    assert decision.reason == "capability_match"
    assert ordered[0].name == "big"


def test_router_cost_first_orders_by_price() -> None:
    options = (
        ModelOption("expensive", "openai", "ref-1", 128000, Decimal("0.5"), ("chat",)),
        ModelOption("free", "ollama", "ref-2", 8192, Decimal("0"), ("chat",)),
    )
    resolution = AliasResolution(alias="x", options=options)
    ordered, decision = Router(RouteStrategy.COST_FIRST).order(resolution)
    assert [o.name for o in ordered] == ["free", "expensive"]
    assert decision.reason == "lowest_unit_price_first"


def test_business_layer_has_no_direct_model_sdk_imports() -> None:
    """Hard constraint: only the gateway may reach model SDKs/providers."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    forbidden = ("litellm", "openai", "anthropic", "ollama", "transformers", "google.generativeai")
    offenders: list[str] = []
    for path in app_dir.rglob("*.py"):
        if "gateway" in path.parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")) and any(f in stripped for f in forbidden):
                offenders.append(f"{path.relative_to(app_dir)}: {stripped}")
    assert not offenders, f"business layer imports a model SDK directly: {offenders}"
