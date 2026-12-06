"""HTTP 接口：入队幂等、查询字段、轮询约定、模拟上游错误。"""

from __future__ import annotations

import uuid

from app.config import load_settings

from .helpers import ORG, SUBJECT, USER_A

HEADERS = {"X-User-Id": str(USER_A), "X-Org-Id": str(ORG)}

BODY = {
    "task_type": "lead_score",
    "subject": {"type": "member_enterprise", "id": str(SUBJECT)},
    "input": {"company_name": "示例会员企业", "headcount": 150, "industry": "智能制造"},
}


async def test_healthz(client):
    resp = await client.get("/healthz")
    assert resp.status_code == 200 and resp.json() == {"status": "ok"}


async def test_enqueue_three_times_over_http_returns_same_task_id(client):
    ids = []
    for i in range(3):
        resp = await client.post("/api/sai/tasks", json=BODY, headers=HEADERS)
        assert resp.status_code in (200, 202)
        body = resp.json()
        ids.append(body["task_id"])
        if i == 0:
            assert resp.status_code == 202 and body["created"] is True
        else:
            assert resp.status_code == 200 and body["idempotent_replay"] is True
    assert len(set(ids)) == 1


async def test_get_task_returns_contract_fields_and_poll_hint(client):
    created = await client.post("/api/sai/tasks", json=BODY, headers=HEADERS)
    task_id = created.json()["task_id"]

    resp = await client.get(f"/api/sai/tasks/{task_id}", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "queued"
    assert body["progress"] == 0
    assert body["error_code"] is None
    assert body["output_version"] == 0
    assert body["review_level"] == "auto"
    # 前端轮询约定随接口下发，前端不各写一份
    assert body["poll"] == {
        "interval_ms": 2000,
        "max_attempts": 90,
        "timeout_message": "仍在处理，可稍后在任务列表查看",
    }
    settings = load_settings()
    assert settings.poll_interval_ms == 2000 and settings.poll_max_attempts == 90


async def test_unknown_task_type_is_422(client):
    bad = dict(BODY, task_type="does_not_exist")
    resp = await client.post("/api/sai/tasks", json=bad, headers=HEADERS)
    assert resp.status_code == 422


async def test_missing_subject_is_422(client):
    bad = {"task_type": "lead_score", "subject": {"type": "member_enterprise"}, "input": {}}
    resp = await client.post("/api/sai/tasks", json=bad, headers=HEADERS)
    assert resp.status_code == 422


async def test_bad_uuid_path_is_422(client):
    resp = await client.get("/api/sai/tasks/not-a-uuid", headers=HEADERS)
    assert resp.status_code == 422


async def test_handlers_endpoint_lists_supported_types(client):
    resp = await client.get("/api/sai/handlers")
    assert resp.status_code == 200
    assert set(resp.json()["task_types"]) == {"lead_score", "outreach_draft", "company_brief"}


async def test_enqueue_accepts_idempotency_key_header(client):
    resp = await client.post(
        "/api/sai/tasks", json=BODY, headers=dict(HEADERS, **{"Idempotency-Key": str(uuid.uuid4())})
    )
    assert resp.status_code == 202
