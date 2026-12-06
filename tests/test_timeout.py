"""验收 2：用 FakeLLM 模拟超时（测试配置把时限缩短），任务最终为 failed、error_code=TIMEOUT。"""

from __future__ import annotations

import time

from app.config import load_settings
from app.errors import ErrorCode

from .helpers import drain, enqueue_one, refresh


async def test_shrunk_timeout_marks_task_failed_with_timeout_code(session, monkeypatch):
    monkeypatch.setenv("SAI_TASK_TIMEOUT_SECONDS", "0.3")
    settings = load_settings()
    assert settings.task_timeout_seconds == 0.3

    task, created = await enqueue_one(
        session,
        input={"company_name": "慢企业", "fake_llm": {"delay_seconds": 5}},
        settings=settings,
    )
    assert created

    started = time.monotonic()
    await drain(settings, rounds=2, max_jobs=2)
    elapsed = time.monotonic() - started

    fresh = await refresh(session, task.id)
    assert fresh.status == "failed"
    assert fresh.error_code == ErrorCode.TIMEOUT
    assert fresh.attempts == 1
    assert fresh.output_payload is None
    assert "0.3" in (fresh.error_message or "")
    # 没有被 FakeLLM 的 5 秒拖住：说明时限真的生效了
    assert elapsed < 4.0, f"超时没有生效，用了 {elapsed:.1f}s"


async def test_hanging_handler_is_bounded_by_task_timeout(session, monkeypatch):
    """behavior=hang 永不返回，同样必须被 wait_for 打断。"""
    monkeypatch.setenv("SAI_TASK_TIMEOUT_SECONDS", "0.2")
    settings = load_settings()
    task, _ = await enqueue_one(
        session, task_type="company_brief",
        input={"notes": "走访记录", "fake_llm": {"behavior": "hang"}},
        settings=settings,
    )
    await drain(settings, rounds=2, max_jobs=2)
    fresh = await refresh(session, task.id)
    assert (fresh.status, fresh.error_code) == ("failed", ErrorCode.TIMEOUT)


async def test_handler_error_is_recorded_without_marking_timeout(session):
    """非超时失败要落各自的错误码，别一律 TIMEOUT。"""
    task, _ = await enqueue_one(session, input={"company_name": "报错企业", "fake_llm": {"behavior": "error"}})
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert fresh.status == "failed"
    assert fresh.error_code == ErrorCode.HANDLER_ERROR


async def test_progress_reaches_100_on_success(session):
    task, _ = await enqueue_one(session, input={"company_name": "正常企业", "headcount": 300})
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert fresh.status == "succeeded"
    assert fresh.progress == 100
    assert fresh.output_payload and fresh.output_payload["score"] >= 55
    assert fresh.output_version == 1
    assert fresh.review_level == "auto"


async def test_review_required_task_lands_in_in_review(session):
    task, _ = await enqueue_one(
        session, task_type="outreach_draft", input={"company_name": "触达企业", "hook": "产业资源对接"}
    )
    await drain(rounds=2)
    fresh = await refresh(session, task.id)
    assert fresh.status == "in_review"
    assert fresh.review_level == "human"
    assert fresh.progress == 100
