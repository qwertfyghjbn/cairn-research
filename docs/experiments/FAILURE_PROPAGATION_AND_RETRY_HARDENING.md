# 失败传播与重试加固（w2-s42 修复实现记录）

- 日期：2026-10-04
- 分支：`research/cairn-component`（活树，未提交；与并行会话的 finalization-IO 工作共存，未触碰其文件）
- 依据诊断：`docs/experiments/BOOTSTRAP_CONCLUDE_FAILURE_CHAIN.md`（w2-s42 = `run-20261004-a638fcacec52`，RUNTIME_INVALID）
- 验证环境：Windows Python 3.12.10（单测）+ WSL Ubuntu-22.04-D `cairn/.venv`（POSIX 回归）；未使用 Docker、未调用真实 DeepSeek；未修改任何旧 run 证据
- 未修改：bootstrap/conclude prompt、Fact–Intent 数据模型、evaluator、任务策略；未增加宽松 JSON 修复；未释放未知 usage 预留

## 1. 原始 w2-s42 failure chain（修复对象）

```text
03:48:15.7Z 基础设施事件（出口 BrokenPipeError + relay/gateway 双向断连 + 网关 fsync 写路径停滞 20 分钟）
→ 15 个未结算调用各永久保留 1,048,576 input 预留
→ 03:55:50 账面 input_tokens 永久耗尽，网关此后 390 次 429（Pi 自动重试全部失败）
→ Pi 以 rc=0 退出，assistant content=[] + stopReason="error" + errorMessage="429 input_tokens"
→ PiDriver.extract_response_text 的 `or stdout` 兜底返回整段 JSONL transcript
→ extract_json_object 的 first-match 取到 {"type":"session",...} 会话头
→ validator 报出误导性的 "accepted must be true or false"
→ scheduler 对 failed 无上限/退避/熔断 → 同一 intent 领取 20 次、放弃 19 次
→ 19m34s 零产出；99.2% 的 artifact 产生于死循环
→ 04:08:17 桥线程异常才置 failed=True → runner 以 provider_failure 终止
```

## 2. Typed failure taxonomy

新增 `cairn/src/cairn/dispatcher/workers/failures.py`：

| failure_class | 证据来源 | 语义 |
|---|---|---|
| `budget_exhausted` | Pi errorMessage 含预算拒绝理由（input_tokens/output_tokens/cost_usd/llm_calls/wall_clock_seconds/budget_reserved/price_contract_expired） | 预留制下永久拒绝，重试必然失败 |
| `provider_error` | 其余上游 HTTP/传输错误（如 5xx） | 上游故障 |
| `upstream_timeout` | timeout/timed out/ETIMEDOUT/deadline | 上游超时 |
| `client_disconnected` | disconnect/ECONNRESET/EPIPE/connection closed | 连接中断 |
| `no_model_output` | transcript 无 assistant 消息 / content 无文本 | 模型从未输出 |
| `contract_invalid` | 模型确有文本但违反 JSON 契约（`ContractViolation`） | 真实格式错误 |

`ModelOutputError(failure_class, detail)` 承载前五类（无输出侧）；`ContractViolation(ValueError)`（消息以 `contract_invalid:` 开头）承载第六类（有输出侧）。二者在日志中可明确区分——消除"无模型输出 → accepted must be true or false"的误导。

## 3. adapter / parser 修改

- `workers/adapters/pi.py::extract_response_text`：
  - 无 assistant 消息 → 抛 `no_model_output`（**删除 `or stdout` transcript 兜底**）；
  - `stopReason=="error"`/errorMessage → 按 `classify_upstream_error` 抛类型化错误（w2 的 "429 input_tokens" → `budget_exhausted`）；
  - content 无文本 → 抛 `no_model_output`；正常文本原样返回。
