"""Memory tests: context budgeter, long-term facts, short-term cache, and executor wiring."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
from app.core.config import get_settings
from app.core.context import tenant_id_var
from app.core.database import get_session
from app.governance.security import hash_password
from app.main import create_app
from app.memory import (
    ContextBudgeter,
    LayeredBudgeter,
    LongTermMemory,
    ShortTermMemory,
    estimate_tokens,
    trim_messages,
)
from app.models import Base, Message, Session, Tenant, User
from app.runtime.executor import AgentExecutor
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@memory.example.com"
VIEWER_EMAIL = "viewer@memory.example.com"
PASSWORD = "secret-123"


# ----------------------------------------------------------------- budgeter (pure)


def test_estimate_tokens_heuristic() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcdefgh") == 2
    assert estimate_tokens("x") == 1  # non-empty never zero


def test_trim_keeps_system_and_drops_oldest() -> None:
    messages = [
        {"role": "system", "content": "you are helpful"},
        {"role": "user", "content": "old question " * 50},
        {"role": "assistant", "content": "old answer " * 50},
        {"role": "user", "content": "new question"},
    ]
    trimmed, dropped = trim_messages(messages, budget_tokens=30)
    assert trimmed[0]["role"] == "system"  # system always retained
    assert trimmed[-1]["content"] == "new question"  # most recent retained
    assert dropped >= 1
    # result must fit the budget (heuristic)
    from app.memory import total_tokens

    assert total_tokens(trimmed) <= 30


def test_trim_noop_when_under_budget() -> None:
    messages = [{"role": "user", "content": "hi"}]
    trimmed, dropped = trim_messages(messages, budget_tokens=1000)
    assert trimmed == messages
    assert dropped == 0


def test_context_budgeter_class() -> None:
    budgeter = ContextBudgeter(10)
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "x" * 100}]
    assert not budgeter.fits(msgs)
    trimmed, dropped = budgeter.trim(msgs)
    assert budgeter.fits(trimmed)
    assert trimmed[0]["role"] == "system"


# ------------------------------------------------------- layered budgeter (M2 §5)


def test_layered_budgeter_noop_when_under_budget() -> None:
    messages = [
        {"role": "system", "layer": "system", "content": "sys"},
        {"role": "user", "layer": "task", "content": "hi"},
    ]
    trimmed, report = LayeredBudgeter(1000).trim(messages)
    assert trimmed == messages
    assert report.changed is False
    assert report.after_tokens == report.before_tokens


def test_layered_budgeter_keeps_system_and_newest_task() -> None:
    messages = [
        {"role": "system", "layer": "system", "content": "you are helpful"},
        {"role": "user", "layer": "retrieved", "content": "retrieved evidence " * 80},
        {"role": "tool", "layer": "tool_results", "content": "tool output " * 80},
        {"role": "user", "layer": "task", "content": "latest question"},
    ]
    trimmed, report = LayeredBudgeter(60).trim(messages)
    from app.memory import total_tokens

    assert trimmed[0]["role"] == "system"
    assert any(m["content"] == "latest question" for m in trimmed)
    assert total_tokens(trimmed) <= 60
    assert report.changed is True
    assert "retrieved" in report.dropped or "tool_results" in report.dropped
    assert report.after_tokens <= 60


def test_layered_budgeter_drops_oldest_within_layer_and_records_digest() -> None:
    messages = [
        {"role": "system", "layer": "system", "content": "sys"},
        {"role": "user", "layer": "task", "content": "oldest message " * 80},
        {"role": "assistant", "layer": "task", "content": "middle reply " * 80},
        {"role": "user", "layer": "task", "content": "new question"},
    ]
    trimmed, report = LayeredBudgeter(400).trim(messages)
    contents = [m["content"] for m in trimmed]
    from app.memory import total_tokens

    assert any("new question" == c for c in contents)
    assert not any(c.startswith("oldest message") for c in contents)
    assert total_tokens(trimmed) <= 400
    assert report.dropped.get("task", 0) >= 1
    # A compact digest is emitted so the model knows earlier turns existed.
    assert any("[context trimmed]" in c for c in contents)


# --------------------------------------------------------------- fake redis helper


class _FakePipe:
    def __init__(self, redis: _FakeRedis):
        self._redis = redis
        self._ops: list[tuple] = []

    def rpush(self, key: str, value: str):
        self._ops.append(("rpush", key, value))
        return self

    def ltrim(self, key: str, start: int, end: int):
        self._ops.append(("ltrim", key, start, end))
        return self

    def expire(self, key: str, ttl: int):
        return self

    async def execute(self) -> None:
        for op in self._ops:
            if op[0] == "rpush":
                self._redis.store.setdefault(op[1], []).append(op[2])
            elif op[0] == "ltrim":
                lst = self._redis.store.get(op[1], [])
                self._redis.store[op[1]] = lst[op[2] :]


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, list[str]] = {}

    def pipeline(self):
        return _FakePipe(self)

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        lst = self.store.get(key, [])
        return lst[start:] if end == -1 else lst[start : end + 1]


async def test_short_term_round_trip_with_fake_redis() -> None:
    stm = ShortTermMemory(_FakeRedis(), ttl_s=60, prefix="t:")
    assert stm.enabled
    await stm.append("sess-1", "user", "hello")
    await stm.append("sess-1", "assistant", "hi there")
    recent = await stm.recent("sess-1", limit=10)
    assert [m["content"] for m in recent] == ["hello", "hi there"]


async def test_short_term_disabled_is_noop() -> None:
    stm = ShortTermMemory(None)
    assert not stm.enabled
    await stm.append("sess-1", "user", "x")
    assert await stm.recent("sess-1") == []


# --------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
    yield
    tenant_id_var.set("")


@pytest.fixture()
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture()
async def seeded(session_factory) -> dict:
    async with session_factory() as s:
        tenant = Tenant(
            id=uuid.uuid4(),
            name="mem-test",
            plan="pro",
            budget_daily=Decimal("100"),
            budget_monthly=Decimal("1000"),
        )
        s.add(tenant)
        await s.flush()
        owner = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=OWNER_EMAIL,
            password_hash=hash_password(PASSWORD),
            role="owner",
        )
        viewer = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=VIEWER_EMAIL,
            password_hash=hash_password(PASSWORD),
            role="viewer",
        )
        s.add_all([owner, viewer])
        tenant_id_var.set(str(tenant.id))
        await s.commit()
        return {"tenant_id": tenant.id, "owner_id": owner.id, "viewer_id": viewer.id}


@pytest.fixture()
async def api(session_factory, monkeypatch) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _override():
        async with session_factory() as s:
            try:
                yield s
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _login(api: httpx.AsyncClient, email: str) -> str:
    res = await api.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD, "tenant": "mem-test"},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


# ------------------------------------------------------------- long-term service


async def test_long_term_remember_recall_forget(session_factory, seeded) -> None:
    user_id = seeded["owner_id"]
    async with session_factory() as s:
        ltm = LongTermMemory(s)
        fact = await ltm.remember(user_id, "user prefers Spanish", kind="preference")
        assert fact is not None
        await s.commit()

    async with session_factory() as s:
        ltm = LongTermMemory(s)
        recalled = await ltm.recall(user_id)
        assert len(recalled) == 1
        assert recalled[0].content == "user prefers Spanish"
        assert recalled[0].kind == "preference"

        block = await ltm.prompt_block(user_id)
        assert "user prefers Spanish" in block
        assert "Known facts" in block

        removed = await ltm.forget(fact.id)
        assert removed is True
        await s.commit()

    async with session_factory() as s:
        assert await LongTermMemory(s).recall(user_id) == []


async def test_long_term_invalid_kind_defaults_and_empty_content_ignored(
    session_factory, seeded
) -> None:
    user_id = seeded["owner_id"]
    async with session_factory() as s:
        ltm = LongTermMemory(s)
        bad = await ltm.remember(user_id, "", kind="fact")
        assert bad is None
        weird = await ltm.remember(user_id, "a fact", kind="not-a-kind")
        await s.commit()
        assert weird is not None
        assert weird.kind == "fact"


# ------------------------------------------------------------- HTTP memory API


async def test_memory_api_unauthenticated_rejected(api) -> None:
    assert (await api.get("/api/v1/memory")).status_code == 401


async def test_memory_api_remember_recall_forget(api, seeded) -> None:
    token = await _login(api, OWNER_EMAIL)
    h = {"Authorization": f"Bearer {token}"}

    created = await api.post(
        "/api/v1/memory", headers=h, json={"content": "allergic to peanuts", "kind": "fact"}
    )
    assert created.status_code == 200
    fact_id = created.json()["id"]

    listed = await api.get("/api/v1/memory", headers=h)
    assert listed.status_code == 200
    assert any(f["content"] == "allergic to peanuts" for f in listed.json()["items"])

    removed = await api.delete(f"/api/v1/memory/{fact_id}", headers=h)
    assert removed.status_code == 200
    assert removed.json()["removed"] is True

    again = await api.get("/api/v1/memory", headers=h)
    assert again.json()["items"] == []


async def test_memory_api_viewer_forbidden_to_remember(api, seeded) -> None:
    token = await _login(api, VIEWER_EMAIL)
    res = await api.post(
        "/api/v1/memory",
        headers={"Authorization": f"Bearer {token}"},
        json={"content": "x"},
    )
    assert res.status_code == 403


# ---------------------------------------------------- executor budgeter integration


async def test_executor_prepare_trims_history_to_budget(session_factory, seeded, monkeypatch):
    tenant_id_var.set(str(seeded["tenant_id"]))
    settings = get_settings()
    monkeypatch.setattr(settings, "runtime__context_budget_tokens", 40)
    monkeypatch.setattr(settings, "memory__long_term_enabled", False)

    async with session_factory() as s:
        session_row = Session(
            id=uuid.uuid4(), tenant_id=seeded["tenant_id"], user_id=seeded["owner_id"]
        )
        s.add(session_row)
        # Seed a long history of bulky messages.
        for i in range(8):
            s.add(
                Message(
                    id=uuid.uuid4(),
                    session_id=session_row.id,
                    tenant_id=seeded["tenant_id"],
                    role="user" if i % 2 == 0 else "assistant",
                    content=f"message {i} " * 40,
                )
            )
        await s.commit()

    async with session_factory() as s:
        row = await s.get(Session, session_row.id)
        executor = AgentExecutor(s, settings=settings)
        prepared = await executor._prepare(row, "what is the status?", trace_id="t-mem")

    from app.memory import total_tokens

    assert prepared.messages[0]["role"] == "system"
    # The bulky history must have been pruned to fit the tiny budget.
    assert total_tokens(prepared.messages) <= 40
    assert len(prepared.messages) < 10  # system + at most a few short messages
