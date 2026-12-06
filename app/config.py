"""配置：一律从环境变量读取，代码里不放任何密钥或 DSN。"""

from __future__ import annotations

import os
from dataclasses import dataclass

ENV_PREFIX = "SAI_"


def _env(name: str, default: str) -> str:
    return os.environ.get(ENV_PREFIX + name, default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(ENV_PREFIX + name)
    return default if raw is None or raw == "" else int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(ENV_PREFIX + name)
    return default if raw is None or raw == "" else float(raw)


@dataclass(frozen=True)
class Settings:
    """运行期配置。tests 通过环境变量覆盖即可（每次调用 load_settings 重新读）。"""

    database_url: str
    redis_url: str
    max_concurrency_per_org: int
    task_timeout_seconds: float
    admission_defer_seconds: float
    max_attempts: int
    queue_name: str
    default_org_id: str
    default_site_id: str
    admin_user_id: str
    progress_flush_seconds: float
    # 前端轮询约定（接口也回给前端，避免两端各写一份常量）
    poll_interval_ms: int = 2000
    poll_max_attempts: int = 90
    poll_timeout_message: str = "仍在处理，可稍后在任务列表查看"

    @property
    def sync_database_url(self) -> str:
        return self.database_url.replace("+psycopg", "")


def load_settings() -> Settings:
    return Settings(
        database_url=_env("DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55840/sai2529"),
        redis_url=_env("REDIS_URL", "redis://127.0.0.1:6390/0"),
        max_concurrency_per_org=_env_int("MAX_CONCURRENCY_PER_ORG", 4),
        task_timeout_seconds=_env_float("TASK_TIMEOUT_SECONDS", 180.0),
        admission_defer_seconds=_env_float("ADMISSION_DEFER_SECONDS", 1.0),
        max_attempts=_env_int("MAX_ATTEMPTS", 3),
        queue_name=_env("QUEUE_NAME", "sai:jobs"),
        default_org_id=_env("DEFAULT_ORG_ID", "11111111-1111-1111-1111-111111111111"),
        default_site_id=_env("DEFAULT_SITE_ID", "22222222-2222-2222-2222-222222222222"),
        admin_user_id=_env("ADMIN_USER_ID", "33333333-3333-3333-3333-333333333333"),
        progress_flush_seconds=_env_float("PROGRESS_FLUSH_SECONDS", 0.25),
    )
