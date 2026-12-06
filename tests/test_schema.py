"""库结构：真迁移产出的部分唯一索引、检查约束、默认值。"""

from __future__ import annotations

from sqlalchemy import text

EXPECTED_INDEXES = {
    "uq_sai_task_active_input",
    "ix_sai_task_org_status",
    "ix_sai_task_subject",
    "ix_sai_task_created_by",
    "ix_sai_subject_grant_user",
    "ix_sai_task_event_task",
}


async def test_partial_unique_index_on_active_input_exists(session):
    row = await session.execute(
        text("SELECT indexdef FROM pg_indexes WHERE tablename = 'sai_task' AND indexname = 'uq_sai_task_active_input'")
    )
    indexdef = row.scalar_one()
    assert "UNIQUE" in indexdef
    assert "queued" in indexdef and "running" in indexdef and "in_review" in indexdef
    assert "deleted_at IS NULL" in indexdef


async def test_expected_indexes_present(session):
    rows = await session.execute(
        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    )
    names = {r[0] for r in rows}
    missing = EXPECTED_INDEXES - names
    assert not missing, f"缺索引: {missing}"


async def test_enum_checks_and_defaults(session):
    constraints = await session.execute(
        text(
            "SELECT conname FROM pg_constraint WHERE conname IN "
            "('ck_sai_task_status','ck_sai_task_progress','ck_sai_task_review_level','ck_sai_task_attempts')"
        )
    )
    assert {r[0] for r in constraints} == {
        "ck_sai_task_status",
        "ck_sai_task_progress",
        "ck_sai_task_review_level",
        "ck_sai_task_attempts",
    }

    # status 约束用 psycopg 单独试一次：非法值必须被库挡住（SQLAlchemy 会话里试会把事务带坏）
    import os

    import psycopg

    dsn = os.environ["SAI_DATABASE_URL"].replace("+psycopg", "")
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute(
                "INSERT INTO sai_task (id, org_id, task_type, subject_type, subject_id, input_payload, "
                "input_hash, status) VALUES (gen_random_uuid(), gen_random_uuid(), 'lead_score', "
                "'member_enterprise', gen_random_uuid(), '{}'::jsonb, 'x', 'bogus')"
            )
            raise AssertionError("非法 status 竟然写进去了")
        except psycopg.errors.CheckViolation:
            pass


async def test_migration_created_all_tables(session):
    rows = await session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
    )
    names = {r[0] for r in rows}
    assert {
        "sai_task",
        "sai_org_runtime",
        "sai_subject_grant",
        "sai_task_event",
        "alembic_version",
    } <= names


async def test_deleted_at_soft_delete_frees_idempotency_slot(session):
    """软删的任务不再占用同输入的幂等名额（index 谓词含 deleted_at IS NULL）。"""
    from .helpers import enqueue_one

    first, _ = await enqueue_one(session, input={"company_name": "软删企业"})
    await session.execute(
        text("UPDATE sai_task SET deleted_at = now() WHERE id = :id"), {"id": str(first.id)}
    )
    await session.commit()
    second, created = await enqueue_one(session, input={"company_name": "软删企业"})
    assert created is True and second.id != first.id
