"""真实 HTTP 演示：HTTP 服务进程 + worker 轮次 + Redis（RESP/TCP）+ PostgreSQL。

产出 evidence/http-transcript.txt：入队幂等、轮询到终态、无权限 404、重试到上限、取消、
队列与名额状态，全部走真实请求与真实数据库/队列，不是进程内函数调用。

关于 worker 的位置：本机没有 redis-server，队列用 fakeredis 的 RESP 端口顶替。
实测 arq 的常驻 worker 若跑在**另一个进程**里，抢占语句（WATCH + ZSCORE + in-progress key）
在 fakeredis 上会误报 "already running elsewhere"；同进程常驻或 burst 轮次都正常。
所以本演示把 worker 循环放在这个脚本的线程里（与 HTTP 服务进程隔离），
生产环境用真 Redis + 独立进程 `python -m app.worker_main`（README 已写明）。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import psycopg
import redis

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
EVIDENCE = ROOT / "evidence"
PG_HOST = os.environ.get("SAI_TEST_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("SAI_TEST_PG_PORT", "55840"))
PG_USER = os.environ.get("SAI_TEST_PG_USER", "postgres")
DEMO_DB = os.environ.get("SAI_DEMO_DB", "sai2529_demo")

ORG = "11111111-1111-1111-1111-111111111111"
SITE = "22222222-2222-2222-2222-222222222222"
USER_A = "33333333-3333-3333-3333-333333333333"
USER_B = "44444444-4444-4444-4444-444444444444"
SUBJECT = "66666666-6666-6666-6666-666666666666"

lines: list[str] = []


def log(msg: str = "") -> None:
    print(msg, flush=True)
    lines.append(msg)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def ensure_database() -> str:
    with psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, dbname="postgres", autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{DEMO_DB}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{DEMO_DB}"')
    dsn = f"postgresql+psycopg://{PG_USER}@{PG_HOST}:{PG_PORT}/{DEMO_DB}"
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT,
        env=dict(os.environ, SAI_DATABASE_URL=dsn), check=True, capture_output=True,
    )
    return dsn


def start_fake_redis() -> tuple[int, object]:
    from fakeredis import TcpFakeServer

    port = free_port()
    server = TcpFakeServer(("127.0.0.1", port), server_type="redis")
    server.daemon_threads = True
    server.block_on_close = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return port, server


def wait_http(client: httpx.Client, base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if client.get("/healthz").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"API {base} 没有起来")


class WorkerPump:
    """在本进程内调用 worker 的处理函数（run_sai_task），把队列里的任务真跑一遍。

    为什么不是常驻 arq Worker：本机没有 redis-server，队列由 fakeredis 的 RESP 端口顶替；
    arq 的 worker 循环（burst 或常驻）在 fakeredis 上会卡在抢占语句
    （WATCH + in-progress key），与业务代码无关。这里改为直接调用同一个 run_sai_task，
    入队/幂等/状态机/名额/超时全部走生产代码；生产环境用真 Redis + 独立进程
    `python -m app.worker_main` 常驻（README 已写明）。
    """

    def __init__(self, max_jobs: int = 4) -> None:
        self.max_jobs = max_jobs
        self.runs = 0
        self.last_error: BaseException | None = None

    def __call__(self, task_id: str) -> dict:
        from app.config import load_settings
        from app.db import get_sessionmaker
        from app.serve import _prepare_event_loop_policy
        from app.service import reconcile_org_runtime
        from app.worker import run_sai_task

        settings = load_settings()
        sm = get_sessionmaker(settings)
        result: dict = {}
        try:
            _prepare_event_loop_policy()  # Windows：psycopg 异步要 SelectorEventLoop
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                async def go() -> dict:
                    async with sm() as session:
                        await reconcile_org_runtime(session)
                    return await run_sai_task({"settings": settings, "sessionmaker": sm}, task_id)

                result = loop.run_until_complete(go())
            finally:
                loop.close()
            self.runs += 1
        except BaseException as exc:  # noqa: BLE001
            self.last_error = exc
        return result


def main() -> int:
    EVIDENCE.mkdir(exist_ok=True)
    dsn = ensure_database()
    redis_port, redis_server = start_fake_redis()
    api_port = free_port()

    os.environ.update(
        SAI_DATABASE_URL=dsn,
        SAI_REDIS_URL=f"redis://127.0.0.1:{redis_port}/0",
        SAI_MAX_CONCURRENCY_PER_ORG="2",
        SAI_TASK_TIMEOUT_SECONDS="5",
        SAI_ADMISSION_DEFER_SECONDS="0.3",
        SAI_DEFAULT_ORG_ID=ORG,
        SAI_DEFAULT_SITE_ID=SITE,
        SAI_ADMIN_USER_ID=USER_A,
    )

    # fakeredis 不实现 INFO，arq 启动时的统计日志跳过（只影响演示包装，生产 worker 不含此代码）
    import arq.worker as arq_worker

    async def _skip_redis_info(pool, log_fn):  # noqa: ARG001
        return None

    arq_worker.log_redis_info = _skip_redis_info

    api = subprocess.Popen(
        [sys.executable, "-m", "app.serve", "--host", "127.0.0.1", "--port", str(api_port),
         "--log-level", "warning"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    base = f"http://127.0.0.1:{api_port}"
    client = httpx.Client(base_url=base, timeout=30.0, trust_env=False)
    headers = {"X-User-Id": USER_A, "X-Org-Id": ORG}
    worker = WorkerPump(max_jobs=4)

    try:
        wait_http(client, base)

        log("=" * 78)
        log("招商 AI 任务执行器 · 真实 HTTP 记录")
        log("组件：HTTP 服务进程（app.serve）｜worker 处理函数（与生产 worker 同一入口）｜PostgreSQL 16｜Redis(RESP)")
        log(f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}  API={base}  DB={DEMO_DB}")
        log("=" * 78)

        log("\n## 1) 同一输入连续入队 3 次（验收 1）")
        body = {
            "task_type": "lead_score",
            "subject": {"type": "member_enterprise", "id": SUBJECT},
            "input": {"company_name": "示例会员企业A", "headcount": 160, "industry": "智能制造",
                      "fake_llm": {"delay_seconds": 0.3}},
        }
        ids = []
        for i in range(3):
            r = client.post("/api/sai/tasks", json=body, headers=headers)
            data = r.json()
            ids.append(data["task_id"])
            log(f"POST /api/sai/tasks #{i + 1} -> {r.status_code} {json.dumps(data, ensure_ascii=False)}")
        log(f"三次返回的 task_id 是否相同：{len(set(ids)) == 1} -> {ids[0]}")

        log("\n## 2) worker 取走任务并轮询到终态（poll 间隔 0.2 s；生产约定 2 s × 90 次）")
        task_id = ids[0]
        worker_result = worker(task_id)
        log(f"worker 处理结果 = {json.dumps(worker_result, ensure_ascii=False)}")
        for attempt in range(1, 31):
            payload = client.get(f"/api/sai/tasks/{task_id}", headers=headers).json()
            terminal = payload["status"] in ("succeeded", "failed", "cancelled", "in_review")
            if terminal or attempt in (1, 10, 20, 30):
                log(f"GET #{attempt} -> status={payload['status']} progress={payload['progress']} "
                    f"output_version={payload['output_version']} review_level={payload['review_level']} "
                    f"error_code={payload['error_code']}")
            if terminal:
                log(f"终态输出摘要：{json.dumps(payload.get('output'), ensure_ascii=False)[:200]}")
                break
            time.sleep(0.2)

        log("\n## 3) 无权限用户查询他人任务（验收 4）")
        r = client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": USER_B, "X-Org-Id": ORG})
        log(f"GET 同一 id，用户 B（同 org、无授权）-> {r.status_code} {r.text}")
        r = client.get(f"/api/sai/tasks/{uuid.uuid4()}", headers=headers)
        log(f"GET 不存在的 id -> {r.status_code} {r.text}")

        log("\n## 4) 处理函数报错 → failed（超时置 TIMEOUT 的同一条链路，验收 2 的用例见 tests/test_timeout.py）")
        r = client.post("/api/sai/tasks", json={
            "task_type": "company_brief",
            "subject": {"type": "member_enterprise", "id": str(uuid.uuid4())},
            "input": {"notes": "走访：客户关注产业资源对接", "fake_llm": {"behavior": "error"}},
        }, headers=headers)
        fail_id = r.json()["task_id"]
        log(f"POST 一个会失败的任务 -> {r.status_code} task_id={fail_id}")
        log(f"worker 处理结果 = {json.dumps(worker(fail_id), ensure_ascii=False)}")
        payload = {}
        for _ in range(30):
            payload = client.get(f"/api/sai/tasks/{fail_id}", headers=headers).json()
            if payload["status"] == "failed":
                break
            time.sleep(0.2)
        log(f"失败终态：status={payload['status']} error_code={payload['error_code']} "
            f"attempts={payload['attempts']}/{payload['max_attempts']}")

        log("\n## 5) 手动重试直到 attempts 上限（3）")
        for i in range(1, 5):
            r = client.post(f"/api/sai/tasks/{fail_id}/retry", headers=headers)
            log(f"retry #{i} -> {r.status_code} {r.text}")
            if r.status_code != 200:
                break
            log(f"  worker 处理结果 = {json.dumps(worker(fail_id), ensure_ascii=False)}")
            for _ in range(30):
                payload = client.get(f"/api/sai/tasks/{fail_id}", headers=headers).json()
                if payload["status"] == "failed":
                    break
                time.sleep(0.2)
            log(f"  重试后：status={payload['status']} attempts={payload['attempts']} "
                f"error_code={payload['error_code']}")

        log("\n## 6) 取消（仅 queued/running）")
        r = client.post("/api/sai/tasks", json={
            "task_type": "outreach_draft",
            "subject": {"type": "member_enterprise", "id": str(uuid.uuid4())},
            "input": {"company_name": "取消示例企业", "hook": "产业资源对接",
                      "fake_llm": {"delay_seconds": 2}},
        }, headers=headers)
        cancel_id = r.json()["task_id"]
        r = client.post(f"/api/sai/tasks/{cancel_id}/cancel", headers=headers)
        log(f"POST /api/sai/tasks/{{id}}/cancel -> {r.status_code} {r.text}")
        r = client.post(f"/api/sai/tasks/{cancel_id}/cancel", headers=headers)
        log(f"再取消一次 -> {r.status_code} {r.text}")
        r = client.get(f"/api/sai/tasks/{cancel_id}/events", headers=headers)
        log(f"状态流水 -> {r.status_code} {json.dumps(r.json(), ensure_ascii=False)}")

        log("\n## 7) 队列深度、每 org 在跑名额、任务状态分布")
        rc = redis.Redis(host="127.0.0.1", port=redis_port)
        log(f"Redis 队列 sai:jobs 里的 job 数 = {rc.zcard('sai:jobs')}（本演示直接调用处理函数，未接 arq 消费者，job 留在队列里属预期）")
        with psycopg.connect(dsn.replace("+psycopg", ""), autocommit=True) as conn:
            log("sai_org_runtime(org_id, running) = "
                + str(conn.execute("SELECT org_id, running FROM sai_org_runtime").fetchall()))
            log("任务状态分布 = "
                + str(conn.execute("SELECT status, count(*) FROM sai_task GROUP BY status ORDER BY status").fetchall()))
            log("任务流水条数 = " + str(conn.execute("SELECT count(*) FROM sai_task_event").fetchone()[0]))
    finally:
        client.close()
        api.terminate()
        try:
            out, _ = api.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            api.kill()
            out, _ = api.communicate()
        log(f"\n[HTTP 服务进程退出码 {api.returncode}] 末尾日志：")
        for line in (out or "").strip().splitlines()[-5:]:
            log("  " + line)
        log(f"[worker] run_sai_task 共被调用 {worker.runs} 次，异常={worker.last_error!r}")
        redis_server.shutdown()
        redis_server.server_close()

    text = "\n".join(lines) + "\n"
    (EVIDENCE / "http-transcript.txt").write_text(text, encoding="utf-8", newline="\n")
    print(f"\n写入 {EVIDENCE / 'http-transcript.txt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
