"""Session and message persistence for the runtime (M2)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import current_tenant_id
from app.core.exceptions import NotFoundError
from app.models import Message, Session

SESSION_STATUSES = ("active", "closed", "expired")


def _as_uuid(value: object) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


class SessionService:
    """CRUD for chat sessions and their transcript."""

    def __init__(self, session: AsyncSession, *, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()

    async def create(
        self,
        *,
        agent_id: uuid.UUID | None = None,
        version_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> Session:
        tenant = _as_uuid(current_tenant_id())
        if tenant is None:
            raise NotFoundError("no tenant in context", code="tenant_required")
        now = datetime.now(UTC)
        record = Session(
            tenant_id=tenant,
            agent_id=agent_id,
            version_id=version_id,
            user_id=user_id,
            status="active",
            created_at=now,
            last_active_at=now,
            expires_at=now + timedelta(days=self._settings.retention__sessions_days),
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def get(self, session_id: uuid.UUID) -> Session:
        row = (
            await self._session.execute(select(Session).where(Session.id == session_id))
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError(f"session {session_id} not found", code="session_not_found")
        return row

    async def list(self, *, page: int = 1, size: int = 20) -> tuple[list[Session], int]:
        total = (
            await self._session.execute(select(func.count()).select_from(Session))
        ).scalar_one()
        rows = (
            (
                await self._session.execute(
                    select(Session)
                    .order_by(Session.created_at.desc())
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            .scalars()
            .all()
        )
        return list(rows), int(total)

    async def touch(self, record: Session) -> None:
        record.last_active_at = datetime.now(UTC)
        await self._session.flush()

    async def add_message(
        self,
        *,
        session_id: uuid.UUID,
        role: str,
        content: str,
        tokens: int = 0,
        cost: Decimal | float = Decimal("0"),
        trace_id: str | None = None,
        artifact_hash: str | None = None,
    ) -> Message:
        tenant = _as_uuid(current_tenant_id())
        if tenant is None:
            raise NotFoundError("no tenant in context", code="tenant_required")
        message = Message(
            tenant_id=tenant,
            session_id=session_id,
            role=role,
            content=content,
            tokens=tokens,
            cost=Decimal(str(cost)),
            trace_id=trace_id,
            artifact_hash=artifact_hash,
            # Set explicitly (microsecond precision) so the transcript order is stable even
            # on databases whose ``now()`` is second-granular (e.g. SQLite).
            created_at=datetime.now(UTC),
        )
        self._session.add(message)
        await self._session.flush()
        return message

    async def history(self, session_id: uuid.UUID, *, limit: int) -> list[Message]:
        """Most recent ``limit`` messages, returned oldest-first."""
        rows = (
            (
                await self._session.execute(
                    select(Message)
                    .where(Message.session_id == session_id)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return list(reversed(rows))

    async def messages(self, session_id: uuid.UUID) -> list[Message]:
        rows = (
            (
                await self._session.execute(
                    select(Message)
                    .where(Message.session_id == session_id)
                    .order_by(Message.created_at.asc(), Message.id.asc())
                )
            )
            .scalars()
            .all()
        )
        return list(rows)