- `workers/base.py`：`extract_response_text` 契约文档化（必须只返回模型文本；stdout-即-输出的驱动如 mock 不受影响）。
- `tasks/common.py::extract_model_output`：adapter→parser 边界，空文本兜底为 `no_model_output`；三个任务（bootstrap/reason/explore）的 execute 与 conclude 解析块全部改为：`ModelOutputError` → 释放租约并返回 `failed:<failure_class>`（**不触发 conclude fallback**——模型不可达时 fallback 必然同样失败，w2 中每轮空转 21s 的来源）；`ContractViolation` → 保留原 conclude fallback（有文本、格式错，fallback 仍可恢复）。
- `contracts.py`：三个 validator 的所有形状违规改抛 `ContractViolation`，消息含实际键集与期望形状（例：`contract_invalid: conclude payload shape {id, type, version} does not match contract (expected accepted boolean wrapper or bare fact payload)`）。

## 4. Hard-budget terminal semantics（阶段二）

- `budget/ledger.py`：`TEMPORARY_DENY_REASONS={budget_reserved, duplicate_request}` 与 `is_permanent_denial()`——其余拒绝在预留制下均为确定性永久拒绝。
- `model_proxy/server.py`：429 响应体区分 `{"type":"budget_exhausted","permanent":true}` 与临时拒绝；audit 的 `request_denied` 行新增 `permanent` 字段。
- `runtime/file_run.py::poll()`：**新增 audit 路径的永久耗尽检测**——w2 中 state.json（fsync 写路径）冻结 20 分钟，而 audit 追加路径持续可用；检测到永久拒绝且无 pending 时返回 `{"budget_type":..., "source":"audit_request_denied"}`，runner 据此 emit `budget_exhausted` 事件并以 `<budget_type>_budget_exhausted` 正常终止（有效 UNSOLVED/budget_exhausted，**不是** provider failure）。state.json 路径（更精确的 limit/observed）优先。
- `scheduler/loop.py`：`failed:budget_exhausted` 结局 → 项目加入 `hard_budget_exhausted_projects`，永久停派。
- 不变量保持：并发 admit 在 ledger 锁内只有一个确定性赢家（12 线程竞争 5 槽位测试）；永久耗尽后 CLI 重试 0 次 upstream attempt（测试：耗尽后 5 请求全部 429、provider 请求数与 attempted 不变）；unknown usage 保留全额预留（测试）。

## 5. Scheduler retry matrix（阶段三）

`cairn/src/cairn/dispatcher/scheduler/failure_policy.py`（`FailurePolicy`，键 = (project, task_type, intent_id)）：

| family | failure_class | retry_limit（默认） | backoff（线性） |
|---|---|---|---|
| no_retry | budget_exhausted, price_contract_expired | 0（立即熔断） | — |
| rare | no_model_output, upstream_timeout, client_disconnected, provider_error | 2 | 5s×n |
| format | contract_invalid | 2 | 1s×n |
| generic | 未分类 plain failed | 3 | 2s×n |

- 计数按 **(project, intent, failure_class)** 独立累计；**worker 切换不重置**（`worker_switch` 字段记录切换事实）；
- 达到上限 → circuit open，`_dispatch_initial_project`/explore intent 选择/reason 派发三处统一经 `_circuit_blocked` 拦截；
- 同键任务成功一次 → `record_success` 清空全部失败计数；
- `unhealthy`/`rejected` 结局沿用既有 worker 级冷却/拉黑（含 failover 语义），不计入熔断——避免破坏健康 worker 接管；
- budget_exhausted 在熔断之外叠加项目级永久停派（阶段二）。

**已知限制（记录）**：当前架构下 `contract_invalid` 的 intent 级重派会从头重跑 bootstrap 工作，无法只重试 conclude 阶段；拆分需要 bootstrap 会话/结果复用机制，超出本轮范围。

## 6. Circuit breaker 状态机

```text
                     ┌──────────────────────────────────────────┐
                     │ (project, task_type, intent) 调度键        │
                     └──────────────────────────────────────────┘
  dispatch 前检查:  circuit open? ──是──→ skip（log terminal_reason=circuit_open:<class>）
                     │否
                     in_backoff?  ──是──→ skip（log backoff/failure_class/retry_count）
                     │否 → 正常 claim/execute
  任务结束:
    success          → record_success → 清空该键全部计数
    failed:<class>   → record_failure → retry_count++ → backoff=n×base
                                          → retry_count > limit → circuit open（终态）
    unhealthy/rejected → 既有 worker 级机制（不变）
    cancelled        → 不计
```

