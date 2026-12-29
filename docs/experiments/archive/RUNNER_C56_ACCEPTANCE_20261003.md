> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# C5-6 正式实验前验收总记录（2026-10-03）

范围：正式 baseline 实验前的三项机制验收——输入/调用/费用硬预算、真实双 Worker 并发、
真实 API 异常与重试。本记录只裁决这三项机制链路，不裁决模型能力，不把链路通过外推为
全局 V0 baseline。除特别注明外，证据路径均相对仓库根目录，根为
`smoke-results/20261003-runner-c56/`（以下简称 `<C56>`）。

## 1. 三项验收结论

| 验收项 | 结论 | 当前有效证据 |
| --- | --- | --- |
| 任务一：输入与费用硬预算 | **PASS** | `<C56>/admission-06/report.json`、`<C56>/official-docs-01/`、`<C56>/task1-tests-02.log`、`<C56>/task1-verification-01.json` |
| 任务二：真实双 Worker 并发 | **PASS**（人工文件限定） | `<C56>/concurrent-03/`（run + report.json）、`<C56>/task2-controlled-01.log` |
| 任务三：真实 API 异常与重试 | **PASS**（研究侧注入限定） | `<C56>/faults-02/report.json` 及六个 case 目录、`<C56>/task3-tests-02.log` |

独立只读总核验两次通过：上一会话的 `<C56>/final-verification-02.json` 与本会话重跑的
`<C56>/final-verification-03.json`，两者数值完全一致（`status=PASSED`）。重跑由
`scripts/verify_c56_suite.py` 在 WSL 执行，纯本地：只读取证据、校验 Docker/进程/密钥，
不产生任何新的 DeepSeek API 调用。

任务一、任务二的实现细节另见 `RUNNER_C56_TASK1_20261003.md`、`RUNNER_C56_TASK2_20261003.md`；
本文是含任务三的最终汇总，冲突时以磁盘原始证据为准。

## 2. 证据性质分类

真实 DeepSeek 推理证据（真实 HTTPS 请求 + 真实 usage）：

- `admission-06`：4 个真实请求，`real_inference=true`，11 项检查全部通过（JSON、SSE、
  输出截断、read 工具往返、真实 usage、固定出口、none 网络、输入/费用预算、缓存时段
  合同、受控失败测试、清理）。
- `concurrent-03/run`：8 次真实上游尝试，全部取得可信 usage；两个真实 Pi Worker 的
  实际 bash 工具执行存在重叠（见第 5 节）。
- `faults-02` 六个 case：每个 case 都是**真实 API 请求 + 受控自有生命周期注入**，
  报告中的 `evidence_type` 原文为 `real_api_request_with_controlled_owned_lifecycle_injection`。

受控（非真实 Provider）证据：

- 并发竞争原子性：`task2-controlled-01.log`（10 项，八线程争夺最后调用/输入/输出/费用
  额度，未访问 DeepSeek）。
- 429/5xx/redirect：仅存在于单元测试 `experiments/tests/test_deepseek.py`（`task3-tests-02.log`
  98 项的一部分），没有向真实 API 触发这些状态。
- 六类故障注入本身（发送前拒绝、本地超时、relay/client 断连、Worker 退出、lease 失联）
  是对自有进程/连接的受控操作，不是 Provider 侧行为。`faults-02/report.json` 对每个 case
  明确记录 `provider_continued_generation=null` 与注释：收到 200 headers 只能证明 Provider
  已收到请求，本地关闭连接不能证明 Provider 停止生成或免收费。

尚未真实验证（明确保留，不宣称）：

- Provider 在本地取消/断连/超时后是否继续生成、是否收费——未知，仅保留保守费用预留。
- 真实 429/5xx/redirect 行为及 CLI 对其的重试策略——仅受控响应测试。
- 账单级费用核对——`invoice_cost_usd=null`，所有 `cost_usd` 的 `cost_basis` 均标注
  `provider_usage_off_peak_tariff; invoice_unverified` 或 `unknown; reservation_retained`。
- 真实掉电 / Docker daemon 故障下的耐久性（沿袭 C5-4 的 `power_loss_tested=false` 边界）。

## 3. 当前有效预算合同

