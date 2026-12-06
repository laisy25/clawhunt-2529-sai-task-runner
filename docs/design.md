# 设计说明：招商 AI 任务执行器

## 1. 数据模型

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `sai_task` | 一个招商 AI 任务 | `uq_sai_task_active_input`：`(org_id, input_hash)` 部分唯一索引，仅覆盖 `queued/running/in_review` 且未软删 |
| `sai_org_runtime` | 每 org 在跑任务计数 | `running >= 0`；占用/归还是条件更新 |
| `sai_subject_grant` | S2-IAM 接口桩：主体级查看授权 | `(org_id, subject_type, subject_id, user_id, permission)` 唯一 |
| `sai_task_event` | 状态流水 | 每次状态迁移一行，`task_id + at` 索引 |

统一列：`id(UUID)`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`（软删除）。
金额字段本单不涉及；如有以「分」存整数（与平台约定一致）。

## 2. 状态机

```
queued ──claim──> running ──success──> succeeded（review_level=auto）
                    │              └─> in_review（review_level=human，需人工复核）
                    ├──timeout───> failed（error_code=TIMEOUT）
                    ├──handler───> failed（HANDLER_ERROR / INTERNAL_ERROR）
                    └──cancel────> cancelled
queued ──cancel──> cancelled
failed ──retry──> queued（attempts 累计，上限 3）
```

所有迁移都是**带条件**的 `UPDATE ... WHERE status = <期望旧状态> RETURNING`，因此：
- 取消与「处理函数写结果」竞争时，谁先到谁生效，迟到的一方写不进去（不会出现 cancelled 被覆盖成 succeeded）；
- 重试与「worker 已领取」竞争时，只有一方成功，不会重复执行。

## 3. 幂等

- 指纹：`sha256(canonical_json({task_type, subject:{type,id}, input}))`，键排序、紧凑分隔符、`ensure_ascii=False`。
- 落库顺序：先查在办任务（快路径）→ 插入 → 撞唯一索引则回滚到保存点并取回胜出行（并发路径）。
- 队列侧：`_job_id = "sai:task:<task_id>"`，同一任务在 Redis 里只会有一份 job。
- 释放条件：任务进终态或软删后，幂等名额自动释放（由索引谓词控制），所以「失败后重新入队」是正确的，
  不需要额外清理逻辑。

## 4. 并发与队列

```
HTTP: POST /api/sai/tasks
  ├─ service.enqueue()：DB 幂等落库（queued）
  └─ queue.push_task()：arq enqueue_job(_job_id=..., _job_timeout=时限+30)

worker: run_sai_task(task_id)
  ├─ 读任务：非 queued（已取消/已跑）→ 直接返回
  ├─ attempts >= max_attempts → failed(MAX_ATTEMPTS_EXCEEDED)
  ├─ acquire_org_slot()：UPDATE sai_org_runtime SET running=running+1 WHERE running < limit RETURNING
  │     抢不到 → Retry(defer=SAI_ADMISSION_DEFER_SECONDS)（排队，不计 attempts）
  ├─ claim_task()：queued → running，attempts+1
  ├─ handler(ctx, llm)，外层 asyncio.wait_for(SAI_TASK_TIMEOUT_SECONDS)
  └─ finish_task()：running → 终态（带状态守卫），finally 里 release_org_slot()
```

为什么名额放数据库而不是 Redis：名额的真相是「谁在跑」，与任务行同库同事务最可靠；
条件更新天然多进程安全，崩溃后还能用真实在跑数重算（`reconcile_org_runtime`）。
Redis 只承担队列搬运，不承担账目。

## 5. 超时

- 业务时限：`asyncio.wait_for(handler, SAI_TASK_TIMEOUT_SECONDS)`（默认 180），
  超时 → `failed` + `error_code=TIMEOUT` + `error_message="exceeded 180s"`。
- 第二道闸：arq `Function(timeout=时限+30)`，防止处理函数里出现不可取消的阻塞把 worker 拖死。
- 单任务超时不影响其它任务；worker 的主循环不因单个任务异常退出（异常统一兜底落库）。

## 6. 权限与可见性（S2-IAM 接口桩）

可见 = 同 org，且满足其一：本人发起、或对该主体有 `view` 授权。不设角色旁路（请求头自报角色不能读到别人的任务）。
`require_visible()` 把「不存在」与「无权限」都映射成 404，避免枚举。

合入点：`app/iam.py::principal_from_headers`（换 JWT 解析）与 `can_view`（换 IAM authorize 调用）。

## 7. 可观测性

- `sai_task_event`：每次迁移一行（from/to/error_code/note），排查「为什么失败了」不用翻日志。
- worker 日志：任务级 `task <id> -> <status>`、超时告警；启动时打印名额上限与时限，并打印名额重算行数。
- `GET /api/sai/tasks/{id}/events` 把流水透出给前端与管理端。

## 8. 前端轮询

`pollSaiTask(taskId, {fetcher, intervalMs=2000, maxAttempts=90, wait, signal, onUpdate})`
- 终态集合：`succeeded / failed / cancelled / in_review`；
- 第 90 次请求后停止，返回 `outcome='timeout'` 与固定文案「仍在处理，可稍后在任务列表查看」；
- 依赖注入 `fetcher`/`wait`/`signal`，单元测试不需要真实计时；`pollConfigFromHint` 读后端下发的 `poll` 字段。

## 9. 已知边界

1. 本机没有 redis-server：测试/演示用 fakeredis 的 RESP 端口（真实 TCP + redis-py 客户端路径）。
   生产把 `SAI_REDIS_URL` 指向真 Redis，`python -m app.worker_main` 常驻，业务代码不变。
2. `running` 任务的「立即中止」是协作式的：DB 状态立刻变 `cancelled`，处理函数在当前 await 点之后
   写结果会被守卫拦下；真正杀死协程需要 arq `allow_abort_jobs` + 中止信号，本单按状态守卫实现，
   并在设计上保证不会产生脏写。
3. 任务列表接口、人工复核工作流不在本单范围（见 README「本单边界」）。
