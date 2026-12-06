"""一条命令重跑全部证据：pytest、前端单测、库结构、真实 HTTP 记录。

用法：
  python scripts/collect_evidence.py

前置：
  - 本机 PostgreSQL 16 已启动（默认 127.0.0.1:55840，可用 SAI_TEST_PG_PORT 覆盖）
  - web/ 下已 npm install（跑前端用例需要）
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"
PG_HOST = os.environ.get("SAI_TEST_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("SAI_TEST_PG_PORT", "55840"))
PG_USER = os.environ.get("SAI_TEST_PG_USER", "postgres")
PG_BIN = Path(os.environ.get(
    "SAI_PG_BIN",
    r"C:\Users\36315\Documents\deepseek-harness\default-workspace\_pg\ext\pgsql\bin",
))

results: list[str] = []


def say(msg: str) -> None:
    print(msg, flush=True)
    results.append(msg)


def run(cmd: list[str], *, cwd: Path = ROOT, env: dict | None = None, timeout: int = 600) -> tuple[int, str]:
    proc = subprocess.run(
        cmd, cwd=str(cwd), env=env or dict(os.environ), capture_output=True, text=True,
        timeout=timeout, encoding="utf-8", errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def write(name: str, text: str) -> Path:
    EVIDENCE.mkdir(exist_ok=True)
    path = EVIDENCE / name
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8", newline="\n")
    say(f"  -> evidence/{name} ({len(text.splitlines())} 行)")
    return path


def env_versions() -> None:
    import alembic
    import arq
    import fakeredis
    import fastapi
    import pytest
    import redis
    import sqlalchemy

    lines = [
        "# 运行环境（本机实测）",
        f"采集时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"python: {sys.version.split()[0]}  {platform.platform()}",
        f"postgresql: {pg_version()}  (127.0.0.1:{PG_PORT})",
        "redis-server: 本机无（队列用 arq + RESP 协议 fake server 验证，生产读 SAI_REDIS_URL）",
        f"fastapi: {fastapi.__version__}",
        f"sqlalchemy: {sqlalchemy.__version__}",
        f"alembic: {alembic.__version__}",
        f"arq: {arq.VERSION}",
        f"redis-py: {redis.__version__}",
        f"fakeredis: {fakeredis.__version__}",
        f"pytest: {pytest.__version__}",
        "node: " + (run(["node", "-v"])[1].strip() or "n/a"),
    ]
    write("env.txt", "\n".join(lines))


def pg_version() -> str:
    try:
        with psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, dbname="postgres") as conn:
            return conn.execute("SELECT version()").fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        return f"unavailable ({exc})"


def schema_evidence() -> None:
    dbname = f"sai2529_schema_{uuid.uuid4().hex[:6]}"
    with psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, dbname="postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    dsn = f"postgresql+psycopg://{PG_USER}@{PG_HOST}:{PG_PORT}/{dbname}"
    env = dict(os.environ, SAI_DATABASE_URL=dsn)
    try:
        code, out = run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env)
        say(f"  alembic upgrade head: exit={code}")
        if code != 0:
            write("alembic-upgrade.txt", out)
            return
        pg_dump = PG_BIN / "pg_dump.exe"
        if pg_dump.exists():
            dump_env = dict(env, PGPASSWORD="")
            proc = subprocess.run(
                [str(pg_dump), "-h", PG_HOST, "-p", str(PG_PORT), "-U", PG_USER, "--schema-only",
                 "--no-owner", "--no-privileges", dbname],
                capture_output=True, text=True, env=dump_env, encoding="utf-8", errors="replace",
            )
            ddl = proc.stdout or ""
        else:  # 没有 pg_dump 就退化成目录查询
            with psycopg.connect(dsn.replace("+psycopg", ""), autocommit=True) as conn:
                ddl = "\n".join(
                    str(r[0]) for r in conn.execute(
                        "SELECT indexdef FROM pg_indexes WHERE schemaname='public' UNION ALL "
                        "SELECT conname || ': ' || pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE connamespace='public'::regnamespace"
                    ).fetchall()
                )
        write("pg-ddl.sql", ddl)
        write("pg-version.txt", pg_version())
        # 迁移可回滚（downgrade 到 base 再 upgrade 一次）
        code2, out2 = run([sys.executable, "-m", "alembic", "downgrade", "base"], env=env)
        code3, out3 = run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env)
        say(f"  alembic downgrade base: exit={code2}；再 upgrade head: exit={code3}")
    finally:
        with psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, dbname="postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')


def backend_tests() -> None:
    env = dict(os.environ, SAI_TEST_PG_PORT=str(PG_PORT), PYTHONUNBUFFERED="1")
    code, out = run([sys.executable, "-m", "pytest"], env=env)
    write("tests.txt", out)
    say(f"  python -m pytest -> exit={code}；末行：{out.strip().splitlines()[-1] if out.strip() else '空'}")
    if code != 0:
        raise SystemExit("后端用例未过，先修再采证")


def frontend_tests() -> None:
    web = ROOT / "web"
    bin_dir = web / "node_modules" / ".bin"
    vitest = bin_dir / ("vitest.cmd" if os.name == "nt" else "vitest")
    tsc = bin_dir / ("tsc.cmd" if os.name == "nt" else "tsc")
    if not vitest.exists():
        say("  跳过前端用例：web/node_modules 不存在（需在 web/ 下 npm install）")
        return
    code, out = run([str(vitest), "run"], cwd=web, timeout=300)
    write("frontend-tests.txt", out)
    say(f"  vitest run -> exit={code}")
    if tsc.exists():
        code2, out2 = run([str(tsc), "--noEmit"], cwd=web, timeout=300)
        write("frontend-typecheck.txt", (out2.strip() or "tsc --noEmit: 无错误"))
        say(f"  tsc --noEmit -> exit={code2}")


def http_demo() -> None:
    env = dict(os.environ, SAI_TEST_PG_PORT=str(PG_PORT), PYTHONUNBUFFERED="1")
    code, out = run([sys.executable, "scripts/http_demo.py"], env=env, timeout=600)
    if code != 0:
        write("http-demo-failure.txt", out)
        say(f"  真实 HTTP 记录失败 exit={code}，详见 evidence/http-demo-failure.txt")
        return
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
    say("  scripts/http_demo.py -> exit=0；" + " / ".join(tail))


def main() -> int:
    say("=" * 70)
    say("采证开始")
    say("=" * 70)
    say("[1/5] 环境版本")
    env_versions()
    say("[2/5] 库结构（真迁移 + pg_dump）")
    schema_evidence()
    say("[3/5] 后端用例")
    backend_tests()
    say("[4/5] 前端用例与类型检查")
    frontend_tests()
    say("[5/5] 真实 HTTP 记录")
    http_demo()
    write("collect-log.txt", "\n".join(results))
    print("\n采证完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