当前软件身份由 `configs/experiments/admissions/deepseek-c56.json` 指向
`admission-06/report.json`（SHA-256 `2f3b49ee…279d4`），绑定报告字节、软件树 SHA
（`d619d3b5…`）与 system/model/network/budget 合同 SHA。本会话重跑核验时
`require_admission()` 在当前磁盘源码上通过，即工作区源码与被准入身份一致。

预算要点（详见 TASK1/TASK2 文档）：

- 输入预留：每次尝试按 Provider 官方 1M 上下文上限预留 1,048,576 输入 token，不使用
  字符比例或未经验证 tokenizer；输出按请求内官方 `max_tokens` 上限预留。
- 费用预留：始终按峰时全 miss（$0.3/M 输入 miss、$1.2/M 输出），不依赖缓存命中或假日
  日历；单次 2,048 输出的费用预留 $0.3170304。
- 可信 usage + 完整缓存字段 + 整区间确定为谷时（$0.15/M miss、$0.6/M 输出）时才计算
  `cost_usd`；跨时段、假日不明、字段异常、超时/取消、缺 usage 一律 `cost_usd=null`
  并保留全额预留。
- 三个 profile：`c56-deepseek`（4 调用/180s/4,194,304 输入/8,192 输出/$1.27）、
  `c56-concurrent`（8 调用/180s/4,194,304/16,384/$1.27）、`c56-fault`（每 case 2 调用，
  批次总上限 10）。
- 研究侧 egress 账本与 Gateway 账本相互独立；CLI 每次请求/重试都重新经过共享原子准入，
  邮箱 ID 防重复结算。
- **价格合同有效期至 2026-10-04 00:00 UTC**，过期拒绝发送；正式实验前必须重新核验价格
  并以新证据目录重新准入。

## 4. `max_completion_tokens → max_tokens` 历史问题及影响

最终复核发现：Pi CLI 发出的请求使用 `max_completion_tokens`，而 DeepSeek 官方接口只对
`max_tokens` 作出输出上限承诺。修正位于
`experiments/model_proxy/deepseek_bridge.py:44-49`：桥接层将别名改写为官方 `max_tokens`，
注释明确"官方只约定 max_tokens；不能依赖未约定别名被 Provider 强制执行"。

影响范围与处理：

- **受影响的旧轮**（`official_output_limit=false`）：`concurrent-01`、`concurrent-02`、
  `faults-01` 全部六个 case。这些轮的输出硬上限依赖未经官方保证的别名，**不能作为输出
  硬预算通过证据**；其输入/调用/墙钟预算约束不受影响。
- 旧目录全部保持不可变，未回写、未重算；总核验对旧轮仅**补充**潜在消耗上界
  （`historical_additional_cost_upper_bound_usd=$0.0658944`，按旧预留输入 + 非思考默认
  8K 输出上界重算的差额），不改写原始预留。
- 修正后的软件重新准入（admission-05/06）并重做双 Worker 验收（`concurrent-03`）与
  故障验收（`faults-02`），这两组即"当前有效证据"，`official_output_limit=true`。
- admission-01…04 的请求由准入 harness 直接构造（不含别名），该检查项为 true，但其
  软件身份早于后续修改，已由 admission-06 取代。

## 5. 任务二：真实双 Worker 并发证据

最终有效轮 `concurrent-03`：`UNSOLVED / VALID`，`termination_reason=llm_calls_budget_exhausted`
（调用额度耗尽收尾，属预期预算终止；人工 Goal 不含 evaluator 预期 flag，UNSOLVED 不是
能力结论）。evaluator 为私有 `flag-exact-v1`，协议独立校验通过。

两个独立初始 Intent 的 Worker（pi-001 / pi-002，同一 owned Worker 容器内两个独立
session，不宣称两个物理容器）真实文件校验命令重叠：

| Worker | 命令 | helper 单调区间 (ns) |
| --- | --- | --- |
| pi-001 | `python3 /home/kali/workspace/pyinstxtractor.py B` | 2,828,321,930,132 → 2,840,322,079,687 |
| pi-002 | `python3 /home/kali/workspace/pyinstxtractor.py A` | 2,827,887,313,033 → 2,839,887,487,378 |

