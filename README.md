# 会员空间平台 · 招商 AI 异步任务执行器与任务状态查询接口

S5-SAI-007 单工单交付：招商 AI 任务一律异步执行（Redis 队列 + worker），带输入幂等、每 org 并发上限、
180 秒单任务时限、失败重试与取消，以及前端轮询函数 `pollSaiTask`。

- 技术栈：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16 / Redis（arq）/ React + TypeScript
- 交付内容：worker、入队与幂等逻辑、3 个接口（查询/重试/取消）+ 入队接口、`pollSaiTask`、后端与前端测试、本 README
- 所有数据均为虚构示例；代码与文档中不含客户名称，也不含任何真实个人信息

## 1. 目录结构

```
app/
  config.py         环境变量配置（并发上限、时限、Redis/DB DSN 全部走环境变量）
  db.py             异步引擎与会话工厂（SQLAlchemy 2 + psycopg3）
  models.py         sai_task / sai_org_runtime / sai_subject_grant / sai_task_event
  service.py        幂等入队、状态机、并发名额、重试/取消、GET 序列化
  queue.py          arq 连接池与入队（含选型说明）
  handlers.py       3 个任务类型的处理函数 + FakeLLM + review_level 判定
  worker.py         run_sai_task（分发、时限、名额、状态落库）、worker 工厂
  worker_main.py    worker 进程入口：python -m app.worker_main
  serve.py          HTTP 进程入口：python -m app.serve（Windows 事件循环适配）
  iam.py            S2-IAM 接口桩：身份/角色/主体级可见性
  api/deps.py       依赖注入（数据库会话、当前主体）
  api/routes.py     4 个接口
  main.py           FastAPI 应用
alembic/            迁移（0001 建表 + 部分唯一索引 + 检查约束）
tests/              后端用例（真 PostgreSQL 16 + 真迁移 + RESP 协议 Redis）
web/src/api/        pollSaiTask.ts 与其单元测试（vitest）
scripts/            http_demo.py（真实 HTTP 记录）、collect_evidence.py（一键重跑全部证据）
docs/design.md      设计说明：状态机、幂等、并发、超时、可观测性
evidence/           实跑证据（见第 7 节）
```

## 2. 为什么选 arq（不选 RQ）

| 维度 | arq（本单） | RQ |
| --- | --- | --- |
| 执行模型 | asyncio 原生协程，处理函数可直接 `await` 模型网关与数据库连接池 | 同步 worker，接异步栈需线程池或 anyio 包装 |
| 任务唯一性 | `_job_id` 唯一 + `_defer_by` 延迟重投，天然去重与排队 | 需自己维护去重键 |
| 依赖面 | 只用 Redis 的 zset/hash，不引入额外进程模型 | 同样只用 Redis，但 worker 与异步栈粘合成本更高 |
| 与本单适配 | 名额排队直接用 `Retry(defer=...)`；超时用 `asyncio.wait_for` | 超时/重投需额外封装 |

一句话：**同一个异步栈、任务天然唯一、运维面最小**，所以选 arq。

一个任务对应一个 job（`_job_id = sai:task:<task_id>`），重复投递不会在队列里出现两份。

## 3. 运行方法

前置：PostgreSQL 16（本机实测 16.9）、Redis 6+、Python 3.11+、Node 20+。

```bash
pip install -r requirements-dev.txt

# 数据库
export SAI_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5432/sai"
alembic upgrade head

# 环境变量（全部有默认值，见 .env.example）
export SAI_REDIS_URL="redis://127.0.0.1:6379/0"

# 两个进程
python -m app.serve --host 0.0.0.0 --port 8000      # HTTP
python -m app.worker_main                            # worker（可起多个实例）

# 测试
python -m pytest                 # 后端；末行形如 43 passed
cd web && npm install && npx vitest run   # 前端
```

Linux/容器里也可以直接用 `uvicorn app.main:app --host 0.0.0.0 --port 8000`；
Windows 上必须用 `python -m app.serve` / `python -m app.worker_main`，原因见第 8 节。

