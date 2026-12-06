"""S2-IAM 接口桩：身份、角色与数据范围。

本单不实现 IAM（那是 S2-IAM 的范围），只用请求头注入的最小主体模型，并把「主体级查看授权」
放在 sai_subject_grant 表里。合入真 IAM 时替换本文件的 load_principal / can_view 两处即可：
  1. load_principal：改为解析网关透传的 JWT，取 user_id / org_id / roles；
  2. can_view：改为调用 IAM 的 /authorize 接口（subject_type + subject_id + permission=view）。
其余代码（路由、任务表、worker）不需要改。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings
from .errors import NotFound
from .models import SaiSubjectGrant, SaiTask


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    roles: tuple[str, ...] = field(default_factory=tuple)

    def has_role(self, name: str) -> bool:
        return name in self.roles


async def can_view(session: AsyncSession, principal: Principal, task: SaiTask) -> bool:
    """可见性：同 org +（本人发起 或 对该主体有 view 授权）。

    严格按任务书「用户只能查询自己发起或有权查看其主体的任务」执行：
    不设任何角色旁路（否则请求头自报的角色就能读到别人发起的任务）。
    管理驾驶舱要看全量时，由 IAM 侧发放主体级授权或另开工单，不在本单放行。
    """
    if task.deleted_at is not None:
        return False
    if task.org_id != principal.org_id:
        return False
    if task.created_by is not None and task.created_by == principal.user_id:
        return True
    grant = await session.scalar(
        select(SaiSubjectGrant.id).where(
            SaiSubjectGrant.org_id == task.org_id,
            SaiSubjectGrant.subject_type == task.subject_type,
            SaiSubjectGrant.subject_id == task.subject_id,
            SaiSubjectGrant.user_id == principal.user_id,
            SaiSubjectGrant.permission == "view",
            SaiSubjectGrant.deleted_at.is_(None),
        )
    )
    return grant is not None


async def require_visible(session: AsyncSession, principal: Principal, task_id: uuid.UUID) -> SaiTask:
    """查不到和无权限一律 404：不泄露"这个 id 存在"。"""
    task = await session.get(SaiTask, task_id)
    if task is None or not await can_view(session, principal, task):
        raise NotFound()
    return task


def principal_from_headers(
    settings: Settings,
    *,
    user_id: str | None,
    org_id: str | None,
    site_id: str | None,
    roles: str | None,
) -> Principal:
    return Principal(
        user_id=uuid.UUID(user_id) if user_id else uuid.UUID(settings.admin_user_id),
        org_id=uuid.UUID(org_id) if org_id else uuid.UUID(settings.default_org_id),
        site_id=uuid.UUID(site_id) if site_id else uuid.UUID(settings.default_site_id),
        roles=tuple(r.strip() for r in (roles or "").split(",") if r.strip()),
    )
