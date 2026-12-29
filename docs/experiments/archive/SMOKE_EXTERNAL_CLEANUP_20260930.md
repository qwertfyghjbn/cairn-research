> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# run 结束后的外部清理与 S2 / S4 复跑

日期：2026-09-30。仓库：`D:\cairn-research\research_workspace\cairn`。
分支：`research/cairn-component`。

## 结论

已在实验测试层实现 `external-run-finalizer-v1`，本次没有修改 Cairn 源码、默认 prompts、
调度或 Fact–Intent 语义。两次 S2 和一次 S4 均通过本轮接入及外部清理检查。
运行前后 Cairn Python 源码与默认 prompts 的 SHA-256 一致；保留工作区原有修改。

| 场景 | 独立判定 | 任务检查 | Cairn 自行回收存活 Worker | 外部清理 | 耗时 |
| --- | --- | --- | --- | --- | --- |
| S2-1 | SOLVED | 复制字节与 Fact 正确，Explore → Reason → Complete | 通过 | 无残留，回收 2 个孤儿僵尸 | 29.2 秒 |
| S2-2 | SOLVED | 复制字节与 Fact 正确，Explore → Reason → Complete | 通过 | 无残留，回收 2 个孤儿僵尸 | 31.5 秒 |
| S4-1 | UNSOLVED，有意停止 | 真实慢任务启动后停止，无 done.marker、无后续 CLI、图稳定 | 通过，包括慢任务子进程 | 无残留，回收 5 个孤儿僵尸 | 21.3 秒 |

三次逻辑 CLI 并发峰值均为 1，无活动 Intent claim 或 Reason lease，provider 请求均成功，
实际 thinking 参数为 `none`，reasoning tokens 为 0。最终补充审计也未发现记录身份对应的残留。

本轮没有复现上次 S2 的存活 git 辅助进程残留，因此不能据此声称 Cairn 内部问题已修复。
真实存活孤儿、独立 session 后代及 TERM→KILL 路径由无模型回归验证。原测试失败历史保留。
S3 的空 Reason 输出拒绝和错误 completed 声明仍是独立问题，本次没有修改或复跑 S3。

## 实现边界与结束顺序

外部模块：`experiments/runtime/process_scope.py`；接入脚本：`scripts/smoke_single_worker.py`。

1. 专用 Linux 测试进程在 run 开始前成为 subreaper，跟踪本次 run 的后代进程。
   退出父进程留下的孤儿被接管，即使后代另建进程组或 session，也能在结束时被发现。
2. 运行期间只采样，不发清理信号，不因单次 Worker CLI 退出而删除后台服务。
3. Project 完成、主动停止或耗尽预算后，保留原有 15 秒自然清理观测，并观察两个调度周期。
   保存独立判定、图快照、导出和工作目录 artifact；关闭 Dispatcher、Server，备份数据库。
4. 外部 finalizer 对仍存活的所属进程发送 TERM，宽限 5 秒，再对剩余进程发送 KILL，
   最多再等 10 秒。回收接管的僵尸，记录所有信号、错误和剩余身份。
5. 确认清理成功后删除临时工作目录。异常路径也调用 finalizer；清理失败时保留临时目录。

进程身份使用 PID 与 `/proc` 启动时间共同确认，信号经 pidfd 发送，避免 PID 复用误杀。
当前 WSL Python/libc 未导出 pidfd 封装，因此 x86_64 使用本机头文件核对的 Linux syscall。
清理不依赖进程名或历史 PGID。已有旧结果的兼容审计仍保留原进程组检查方式。

scope 建立时拒绝已有子进程；存续期间创建的所有子进程必须属于本 run。未来并行运行
需要每个 run 独立 supervisor，不能将此模块直接放进共享进程同时管理无关任务。
实现范围为 Linux 本地后代进程，未覆盖 Docker 容器资源，也不保证 supervisor 自身被
SIGKILL/OOM 终止后的回收；这种情况需要更外层的容器或 cgroup 生命周期管理。