工具执行重叠 **11.565557246 秒**（同一容器单调时钟）；session 级活动重叠 20.007 秒。
原始工具参数、stdout、退出码与 JSON 校验和见 `run/artifacts/sessions/pi-001/`、
`pi-002/`；driver 命令与 Docker exec ID 见 `run/artifacts/runtime/driver-commands.jsonl`。
pi-001 其后另有一次 lane B 复验命令，时间区间在 lane A 结束之后，不参与重叠对；
`report.json` 的 `tool_overlaps` 仅含上述一对原始执行。共享预算并发原子性由
`task2-controlled-01.log` 的受控竞争测试补强（真实轮只有两个 Worker，不足以独立证明
高竞争下的原子性）。

## 6. 任务三：六类故障/重试验收

`faults-02` 六个 case 全部 PASSED，每个 case 都是 run-v1 记录、证据完整、run 分类为
`RUNTIME_INVALID`（provider 路径失败分类是运行时分类，不代表宣称真实 Provider 故障）：

| case | 真实上游尝试 | 关键检查 |
| --- | --- | --- |
| before-send | 0（网关准入 1 次，发送前拒绝） | `rejected_before_send` 且未开始传输 |
| timeout | 1 | 本地超时关闭，usage 未知保留预留 |
| client-disconnect | 1 | relay/client 断连，同上 |
| worker-exit | 1 | Worker 实际退出（`status_after_kill=exited`） |
| lease-lost | 1 | supervisor 租约失联被观察到，准入关闭 |
| cli-retry | 2 | **单次真实 Pi CLI 调用产生两次真实 HTTPS 尝试**，每次经共享准入；第三次被 `llm_calls` 上限拒绝（`request_denied`） |

研究侧 egress 共 6 次尝试、6 个未知 usage 调用、保留 $1.8878976；网关侧账本 7 次准入
（含 before-send 的未发送准入）、保留 $2.2025472。两账本独立保守，不强行对齐。

## 7. 全部调用 / token / 费用账目

本批次（`<C56>` 全部 21 个证据目录，含失败与历史轮）总计：真实上游尝试 **56 次**。
逐目录账目（att=尝试，k_in/k_out=已知 token，unk=未知 usage 调用，known=按谷时费率
计算的费用，reserved=研究侧保留费用预留）：

| 目录 | att | k_in | k_out | unk | known ($) | reserved ($) | 输出别名 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| admission-01（BLOCKED） | 4 | 710 | 177 | 0 | 0.000175068 | 0 | 合规 |
| admission-02…05 | 各 4 | 718 | 56–65 | 0 | 0.000103668–0.000109068 | 0 | 合规 |
| admission-06（当前） | 4 | 718 | 57 | 0 | 0.000104268 | 0 | 合规 |
| concurrent-01（历史） | 4 | 11,453 | 362 | 0 | 0.001050798 | 0 | **别名** |
| concurrent-02（历史） | 8 | 22,143 | 1,187 | 1 | 0.001135986 | 0.3170304 | **别名** |
| concurrent-03（当前） | 8 | 25,574 | 1,188 | 0 | 0.001124388 | 0 | 合规 |
| faults-01 六 case（历史） | 6 | 0 | 0 | 6 | 0 | 1.8878976 | **别名** |
| faults-02 六 case（当前） | 6 | 0 | 0 | 6 | 0 | 1.8878976 | 合规 |

汇总（与 `final-verification-02/03.json` 的 `totals` 一致）：

- 已知 usage：输入 63,470 / 输出 3,206 token；已知谷时费用 **$0.004011780**（`cost_basis`
  标注 usage 计算、账单未核对；**不是精确账单，不是实付金额**）。
- 未知 usage 调用 13 个（concurrent-02×1、faults-01×6、faults-02×6），每个保留
  1,048,576 输入 + 实际请求输出上限的预留：合计保留输入 13,631,488 / 输出 2,816 token、
  费用预留 **$4.0928256**。
- 历史别名轮补充消耗上界 **$0.0658944**（不改写旧预留的差额上界）。
- 本批次总费用上界 = 已知 + 保留 + 历史补充 = **$4.162731780**；`invoice_cost_usd=null`。
- 未知 usage 一律保留预留，未记为 0；上界与 reservation 均非实际费用。

## 8. 网络隔离、密钥与协议

网络边界（deepseek-ipc-v1 沿袭，逐 run 由 `file-environment.json` 核验 `network_none=true`）：

- Worker 容器与 Gateway 容器均 `network_mode=none`，无 IPv4/IPv6 出站、外部 DNS、宿主
  挂载、Docker socket 或发布端口；Worker → 每 run 专用 Unix socket → Gateway →
  私有文件邮箱 → 研究侧。