## 7. Bridge health detection（阶段四）

`model_proxy/deepseek_bridge.py`：

- **遥测**（`BridgeTelemetry`，monotonic）：`last_poll_tick`（心跳，poll 循环每轮更新）、`last_request_received`、`last_request_forwarded`、`last_request_settled`、`last_successful_settlement`；外加 `pending_count`、`oldest_pending_age`。
- **health() 判定**（只依据明确证据，不靠单次无请求）：
  - `thread_failed`：线程已失败；
  - `heartbeat_stale`：心跳停跳 > 120s（poll 线程卡死/死亡——覆盖 w2 的"drain exec 阻塞"变体）；
  - `stale_pending_without_progress`：在途转发超过 forward 超时+30s 且期间无任何进度戳更新（正常慢请求：在途未超阈值或仍有其它结算 → 不判死；纯 idle：无在途 → 永不判死）。
- **异常持久化**：`record_thread_exception(scope, exc)` 记录 timestamp/scope/exception_type/message/**完整 traceback**/pending request ids/最后成功进度；poll 与 forward.put_file 的 except 分支全部接入；随 `close()` 进入 `deepseek-egress.json` artifact（新增 `health` 与 `thread_exceptions` 字段）。
- **runner 集成**：`file_run.poll()` 每轮检查 `bridge.health()`，unhealthy 即抛 `FileRunError("provider_failure", "受限 DeepSeek 出口健康失败:{...结构化 JSON...}")` → runner 停止调度、走既有清理路径。

## 8. 新增事件/日志字段

- dispatcher.log（任务层）：`failure_class`、`detail`（`produced no model output`/`parse failed failure_class=contract_invalid` 系列日志）。
- dispatcher.log（scheduler 层）：`failure_class/retry_count/retry_limit/backoff/circuit_opened/terminal_reason/worker_switch`（`task failure recorded`）与 `because=circuit_open|backoff ... circuit_opened=`（`skip dispatch`）。
- 网关 audit：`request_denied` 行新增 `permanent`；429 响应体新增 `type=budget_exhausted` 与 `permanent`。
- runner 事件：`budget_exhausted`（新来源 `audit_request_denied`）；`runtime_error` message 携带桥健康结构化 JSON。
- deepseek-egress.json：`health`（全部遥测/判定）与 `thread_exceptions`（含 traceback）。

## 9. 单元与集成测试结果

| 套件 | 结果 | 覆盖 |
|---|---|---|
| `cairn/tests/test_failure_propagation.py`（新） | 23 passed | 分类器、Pi adapter 六类 typed 失败、parser 边界（不调用）、ContractViolation 消息、任务级 outcome 与 fallback 取舍 |
| `experiments/tests/test_hard_budget_terminal.py`（新） | 9 passed | 永久/临时拒绝分类、并发 admit 确定性、耗尽后 0 新 upstream（CLI 重试模拟）、unknown 预留保留、poll 冻结 state 场景、旧 audit 行兼容 |
| `cairn/tests/test_failure_circuit.py`（新） | 14 passed | 重试矩阵、成功重置、worker 切换不绕过、退避窗口、bootstrap/explore/reason 三键拦截、budget 项目级停派 |
| `experiments/tests/test_bridge_health.py`（新） | 11 passed | idle/慢请求不误杀、stale pending、心跳停跳、异常 traceback 持久化、close 归档、poll 抛结构化错误 |
| `cairn/tests/`（WSL 全量） | 147 passed | 含 6 项 mock 端到端（真实 DispatcherLoop+任务链） |
| `experiments/tests/`（WSL 全量） | 144 passed, 5 skipped（docker 依赖） | 含 test_deepseek/test_model_proxy/test_c34 等既有回归 |
| Windows 全量 | 57+12 失败均为预存环境项 | 与 HEAD 干净树逐 test-id 对比一致（local process POSIX 语义 + fsync 时序），WSL 下全过 |

