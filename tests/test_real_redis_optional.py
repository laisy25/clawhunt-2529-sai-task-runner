"""真 Redis 冒烟测试（可选）：设置 SAI_REAL_REDIS_URL 时才会跑。

交付机没有 redis-server，日常 `python -m pytest` 会把本文件标成 skipped。
在有真 Redis 的环境（CI / 客户机房）跑：

    export SAI_REAL_REDIS_URL="redis://127.0.0.1:6379/15"
    python -m pytest tests/test_real_redis_optional.py -v

它只验证「arq 队列语义在真 Redis 上可用」这一层：入队、同一 job_id 不重复入队、队列深度；
任务状态机、幂等、并发名额由其余用例在真 PostgreSQL 上覆盖。
"""

from __future__ import annotations

import os
import uuid

import pytest

REAL_REDIS = os.environ.get("SAI_REAL_REDIS_URL")

pytestmark = pytest.mark.skipif(
    not REAL_REDIS, reason="未设置 SAI_REAL_REDIS_URL（本机无 redis-server），跳过真 Redis 冒烟"
)


async def test_queue_works_against_real_redis(app_env, monkeypatch):
    from app.queue import close_pool, push_task, queue_depth

    monkeypatch.setenv("SAI_REDIS_URL", REAL_REDIS)
    await close_pool()
    task_id = uuid.uuid4()
    try:
        assert await push_task(task_id) is True
        assert await queue_depth() >= 1
        # 同一个 task_id 重复入队不会在队列里出现第二份
        assert await push_task(task_id) is False
    finally:
        await close_pool()
