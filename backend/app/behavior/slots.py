"""Traffic slots and production rollback (M10).

A *slot* binds a share of traffic (``traffic_pct``) for one environment to a specific
behaviour version. Canarying a new version and rolling back are both just slot rewrites,
so neither restarts the process: the next request resolves the slot and loads that
version's hash.
"""

from __future__ import annotations

import random
import uuid
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models import AgentVersion, BehaviorSlot

MAX_TRAFFIC_PCT = 100


def _tenant_id() -> uuid.UUID:
    raw = current_tenant_id()
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError) as exc:
        raise NotFoundError("no tenant in context", code="tenant_required") from exc


class SlotService:
    """Read/write traffic slots and resolve the effective version for a request."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, agent_id: UUID, *, env: str | None = None) -> list[BehaviorSlot]:
        stmt = select(BehaviorSlot).where(BehaviorSlot.agent_id == agent_id)
        if env is not None:
            stmt = stmt.where(BehaviorSlot.env == env)
        rows = (
            (await self._session.execute(stmt.order_by(BehaviorSlot.traffic_pct.desc())))
            .scalars()
            .all()
        )
        return list(rows)

    async def set_slots(
        self, agent_id: UUID, entries: list[tuple[UUID, int]], *, env: str = "local"
    ) -> list[BehaviorSlot]:
        """Replace all slots for ``(agent_id, env)`` with ``entries`` (version, pct)."""
        total = 0
        seen: set[UUID] = set()
        for version_id, pct in entries:
            if not 0 <= pct <= MAX_TRAFFIC_PCT:
                raise ValidationError(
                    f"traffic_pct must be within 0..{MAX_TRAFFIC_PCT}", code="invalid_traffic_pct"
                )
            if version_id in seen:
                raise ValidationError("duplicate version in slots", code="duplicate_slot_version")
            seen.add(version_id)
            total += pct
        if total > MAX_TRAFFIC_PCT:
            raise ValidationError(
                f"slot traffic sums to {total}% which exceeds {MAX_TRAFFIC_PCT}%",
                code="slot_traffic_overflow",
            )

        for version_id in seen:
            version = await self._session.get(AgentVersion, version_id)
            if version is None:
                raise NotFoundError(
                    f"agent version {version_id} not found", code="version_not_found"
                )
            if version.agent_id != agent_id:
                raise ConflictError(
                    "version does not belong to this agent", code="version_agent_mismatch"
                )

        await self._session.execute(
            delete(BehaviorSlot).where(BehaviorSlot.agent_id == agent_id, BehaviorSlot.env == env)
        )
        tenant = _tenant_id()
        rows: list[BehaviorSlot] = []
        for version_id, pct in entries:
            row = BehaviorSlot(
                tenant_id=tenant,
                agent_id=agent_id,
                version_id=version_id,
                traffic_pct=pct,
                env=env,
            )
            self._session.add(row)
            rows.append(row)
        await self._session.flush()
        return rows

    async def select_version(
        self,
        agent_id: UUID,
        *,
        env: str = "local",
        rng: random.Random | None = None,
    ) -> AgentVersion | None:
        """Resolve which version a new request should run.

        Weighted by ``traffic_pct`` over the agent's slots for ``env``. When no slot
        carries traffic, fall back to the agent's current production version.
        """
        rows = (
            (
                await self._session.execute(
                    select(BehaviorSlot)
                    .where(
                        BehaviorSlot.agent_id == agent_id,
                        BehaviorSlot.env == env,
                        BehaviorSlot.traffic_pct > 0,
                    )
                    .order_by(BehaviorSlot.traffic_pct.desc())
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return await self._production_version(agent_id)

        rng = rng or random.Random()
        total = sum(row.traffic_pct for row in rows)
        threshold = rng.random() * total
        cumulative = 0
        chosen = rows[-1]
        for row in rows:
            cumulative += row.traffic_pct
            if threshold < cumulative:
                chosen = row
                break
        version = await self._session.get(AgentVersion, chosen.version_id)
        if version is None:  # pragma: no cover - FK guarantees existence
            return await self._production_version(agent_id)
        return version

    async def rollback(
        self, agent_id: UUID, target_version_id: UUID, *, env: str = "local"
    ) -> tuple[AgentVersion, list[BehaviorSlot]]:
        """Point 100% of ``env`` traffic at ``target_version_id`` and promote it."""
        target = await self._session.get(AgentVersion, target_version_id)
        if target is None:
            raise NotFoundError(
                f"agent version {target_version_id} not found", code="version_not_found"
            )
        if target.agent_id != agent_id:
            raise ConflictError(
                "version does not belong to this agent", code="version_agent_mismatch"
            )

        others = (
            (
                await self._session.execute(
                    select(AgentVersion).where(
                        AgentVersion.agent_id == agent_id,
                        AgentVersion.status == "production",
                        AgentVersion.id != target_version_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in others:
            row.status = "deprecated"
        target.status = "production"
        await self._session.flush()

        slots = await self.set_slots(agent_id, [(target_version_id, MAX_TRAFFIC_PCT)], env=env)
        return target, slots

    async def _production_version(self, agent_id: UUID) -> AgentVersion | None:
        return (
            (
                await self._session.execute(
                    select(AgentVersion)
                    .where(
                        AgentVersion.agent_id == agent_id,
                        AgentVersion.status == "production",
                    )
                    .order_by(AgentVersion.created_at.desc())
                )
            )
            .scalars()
            .first()
        )
