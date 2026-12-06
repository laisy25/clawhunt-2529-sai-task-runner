"""测试辅助：入队、跑 worker、查状态。"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from sqlalchemy import func, select

from app.config import Settings, load_settings
from app.db import get_sessionmaker
from app.models import TERMINAL_STATUSES, SaiTask
from app.service import enqueue

ORG = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE = uuid.UUID("22222222-2222-2222-2222-222222222222")
USER_A = uuid.UUID("33333333-3333-3333-3333-333333333333")
USER_B = uuid.UUID("44444444-4444-4444-4444-444444444444")
USER_C = uuid.UUID("55555555-5555-5555-5555-555555555555")
SUBJECT = uuid.UUID("66666666-6666-6666-6666-666666666666")


async def enqueue_one(
    session,
    *,
    task_type: str = "lead_score",
    input: dict[str, Any] | None = None,
    subject_id: uuid.UUID = SUBJECT,
    org_id: uuid.UUID = ORG,
    user_id: uuid.UUID = USER_A,
    settings: Settings | None = None,
) -> tuple[SaiTask, bool]:
    return await enqueue(
        session,
        task_type=task_type,
        subject={"type": "member_enterprise", "id": subject_id},
        input=input if input is not None else {"company_name": "示例会员企业", "headcount": 120},
        org_id=org_id,
        user_id=user_id,
        site_id=SITE,
        settings=settings or load_settings(),
    )


async def refresh(session, task_id: uuid.UUID) -> SaiTask:
    session.expire_all()
    task = await session.get(SaiTask, task_id)
    assert task is not None
    await session.refresh(task)
    return task


async def _all_terminal(settings: Settings) -> bool:
    sm = get_sessionmaker(settings)
    async with sm() as session:
        pending = await session.scalar(
            select(func.count()).select_from(SaiTask).where(SaiTask.status.not_in(TERMINAL_STATUSES))
        )
    return not pending


async def _close_worker(worker) -> None:
    for name in ("close", "aclose"):
        fn = getattr(worker, name, None)
        if fn is None:
            continue
        try:
            await fn()
        except Exception:  # noqa: BLE001 —— burst 收尾时连接池可能已被 worker 自己关掉
            pass
        return


async def drain(settings: Settings | None = None, *, rounds: int = 6, max_jobs: int = 8) -> int:
    """反复跑 burst 模式的 arq worker，直到没有非终态任务（或轮次用尽）。

    为什么多轮：名额不足时任务会被 arq 延后重投（Retry(defer=...)），burst 模式的
    worker 看不到"未来才到点"的任务就会退出，所以要多跑几轮把它们跑完。
    """
    from app.worker import build_worker

    settings = settings or load_settings()
    runs = 0
    for _ in range(rounds):
        worker = build_worker(settings, burst=True, max_jobs=max_jobs)
        try:
            await worker.main()
        finally:
            await _close_worker(worker)
        runs += 1
        if await _all_terminal(settings):
            break
        await asyncio.sleep(settings.admission_defer_seconds + 0.05)
    return runs