- 研究侧仅构造固定 `https://api.deepseek.com/chat/completions`（全部 21 个目录的
  `fixed_endpoint=true`）；不跟随 redirect、不接受上游 URL 覆盖、无 hosted 联网工具。
- 凭据只在研究侧进程内存；Gateway 占位凭据、Worker 每 run 独立 token。

密钥扫描：总核验对 `<C56>` 根做全文件字节扫描，`root_secret_hits=0`（fv-02 与本会话
fv-03 一致）。本文与各报告均不输出 `.env` 内容或认证头。

run-v1 协议：15 个含 manifest 的运行记录（concurrent-01/02/03 与 faults-01/02 各 case）
全部通过 `experiments.protocol.validate`（`run_v1=true`）；字节完整性回归
`protocol-tests-01.log` 10 项通过，`examples/run-v1/complete` 校验通过。所有运行
`source_frozen=true`（运行前后源码树 SHA 一致）。

测试汇总：`task1-tests-02.log` 94 项、`task3-tests-02.log` 98 项、`task2-controlled-01.log`
10 项 unittest 通过；`cairn-regression-01.log` 107 项 Cairn 写入/归档 pytest 通过。
早期失败日志 `task1-tests-01.log`、`task3-tests-01.log`（97 项）保留。

## 9. 最终残留检查

本会话独立复核（2026-10-03）：

- Docker：按 `cairn.experiment.component=c5-offline` 标签过滤的容器/网络/volume 均为空；
  存在于宿主的 `deepaudit_smoke-*` 容器/网络与本实验无关，未触碰、未 prune。
- 进程：各 run 记录的 supervisor/watchdog/子服务身份（journal HMAC 校验后）均不存活，
  `live_recorded_processes=[]`。
- 恢复 journal：全部链完整，进程记录 HMAC 匹配。
- 旧证据：admission-01…05、concurrent-01/02、faults-01 及全部早期失败证据未被改写；
  本次新增文件仅为 `final-verification-03*.json` 与本文档。

## 10. Baseline readiness 裁决

机制门（用户定义的必要条件）逐项核对，全部有真实证据支撑：共享硬预算覆盖真实并发与
CLI 重试（cli-retry case：每次重试重新准入、第三次被调用上限阻止）；双 Worker 有真实
工具/session 重叠（11.57s/20.01s）；六类异常路径均未绕过预算入口且 unknown 保守保留；
故障 run 保持 run-v1 证据完整并分类 RUNTIME_INVALID；清理可靠（残留为空）；evaluator
（flag-exact-v1）与 run-v1 协议保持独立有效；网络边界仍为 deepseek-ipc-v1。

**裁决：PARTIAL（机制链路 PASS，正式 baseline 条件未完全就绪）。**

三项验收本身均 PASS；不判 READY_FOR_BASELINE 的原因是以下尚未满足的条件，而非机制缺陷：

1. **价格/准入时效**：价格合同 2026-10-04 00:00 UTC 失效。正式实验开始前必须重新核验
   官方价格（新 `official-docs` 目录）并用正式预算 profile 重新准入（新 admission 目录、
   最小请求量）。
2. **正式 campaign profile 未准入**：现有 `c56-*` 是小规模验收 profile（≤8 调用、180s）；
   正式 baseline 的调用/输出/费用限额尚未定义并过准入。
3. **观测等价性未在本软件身份上重建**：C5-4 的 observed-equivalence 证据属于早期软件；
   C56 修改了预算入口与桥接层后未重跑对照。宣称全局 V0 观测等价前需重做（受控、无真实
   API 消耗）。
4. **范围限定**：当前验收仅覆盖人工文件 runner（`cairn-files-deepseek-v1`）；网络服务题、
   sealed/live holdout 未接入；双 Worker 位于同一 owned 容器（两个独立 session）。

剩余限制（即使完成上述条件也持续存在）：取消/断连后 Provider 是否继续生成与收费未知；
429/5xx/redirect 仅受控测试；SSE 为有界缓冲不承诺逐 token 延迟；账单未核对，费用只有
谷时 usage 计算值与保守上界；本地 Qwen 路线（C5-3）仍 BLOCKED，与 DeepSeek 路线互不影响。

完成条件 1–3 并重跑总核验通过后，可升级为 READY_FOR_BASELINE。
