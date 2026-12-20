"""Audit log endpoint, mounted at /api/admin."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.modules.audit import service
from app.modules.auth.deps import require_admin

router = APIRouter(tags=["admin:audit"], dependencies=[Depends(require_admin)])


class AuditEntryOut(BaseModel):
    id: int
    created_at: datetime
    actor_email: str | None
    action: str
    entity_type: str | None
    entity_id: str | None
    reason: str | None
    before: dict | None
    after: dict | None
    ip: str | None


class AuditPage(BaseModel):
    items: list[AuditEntryOut]
    total: int
    page: int
    page_size: int


@router.get("/audit", response_model=AuditPage)
async def audit_log(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    action: str | None = Query(None, max_length=64, description="Action prefix, e.g. 'transaction.'"),
    entity_type: str | None = Query(None, max_length=32),
    entity_id: str | None = Query(None, max_length=128),
    db: AsyncSession = Depends(get_session),
) -> AuditPage:
    rows, total = await service.list_entries(
        db,
        page=page,
        page_size=page_size,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    return AuditPage(
        items=[AuditEntryOut.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