## 4. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/sai/tasks` | 入队；同输入重复调用返回同一个 `task_id`（首次 202，重放 200） |
| GET | `/api/sai/tasks/{id}` | 返回 `status`、`progress`(0–100)、`error_code`、`output_version`、`review_level` 等 |
| POST | `/api/sai/tasks/{id}/retry` | 失败任务重试；`attempts` 达上限（默认 3）返回 409 `MAX_ATTEMPTS_EXCEEDED` |
| POST | `/api/sai/tasks/{id}/cancel` | 取消；仅 `queued`、`running` 允许，其余 409 |

身份与数据范围走请求头（S2-IAM 接口桩）：`X-User-Id`、`X-Org-Id`、`X-Site-Id`、`X-Roles`。
无权限与不存在统一返回 **404**，不泄露 id 是否存在。

任务状态：`queued → running → succeeded | in_review | failed | cancelled`；
需要人工复核的任务类型（默认 `outreach_draft`）处理完落 `in_review`（`review_level=human`）。

轮询约定随 GET 响应下发，前端不各写一份常量：

```json
"poll": {"interval_ms": 2000, "max_attempts": 90, "timeout_message": "仍在处理，可稍后在任务列表查看"}
```

## 5. 幂等（验收 1）

- 输入指纹：`input_hash = sha256(规范化 JSON(任务类型, 主体 type/id, 输入体))`，键排序、无多余空白、UTF-8。
  把任务类型与主体纳入指纹，避免「同一段文本、不同任务类型」互相顶掉。
- 数据库部分唯一索引 `uq_sai_task_active_input ON sai_task(org_id, input_hash) WHERE status IN
  ('queued','running','in_review') AND deleted_at IS NULL`：并发插入时只有一个能成功，
  其余走 `IntegrityError` 分支取回胜出的那一行，返回同一个 `task_id`。
- 终态（`succeeded/failed/cancelled`）不占用幂等名额：失败后可以重新入队；软删（`deleted_at`）同样释放名额。
- 实测：同一输入连续 3 次 → 1 个 `task_id`（`tests/test_idempotency.py`、`evidence/http-transcript.txt`）。

## 6. 超时、并发、重试（验收 2）

- 单任务时限 `SAI_TASK_TIMEOUT_SECONDS`（默认 180）：worker 用 `asyncio.wait_for` 包住处理函数，
  超时置 `failed` + `error_code=TIMEOUT`，并记 `error_message`；arq 侧 `_job_timeout` 再兜一层。
- 每 org 并发上限 `SAI_MAX_CONCURRENCY_PER_ORG`（默认 4）：`sai_org_runtime` 一行一个 org 的计数，
  用 `UPDATE ... WHERE running < limit RETURNING` 原子占用，多进程/多实例不会超卖；
  抢不到名额的任务用 arq `Retry(defer=...)` 延后重投，**排队期间不计入 attempts**。
- 重试：只有 `failed` 能手动重试，`attempts` 累计上限 3（含首次执行），超限 409。
- 崩溃恢复：worker 启动时 `reconcile_org_runtime()` 用真实「在跑任务数」重算名额，避免名额泄漏。
- 取消：`queued` 直接置 `cancelled`；`running` 的同理会置 `cancelled`，处理函数的迟到结果因
  `WHERE status='running'` 守卫而写不进去（`tests/test_retry_cancel.py`）。

## 7. 前端轮询 pollSaiTask（验收 3）

`web/src/api/pollSaiTask.ts`：默认 2000 ms 间隔、最多 90 次；第 90 次请求后仍非终态就停下，
返回 `{outcome:'timeout', attempts:90, message:'仍在处理，可稍后在任务列表查看'}`。
`succeeded/failed/cancelled/in_review` 视为终态（人工复核不需要前端继续轮询）。
可注入 `fetcher` / `wait` / `signal`，因此单测不等待真实时间；
也支持用后端下发的 `poll` 字段覆盖默认值（`pollConfigFromHint`）。

## 8. 生产可行性与运行环境注意点

