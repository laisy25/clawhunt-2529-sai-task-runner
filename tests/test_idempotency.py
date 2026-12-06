"""验收 1：同一输入连续入队 3 次只生成 1 个任务，3 次返回的 task_id 相同。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from app.config import load_settings
from app.db import get_sessionmaker
from app.models import SaiTask
from app.service import enqueue, find_active_by_hash, canonical_input_hash

from .helpers import ORG, SITE, SUBJECT, USER_A, drain, enqueue_one, refresh

PAYLOAD = {"company_name": "示例会员企业", "headcount": 120, "industry": "智能制造"}


async def test_three_enqueues_same_input_return_same_task_id(session):
    ids, created_flags = [], []
    for _ in range(3):
        task, created = await enqueue_one(session, input=dict(PAYLOAD))
        ids.append(task.id)
        created_flags.append(created)

    assert len(set(ids)) == 1, f"三次入队拿到了不同的 task_id: {ids}"
    assert created_flags == [True, False, False]
    total = await session.scalar(select(func.count()).select_from(SaiTask))
    assert total == 1, "同输入只应落一条任务"

    # 第三次之后任务已被 worker 跑完（终态），幂等键释放，再入队才是新任务
    await drain()
    again, created_again = await enqueue_one(session, input=dict(PAYLOAD))
    assert created_again is True
    assert again.id != ids[0]


async def test_concurrent_enqueue_from_three_sessions_creates_one_task(app_env):
    """三条并发请求同时插入：部分唯一索引 uq_sai_task_active_input 兜底，只有一个胜出。"""
    settings = load_settings()
    sm = get_sessionmaker(settings)

    async def fire():
        async with sm() as s:
            task, created = await enqueue_one(s, input={"company_name": "并发企业", "headcount": 88})
            return task.id, created

    results = await asyncio.gather(fire(), fire(), fire())
    ids = {r[0] for r in results}
    assert len(ids) == 1, f"并发入队产生了多个 task_id: {ids}"
    assert sum(1 for r in results if r[1]) == 1, "只应有一个请求自认为创建成功"

    async with sm() as s:
        total = await s.scalar(select(func.count()).select_from(SaiTask))
    assert total == 1


async def test_different_input_or_task_type_creates_separate_tasks(session):
    first, _ = await enqueue_one(session, input={"company_name": "甲企业"})
    second, _ = await enqueue_one(session, input={"company_name": "乙企业"})
    third, _ = await enqueue_one(
        session, task_type="company_brief", input={"company_name": "甲企业"}
    )
    assert len({first.id, second.id, third.id}) == 3


async def test_idempotency_key_covers_task_type_and_subject(session):
    """同一段文本、不同主体 → 两个任务，不会被误顶掉。"""
    a, _ = await enqueue_one(session, input={"notes": "走访记录"}, subject_id=SUBJECT)
    b, _ = await enqueue_one(
        session, input={"notes": "走访记录"}, subject_id=uuid.uuid4()
    )
    assert a.id != b.id


async def test_input_hash_is_stable_and_payload_order_insensitive(session):
    one = canonical_input_hash("lead_score", "member_enterprise", SUBJECT, {"a": 1, "b": 2})
    two = canonical_input_hash("lead_score", "member_enterprise", SUBJECT, {"b": 2, "a": 1})
    assert one == two and len(one) == 64


async def test_no_duplicate_enqueue_while_running(session):
    task, created = await enqueue_one(
        session, input={"company_name": "慢企业", "fake_llm": {"delay_seconds": 0.6}}
    )
    assert created
    replay, created2 = await enqueue_one(
        session, input={"company_name": "慢企业", "fake_llm": {"delay_seconds": 0.6}}
    )
    assert (replay.id, created2) == (task.id, False)
    # 队列里也只有一个 job
    from app.queue import queue_depth

    assert await queue_depth() == 1
