"""测试基座：真 PostgreSQL 16 + 真迁移 + RESP 协议假 Redis（本机没有 redis-server）。

为什么要假 Redis：这台机器上没有任何 redis/valkey 可执行文件，也不允许装系统软件。
fakeredis 的 TcpFakeServer 在 127.0.0.1 上开一个真正的 RESP 端口，arq 与 redis-py 走的是
和线上完全一样的 TCP 客户端路径（不是内存 mock）；线上把 SAI_REDIS_URL 指向真 Redis 即可。
唯一的差异是 fakeredis 不实现 INFO，arq 启动时的日志自检（log_redis_info）要跳过——
只在本测试基座里跳，生产 worker 不动。
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import threading
import uuid

import pytest
import pytest_asyncio

# Windows 默认的 ProactorEventLoop 不能跑 psycopg 异步连接（psycopg 明确要求 Selector）。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

PG_HOST = os.environ.get("SAI_TEST_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("SAI_TEST_PG_PORT", "55840"))
PG_USER = os.environ.get("SAI_TEST_PG_USER", "postgres")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _admin_conn(dbname: str = "postgres"):
    import psycopg

    return psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, dbname=dbname, autocommit=True)


@pytest.fixture(scope="session")
def pg_database():
    dbname = f"sai2529_test_{uuid.uuid4().hex[:8]}"
    with _admin_conn() as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    url = f"postgresql+psycopg://{PG_USER}@{PG_HOST}:{PG_PORT}/{dbname}"
    os.environ["SAI_DATABASE_URL"] = url

    from alembic import command
    from alembic.config import Config

    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    command.upgrade(cfg, "head")
    try:
        yield url
    finally:
        with _admin_conn() as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')


@pytest.fixture(scope="session")
def fake_redis():
    from fakeredis import TcpFakeServer

    port = _free_port()
    server = TcpFakeServer(("127.0.0.1", port), server_type="redis")
    # socketserver 默认给每条连接起一个非 daemon 执行线程：worker/连接池的 keep-alive 连接
    # 会让这些线程活到进程退出，pytest 跑完就退不出去。改成 daemon，收尾时也不阻塞。
    server.daemon_threads = True
    server.block_on_close = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"redis://127.0.0.1:{port}/0"
    os.environ["SAI_REDIS_URL"] = url

    import arq.worker as arq_worker

    async def _skip_redis_info(pool, log):  # fakeredis 没有 INFO 命令
        return None

    original = arq_worker.log_redis_info
    arq_worker.log_redis_info = _skip_redis_info
    try:
        yield url
    finally:
        arq_worker.log_redis_info = original
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.fixture(scope="session", autouse=True)
def app_env(pg_database, fake_redis):
    os.environ.update(
        {
            "SAI_MAX_CONCURRENCY_PER_ORG": "4",
            "SAI_TASK_TIMEOUT_SECONDS": "5",
            "SAI_ADMISSION_DEFER_SECONDS": "0.2",
            "SAI_MAX_ATTEMPTS": "3",
            "SAI_PROGRESS_FLUSH_SECONDS": "0.05",
            "SAI_DEFAULT_ORG_ID": "11111111-1111-1111-1111-111111111111",
            "SAI_DEFAULT_SITE_ID": "22222222-2222-2222-2222-222222222222",
            "SAI_ADMIN_USER_ID": "33333333-3333-3333-3333-333333333333",
        }
    )
    yield os.environ


@pytest.fixture(autouse=True)
def clean_state(app_env, monkeypatch):
    """每个用例从空表、空队列、默认并发上限开始。"""
    import psycopg
    import redis as sync_redis

    yield
    dsn = os.environ["SAI_DATABASE_URL"].replace("+psycopg", "")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("TRUNCATE sai_task, sai_task_event, sai_org_runtime, sai_subject_grant CASCADE")
    client = sync_redis.Redis.from_url(os.environ["SAI_REDIS_URL"])
    client.flushall()
    client.close()


@pytest_asyncio.fixture
async def session():
    from app.config import load_settings
    from app.db import get_sessionmaker

    sm = get_sessionmaker(load_settings())
    async with sm() as s:
        yield s


@pytest_asyncio.fixture
async def client(app_env):
    import httpx

    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