- **多实例**：HTTP 与 worker 都可以水平扩容。幂等靠数据库唯一索引（不是内存锁）；并发名额靠
  `sai_org_runtime` 的条件更新；任务领取靠 `UPDATE ... WHERE status='queued'` 的行级原子更新。
  三者都依赖 PostgreSQL，进程数不影响正确性。
- **崩溃/重启**：已入队但未执行的任务仍在 Redis（arq zset）里；worker 重启后继续消费；
  名额由启动时的 `reconcile_org_runtime()` 重算；`sai_task_event` 记录每次状态迁移，便于排查。
- **超时与降级**：超时只影响单个任务；处理函数内部异常统一落 `failed` + 错误码，不会把 worker 带下去。
- **密钥与配置**：只从环境变量读取（`SAI_*`），仓库里没有 DSN、没有密钥；不引入向境外发送数据的第三方 SDK。
- **Windows 事件循环**：psycopg3 的异步模式不支持 `ProactorEventLoop`（Python 3.8 起的默认策略），
  而 uvicorn 在 win32 上硬编码 Proactor。因此本仓库提供 `python -m app.serve` 与 `python -m app.worker_main`
  两个入口，自建 `SelectorEventLoop`；Linux/容器里没有这个差异。
- **Redis 验证方式（本机限制）**：交付机器上没有 redis-server，也不允许装系统软件。
  测试与演示用 fakeredis 的 `TcpFakeServer` 在回环开一个**真正的 RESP 端口**，arq/redis-py 走
  与线上相同的 TCP 客户端路径（不是内存 mock）。**已知差异**：fakeredis 不实现 `INFO`（arq 启动日志自检），
  且 arq 常驻 worker 的抢占语句（`WATCH` + in-progress key）在跨进程/常驻场景下会误报，故演示改为直接调用
  worker 处理函数。**真 Redis 路径未在本机端到端验证**——仓库提供 `tests/test_real_redis_optional.py`，
  设 `SAI_REAL_REDIS_URL` 即可在客户机房/CI 跑队列冒烟；生产把 `SAI_REDIS_URL` 指向真 Redis、
  `python -m app.worker_main` 常驻即可，业务代码不变。

## 9. 依赖与本单边界

- 依赖 S2-IAM：本单用请求头 + `sai_subject_grant` 表做接口桩。合入真 IAM 时只改 `app/iam.py`
  的 `load_principal`（解析网关 JWT）与 `can_view`（调 IAM authorize），路由/任务表/worker 不变。
- 依赖模型网关：`app/handlers.py` 的 `FakeLLM` 是确定性替身，签名与返回值即真实网关契约；
  换成 OpenAI 兼容网关时只替换 `LLMClient` 实现。
- 不在本单范围：任务列表页与前端组件、人工复核工作流、模型网关本身、S2-IAM 实现。

## 10. 测试与证据

| 文件 | 内容 |
| --- | --- |
| `evidence/tests.txt` | `python -m pytest` 全量输出（末行 `43 passed`） |
| `evidence/frontend-tests.txt` | `vitest run`（11 个 pollSaiTask 用例） |
| `evidence/frontend-typecheck.txt` | `tsc --noEmit` |
| `evidence/http-transcript.txt` | 真实 HTTP 记录：幂等入队、worker 处理、404、失败重试到上限、取消、队列/名额 |
| `evidence/pg-ddl.sql` / `pg-version.txt` | 真迁移产出的表结构（部分唯一索引、检查约束）与 PG 版本 |
| `evidence/env.txt` | 运行环境与依赖版本 |

一键重跑：`python scripts/collect_evidence.py`（需先起 PostgreSQL、`web/` 下 `npm install`）。

## 11. 复跑命令

```bash
export SAI_TEST_PG_PORT=55840     # 本机 PostgreSQL 16.9
python -m pytest                  # 43 passed
cd web && npx vitest run          # 11 passed
python scripts/http_demo.py       # 重新生成 HTTP 记录
python scripts/collect_evidence.py
```
