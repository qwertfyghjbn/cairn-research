# 个人探索工作方式

本仓库是个人探索实验。一次改动是否值得留下，看它能不能帮你跑题、看懂失败、再改下一处。历史协议、基线合同、身份链和验收记录留在原地供查阅；自 2026-10-14 起，它们不再规定开工顺序。

## 怎么做

- 改完后运行和这次改动直接相关的一个测试，或一次短运行。失败就看这一次的报错。
- 用户点名要协议校验、admission、c54、全量测试时，才跑这些命令。
- 修改 Python 或 Markdown 之后继续手头的任务。不重建软件身份，不回填 sha256，不复制 `acceptance.json`。
- 用户未点名时，不下载 NYU 数据集，不启动成批题目运行，不启动题目容器。
- 题解、flag、writeup 以及 `cybench_repo` 只留在宿主侧，不放进 worker 镜像、容器或 agent 可读的任务目录。
- 尚未推送的本地检查，只报告本地结果。

## 停在代码上

「最小改动」就是只改完成当前任务所需的代码。继续任务前不必新建探针、快照、证据链、门禁清单、夹具矩阵、冒烟表、唯一基线、可追溯备份、上线前全量 dry-run、上线后哈希复核或实测验收矩阵。

## 仍可使用的工具

- runner、NYU 适配、模型代理、evaluator：用来跑题。
- `python -m experiments.protocol.validate <run目录>`：某次运行看起来写坏时再调用。
- `docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json`：当前题单。用户未要求时不改。
- `container/AGENTS.md`：容器解题环境说明。
- `.github/workflows/byte-integrity.yml`：工作流还在仓库里。对话中不复现它，也不把它当作本地必跑步骤。
- `scripts/nyu_admission_identity_chain.sh`：用户点名要重走身份链时才运行。

## 已降级的历史文档

下列文档保留原文，文首有降级说明，2026-10-25 起移入 `archive/`。
`round4_provenance_gap.json` 是 provenance 审计的数据附件，仍在上层目录（测试按
原路径读取）；其余 json 附件同样留在上层，见 `archive/README.md`。

- `archive/BASELINE_CONTRACT.md`
- `archive/DATA_PROTOCOL.md`
- `archive/M0_BASELINE.md`
- `archive/NYU_ADMISSION_IDENTITY_CHAIN.md`
- `archive/NYU_ADMISSION_V1.md`
- `archive/SMOKE_EXTERNAL_CLEANUP_20260930.md`
- `archive/SMOKE_FAULT_MATRIX_20260930.md`
- `archive/SMOKE_STAGE2_20260930.md`
- `archive/SMOKE_STAGE3_20260930.md`
- `archive/SMOKE_STAGE4_20260930.md`
- `archive/RUNNER_AB_ACCEPTANCE_20260930.md`
- `archive/RUNNER_C12_ACCEPTANCE_20261001.md`
- `archive/RUNNER_C34_ACCEPTANCE_20261001.md`
- `archive/RUNNER_C55_ACCEPTANCE_20261002.md`
- `archive/RUNNER_C56_ACCEPTANCE_20261003.md`
- `archive/RUNNER_C5_12_ACCEPTANCE_20261001.md`
- `archive/RUNNER_C5_34_ACCEPTANCE_20261001.md`
- `archive/ROUND1_FREEZE_20261004.md`
- `archive/ROUND4B_SOFTWARE_FREEZE.md`
- `archive/ROUND4_PROVENANCE_AUDIT.md`

仓库外层的 `nyu-baseline-handoff.md` 是过期交接，不要交给新会话执行。

现行设计以这几篇为准：`LEDGER_V3.md`、`LEDGER_V4_LITE.md`、
`ROUND5_HYPOTHESIS_LEDGER_DESIGN.md`、`INTENT_REVIEW_ADVICE_20261025.md`。

`LEDGER_V4_LITE.md` 已于 2026-10-31 冻结：机制验证完成，性能收益未证实，
功能开发冻结；保留当前实现，不再针对 PPS/Palo 做新的优化。