原 Cairn 的停止路径继续负责取消任务和清除 lease；外部层不会改图或伪造 lease 清理。
新评估版本为 3，分别记录 `natural_worker_cleanup_passed`、`external_cleanup_passed`、
`leases_clear`。外部回收成功不再被误归类为 Cairn 自行回收成功。
未来比较各 system 时必须固定并声明这一外部清理规则。

## 验证

无模型回归 **7 项通过**，其中 5 项检查真实进程管理，2 项检查冒烟脚本收尾：

- 父进程正常退出后，另建 session 的子进程保持存活，跨下一执行步骤后由 run finalizer 回收。
- 忽略 TERM 的进程在宽限后收到 KILL，且最终退出。
- 存在无关子进程时拒绝建立 scope，该子进程不被清理。
- 错误启动时间的 PID 身份不会收到信号。
- run 异常路径回收所属子进程；清理可重复调用。
- 冒烟脚本准备阶段发生异常时，先回收真实子进程，再删除临时目录并记录 RUNTIME_INVALID。
- 外部清理失败时，门禁失败且保留临时目录供诊断。

字节完整性回归 **10 项通过**；已提交的 run-v1 示例校验通过。源码编译检查与
`git diff --check` 通过。本次没有变更 Cairn 内部逻辑，未重复整套 Cairn pytest。

真实复跑条件与前一轮一致：WSL `Ubuntu-22.04-D`、Node `22.22.2`、Codex CLI `0.159.0`、
`local` 模式、`deepseek-flash`、thinking disabled、各 Worker/Project 并发上限为 1。
只运行人工文件任务，使用已授权的 DeepSeek 官方 API，没有运行 benchmark 或 Docker Worker。

本轮 **14 次 API 请求，135,646 tokens**。68 个当时已有证据文件的密钥扫描未发现真实密钥。
Worker 只持有代理占位认证值，真实密钥由外部转发器在内存中用于官方认证。

## 证据与协议有效性

新证据目录：`smoke-results/20260930-stage3-external-cleanup/`。

- `summary.json`：三次任务检查与清理结果。
- `test-plan.json`、`source-integrity.json`：固定条件与 Cairn 源码、prompt 完整性。
- 每个 case 的 `pre-cleanup-result.json`：外部清理前的独立判定与自然清理状态。
- 每个 case 的 `external-cleanup.json`：观察过的进程身份、清理前状态、信号及剩余进程。
- 每个 case 的 `owned-process-observations.jsonl`：运行期间只读的后代进程采样。
- 每个 case 的日志、CLI trace、输入输出、图、数据库及最终 `result.json`。
- `cleanup-audit.json`、`verification.json`：补充审计、密钥扫描与协议验证结果。

已按仓库要求执行 `python -m experiments.protocol.validate <本轮目录>`，退出码为 1，
原因是接入冒烟目录尚未生成 run-v1 的 manifest、metrics、标准事件流等必需文件。
原始诊断保存在 `protocol-validation.log`；本轮仅标记接入及外部清理检查通过，
**不标记为完整 run-v1 协议有效，不用于正式 benchmark 能力比较**。

## 重跑

无模型回归，从仓库根目录在 Linux Python 环境执行：

```text
python -m unittest discover -s experiments/runtime/tests -v
```

真实复跑需使用不存在的新结果目录，保留既有证据：

```powershell
wsl -d Ubuntu-22.04-D -- env PATH=/home/lqs/.nvm/versions/node/v22.22.2/bin:/usr/local/bin:/usr/bin:/bin /mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python /mnt/d/cairn-research/research_workspace/cairn/scripts/smoke_single_worker.py --env-file /mnt/d/cairn-research/.env --output /mnt/d/cairn-research/research_workspace/cairn/smoke-results/<新ID> --cases S2-1 S2-2 S4-1
```

对既有目录添加 `--audit-existing` 可只执行进程审计，不调用 API。
