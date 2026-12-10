"""Agent/version persistence and promotion (M10).

A :class:`~app.behavior.artifact.Artifact` is *registered* as an :class:`AgentVersion`.
Registration is idempotent on ``(agent_id, artifact_hash)``: recompiling unchanged sources
yields the same hash and therefore returns the existing version instead of a duplicate.
"""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior.artifact import Artifact
from app.core.context import current_tenant_id
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models import Agent, AgentVersion
from app.models.behavior import AGENT_VERSION_STATUSES

AGENT_STATUSES = ("active", "archived")


def _tenant_id() -> uuid.UUID:
    raw = current_tenant_id()
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError) as exc:
        raise NotFoundError("no tenant in context", code="tenant_required") from exc


class BehaviorRegistry:
    """CRUD over :class:`Agent` and :class:`AgentVersion`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------- agents

    async def get_agent(self, agent_id: UUID) -> Agent:
        row = await self._session.get(Agent, agent_id)
        if row is None:
            raise NotFoundError(f"agent {agent_id} not found", code="agent_not_found")
        return row

    async def get_agent_by_name(self, name: str) -> Agent | None:
        return (
            await self._session.execute(select(Agent).where(Agent.name == name))
        ).scalar_one_or_none()

    async def list_agents(
        self, *, page: int = 1, size: int = 20, status: str | None = None
    ) -> tuple[list[Agent], int]:
        stmt = select(Agent)
        if status is not None:
            stmt = stmt.where(Agent.status == status)
        total = (
            await self._session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        rows = (
            (
                await self._session.execute(
                    stmt.order_by(Agent.created_at.desc(), Agent.name)
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            .scalars()
            .all()
        )
        return list(rows), int(total)

    async def upsert_agent(
        self,
        *,
        name: str,
        runtime_spec: dict[str, Any],
        graph_template: str,
        created_by: uuid.UUID | None = None,
    ) -> tuple[Agent, bool]:
        """Create the agent or refresh its current spec. Returns ``(row, created)``."""
        existing = await self.get_agent_by_name(name)
        if existing is not None:
            existing.spec_json = runtime_spec
            existing.graph_template = graph_template
            await self._session.flush()
            return existing, False
        row = Agent(
            tenant_id=_tenant_id(),
            name=name,
            spec_json=runtime_spec,
            graph_template=graph_template,
            status="active",
            created_by=created_by,
        )
        self._session.add(row)
        await self._session.flush()
        return row, True

    # ----------------------------------------------------------------- versions

    async def get_version(self, version_id: UUID) -> AgentVersion:
        row = await self._session.get(AgentVersion, version_id)
        if row is None:
            raise NotFoundError(f"agent version {version_id} not found", code="version_not_found")
        return row

    async def get_version_by_hash(self, agent_id: UUID, artifact_hash: str) -> AgentVersion | None:
        return (
            await self._session.execute(
                select(AgentVersion).where(
                    AgentVersion.agent_id == agent_id,
                    AgentVersion.artifact_hash == artifact_hash,
                )
            )
        ).scalar_one_or_none()

    async def list_versions(self, agent_id: UUID) -> list[AgentVersion]:
        rows = (
            (
                await self._session.execute(
                    select(AgentVersion)
                    .where(AgentVersion.agent_id == agent_id)
                    .order_by(AgentVersion.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    async def production_version(self, agent_id: UUID) -> AgentVersion | None:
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

    async def register_version(
        self,
        agent: Agent,
        artifact: Artifact,
        *,
        status: str = "draft",
        promoted_by: uuid.UUID | None = None,
    ) -> tuple[AgentVersion, bool]:
        """Register an artifact as a version. Idempotent on the artifact hash."""
        if status not in AGENT_VERSION_STATUSES:
            raise ValidationError(
                f"status must be one of {sorted(AGENT_VERSION_STATUSES)}",
                code="invalid_version_status",
            )
        existing = await self.get_version_by_hash(agent.id, artifact.artifact_hash)
        if existing is not None:
            return existing, False

        parent = await self.production_version(agent.id)
        row = AgentVersion(
            tenant_id=agent.tenant_id,
            agent_id=agent.id,
            version=artifact.version,
            artifact_hash=artifact.artifact_hash,
            spec_json=artifact.runtime_spec,
            prompt_refs_json={**artifact.prompt_refs, **artifact.policy_refs},
            status=status,
            promoted_by=promoted_by,
            parent_hash=parent.artifact_hash if parent is not None else None,
        )
        self._session.add(row)
        await self._session.flush()
        if status == "production":
            await self._demote_other_production(agent.id, keep=row.id)
        return row, True

    async def promote(
        self,
        agent_id: UUID,
        version_id: UUID,
        status: str,
        *,
        promoted_by: uuid.UUID | None = None,
    ) -> AgentVersion:
        """Move a version to ``status``; promoting to production demotes siblings."""
        if status not in AGENT_VERSION_STATUSES:
            raise ValidationError(
                f"status must be one of {sorted(AGENT_VERSION_STATUSES)}",
                code="invalid_version_status",
            )
        version = await self.get_version(version_id)
        if version.agent_id != agent_id:
            raise ConflictError(
                "version does not belong to this agent", code="version_agent_mismatch"
            )
        version.status = status
        if promoted_by is not None:
            version.promoted_by = promoted_by
        await self._session.flush()
        if status == "production":
            await self._demote_other_production(agent_id, keep=version_id)
            await self._promote_agent_spec(agent_id, version)
        return version

    async def _demote_other_production(self, agent_id: UUID, *, keep: UUID) -> None:
        rows = (
            (
                await self._session.execute(
                    select(AgentVersion).where(
                        AgentVersion.agent_id == agent_id,
                        AgentVersion.status == "production",
                        AgentVersion.id != keep,
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            row.status = "deprecated"
        await self._session.flush()

    async def _promote_agent_spec(self, agent_id: UUID, version: AgentVersion) -> None:
        """Point the ``agents`` row at the promoted version's spec (fast path)."""
        agent = await self.get_agent(agent_id)
        agent.spec_json = dict(version.spec_json or {})
        agent.graph_template = str((version.spec_json or {}).get("graph_template", "react"))
        await self._session.flush()