## 10. w2-s42 离线 replay 前后对比

| 场景 | 修复前（诊断报告记录） | 修复后（本次重放） |
|---|---|---|
| 真实 claim5/6/19 conclude transcript | adapter 回退整段 stdout（13,698 字符）→ parser 取 session 头 → `accepted must be true or false` | `typed_failure:budget_exhausted (parser_not_invoked)`（`replay_failure_propagation` 9/9 PASS） |
| 合法 JSON（裸/包装） | accepted | accepted（不变） |
| 真实 schema-invalid 模型文本 | `accepted must be true or false` | `contract_invalid: <键集与期望形状>` |
| 首条永久 budget 拒绝（03:55:50.725Z） | 不可见，run 继续 16 轮重派 + 385×429，04:08:17 才 provider_failure 终止 | poll() 即返回 `input_tokens` budget_exhausted 终态（`replay_hard_budget_terminal` 5/5 PASS；artifact 字节级校验通过） |
| 20 次领取/19 次放弃 | 实际发生 | 口径 A（plain failed）：4 次领取后 generic 熔断；口径 C（typed budget）：1 次即熔断（`replay_circuit_breaker` 6/6 PASS） |
| 旧诊断 replay 脚本自身 | 打印 "REJECTED error=accepted must be true or false" | 第一条真实 transcript 即抛 `ModelOutputError: budget_exhausted`（旧脚本成为修复的活证明） |

三个新 replay 脚本（均纯本地、只读旧证据）：
`docs/experiments/replay_failure_propagation_20261004.py`、`replay_hard_budget_terminal_20261004.py`、`replay_circuit_breaker_20261004.py`。

## 11. 剩余限制

1. `contract_invalid` 的 intent 级重派仍会从头执行 bootstrap 工作（无法只重试 conclude）；需会话/结果复用机制支持。
2. 熔断与项目停派状态在 dispatcher 进程内存中，dispatcher 重启后清零（重启场景未在本轮范围）。
3. 桥"心跳健康但零转发"（w2 的精确形态：请求未达 mailbox）无法与 idle 区分——该场景由阶段二 audit 终态与阶段三 typed 熔断兜底；阶段四覆盖的是 poll 线程卡死与在途停滞两个变体。
4. 重试矩阵常量（0/2/2/3 与退避基数）为代码内默认值，未接入 YAML 配置；调整需改 `failure_policy.py` 顶部常量。
5. `experiments/tests/test_c34.py` 的 3 个用例在 Windows 失败（fsync/deadline 时序），WSL 全过；属并行会话 WIP 目录的环境敏感性，与本轮改动无关（HEAD 无该目录，无法做历史基线）。
6. 未做真实 API 端到端（受控故障已覆盖语义；真实出口行为留待下一轮 campaign 准入）。

## 裁决

```text
typed_failure_propagation: PASS
hard_budget_terminal: PASS
scheduler_circuit_breaker: PASS
bridge_health_detection: PASS
```

**最重要的回归问题**——如果 w2-s42 的同一失败再次发生，是否还可能出现 20 次 bootstrap claim / 19 分钟零产出循环 / transcript 被误解析成 conclude JSON？

**不会，且由测试证据（非代码审查）支持：**

1. *transcript 误解析*：真实 w2 transcript 重放（`replay_failure_propagation` 场景 3/4）在 parser 之前即抛 `budget_exhausted`；单测证明 parser 调用次数为 0。
2. *20 次领取*：同一结局序列喂给真实 `FailurePolicy`，plain-failed 口径 4 次领取后熔断、typed 口径 1 次即熔断（`replay_circuit_breaker`）；scheduler 集成单测证明熔断后 client 不再被调用。
3. *19 分钟零产出*：真实 audit 逐行喂给真实 `poll()`，在 03:55:50（实际终止前 12.4 分钟）即返回 budget_exhausted 终态（`replay_hard_budget_terminal`）；即使 runner 侧全部失效，熔断上限（4 次超时 × ~2.5 分钟 ≈ 10 分钟）也远低于 19.6 分钟。
