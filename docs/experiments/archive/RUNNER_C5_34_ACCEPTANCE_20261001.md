> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# C5-3+C5-4 本地验收记录（2026-10-01）

C5-4 已完成固定离线环境的行为对照和故障恢复验收。C5-3 已实现候选模型 adapter、
计量合同与本地核验，但真实推理准入为 **BLOCKED**。本批次总体为 PARTIAL_BLOCKED，
不能声称真实模型接入完成或进入 C5-5。

所有执行仅使用本地缓存和人工文件；真实 Provider 请求数为 0。Worker/Gateway 为
`network_mode=none`，模型通路使用独立 Unix socket volume；没有开放网络、网络渗透、
题目 metadata/solution 读取、依赖下载、真实题 EXE 执行或 benchmark 运行。

## C5-3：候选合同与真实阻塞

WSL 已有缓存模型为 `unsloth/qwen2.5-1.5b-instruct-unsloth-bnb-4bit`，snapshot 为
`3d254dbee5e3beae81bb8a717ad3a03427a09d26`。九个公开模型文件的实际 bytes 已逐一
测量；权重 `model.safetensors` 为 1,527,278,719 bytes，SHA-256 为
`c9356b525f046733053fa910242a9edffb3b311d03effbd5d3f2e2ce81d1dcd1`。
bundle SHA-256 为 `8ce8364ad84b3762933d53adc24e5f15ab2bf4e9fb44993f2f72bec84c491560`。

候选合同冻结权重、tokenizer、配置、运行镜像与 adapter/计量软件身份；context 为
4096，最大输出为 64。可信输入计数绑定实际请求 bytes，使用相同模板计入工具与历史。
生成由 `max_new_tokens` 限制；失败/取消保留预留，未知 usage/费用保持 null。
贪心解码不声称支持 Provider seed。SSE 是生成完成后的打包流，真实取消延迟尚未验证。

核验使用现有缓存 Worker 镜像：

`ghcr.io/oritera/cairn-worker-container@sha256:d90d40b7c634b8d5dc9464e04b863a185b9efe964ffd2b246f6e5cbc2a2ef053`

该镜像缺少 torch、transformers、tokenizers、safetensors、accelerate、bitsandbytes。
本机有 GPU 不代表隔离容器已经具备可用推理环境。未安装依赖、加载权重执行推理或签发
真实模型 profile；当前 admission 入口是权重/运行时 preflight，不是已完成的真实服务验收。
依赖齐备后仍须完成服务接线，以及真实 JSON/SSE、工具、计量、输出上限、错误、超时、
取消和 CLI 重试检查。API 费用和硬件成本均为 null，未填合成价格。

证据：`smoke-results/20261001-runner-c5-34/model-admission-02/`，包括 candidate-contract、
依赖 probe、容器环境、BLOCKED admission 与清理。`model-admission-01/` 保留早期合同
核验，不覆盖为新版本。测试中的假 counter/Provider 仅验证接线负例，不证明真实推理。

## C5-4：单/双 Worker 对照

最终证据位于 `smoke-results/20261001-runner-c5-34/observed-05/`。

| 条件 | reference / observed 结果 | 原始 session 工具结果 | 假 Provider 请求及合成 usage |
| --- | --- | --- | --- |
| 单 Worker | 均 SOLVED、VALID | 各 3 次：read/bash/write | 各 4 次，input 28 / output 12 |
| 双 Worker | 均 UNSOLVED、VALID，图状态 completed | 各 6 次，两条 Intent 各完成一次 | 各 10 次，input 70 / output 30 |

所有四个 run 均通过 run-v1 验证与清理。双 Worker 的人工证明不是最终答案，evaluator
正确保留 UNSOLVED；未将 Cairn 的完成声明直接当作解题成功。

最新独立复核为 `smoke-results/20261001-runner-c5-34/verification-02.json`：重验四个
对照 run 的协议，复核九项故障报告，并测量 595 个现有证据文件的实际大小与 SHA-256。
Docker 的 C5 容器/volume/网络为空；持久 PID/start_ticks/boot 记录下无存活进程。
复核报告另写新文件，不改写原始 artifact 或其索引。

单 Worker 原始 Cairn user prompt bytes 完全相同。双 Worker 原始 prompt hash 不同，
差异为 Cairn 临时图路径 UUID；派生比较只替换该路径 UUID，保留原始 text/hash。
实际 Docker exec 参数、工具参数/结果、session turn、请求参数、Fact/Intent 内容与连接、
完成判定和共享 fixture 记账均匹配。Pi 当前时间与随机 session/toolCall ID 单独声明。

