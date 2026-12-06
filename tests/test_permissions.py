"""验收 4：无权限用户查询他人任务返回 404。"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.iam import Principal
from app.models import SaiSubjectGrant

from .helpers import ORG, SUBJECT, USER_A, USER_B, USER_C, enqueue_one

ORG_A = str(ORG)
ORG_B = str(uuid.UUID("99999999-9999-9999-9999-999999999999"))


async def _task_id(session, **kwargs) -> str:
    task, _ = await enqueue_one(session, **kwargs)
    return str(task.id)


async def test_other_user_cannot_read_someone_elses_task_by_creator(session, client):
    task_id = await _task_id(session)
    resp = await client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": str(USER_B), "X-Org-Id": ORG_A})
    assert resp.status_code == 404
    assert resp.json()["code"] == "NOT_FOUND"


async def test_creator_can_read_own_task(session, client):
    task_id = await _task_id(session)
    resp = await client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": str(USER_A), "X-Org-Id": ORG_A})
    assert resp.status_code == 200
    body = resp.json()
    for key in ("status", "progress", "error_code", "output_version", "review_level"):
        assert key in body


async def test_cross_org_user_gets_404_even_with_grant_row(session, client):
    task_id = await _task_id(session)
    session.add(
        SaiSubjectGrant(org_id=ORG, subject_type="member_enterprise", subject_id=SUBJECT, user_id=USER_B)
    )
    await session.commit()
    resp = await client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": str(USER_B), "X-Org-Id": ORG_B})
    assert resp.status_code == 404


async def test_subject_grant_lets_a_colleague_read(session, client):
    task_id = await _task_id(session)
    before = await client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": str(USER_B), "X-Org-Id": ORG_A})
    assert before.status_code == 404

    session.add(
        SaiSubjectGrant(org_id=ORG, subject_type="member_enterprise", subject_id=SUBJECT, user_id=USER_B)
    )
    await session.commit()

    after = await client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": str(USER_B), "X-Org-Id": ORG_A})
    assert after.status_code == 200
    assert after.json()["id"] == task_id


async def test_grant_on_another_subject_does_not_leak(session, client):
    task_id = await _task_id(session)
    session.add(
        SaiSubjectGrant(
            org_id=ORG, subject_type="member_enterprise", subject_id=uuid.uuid4(), user_id=USER_B
        )
    )
    await session.commit()
    resp = await client.get(f"/api/sai/tasks/{task_id}", headers={"X-User-Id": str(USER_B), "X-Org-Id": ORG_A})
    assert resp.status_code == 404


async def test_unknown_task_id_is_404(session, client):
    resp = await client.get(f"/api/sai/tasks/{uuid.uuid4()}", headers={"X-Org-Id": ORG_A})
    assert resp.status_code == 404


async def test_self_asserted_admin_role_does_not_bypass_visibility(session, client):
    """请求头自报角色不能绕过可见性：只有「本人发起」或「主体授权」两条路。"""
    task_id = await _task_id(session)
    resp = await client.get(
        f"/api/sai/tasks/{task_id}",
        headers={"X-User-Id": str(USER_C), "X-Org-Id": ORG_A, "X-Roles": "sai_admin"},
    )
    assert resp.status_code == 404


async def test_retry_and_cancel_also_apply_visibility(session, client):
    task_id = await _task_id(session)
    headers = {"X-User-Id": str(USER_B), "X-Org-Id": ORG_A}
    assert (await client.post(f"/api/sai/tasks/{task_id}/retry", headers=headers)).status_code == 404
    assert (await client.post(f"/api/sai/tasks/{task_id}/cancel", headers=headers)).status_code == 404

    owner = {"X-User-Id": str(USER_A), "X-Org-Id": ORG_A}
    assert (await client.post(f"/api/sai/tasks/{task_id}/cancel", headers=owner)).status_code == 200


async def test_events_endpoint_requires_visibility(session, client):
    task_id = await _task_id(session)
    denied = await client.get(f"/api/sai/tasks/{task_id}/events", headers={"X-User-Id": str(USER_B), "X-Org-Id": ORG_A})
    assert denied.status_code == 404
    ok = await client.get(f"/api/sai/tasks/{task_id}/events", headers={"X-User-Id": str(USER_A), "X-Org-Id": ORG_A})
    assert ok.status_code == 200
    assert ok.json()["events"][0]["to"] == "queued"
