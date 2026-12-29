> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# 第四阶段：2 Worker 接入冒烟

日期：2026-09-30。仓库：`D:\cairn-research\research_workspace\cairn`。
分支：`research/cairn-component`。只运行人工本地文件任务，不运行 benchmark。

## 结论与门禁

**2 Worker 的并发执行、独立结果写回和停止接入通过；在固定外部 finalizer 下，run 资源全部回收。**
本次未修改 Cairn 源码、默认 prompts、scheduler、Fact–Intent 语义或内部取消逻辑。
运行前后 Cairn Python 源码与默认 prompts 的 SHA-256 一致，保留工作区已有修改。

| 测试 | 实际并发与独立判定 | 停止与清理 | 结果 |
| --- | --- | --- | --- |
| M1-1 | 两个 Explore CLI 重叠 5.64 秒；两个输出字节及各自 Fact 正确，SOLVED | 自行回收存活 Worker；外部清理后无残留 | 通过，35.0 秒 |
| M1-2 | 两个 Explore CLI 重叠 5.13 秒；两个输出字节及各自 Fact 正确，SOLVED | 自行回收存活 Worker；外部清理后无残留 | 通过，35.2 秒 |
| M2-1 | 两个真实慢任务均启动并同时存活；有意停止，UNSOLVED | 两个 Worker 被取消，lease 清除；两个慢任务子进程由外部 TERM 回收 | 按外部清理门禁通过，32.3 秒 |

三个测试的逻辑 CLI 并发峰值均为 2，图中的活动 Intent claim 峰值为 2。没有发现同一
Intent 被两个 CLI 同时执行，也没有发现同一具名 Worker 同时执行两次 CLI。
输入保持不变，没有 provider 故障或输出契约拒绝，实际 thinking 为 `none`，reasoning tokens 为 0。
结束后的进程审计确认所有记录身份均已回收。

**M2 不能标记为 Cairn 自行清理全部工具子进程成功。** 两个 Worker CLI 已被取消，但
两个另建进程组的慢任务子进程仍存活，最终由 run finalizer 回收。原始结果中的
`natural_worker_cleanup_passed=false` 被保留，没有用外部清理成功覆盖这个发现。

## 固定条件与 fixture

- WSL `Ubuntu-22.04-D`、Node `22.22.2`、Codex CLI `0.159.0`、`local` 执行模式。
- 模型 `deepseek-flash`，thinking disabled，使用已授权的 DeepSeek 官方 API。
- 一个真实 Server、一个真实 Dispatcher、一个 Project、两个具名 Worker：`codex-1`、`codex-2`。
- `max_workers=2`、`max_project_workers=2`、`max_running_projects=1`，每个 Worker `max_running=1`。
- 两个 Worker 使用独立 `CODEX_HOME`，加载相同模型与 provider 配置，共享 Project 工作目录。
  通过 Cairn 已有的 Worker `env` 配置实现，没有修改 adapter 或 runtime。
- Bootstrap 关闭。启动 Dispatcher 前，通过 Server API 创建两个来源为 origin 的独立 Intent。
- M1：分别复制 `input_a.txt → copied_a.txt`、`input_b.txt → copied_b.txt`。输入包含独立随机值，
  预期值不直接写进模型的任务描述；每个 Intent 的返回 Fact 必须包含它自己读取的值。
- M2：分别执行不可修改的 `slow_probe_a.py`、`slow_probe_b.py`，每个脚本写出自己的 running
  标记后等待 90 秒。只有两个实际子进程均被观察到存活，测试端才通过 Server 改为 stopped。
- 总 wall-clock budget 为 120 秒，从启动 Dispatcher 后计时。Explore timeout 45 秒、
  conclude 15 秒，Reason 30 秒；自然清理观察宽限 15 秒，外部 TERM 5 秒、KILL 10 秒。
- 每 case 最多 20 次模型请求，整轮最多 64 次。CLI healthcheck 关闭，保留已有本地 CLI 可用性检查。
- 运行期间只有只读观测与预先声明的主动停止，没有人工追加 Fact、Hint 或 Intent。

结果属于当前本地 CLI 接入条件，尚不覆盖冻结 Docker 镜像中的 Codex `0.118.0`，不作
多 Worker 能力优于单 Worker的结论，也没有宣称模型 seed 可确定性复现。

## 并发与 claim 证据

双 Worker CLI 各自写独立的 `<invocation>.lifecycle.jsonl`，统一 trace 由外部 supervisor
结束后合并。写入使用 `experiments/protocol/io.py`，每个文件只有一个写入者，避免并发
追加同一文件干扰证据。记录原始 argv、Intent、Worker 名、进程组、原生 CLI 子进程 PID、
stdout/stderr 和退出码；包装器保持真实 CLI 的参数、输出及退出码。

并发判定同时要求：

1. 两个不同 Worker、不同 Intent 的 Explore 执行区间有重叠。
2. 进程采样中两个 Explore 对应的原生 CLI 子进程同时存活。只出现 Reason 与 Explore
   的混合并发、辅助进程组残留或串行调用，不足以通过这一检查。
