"""招商 AI 任务接口：入队、查询、重试、取消。"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..iam import Principal, require_visible
from ..service import cancel_task, enqueue, get_task, retry_task, serialize_task
from .deps import current_principal, db_session, parse_uuid, settings_dep

router = APIRouter(prefix="/api/sai", tags=["sai"])


class Subject(BaseModel):
    type: str = Field(min_length=1, max_length=64)
    id: uuid.UUID


class EnqueueRequest(BaseModel):
    task_type: Literal["lead_score", "outreach_draft", "company_brief"]
    subject: Subject
    input: dict[str, Any] = Field(default_factory=dict)


class EnqueueResponse(BaseModel):
    task_id: uuid.UUID
    status: str
    created: bool
    idempotent_replay: bool


def _task_payload(task, settings: Settings) -> dict[str, Any]:
    body = serialize_task(task, settings)
    return body


@router.post("/tasks", response_model=EnqueueResponse, status_code=202)
async def enqueue_task(
    body: EnqueueRequest,
    response: Response,
    principal: Principal = Depends(current_principal),
    session: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> EnqueueResponse:
    """入队。同一输入（同任务类型 + 同主体 + 同输入体）连续调用只会有一个 task_id。

    Idempotency-Key 仅作为调用方自己的追踪号写进日志，真正的幂等键是输入指纹 input_hash。
    """
    task, created = await enqueue(
        session,
        task_type=body.task_type,
        subject={"type": body.subject.type, "id": body.subject.id},
        input=body.input,
        org_id=principal.org_id,
        user_id=principal.user_id,
        site_id=principal.site_id,
        settings=settings,
    )
    if not created:
        response.status_code = 200
    return EnqueueResponse(
        task_id=task.id, status=task.status, created=created, idempotent_replay=not created
    )


@router.get("/tasks/{task_id}")
async def read_task(
    task_id: str,
    principal: Principal = Depends(current_principal),
    session: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
) -> dict[str, Any]:
    """查询任务：status / progress / error_code / output_version / review_level。

    无权限与不存在都回 404。
    """
    task = await require_visible(session, principal, parse_uuid(task_id, "task_id"))
    return _task_payload(task, settings)


@router.post("/tasks/{task_id}/retry")
async def retry(
    task_id: str,
    principal: Principal = Depends(current_principal),
    session: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
) -> dict[str, Any]:
    """失败任务手动重试；attempts 已达上限（默认 3）返回 409 MAX_ATTEMPTS_EXCEEDED。"""
    task = await require_visible(session, principal, parse_uuid(task_id, "task_id"))
    task, pushed = await retry_task(session, task.id, settings)
    return {"task_id": str(task.id), "status": task.status,
            "attempts": task.attempts, "max_attempts": task.max_attempts, "enqueued": pushed}


@router.post("/tasks/{task_id}/cancel")
async def cancel(
    task_id: str,
    principal: Principal = Depends(current_principal),
    session: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
) -> dict[str, Any]:
    """取消：仅 queued、running 允许；其余状态 409。"""
    task = await require_visible(session, principal, parse_uuid(task_id, "task_id"))
    task = await cancel_task(session, task.id)
    return {"task_id": str(task.id), "status": task.status}


@router.get("/tasks/{task_id}/events")
async def read_events(
    task_id: str,
    principal: Principal = Depends(current_principal),
    session: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
) -> dict[str, Any]:
    """状态流水（排查用）。"""
    from sqlalchemy import select

    from ..models import SaiTaskEvent

    task = await require_visible(session, principal, parse_uuid(task_id, "task_id"))
    rows = (
        await session.execute(
            select(SaiTaskEvent).where(SaiTaskEvent.task_id == task.id).order_by(SaiTaskEvent.at)
        )
    ).scalars().all()
    return {
        "task_id": str(task.id),
        "events": [
            {
                "at": r.at.isoformat(),
                "from": r.from_status,
                "to": r.to_status,
                "error_code": r.error_code,
                "note": r.note,
            }
            for r in rows
        ],
    }


@router.get("/handlers")
async def list_handlers() -> dict[str, Any]:
    """支持的任务类型（前端下拉用）。"""
    from ..handlers import HANDLERS

    return {"task_types": sorted(HANDLERS)}
