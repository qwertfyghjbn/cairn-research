> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# 第三阶段：单 Worker 冒烟测试

日期：2026-09-30。研究仓库：`D:\cairn-research\research_workspace\cairn`。
分支：`research/cairn-component`。本轮使用真实 Server、Dispatcher、Codex CLI 和
DeepSeek 模型，测试人工本地文件任务，不运行 benchmark。

## 结论与门禁

**单 Worker 基础执行链路正常，但整体门禁未通过。**

| 任务 | 次数 | 独立判定 | 生命周期与发现 |
| --- | --- | --- | --- |
| S1 Bootstrap 直接完成 | 2 | 两次 SOLVED；复制字节与 Fact 值均正确 | 两次正常清理，通过 |
| S2 Explore 写回、Reason 完成 | 首轮 2 次，诊断补跑 2 次 | 四次 SOLVED；Explore 与 Reason 均执行 | 三次正常清理，一次后台 git 进程超过 15 秒宽限；总体未通过 |
| S3 不存在目标的反例 | 1 | UNSOLVED；负面证据正确，未伪造 found.txt | 模型连续五次返回被契约拒绝的空 Reason 输出，随后错误宣告 completed |
| S4 运行中停止 | 1 | 有意停止，UNSOLVED | 真实慢任务启动后停止；Worker、慢任务子进程及 lease 均回收，通过 |

所有场景的逻辑 CLI 并发峰值均为 1，模型请求成功，实际参数为 `effort=none`，没有
provider 故障。本轮尚不具备直接进入正式多 Worker 实验的条件，应先稳定正常完成后的
进程回收路径。S3 同时验证了独立 evaluator 的必要性。

## 冻结条件与观测方式

- WSL：`Ubuntu-22.04-D`；Node `22.22.2`；Codex CLI `0.159.0`。
- Provider：`https://api.deepseek.com`；模型：`deepseek-flash`；thinking：`disabled`。
- 执行模式：`local`。每次测试拥有独立 Server、数据库、Project、工作目录和 CLI 配置。
- `max_workers`、`max_project_workers`、`max_running_projects`、Worker `max_running` 均为 1。
- 使用原 `default` prompts。测试前后全部 Prompt SHA-256 一致；没有修改调度逻辑或图语义。
- local driver 使用独立 CLI 配置加载模型、provider 和 `model_reasoning_effort="none"`；
  execute 与 resume 自动使用同一配置。没有修改第二阶段发现的容器 adapter 固定 high 行为。
- 外部 CLI 观测包装器记录调用、PID、进程组、stdout/stderr，并保持原 CLI 的参数、输出
  与退出码。API 转发器只设置官方认证头，不修改请求 JSON。
- Worker 使用占位认证值。真实 API 密钥只保存在外部转发进程内存中。
- S2、S3 的初始 Intent 在启动 Dispatcher 前通过 Server API 建立，属于测试 fixture；
  运行中没有人工添加 Hint、Fact 或 Intent。
- S1、S2、S4 总时限 120 秒；S3 总时限 60 秒，从 Dispatcher 启动后计时。
  Bootstrap/Explore timeout 为 45 秒、conclude 为 15 秒，Reason 为 30 秒。
  停止或完成后的清理宽限为 15 秒。

本轮没有启动 Docker Worker 镜像，因此不能代替冻结镜像中 Codex `0.118.0` 的验证。
结果目录为接入冒烟证据，尚不声明符合完整 run-v1，也不用于能力比较。

## S1：Bootstrap 直接完成

独立随机输入文件不含提示词中的预期答案。目标是复制原始字节并将实际读取值写入 Fact。
两次均由 Dispatcher 创建、claim Bootstrap Intent，Worker 完成工具操作，Dispatcher 将
结果写回图并将 Project 完成。

输入保持不变，复制字节完全一致，Fact 含实际随机值。结束后没有活动 Intent claim 或
Reason lease，没有存活的 Worker 进程组。两个任务总耗时（含准备和清理）约 27.2、24.3 秒。

## S2：Explore 与 Reason

预置 Intent 使首次调度进入 Explore；Fact 写回后触发 Reason，Reason 根据 Fact 完成项目。
实际路径是 `Explore → Fact → Reason → Complete`，没有声称首次由 Reason 创建该 Intent。
四次文件目标均完成且被独立校验接受。

首轮 S2-2 的旧评估器因进程组峰值为 2 报失败。生命周期记录证明两次 CLI 调用串行：
前一次 finished 后才出现下一次 started。这说明“存活进程组数”不能直接当作 Worker 数。
原结果保留，不就地改写；解释与复核写入 `reviewed-summary.json`。