3. 图中同时观察到两个活动 Intent claim；所有执行区间没有同 Intent 或同 Worker 重叠。

严格复核分别有 19、17、19 个双 Explore 原生进程同时存活的采样点。M2 的取消可能使
CLI 来不及写 finished，因而不将它的推算区间时长当作精确执行耗时；并发结论依据实际采样
与两个真实慢任务同时存活的记录。

两次 M1 中，第一个 Fact 写回时 Reason 曾与仍在执行的另一个 Explore 并行。Reason 的
旧图快照还有未关闭 Intent，返回空 data；第二个 Fact 写回触发下一次 Reason，并引用
`f001` 与 `f002` 完成 Project。这是原有 scheduler / checkpoint 路径，没有输出拒绝。
独立 evaluator 检查两个实际输出、两个初始 Intent 的关闭状态以及各自指向的 Fact，
不只依据 Project.completed。

## M2：外部 finalizer 的实际兜底

停止记录确认真实子进程：a 的 PID 1569 / PGID 1568，b 的 PID 1618 / PGID 1618。
两个 Worker 均记录 `explore cancelled ... reason=stopped`，之后没有新增 CLI 调用，
图在两个调度周期后保持稳定，没有活动 Intent claim 或 Reason lease，也没有 done 标记。

保存图、输出、独立判定并关闭 Dispatcher / Server 后，外部清理仍发现两个慢任务及
一个存活 bash 辅助进程。finalizer 对 PID 1569、1616、1618 发出 TERM，随后全部退出，
没有使用 KILL。接管的孤儿僵尸也被回收；最终 remaining 为空。

这确认当前内部取消不能覆盖所有独立进程组的工具后代；本次保留该行为，通过已固定的
run 结束后清理规则处理。未来 4 Worker 或正式运行器继续沿用同一外部资源边界。

## 验证与用量

- 外部清理、脚本异常收尾、并发判定和双 CLI trace 回归 **16 项通过**。
- 字节完整性回归 **10 项通过**，已提交的 run-v1 示例校验通过。
- 源码编译检查与 `git diff --check` 通过；本次没有改动 Cairn 内部代码，未重复整套 Cairn pytest。
- 真实复跑 **34 次 API 请求，341,349 tokens**；没有根据 token 数猜测费用。
- 116 个当时已有证据文件的扫描未发现真实 API 密钥。真实密钥仅在外部代理内存中用于官方认证。

## 证据与协议边界

新证据目录：`smoke-results/20260930-stage4-two-worker/`。

- `summary.json`：本轮三个 case 的原始评估结果。
- `verification.json`：严格并发复核、清理审计、源码完整性、用量和密钥扫描。
- `test-plan.json` / `source-integrity.json`：固定条件、Cairn 源码和 prompt 哈希。
- `harness/` / `harness-snapshot.json`：实际运行时使用的六个未提交脚本和支持模块的字节快照。
- `analysis-checker.py`：严格复核使用的判定代码，SHA-256 记入 verification。
- 每 case 的 `fixture-plan.json`、初始 / 最终图、图与进程采样、数据库、工作目录、CLI trace 和日志。
- 每 case 的 `multi-worker-checks.json` 与 `reviewed-multi-worker-checks.json`：原始评估和更严格的
  双 Explore 原生进程复核。原始证据不覆盖、不重新计算 artifact 哈希。
- 每 case 的 `pre-cleanup-result.json` / `external-cleanup.json`：外部清理前的事实和清理信号。
- `cleanup-audit.json`：结束后的进程身份审计。

已执行本轮目录的 run-v1 验证，退出码为 1，原因是冒烟目录尚缺 manifest、metrics、
标准 events 等协议必需文件；诊断保存在 `protocol-validation.log`。因此本轮只标记
接入及外部清理门禁通过，**不标记完整 run-v1 协议有效，也不作为正式 benchmark 结果**。
之前 S3 的输出拒绝和错误完成声明继续保留为独立失败素材。

## 重跑

入口：`scripts/smoke_multi_worker.py`，复用单 Worker 脚本的 Server / Dispatcher / API
接入和外部 finalizer；双 Worker 独立判定在 `scripts/smoke_multi_checks.py`。

```powershell
wsl -d Ubuntu-22.04-D -- env PATH=/home/lqs/.nvm/versions/node/v22.22.2/bin:/usr/local/bin:/usr/bin:/bin /mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python /mnt/d/cairn-research/research_workspace/cairn/scripts/smoke_multi_worker.py --env-file /mnt/d/cairn-research/.env --output /mnt/d/cairn-research/research_workspace/cairn/smoke-results/<新ID>
```

默认执行 `M1-1 M1-2 M2-1`，可用 `--cases` 指定范围。结果目录必须不存在，以保留历史。
对已有目录使用 `--audit-existing` 可只审计进程，不调用模型。

当前可以继续规划 4 Worker 接入冒烟；正式 benchmark 前仍需完成 run-v1 运行器与独立 evaluator 接入。
