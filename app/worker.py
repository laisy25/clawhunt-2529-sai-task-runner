"""arq worker：拉起、按 task_type 分发、180 s 单任务时限、每 org 并发名额。"""

from __future__ import annotations

import asyncio
import logging
import uuid

from arq.worker import Retry, Worker
from arq.worker import func as arq_func

from .config import Settings, load_settings
from .db import get_sessionmaker
from .errors import ErrorCode, SAIError
from .handlers import HANDLERS, FakeLLM, HandlerContext, review_level_for
from .models import SaiTask
from .queue import redis_settings
from .service import (
    acquire_org_slot,
    claim_task,
    finish_task,
    reconcile_org_runtime,
    release_org_slot,
    update_progress,
)

logger = logging.getLogger("sai.worker")


async def run_sai_task(ctx: dict, task_id: str, **_: object) -> dict:
    """一个 Redis job = 一个任务。执行前先抢名额，抢不到就 Requeue（不消耗 attempts）。"""
    settings: Settings = ctx["settings"]
    sm = ctx["sessionmaker"]
    tid = uuid.UUID(str(task_id))

    async with sm() as session:
        task = await session.get(SaiTask, tid)
        if task is None or task.deleted_at is not None:
            logger.info("task %s not found, skip", task_id)
            return {"skipped": "not_found"}
        if task.status != "queued":
            logger.info("task %s status=%s, skip", task_id, task.status)
            return {"skipped": task.status}
        if task.attempts >= task.max_attempts:
            await finish_task(
                session,
                tid,
                status="failed",
                error_code=ErrorCode.MAX_ATTEMPTS_EXCEEDED,
                error_message=f"attempts {task.attempts} >= max {task.max_attempts}",
                progress=0,
            )
            return {"failed": ErrorCode.MAX_ATTEMPTS_EXCEEDED}
        org_id = task.org_id

    # 每 org 并发名额：数据库条件更新原子占用，多进程/多实例不会超卖
    async with sm() as session:
        acquired = await acquire_org_slot(session, org_id, settings.max_concurrency_per_org)
    if not acquired:
        # arq 的 Retry 会把同一个 job 延后重投；排队期间不计入 attempts
        raise Retry(defer=settings.admission_defer_seconds)

    try:
        async with sm() as session:
            task = await claim_task(session, tid)
        if task is None:
            return {"skipped": "not_queued"}  # 被取消或已被别的 worker 领走

        task_type = task.task_type
        payload = task.input_payload or {}
        handler = HANDLERS.get(task_type)
        if handler is None:
            async with sm() as session:
                await finish_task(
                    session, tid, status="failed",
                    error_code=ErrorCode.UNSUPPORTED_TASK_TYPE,
                    error_message=f"no handler for {task_type}",
                )
            return {"failed": ErrorCode.UNSUPPORTED_TASK_TYPE}

        async def report(progress: int) -> None:
            async with sm() as session:
                await update_progress(session, tid, progress)

        ctx_task = HandlerContext(
            task_id=tid,
            org_id=org_id,
            subject_type=task.subject_type,
            subject_id=task.subject_id,
            input=payload,
            progress=report,
            task_type=task_type,
        )
        llm = FakeLLM.from_input(payload)

        try:
            output = await asyncio.wait_for(
                handler(ctx_task, llm), timeout=settings.task_timeout_seconds
            )
        except (asyncio.TimeoutError, TimeoutError):
            async with sm() as session:
                await finish_task(
                    session, tid, status="failed",
                    error_code=ErrorCode.TIMEOUT,
                    error_message=f"exceeded {settings.task_timeout_seconds}s",
                )
            logger.warning("task %s TIMEOUT after %.1fs", task_id, settings.task_timeout_seconds)
            return {"failed": ErrorCode.TIMEOUT}
        except SAIError as exc:
            async with sm() as session:
                await finish_task(
                    session, tid, status="failed", error_code=exc.code, error_message=exc.message
                )
            return {"failed": exc.code}
        except Exception as exc:  # noqa: BLE001 —— 处理函数里的任何异常都不能把 worker 带下去
            logger.exception("task %s crashed", task_id)
            async with sm() as session:
                await finish_task(
                    session, tid, status="failed",
                    error_code=ErrorCode.INTERNAL_ERROR,
                    error_message=str(exc)[:500],
                )
            return {"failed": ErrorCode.INTERNAL_ERROR}

        level = review_level_for(task_type)
        final_status = "in_review" if level == "human" else "succeeded"
        async with sm() as session:
            await finish_task(session, tid, status=final_status, output=output, review_level=level)
        logger.info("task %s -> %s", task_id, final_status)
        return {"status": final_status}
    finally:
        async with sm() as session:
            await release_org_slot(session, org_id)


def build_worker(settings: Settings | None = None, *, burst: bool = False, max_jobs: int = 8) -> Worker:
    settings = settings or load_settings()
    sm = get_sessionmaker(settings)

    async def on_startup(ctx: dict) -> None:
        ctx["settings"] = settings
        ctx["sessionmaker"] = sm
        async with sm() as session:
            fixed = await reconcile_org_runtime(session)
        logger.info("worker up: org cap=%s timeout=%ss (reconciled %s rows)",
                    settings.max_concurrency_per_org, settings.task_timeout_seconds, fixed)

    async def on_shutdown(ctx: dict) -> None:
        logger.info("worker down")

    job_func = arq_func(
        run_sai_task,
        name="run_sai_task",
        timeout=settings.task_timeout_seconds + 30,
        # 名额排队的重投也算 arq 的 try，这里给足，真正的 attempts 由 sai_task.attempts 记
        max_tries=300,
        keep_result=0,
    )
    return Worker(
        functions=[job_func],
        redis_settings=redis_settings(settings),
        queue_name=settings.queue_name,
        burst=burst,
        max_jobs=max_jobs,
        poll_delay=0.1,
        handle_signals=False,
        on_startup=on_startup,
        on_shutdown=on_shutdown,
        keep_result=0,
        log_results=False,
        health_check_interval=60,
    )