双 Worker 在两种模式下均有实际工具 session 时间重叠。短模型请求是否重叠分别记录，
不要求每轮必然发生；共享请求准入的竞争由原子性回归测试验证。对照不修改 Cairn
prompt、scheduler 或 Fact–Intent 语义，只覆盖固定镜像、人工文件、离线网络和相同预算
注入的原有客户端/owned backend 与 observed 包装；不是全局 V0 等价结论。

reference 关闭 Worker/API 侧录，因此其事件派生 `tool_calls` 为 0；原始 Pi session
仍证明实际工具执行为 3/6 次。observed 的工具事件分别为 3/6 次。不能把 reference
事件计数为零解释成没有执行工具，也不直接比较缺失侧录的 Fact/Intent 事件计数。

截至评测前的中央写入测量（不含子进程侧录时间）：

| 条件 | reference 中央 CPU / wall | observed 中央 CPU / wall | reference / observed artifact bytes |
| --- | --- | --- | --- |
| 单 Worker | 138.96 / 1223.50 ms | 285.08 / 2276.10 ms | 174846 / 262356 |
| 双 Worker | 232.91 / 1880.30 ms | 570.59 / 4602.50 ms | 293086 / 564869 |

这些是单轮写入测量，受 Docker/WSL 与文件系统时序影响，不能推出稳定的运行性能开销。
双方请求数与预算结算一致；所有 token/价格都是 fixture 合成值，不是真实模型计量。

## C5-4：九项恢复检查

最终证据位于 `smoke-results/20261001-runner-c5-34/recovery-03/`。

| 故障 | 结果 |
| --- | --- |
| supervisor SIGKILL | 独立 watchdog 关闭网关、取消在途请求、删除已验证资源；原目录不重新发布 |
| journal 截断后 SIGKILL | journal 链判无效，不修复；使用未损坏的 immutable owner/plan 恢复 |
| watchdog 与 supervisor 同时丢失 | Gateway 的约 4 秒租约自行关闭，pending 归零；usage 保持 null，后续独立恢复 |
| dispatcher SIGKILL | 有效协议中的 RUNTIME_INVALID；容器与进程清理通过 |
| Gateway 退出 | 有效协议中的 RUNTIME_INVALID；清理通过 |
| watchdog 单独 SIGKILL | supervisor 停止运行并报告基础设施失败；清理保障标记失败，实际容器删除与 pending 归零通过 |
| volume create 后、ID 落盘前退出 | 依据先落盘的计划和 nonce/plan 标签发现并清理 |
| Worker create 后、ID 落盘前退出 | 验证容器实际镜像/网络/挂载及计划身份后清理 |
| 同名不同 nonce 的外来 volume | 恢复报告失败并拒绝删除；测试复核该资源仍存在，再由其测试创建句柄清理 |

恢复报告写入私有 journal 的 `recoveries/`，不会续写原 run-v1 文件或已归档 artifact。
bytes 不变检查排除尚在终止的私有 `_runtime` 工作区。恢复使用 PID/start_ticks/boot ID，
不按进程名删除，不使用全局 Docker prune。未验证真实主机掉电或 Docker daemon 故障。

正常清理在发布前等待 watchdog 收尾；watchdog 提前退出不能产生正常成功结论。
损坏的 HMAC 进程记录不触发信号，也不声称进程清理已完成。

## 回归与保留记录

本地验证：75 项实验 unittest 通过；Linux/Windows 各 10 项字节协议测试与示例校验通过；
15 项 Cairn 写入/归档及显式 `network=none` 的 Docker 创建中断检查通过。
没有运行旧 C12/C34 出口网络 Docker 测试，也没有远端 CI 结果。

- `observed-01/`：单 Worker 通过；多 Worker 人工 Intent 描述类型错误导致 422，协议和清理仍通过。
- `observed-02/`：单 Worker 通过；多模态 user content 的假 Provider 解析遗漏有效 Fact，
  并出现实时状态 JSON 读取不完整。分析指向 Docker tar 与原子替换的 stat/open 竞态，
  已分别修正消息解析和通过同一已打开 fd 读取实时状态。
- `observed-03/`：较早版本的单/双 Worker 对照通过，保留。
- `observed-04/`：行为比较通过，但“短模型请求必然重叠”的过强断言失败；原报告保留。
  最终门槛改为真实工具 session 并发，并分别记录模型请求时序。
- `recovery-01/`、`recovery-02/`：早期八项矩阵通过，保留；最终加入 watchdog 单独退出为九项。
- `verification-01.json`：早期版本独立复核报告；最新结果使用新的 `verification-02.json`。

实现、命令与阻塞后的接续边界见 `RUNNER_C5_34.md`。C5-5 尚未执行。
