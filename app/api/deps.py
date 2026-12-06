"""FastAPI 依赖：数据库会话与当前主体。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from fastapi import Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings, load_settings
from ..db import get_sessionmaker
from ..iam import Principal, principal_from_headers


def settings_dep() -> Settings:
    return load_settings()


async def db_session(settings: Settings = Depends(settings_dep)) -> AsyncIterator[AsyncSession]:
    sm = get_sessionmaker(settings)
    async with sm() as session:
        yield session


async def current_principal(
    settings: Settings = Depends(settings_dep),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_site_id: str | None = Header(default=None, alias="X-Site-Id"),
    x_roles: str | None = Header(default=None, alias="X-Roles"),
) -> Principal:
    return principal_from_headers(
        settings, user_id=x_user_id, org_id=x_org_id, site_id=x_site_id, roles=x_roles
    )


def parse_uuid(raw: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError) as exc:  # noqa: F841
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail=f"{field} is not a uuid") from None
