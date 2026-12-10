"""Alias resolution.

Business code names a *model alias* (e.g. ``balanced``); only the registry knows the
concrete provider + model behind it. Resolution returns an ordered candidate list so the
router can apply a strategy and the gateway can fall back.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models import ModelAlias, ModelRegistry


@dataclass(frozen=True)
class ModelOption:
    """One concrete model candidate behind an alias."""

    name: str
    provider: str
    model_ref: str
    context_window: int
    unit_price: Decimal
    capability_tags: tuple[str, ...]

    @staticmethod
    def from_row(row: ModelRegistry) -> ModelOption:
        return ModelOption(
            name=row.name,
            provider=row.provider,
            model_ref=row.model_ref,
            context_window=row.context_window,
            unit_price=row.unit_price,
            capability_tags=tuple(row.capability_tags_json or ()),
        )


@dataclass(frozen=True)
class AliasResolution:
    """Primary candidate first, then the configured fallback (if any)."""

    alias: str
    options: tuple[ModelOption, ...]

    @property
    def primary(self) -> ModelOption:
        return self.options[0]


class AliasResolver:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def resolve(self, alias_name: str) -> AliasResolution:
        alias = (
            await self._session.execute(select(ModelAlias).where(ModelAlias.name == alias_name))
        ).scalar_one_or_none()
        if alias is None:
            raise NotFoundError(f"Unknown model alias: {alias_name}", code="unknown_alias")

        ordered_ids: list[uuid.UUID] = [alias.model_id]
        if alias.fallback_model_id is not None and alias.fallback_model_id != alias.model_id:
            ordered_ids.append(alias.fallback_model_id)

        rows = (
            (
                await self._session.execute(
                    select(ModelRegistry).where(ModelRegistry.id.in_(ordered_ids))
                )
            )
            .scalars()
            .all()
        )
        by_id = {row.id: row for row in rows}
        options = tuple(
            ModelOption.from_row(by_id[model_id]) for model_id in ordered_ids if model_id in by_id
        )
        if not options:
            raise NotFoundError(f"Alias {alias_name} points at no known model")
        return AliasResolution(alias=alias.name, options=options)
