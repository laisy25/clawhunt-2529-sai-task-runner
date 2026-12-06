"""表结构：统一业务列（id/org_id/site_id/created_at/created_by/updated_at/deleted_at）+ 任务列。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TASK_STATUSES = ("queued", "running", "in_review", "succeeded", "failed", "cancelled")
ACTIVE_STATUSES = ("queued", "running", "in_review")
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
REVIEW_LEVELS = ("none", "auto", "human")


class Base(DeclarativeBase):
    pass


class UnifiedColumns:
    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SaiTask(UnifiedColumns, Base):
    """一个招商 AI 任务。input_hash 是幂等键，只对"在办"状态生效（见部分唯一索引）。"""

    __tablename__ = "sai_task"

    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    input_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    progress: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    review_level: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    output_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=3)

    enqueued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('queued','running','in_review','succeeded','failed','cancelled')",
                        name="ck_sai_task_status"),
        CheckConstraint("progress >= 0 AND progress <= 100", name="ck_sai_task_progress"),
        CheckConstraint("review_level IN ('none','auto','human')", name="ck_sai_task_review_level"),
        CheckConstraint("attempts >= 0", name="ck_sai_task_attempts"),
        # 幂等键：同一 org 同一输入，只允许一条"在办"任务；终态（failed/cancelled/succeeded）不占用名额。
        Index(
            "uq_sai_task_active_input",
            "org_id",
            "input_hash",
            unique=True,
            postgresql_where=text("status IN ('queued','running','in_review') AND deleted_at IS NULL"),
        ),
        Index("ix_sai_task_org_status", "org_id", "status"),
        Index("ix_sai_task_subject", "org_id", "subject_type", "subject_id"),
        Index("ix_sai_task_created_by", "created_by", "created_at"),
    )


class SaiOrgRuntime(Base):
    """每 org 的在跑任务计数：并发上限靠这一行的条件更新来原子占用，天然多进程安全。"""

    __tablename__ = "sai_org_runtime"

    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    running: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (CheckConstraint("running >= 0", name="ck_sai_org_runtime_running"),)


class SaiSubjectGrant(Base):
    """S2-IAM 的接口桩：主体级查看授权（合入真 IAM 时替换本表即可）。"""

    __tablename__ = "sai_subject_grant"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    permission: Mapped[str] = mapped_column(String(16), nullable=False, default="view")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("org_id", "subject_type", "subject_id", "user_id", "permission",
                         name="uq_sai_subject_grant"),
        Index("ix_sai_subject_grant_user", "org_id", "user_id"),
    )


class SaiTaskEvent(Base):
    """任务状态流水：排查与审计用，不改业务表。"""

    __tablename__ = "sai_task_event"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    task_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("sai_task.id", ondelete="CASCADE"),
                                               nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_sai_task_event_task", "task_id", "at"),)
