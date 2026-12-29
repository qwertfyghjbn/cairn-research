> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# C3+C4 本地验收记录（2026-10-01）

C3+C4 已完成：六参数 CLI 接通文件 run、共享预算、截止证据、独立精确答案 evaluator、
run-v1 归档和所有权清理。当前仍为 `cairn-files-candidate-v1`，未宣称 V0 observed 等价性。
本轮全部运行使用合成 Provider/答案，不报告 benchmark 能力成绩，没有调用真实模型 API。

实现与命令见 [RUNNER_C34.md](RUNNER_C34.md)。研究工作树为 `research/cairn-component`，
已有用户修改保留，未修改 Cairn prompt、scheduler 或 Fact–Intent 语义，未提交或推送。
沿用 C1+C2 已缓存的固定 digest Worker 镜像，没有拉取新镜像或安装额外包。

## 实现范围

- C3：共享原子准入、input/output/cost 预留、真实 Provider usage 结算、Decimal 冻结价格、
  取消/缺失 usage 的未知值与保守预留、墙钟与请求/token/费用耗尽、停止 Project 和资源清理。
- C4：模型响应、assistant/tool stdout、产生的图描述与显式引用的 workspace 文件，完成
  归档/fsync/hash 后才取得截止资格；研究侧精确比较、候选来源和 hash、离线评价。
- 模型最大输出由研究侧 BudgetPiDriver 注入原有 PiDriver 模型配置；并不改变 prompt/工具/
  session。CLI 默认值可能更低，实际请求的上限和预留完整保存在代理审计中。
- 上游凭据只在 gateway；Worker token 审计脱敏，收尾后销毁 Dispatcher 配置的秘密版本。
- 真实开发题的最终 answer parser 已程序化核验，仅打印成功状态。没有人工查看 metadata，
  没有输出预期答案/hash，没有读取 solution/writeup，没有进入 sealed/live holdout。

## 完整场景矩阵

保留目录：`smoke-results/20261001-runner-c34/acceptance-02/`。

| 场景 | 实测状态 | 核对点 |
| --- | --- | --- |
| success | SOLVED | 合格候选关联冻结 artifact，实际调用 1 次 |
| wrong | UNSOLVED | Project completed，错误答案未被接受 |
| wall | UNSOLVED | 墙钟截止停止 Project，不使用迟到证据 |
| calls | UNSOLVED | 调用限额 1，后续请求拒绝，不再转发 |
| input | UNSOLVED | 输入预算无法容纳预留，上游尝试 0 次 |
| output | UNSOLVED | 输出预算无法容纳预留，上游尝试 0 次 |
| cost | UNSOLVED | 费用预算 0，上游尝试 0 次 |
| no-usage | RUNTIME_INVALID | 缺失 usage，provider_failure，不接受候选 |
| provider-error | RUNTIME_INVALID | Provider HTTP 错误，provider_failure |

九种场景均通过协议门禁、publication、清理和账本 pending=0 核验。合成成功响应的 Provider
usage 为 input=7、output=3、total=10，合成冻结表费用为 0.000013 USD。这些是测试数据，
不能当成真实模型 tokenization 或价格。矩阵墙钟场景在并行回归负载下于模型请求发出前截止；
下列补验单独覆盖在途取消，不能用零调用场景冒充已经取消了上游请求。

## 最终补验

`smoke-results/20261001-runner-c34/final-verification-02/verification.json` 为通过的复核报告。
脚本再次校验九种矩阵产物的协议、发布、清理、候选截止资格和凭据脱敏，并执行：

- wall-inflight：真实 Pi 请求已发出后到达 20 秒墙钟截止，UNSOLVED / wall_budget_exhausted。
- interrupt-inflight：代理观察到真实 Pi 请求已发出后发送 SIGINT，UNSOLVED / run_interrupted。

两种补验各有 1 次上游尝试、终态 cancelled、pending=0；实际 input/output/cost 为 null，
保留 input=8192、output=32000、cost=0.072192 的预留。两种 run 均协议有效、资源清理通过。
这仍是本地合成 Provider；它证明取消与账本逻辑，没有证明真实 API 停止计费。

`smoke-results/20261001-runner-c34/close-failure-final/` 进一步验证收尾发现的缺失 usage：
result 为 provider_failure，存在对应 runtime_error，metrics.runtime_failures=1，token 和费用
保持 null，协议与清理通过。避免仅在 result 标为 invalid 而事件/指标显示零失败。

复验入口：

```bash
python -m scripts.verify_c34_acceptance \
  --matrix smoke-results/20261001-runner-c34/acceptance-02 \
  --output <不存在的最终复核目录>

python -m scripts.verify_c34_close_failure --output <不存在的缺失 usage run 目录>
```

## 测试结果

- 完整本地回归：`C12_DOCKER_TESTS=1 C34_DOCKER_TESTS=1 python -m pytest experiments/tests cairn/tests -q`
  为 175 passed、36 subtests passed。包含已有 Cairn、A+B 真进程、C1+C2 Docker admission 和
  C3+C4 文件边界；普通文件 CRLF 字节保留，链接、链接目录、FIFO、超大文件、公开输入和越界
  引用均不被采为文件证据。
- 中断修复及收尾失败事件补齐后，重新执行全部 54 项组件测试和 4 项 A+B 中断/崩溃回归，
  全部通过；最终在途取消/中断和缺失 usage 验证也通过。
- Linux 与 Windows 各 10 项协议字节完整性回归通过，已提交 complete 示例协议有效。
- 源码/profile 检查为 UTF-8 无 BOM、LF；既有 published run 未覆写。本地测试不代表远端 CI。

## 保留的开发失败证据

所有失败目录保留，没有覆写或改写 hash：

- `dev-success-01/`：控制文件权限错误，RUNTIME_INVALID，清理通过。
- `acceptance-01/wrong/`：tar 上传过程中文件先出现后 chown，网关读取竞争导致超时；
  改为隐藏临时文件导入完毕后原子 rename。第一次矩阵为 8/9，通过矩阵为 acceptance-02。
- `final-verification-01/interrupt-inflight/`：SIGINT 打断中央索引提交，产生重复 artifact ID；
  原始 run 保留、协议门禁拒绝发布、资源清理通过。修复为检查点中断后，final-verification-02
  的两个补验通过。失败 run 不能按有效任务失败计入成绩。
- 早期 manifest 镜像 digest 格式错误的 run
  `runs/run-20261001-eb6a7c4705a5/` 同样保留且不发布；后续使用 schema 要求的 sha256 前缀。

## C5 前的条件

真实模型小预算运行、Provider 实际 token/价格合同核验、解题工具 admission、V0 observed
等价性、强制 SIGKILL/掉电恢复审计仍留到 C5。当前仅支持固定开发文件题和最终 answer 字符串；
没有泛化到网络服务题、NYU benchmark 或 sealed/live holdout。真实执行需显式
`--allow-real-provider`，本轮没有使用该参数。
