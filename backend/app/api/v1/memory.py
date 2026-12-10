"""Long-term memory API: remember / recall / forget user facts (M2)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.governance.auth import Principal, require_permission
from app.memory import LongTermMemory
from app.schemas.common import Page
from app.schemas.memory import MemoryFactCreate, MemoryFactOut

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.post("", response_model=MemoryFactOut, summary="Remember a fact about the user")
async def remember_fact(
    payload: MemoryFactCreate,
    principal: Annotated[Principal, Depends(require_permission("session:write"))],
    session: SessionDep,
) -> MemoryFactOut:
    fact = await LongTermMemory(session).remember(
        principal.user_id,
        payload.content,
        kind=payload.kind,
        source=payload.source,
        session_id=payload.session_id,
    )
    if fact is None:
        raise HTTPException(status_code=400, detail="could not store fact")
    await session.commit()
    await session.refresh(fact)
    return MemoryFactOut.model_validate(fact)


@router.get("", response_model=Page[MemoryFactOut], summary="List facts about the user")
async def recall_facts(
    principal: Annotated[Principal, Depends(require_permission("session:read"))],
    session: SessionDep,
    limit: int = 20,
) -> Page[MemoryFactOut]:
    facts = await LongTermMemory(session).recall(principal.user_id, limit=limit)
    items = [MemoryFactOut.model_validate(f) for f in facts]
    return Page(items=items, total=len(items), page=1, size=len(items))


@router.delete("/{fact_id}", summary="Forget a fact")
async def forget_fact(
    fact_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("session:write"))],
    session: SessionDep,
) -> dict[str, bool]:
    removed = await LongTermMemory(session).forget(fact_id)
    if not removed:
        raise HTTPException(status_code=404, detail="fact not found")
    await session.commit()
    return {"removed": True}
