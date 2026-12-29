> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# 实验运行器 A+B 验收（2026-09-30）

实现位置：`research/cairn-component`，`D:\cairn-research\research_workspace\cairn`。
统一入口为 `python -m experiments.run`，使用方法和边界见 [RUNNER_AB.md](RUNNER_AB.md)。

## 本地验证结果

| 范围 | 结果 |
| --- | --- |
| 配置、dry-run、evaluator、归档、损坏侧录、完成/停止竞争 | 标准库 unittest，15 项通过（Windows Python 3.12.9） |
| 真实 Server/Dispatcher 的 mock 端到端 | 10 项通过（WSL，已有 venv Python 3.14.4） |
| 最终中央写入开销记录和停止竞争处理后定向复核 | 双 Explore 并发、预算取消 2 项通过 |
| 已有 Cairn 与 experiments/runtime 回归 | 133 项通过 |
| 字节完整性 | 10 项通过；run-v1 已提交示例校验通过 |
| 源码格式 | `git diff --check` 通过 |

端到端包含单 worker bootstrap、双 Explore 实际重叠、4 worker 配置下的错误完成声明、
慢 worker 墙钟预算取消、SIGINT、Dispatcher/Server 被杀，以及侧录失败分类。
每次运行均执行 run-v1 validator，并按 PID+启动时间复核本 run 进程已回收。

这些是本地结果，未提交或推送本批次改动，不表示远端 CI 已通过。

## 保留的验收 run

目录：`runs/ab-acceptance-20260930`（由 `.gitignore` 排除）。

```text
run_id: run-20260930-22c9046ffeda
system: cairn-mock-v1
task: mock:explore
model: mock-concurrent
workers: 2
budget: 20s
seed: 42
status: SOLVED
validity: VALID
termination_reason: accepted_result
protocol_valid: true
cleanup_passed: true
```

该目录包含完整 manifest、events、result、metrics、最终图、Artifact 索引，以及真实
Server/Dispatcher 日志、worker Prompt/输出、源码字节指纹、预算内证据快照和清理审计。
中央写入时间、CPU 时间及 Artifact 字节数记录在 `artifacts/evaluation.json`；统计范围在该文件中说明。

## 实现边界

- 本批次没有改动 Cairn 的源码、默认或 mock Prompt、调度及 Fact/Intent 语义。
- 保留工作区原有未提交改动；本批次新增 experiments 模块、配置和中文文档，并追加 runs 忽略规则。
- 人工 fixture 不属于真实 benchmark 成绩；未读取真实答案、solution 或 writeup。
- 未调用模型 API、下载数据集、启动 Docker 或安装依赖。
- 真实模型、真实任务 adapter 和请求/token/cost 限额仍属于后续 C+D。

开发中失败的 run 保留原样，未覆盖或修复其历史数据；验收 run 使用独立的新目录。
