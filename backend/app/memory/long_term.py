"""Long-term memory: persistent user facts and preferences in PostgreSQL.

These are surfaced in the agent's system prompt (``prompt_block``) so a conversation can
refer to what the platform already knows about a user across sessions. Writes are
best-effort: a memory failure must never break the primary agent run.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.core.logging import get_logger
from app.models.memory import MEMORY_KINDS, MemoryFact

log = get_logger(__name__)


def _as_uuid(value: object) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


class LongTermMemory:
    def __init__(self, session: AsyncSession, *, max_facts: int = 50):
        self._session = session
        self._max_facts = max_facts

    async def remember(
        self,
        user_id: str | uuid.UUID,
        content: str,
        *,
        kind: str = "fact",
        source: str | None = None,
        session_id: str | uuid.UUID | None = None,
    ) -> MemoryFact | None:
        content = (content or "").strip()
        if not content:
            return None
        tenant = _as_uuid(current_tenant_id())
        if tenant is None:
            return None
        if kind not in MEMORY_KINDS:
            kind = "fact"
        fact = MemoryFact(
            tenant_id=tenant,
            user_id=_as_uuid(user_id),
            session_id=_as_uuid(session_id) if session_id else None,
            kind=kind,
            content=content,
            source=source,
        )
        self._session.add(fact)
        try:
            await self._session.flush()
        except Exception:  # pragma: no cover - best-effort
            await self._session.rollback()
            log.warning("long_term.remember failed", extra={"user_id": str(user_id)})
            return None
        return fact

    async def recall(self, user_id: str | uuid.UUID, *, limit: int = 20) -> list[MemoryFact]:
        stmt = (
            select(MemoryFact)
            .where(MemoryFact.user_id == uuid.UUID(str(user_id)))
            .order_by(MemoryFact.created_at.desc())
            .limit(limit)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def forget(self, fact_id: str | uuid.UUID) -> bool:
        fact = await self._session.get(MemoryFact, uuid.UUID(str(fact_id)))
        if fact is None:
            return False
        await self._session.delete(fact)
        await self._session.flush()
        return True

    async def prompt_block(self, user_id: str | uuid.UUID, *, limit: int = 10) -> str:
        facts = await self.recall(user_id, limit=limit)
        if not facts:
            return ""
        lines = [f"- [{f.kind}] {f.content}" for f in reversed(facts)]
        return "Known facts about this user:\n" + "\n".join(lines)
