"""Redis 队列（arq）：入队、幂等键、连接池。

为什么选 arq 不选 RQ：
1. 工作台后端是 asyncio（FastAPI + SQLAlchemy 异步），arq 的 worker 就是 asyncio 原生，
   处理函数里可以直接 await 模型网关/数据库连接池；RQ 是同步 worker，接异步栈要额外套线程或 anyio。
2. arq 的 job_id 天然唯一、支持 _defer_by 延迟重投，正好给"每 org 并发上限超出就排队"用。
3. arq 只用 Redis 的 zset/hash，不引入额外进程模型，运维面小。
"""

from __future__ import annotations

import uuid

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from .config import Settings, load_settings

_pool: ArqRedis | None = None
_pool_dsn: str | None = None


def redis_settings(settings: Settings | None = None) -> RedisSettings:
    settings = settings or load_settings()
    return RedisSettings.from_dsn(settings.redis_url)


async def get_pool(settings: Settings | None = None) -> ArqRedis:
    global _pool, _pool_dsn
    settings = settings or load_settings()
    if _pool is None or _pool_dsn != settings.redis_url:
        _pool = await create_pool(redis_settings(settings))
        _pool_dsn = settings.redis_url
    return _pool


async def close_pool() -> None:
    global _pool, _pool_dsn
    if _pool is not None:
        await _pool.aclose()
    _pool = None
    _pool_dsn = None


def job_id_for(task_id: uuid.UUID | str) -> str:
    """一个任务在 Redis 里只有一个 job：重投用同一个 job_id，队列里不会出现两份。"""
    return f"sai:task:{task_id}"


async def push_task(task_id: uuid.UUID | str, settings: Settings | None = None) -> bool:
    """把任务丢进队列。返回 True 表示本次真的写入了队列（False = 同 job_id 已在队列里）。"""
    settings = settings or load_settings()
    pool = await get_pool(settings)
    job = await pool.enqueue_job(
        "run_sai_task",
        str(task_id),
        _job_id=job_id_for(task_id),
        _queue_name=settings.queue_name,
        _job_timeout=settings.task_timeout_seconds + 30,
    )
    return job is not None


async def queue_depth(settings: Settings | None = None) -> int:
    settings = settings or load_settings()
    pool = await get_pool(settings)
    return int(await pool.zcard(settings.queue_name))
