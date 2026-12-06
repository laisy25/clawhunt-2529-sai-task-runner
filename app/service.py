"""任务服务层：幂等入队、状态机、每 org 并发名额。"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings, load_settings
from .errors import ErrorCode, InvalidState, NotFound, SAIError
from .handlers import HANDLERS, review_level_for
from .models import ACTIVE_STATUSES, SaiOrgRuntime, SaiTask, SaiTaskEvent

ACTIVE_STATUS_LIST = list(ACTIVE_STATUSES)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def canonical_input_hash(task_type: str, subject_type: str, subject_id: uuid.UUID | str, payload: dict[str, Any]) -> str:
    """输入指纹：任务类型 + 主体 + 输入体的规范化 JSON（键排序、无多余空白、UTF-8）。

    把任务类型与主体一起纳入指纹，是为了避免"同一段文本、不同任务类型"互相顶掉；
    单纯业务输入的哈希不足以区分这两种情况。
    """
    canonical = json.dumps(
        {
            "task_type": task_type,
            "subject": {"type": subject_type, "id": str(subject_id)},
            "input": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _record_event(
    session: AsyncSession,
    task: SaiTask,
    to_status: str,
    from_status: str | None = None,
    error_code: str | None = None,
    note: str | None = None,
) -> None:
    session.add(
        SaiTaskEvent(
            org_id=task.org_id,
            task_id=task.id,
            from_status=from_status,
            to_status=to_status,
            error_code=error_code,
            note=note,
        )
    )


async def find_active_by_hash(
    session: AsyncSession, org_id: uuid.UUID, input_hash: str
) -> SaiTask | None:
    return await session.scalar(
        select(SaiTask).where(
            SaiTask.org_id == org_id,
            SaiTask.input_hash == input_hash,
            SaiTask.status.in_(ACTIVE_STATUS_LIST),
            SaiTask.deleted_at.is_(None),
        )
    )


async def create_task(
    session: AsyncSession,
    *,
    task_type: str,
    subject: dict[str, Any],
    input: dict[str, Any],
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    site_id: uuid.UUID | None = None,
    settings: Settings | None = None,
) -> tuple[SaiTask, bool]:
    """幂等创建任务：同一 org 同输入只留一条在办任务。返回 (task, 本次是否新建)。

    幂等靠数据库部分唯一索引 uq_sai_task_active_input 兜底（只覆盖 queued/running/in_review），
    并发下三条同时插入也只会有 1 条成功，其余走 IntegrityError 分支取回既有的 task_id。
    """
    settings = settings or load_settings()
    if task_type not in HANDLERS:
        raise SAIError(ErrorCode.UNSUPPORTED_TASK_TYPE, f"unknown task_type: {task_type}", 422)

    subject_type = str(subject.get("type") or "")
    subject_raw = subject.get("id")
    if not subject_type or not subject_raw:
        raise SAIError(ErrorCode.INVALID_INPUT, "subject.type / subject.id required", 422)
    subject_id = uuid.UUID(str(subject_raw))
    payload = input or {}

    input_hash = canonical_input_hash(task_type, subject_type, subject_id, payload)
    existing = await find_active_by_hash(session, org_id, input_hash)
    if existing is not None:
        return existing, False

    task = SaiTask(
        id=uuid.uuid4(),
        org_id=org_id,
        site_id=site_id,
        created_by=user_id,
        task_type=task_type,
        subject_type=subject_type,
        subject_id=subject_id,
        input_payload=payload,
        input_hash=input_hash,
        status="queued",
        progress=0,
        attempts=0,
        max_attempts=settings.max_attempts,
        review_level=review_level_for(task_type),
        enqueued_at=utcnow(),
    )
    session.add(task)
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:
        # 并发下输给了另一条同输入任务：取回胜出的那条，返回它的 task_id
        await session.rollback()
        existing = await find_active_by_hash(session, org_id, input_hash)
        if existing is None:  # 极端情况：对方刚好在两次查询之间落终态
            raise
        return existing, False

    await _record_event(session, task, "queued", None, None, "created by enqueue")
    return task, True


async def enqueue(
    session: AsyncSession,
    *,
    task_type: str,
    subject: dict[str, Any],
    input: dict[str, Any],
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    site_id: uuid.UUID | None = None,
    settings: Settings | None = None,
) -> tuple[SaiTask, bool]:
    """幂等入队：DB 落库 → 提交 → 投 Redis。重复入队只返回原 task_id，不再投队列。"""
    from .queue import push_task

    settings = settings or load_settings()
    task, created = await create_task(
        session,
        task_type=task_type,
        subject=subject,
        input=input,
        org_id=org_id,
        user_id=user_id,
        site_id=site_id,
        settings=settings,
    )
    await session.commit()
    if created:
        await push_task(task.id, settings)
    return task, created


async def acquire_org_slot(session: AsyncSession, org_id: uuid.UUID, limit: int) -> bool:
    """原子占用一个并发名额：条件更新命中就说明 running < limit，多进程下也不会超卖。"""
    if limit <= 0:
        return False
    await session.execute(
        text(
            "INSERT INTO sai_org_runtime (org_id, running) VALUES (:org, 0) "
            "ON CONFLICT (org_id) DO NOTHING"
        ),
        {"org": str(org_id)},
    )
    row = (
        await session.execute(
            update(SaiOrgRuntime)
            .where(SaiOrgRuntime.org_id == org_id, SaiOrgRuntime.running < limit)
            .values(running=SaiOrgRuntime.running + 1, updated_at=func.now())
            .returning(SaiOrgRuntime.running)
        )
    ).first()
    await session.commit()
    return row is not None


async def release_org_slot(session: AsyncSession, org_id: uuid.UUID) -> int:
    row = (
        await session.execute(
            update(SaiOrgRuntime)
            .where(SaiOrgRuntime.org_id == org_id, SaiOrgRuntime.running > 0)
            .values(running=SaiOrgRuntime.running - 1, updated_at=func.now())
            .returning(SaiOrgRuntime.running)
        )
    ).first()
    await session.commit()
    return 0 if row is None else int(row[0])


async def reconcile_org_runtime(session: AsyncSession) -> int:
    """进程崩溃后修名额：把每个 org 的 running 重算成真实在跑任务数。"""
    result = await session.execute(
        text(
            "UPDATE sai_org_runtime r SET running = COALESCE(sub.c, 0), updated_at = now() "
            "FROM (SELECT o.org_id, (SELECT count(*) FROM sai_task t "
            "       WHERE t.org_id = o.org_id AND t.status = 'running' AND t.deleted_at IS NULL) AS c "
            "      FROM sai_org_runtime o) sub WHERE r.org_id = sub.org_id"
        )
    )
    await session.commit()
    return result.rowcount or 0


async def claim_task(session: AsyncSession, task_id: uuid.UUID) -> SaiTask | None:
    """queued → running；attempts +1。只有真正开始执行才计一次 attempt。"""
    row = (
        await session.execute(
            update(SaiTask)
            .where(SaiTask.id == task_id, SaiTask.status == "queued")
            .values(
                status="running",
                attempts=SaiTask.attempts + 1,
                progress=1,
                started_at=func.now(),
                updated_at=func.now(),
            )
            .returning(SaiTask.attempts)
        )
    ).first()
    if row is None:
        await session.commit()
        return None
    task = await session.get(SaiTask, task_id)
    await _record_event(session, task, "running", "queued", None, f"attempt {row[0]}")
    await session.commit()
    return task


async def update_progress(session: AsyncSession, task_id: uuid.UUID, progress: int) -> None:
    await session.execute(
        update(SaiTask)
        .where(SaiTask.id == task_id, SaiTask.status == "running")
        .values(progress=func.greatest(SaiTask.progress, max(0, min(100, int(progress)))), updated_at=func.now())
    )
    await session.commit()


async def finish_task(
    session: AsyncSession,
    task_id: uuid.UUID,
    *,
    status: str,
    output: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    review_level: str | None = None,
    progress: int = 100,
) -> bool:
    """running → 终态。带 status='running' 守卫：任务已被人取消时不会覆盖。"""
    values: dict[str, Any] = {
        "status": status,
        "error_code": error_code,
        "error_message": error_message,
        "finished_at": func.now(),
        "updated_at": func.now(),
        "progress": 100 if status in ("succeeded", "in_review") else progress,
    }
    if output is not None:
        values["output_payload"] = output
    if status in ("succeeded", "in_review"):
        values["output_version"] = SaiTask.output_version + 1
    if review_level is not None:
        values["review_level"] = review_level

    row = (
        await session.execute(
            update(SaiTask)
            .where(SaiTask.id == task_id, SaiTask.status == "running")
            .values(**values)
            .returning(SaiTask.status)
        )
    ).first()
    if row is None:
        await session.commit()
        return False
    task = await session.get(SaiTask, task_id)
    await _record_event(session, task, status, "running", error_code, error_message)
    await session.commit()
    return True


async def fail_if_exhausted(session: AsyncSession, task: SaiTask) -> bool:
    if task.attempts >= task.max_attempts:
        await finish_task(
            session,
            task.id,
            status="failed",
            error_code=ErrorCode.MAX_ATTEMPTS_EXCEEDED,
            error_message=f"attempts {task.attempts} >= max {task.max_attempts}",
            progress=0,
        )
        return True
    return False


async def cancel_task(session: AsyncSession, task_id: uuid.UUID) -> SaiTask:
    current = await session.get(SaiTask, task_id)
    if current is None:
        raise NotFound()
    previous_status = current.status
    row = (
        await session.execute(
            update(SaiTask)
            .where(SaiTask.id == task_id, SaiTask.status.in_(["queued", "running"]))
            .values(status="cancelled", finished_at=func.now(), updated_at=func.now())
            .returning(SaiTask.status)
        )
    ).first()
    if row is None:
        await session.commit()
        raise InvalidState(ErrorCode.INVALID_STATE, f"only queued/running can be cancelled, current={current.status}")
    task = await session.get(SaiTask, task_id)
    await _record_event(session, task, "cancelled", previous_status, ErrorCode.TASK_CANCELLED, "manual cancel")
    await session.commit()
    return task


async def retry_task(session: AsyncSession, task_id: uuid.UUID, settings: Settings | None = None) -> tuple[SaiTask, bool]:
    """失败任务手动重试：只有 failed 能重试，attempts 已到上限就 409。"""
    from .queue import push_task

    settings = settings or load_settings()
    task = await session.get(SaiTask, task_id)
    if task is None:
        raise NotFound()
    if task.status != "failed":
        raise InvalidState(ErrorCode.INVALID_STATE, f"only failed can be retried, current={task.status}")
    if task.attempts >= task.max_attempts:
        raise InvalidState(
            ErrorCode.MAX_ATTEMPTS_EXCEEDED,
            f"attempts {task.attempts} >= max {task.max_attempts}",
        )

    row = (
        await session.execute(
            update(SaiTask)
            .where(SaiTask.id == task_id, SaiTask.status == "failed")
            .values(
                status="queued",
                progress=0,
                error_code=None,
                error_message=None,
                started_at=None,
                finished_at=None,
                enqueued_at=func.now(),
                updated_at=func.now(),
            )
            .returning(SaiTask.status)
        )
    ).first()
    if row is None:
        await session.commit()
        raise InvalidState(ErrorCode.INVALID_STATE, "task state changed concurrently")
    task = await session.get(SaiTask, task_id)
    await _record_event(session, task, "queued", "failed", None, "manual retry")
    await session.commit()
    pushed = await push_task(task.id, settings)
    return task, pushed


async def get_task(session: AsyncSession, task_id: uuid.UUID) -> SaiTask | None:
    return await session.get(SaiTask, task_id)


def serialize_task(task: SaiTask, settings: Settings) -> dict[str, Any]:
    """GET 接口的返回体。字段名按接口约定，另带轮询提示，前端不再自带一份常量。"""
    return {
        "id": str(task.id),
        "org_id": str(task.org_id),
        "task_type": task.task_type,
        "subject": {"type": task.subject_type, "id": str(task.subject_id)},
        "status": task.status,
        "progress": int(task.progress),
        "error_code": task.error_code,
        "error_message": task.error_message,
        "output_version": int(task.output_version),
        "review_level": task.review_level,
        "attempts": int(task.attempts),
        "max_attempts": int(task.max_attempts),
        "output": task.output_payload,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
        "input_hash": task.input_hash,
        "poll": {
            "interval_ms": settings.poll_interval_ms,
            "max_attempts": settings.poll_max_attempts,
            "timeout_message": settings.poll_timeout_message,
        },
    }
