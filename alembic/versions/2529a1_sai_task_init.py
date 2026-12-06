"""S5-SAI-007 初始表：sai_task / sai_org_runtime / sai_subject_grant / sai_task_event

Revision ID: 2529a1
Revises:
Create Date: 2026-12-06
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "2529a1"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sai_task",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("task_type", sa.String(64), nullable=False),
        sa.Column("subject_type", sa.String(64), nullable=False),
        sa.Column("subject_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("input_payload", postgresql.JSONB, nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("progress", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(48), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("output_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("review_level", sa.String(16), nullable=False, server_default="none"),
        sa.Column("output_payload", postgresql.JSONB, nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.SmallInteger(), nullable=False, server_default="3"),
        sa.Column("enqueued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','in_review','succeeded','failed','cancelled')",
            name="ck_sai_task_status",
        ),
        sa.CheckConstraint("progress >= 0 AND progress <= 100", name="ck_sai_task_progress"),
        sa.CheckConstraint("review_level IN ('none','auto','human')", name="ck_sai_task_review_level"),
        sa.CheckConstraint("attempts >= 0", name="ck_sai_task_attempts"),
    )
    op.create_index(
        "uq_sai_task_active_input",
        "sai_task",
        ["org_id", "input_hash"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('queued','running','in_review') AND deleted_at IS NULL"
        ),
    )
    op.create_index("ix_sai_task_org_status", "sai_task", ["org_id", "status"])
    op.create_index("ix_sai_task_subject", "sai_task", ["org_id", "subject_type", "subject_id"])
    op.create_index("ix_sai_task_created_by", "sai_task", ["created_by", "created_at"])

    op.create_table(
        "sai_org_runtime",
        sa.Column("org_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("running", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("running >= 0", name="ck_sai_org_runtime_running"),
    )

    op.create_table(
        "sai_subject_grant",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subject_type", sa.String(64), nullable=False),
        sa.Column("subject_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("permission", sa.String(16), nullable=False, server_default="view"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "org_id", "subject_type", "subject_id", "user_id", "permission",
            name="uq_sai_subject_grant",
        ),
    )
    op.create_index("ix_sai_subject_grant_user", "sai_subject_grant", ["org_id", "user_id"])

    op.create_table(
        "sai_task_event",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sai_task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("from_status", sa.String(16), nullable=True),
        sa.Column("to_status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(48), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
    )
    op.create_index("ix_sai_task_event_task", "sai_task_event", ["task_id", "at"])


def downgrade() -> None:
    op.drop_index("ix_sai_task_event_task", table_name="sai_task_event")
    op.drop_table("sai_task_event")
    op.drop_index("ix_sai_subject_grant_user", table_name="sai_subject_grant")
    op.drop_table("sai_subject_grant")
    op.drop_table("sai_org_runtime")
    op.drop_index("ix_sai_task_created_by", table_name="sai_task")
    op.drop_index("ix_sai_task_subject", table_name="sai_task")
    op.drop_index("ix_sai_task_org_status", table_name="sai_task")
    op.drop_index("uq_sai_task_active_input", table_name="sai_task")
    op.drop_table("sai_task")
