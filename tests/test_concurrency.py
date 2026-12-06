"""每 org 并发上限（SAI_MAX_CONCURRENCY_PER_ORG，默认 4）：超出排队，不超卖。"""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.config import load_settings
from app.handlers import HANDLERS
from app.service import acquire_org_slot, release_org_slot

from .helpers import ORG, drain, enqueue_one, refresh


async def test_slot_semaphore_is_atomic(session):
    assert await acquire_org_slot(session, ORG, 1) is True
    assert await acquire_org_slot(session, ORG, 1) is False, "上限 1 时不能拿到第二个名额"
    assert await release_org_slot(session, ORG) == 0
    assert await acquire_org_slot(session, ORG, 1) is True


async def test_default_cap_is_four(app_env):
    assert load_settings().max_concurrency_per_org == 4


async def test_org_cap_queue_excess_tasks(session, monkeypatch):
    """上限设成 1，入队 3 个任务：同时最多 1 个在处理，其余排队，最终都成功。"""
    monkeypatch.setenv("SAI_MAX_CONCURRENCY_PER_ORG", "1")
    settings = load_settings()
    assert settings.max_concurrency_per_org == 1

    peak = {"current": 0, "max": 0, "starts": 0}
    original = HANDLERS["lead_score"]

    async def probe(ctx, llm):
        peak["current"] += 1
        peak["starts"] += 1
        peak["max"] = max(peak["max"], peak["current"])
        try:
            return await original(ctx, llm)
        finally:
            peak["current"] -= 1

    monkeypatch.setitem(HANDLERS, "lead_score", probe)

    tasks = []
    for i in range(3):
        task, created = await enqueue_one(
            session, input={"company_name": f"企业{i}", "fake_llm": {"delay_seconds": 0.2}}
        )
        assert created
        tasks.append(task.id)

    await drain(settings, rounds=8, max_jobs=8)

    assert peak["max"] == 1, f"同 org 同时跑了 {peak['max']} 个任务，超过上限 1"
    assert peak["starts"] == 3, "三个任务都应最终被执行"
    for task_id in tasks:
        fresh = await refresh(session, task_id)
        assert fresh.status == "succeeded", fresh.error_code


async def test_org_cap_is_per_org_not_global(session, monkeypatch):
    """不同 org 各自有上限，互不阻塞。"""
    monkeypatch.setenv("SAI_MAX_CONCURRENCY_PER_ORG", "1")
    settings = load_settings()

    other_org = __import__("uuid").UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    peak = {"current": 0, "max": 0}
    original = HANDLERS["lead_score"]

    async def probe(ctx, llm):
        peak["current"] += 1
        peak["max"] = max(peak["max"], peak["current"])
        try:
            return await original(ctx, llm)
        finally:
            peak["current"] -= 1

    monkeypatch.setitem(HANDLERS, "lead_score", probe)

    await enqueue_one(session, input={"company_name": "甲 org 企业", "fake_llm": {"delay_seconds": 0.2}})
    await enqueue_one(
        session, org_id=other_org, input={"company_name": "乙 org 企业", "fake_llm": {"delay_seconds": 0.2}}
    )
    await drain(settings, rounds=6, max_jobs=8)
    assert peak["max"] == 2, f"两个 org 应能并行各跑一个，实际峰值 {peak['max']}"


async def test_running_counter_never_leaks(session):
    task, _ = await enqueue_one(session, input={"company_name": "计数企业"})
    await drain(rounds=2)
    running = await session.scalar(text("SELECT running FROM sai_org_runtime"))
    assert running == 0, f"任务结束后名额没有归还：{running}"
