"""HTTP 服务入口：python -m app.serve [--host 127.0.0.1] [--port 8000]

为什么不直接 `uvicorn app.main:app`：Windows 上 psycopg 的异步连接明确不支持
ProactorEventLoop（Python 3.8 起的默认策略），而 uvicorn 自己建循环时用的就是它。
这个入口先把策略换成 SelectorEventLoop 再启动 uvicorn；Linux/容器里无差异，可继续用
`uvicorn app.main:app --host 0.0.0.0 --port 8000`。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import warnings


def _prepare_event_loop_policy() -> None:
    if sys.platform == "win32":
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="招商 AI 任务执行器 HTTP 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    _prepare_event_loop_policy()
    import uvicorn

    # 不走 uvicorn.run()：它在 win32 上硬编码 ProactorEventLoop（uvicorn.loops.asyncio），
    # 用自己的循环跑 Server.serve() 才能保证 psycopg 异步可用。
    config = uvicorn.Config(
        "app.main:app", host=args.host, port=args.port, log_level=args.log_level, loop="asyncio"
    )
    server = uvicorn.Server(config)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(server.serve())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
