"""worker 进程入口：python -m app.worker_main

Windows 上 psycopg 异步需要 SelectorEventLoop（见 app/serve.py 的说明），
worker 也自己建循环，避免落到 uvicorn/asyncio 默认的 ProactorEventLoop。
"""

from __future__ import annotations

import asyncio
import logging

from .config import load_settings
from .serve import _prepare_event_loop_policy
from .worker import build_worker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    _prepare_event_loop_policy()
    settings = load_settings()
    worker = build_worker(settings)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(worker.main())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