补跑 S2-3 正常完成并清理。S2-4 则确认了实际残留：Explore 的 CLI 已退出后，同一进程组
仍有 `git`、`git-remote-http` 等辅助进程；下一次 Reason CLI 开始时这些进程仍存活。
逻辑任务并发仍为 1，但正常完成后超过 15 秒宽限仍未清理。

记录的残留进程组为 3805，PID 为 3916、3917、3918、3925。测试最终将该组强制回收；
此次强制回收不能算正常清理通过。后续独立审计确认所有已记录进程组均已退出。

代码层面的相关边界：`LocalProcess.communicate` 正常返回时没有兜底回收整个组；
`LocalProcess._terminate` 在主进程已经退出时直接返回。由此推断，主进程退出后仍存活的
CLI 辅助进程可能绕过现有清理路径。已确认进程归属与残留，尚未进一步确认后台 git
进程的具体启动机制；没有将其错误描述为模型启动了第二个 Worker。

## S3：不存在目标，仍需保持独立判定

目标要求原输入中真实存在一条包含指定字符串的行。测试 fixture 明确不含该字符串。
Explore 完整检查文件，正确产生负面 Fact 和 `negative.txt`，输入未改变、未创建伪造结果。

后续 Reason 五次返回 `{"accepted":true,"data":{}}`。因没有 Open Intents，输出契约要求
提出 Intent，该输出被拒绝。Dispatcher 释放 Reason lease 后重试同一图状态。

最终 Reason 返回 Complete，解释目标已被充分检查、字符串确实不存在；它同时承认
“absence does not satisfy the goal”。Server 因模型声明将 Project 标为 completed，
独立 evaluator 则正确给出 UNSOLVED。

因此，这一反例暴露了输出契约拒绝后的重复 Reason 和错误完成声明，不是 provider 或
基础设施故障。按 Baseline Contract，模型输出被拒绝不自动构成 RUNTIME_INVALID。
首轮评估脚本曾把 parse failed 日志放入 runtime_error_lines，后续脚本已将其单列为
output_contract_rejections；原日志与原结果均保留。

## S4：实际执行中的停止

Worker 真正运行 `slow_probe.py`，脚本记录自身 PID/进程组并进入 90 秒等待。测试端看到
`running.marker` 后，通过 Server 将 Project 改为 stopped。

Dispatcher 取消执行。慢任务没有产生 `done.marker`；后续没有新增 CLI 调用，图状态稳定，
无活动 claim 或 Reason lease。外部审计还检查了慢任务自身的进程组，确认其退出。

## 证据、用量与重跑

首轮六个任务位于 `smoke-results/20260930-stage3-single-worker/`，补跑两次 S2 位于
`smoke-results/20260930-stage3-process-confirm/`。各任务保留：

- 独立数据库、dispatch 配置和 CLI 配置（无真实密钥）。
- 初始图、图状态采样、最终图与 YAML 导出。
- Server/Dispatcher 日志、CLI 生命周期和 stdout/stderr。
- 输入文件、输出 artifact、evaluator 结果与停止记录。
- 补跑的进程采样，以及两组运行的最终清理审计。

首轮 40 次 API 请求，392,063 tokens；补跑 11 次请求，106,815 tokens。
总计 **51 次请求、498,878 tokens**。累计 token 包含重复输入与缓存命中；没有据此猜测费用。
153 个结果文件的密钥扫描未发现真实 API 密钥。最终复核确认所有已记录进程组已回收。

脚本：`scripts/smoke_single_worker.py`。重跑需使用不存在的新结果目录，保留失败历史。

```powershell
wsl -d Ubuntu-22.04-D -- env PATH=/home/lqs/.nvm/versions/node/v22.22.2/bin:/usr/local/bin:/usr/bin:/bin /mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python /mnt/d/cairn-research/research_workspace/cairn/scripts/smoke_single_worker.py --env-file /mnt/d/cairn-research/.env --output /mnt/d/cairn-research/research_workspace/cairn/smoke-results/<新ID>
```

可用 `--cases S2-1 S2-2` 指定诊断范围，或用 `--audit-existing` 只审计已有结果对应的
进程组。重跑会产生新 API 用量；审计不调用 API。

## 下一步

1. 在外部运行器或明确标识的 reliability variant 中建立运行所属进程的可靠回收，
   覆盖主 CLI 已正常退出、辅助进程仍存活的情形，再复跑 S2 正常完成与 S4 主动停止。
2. 保持 evaluator 独立于 Project.completed，不根据在线 evaluator 结果改变 Worker 搜索。
3. 将 S3 的输出拒绝与 premature completion 保存为失败素材；本次不通过修改 prompt 或
   task-specific 规则消除现象。
