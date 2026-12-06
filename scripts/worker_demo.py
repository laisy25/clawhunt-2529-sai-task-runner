"""演示用 worker 进程入口（仅本仓库的 http_demo/本地演示使用）。

本机没有 redis-server，演示用 fakeredis 的 RESP 端口顶替。fakeredis 不实现 INFO，
而 arq 的 Worker.main 启动时会用 INFO 打一行统计日志——线上真 Redis 有这个命令，
所以这里只在演示包装里跳过那行日志，app/worker.py 本身不含任何测试专用代码。
"""

from __future__ import annotations

import logging
import os
import sys

import arq.worker as arq_worker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


async def _skip_redis_info(pool, log):  # noqa: ARG001
    return None


def main() -> None:
    arq_worker.log_redis_info = _skip_redis_info
    level = logging.DEBUG if os.environ.get("SAI_DEBUG") else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from app.worker_main import main as worker_main

    worker_main()


if __name__ == "__main__":
    main()
