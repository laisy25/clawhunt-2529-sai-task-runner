"""重试（attempts 上限 3）与取消（仅 queued/running）。"""

from __future__ import annotations

from app.config import load_settings
from app.errors import ErrorCode
from app.service import cancel_task, finish_task
from app.models import SaiTask

from .helpers import ORG, USER_A, drain, enqueue_one, refresh

ORG_A = str(ORG)


async def test_retry_path_and_attempts_cap(session, client):
    task, _ = await enqueue_one(session, input={"company_name": "报错企业", "fake_llm": {"behavior": "error"}})
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert (fresh.status, fresh.attempts) == ("failed", 1)

    headers = {"X-User-Id": str(USER_A), "X-Org-Id": ORG_A}
    first = await client.post(f"/api/sai/tasks/{task.id}/retry", headers=headers)
    assert first.status_code == 200 and first.json()["status"] == "queued"

    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert (fresh.status, fresh.attempts) == ("failed", 2)

    second = await client.post(f"/api/sai/tasks/{task.id}/retry", headers=headers)
    assert second.status_code == 200
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert (fresh.status, fresh.attempts) == ("failed", 3)

    third = await client.post(f"/api/sai/tasks/{task.id}/retry", headers=headers)
    assert third.status_code == 409
    assert third.json()["code"] == ErrorCode.MAX_ATTEMPTS_EXCEEDED


async def test_retry_rejected_for_non_failed_task(session, client):
    task, _ = await enqueue_one(session)
    headers = {"X-User-Id": str(USER_A), "X-Org-Id": ORG_A}
    resp = await client.post(f"/api/sai/tasks/{task.id}/retry", headers=headers)
    assert resp.status_code == 409
    assert resp.json()["code"] == ErrorCode.INVALID_STATE


async def test_cancel_queued_task(session, client):
    task, _ = await enqueue_one(session)
    headers = {"X-User-Id": str(USER_A), "X-Org-Id": ORG_A}
    resp = await client.post(f"/api/sai/tasks/{task.id}/cancel", headers=headers)
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"

    again = await client.post(f"/api/sai/tasks/{task.id}/cancel", headers=headers)
    assert again.status_code == 409

    # 取消后 worker 不会把它再跑起来
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert fresh.status == "cancelled"


async def test_cancelled_queued_task_does_not_run(session):
    task, _ = await enqueue_one(session, input={"company_name": "取消企业"})
    await cancel_task(session, task.id)
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert fresh.status == "cancelled"
    assert fresh.attempts == 0


async def test_running_task_can_be_cancelled_and_result_is_discarded(session):
    """running 中取消：状态落 cancelled，处理函数的迟到结果不能覆盖它（finish_task 带守卫）。"""
    task, _ = await enqueue_one(session)
    sm = __import__("app.db", fromlist=["get_sessionmaker"]).get_sessionmaker(load_settings())
    async with sm() as s:
        claimed = await s.get(SaiTask, task.id)
        claimed.status = "running"
        await s.commit()

    async with sm() as s:
        cancelled = await cancel_task(s, task.id)
        assert cancelled.status == "cancelled"

    async with sm() as s:
        written = await finish_task(s, task.id, status="succeeded", output={"late": True})
    assert written is False, "已取消的任务不应被迟到的结果覆盖"

    fresh = await refresh(session, task.id)
    assert fresh.status == "cancelled"
    assert fresh.output_payload is None
