# 存档

2026-10-25 起，这里收两类材料：

1. `PERSONAL_EXPLORATION.md` 点名的已降级历史协议与验收记录（文首有降级说明）；
2. 更早轮次的带日期实验记录、研究记录和数据附件之外的 `.py` 回放脚本。

它们保留原文，不再规定开工顺序。`round4_provenance_gap.json`、
`round4b_*.json`、`nyu-repair-manifest-*.json` 等 json 附件仍在上层目录，
因为有测试和脚本按原路径读取（`test_round4_campaign.py` 读 provenance gap，
`round4b_candidate.py` 读 candidate tree 与 freeze manifest，身份链脚本在
`docs/experiments/` 根下生成新的 repair manifest）。

现行设计以回到上层目录的几篇为准：`LEDGER_V3.md`、`LEDGER_V4_LITE.md`、
`ROUND5_HYPOTHESIS_LEDGER_DESIGN.md`、`INTENT_REVIEW_ADVICE_20261025.md`，
以及同期的实验记录（`LEDGER_V3_BATCH6_REVIEW_20261018.md` 起）。

历史产物里的旧路径引用不是遗漏，按「写成时是否为真」校验，不随目录整理
更新：`CRS_PROJECT_INIT.md`、`failure_policy.py` 与 `fc2.py` 的 docstring、
`nyu-admission-v1.json` 的 purpose、round4b 与 nyu manifest json 内部记录，
写的都是各自成文时的位置；回改等于伪造当时的记录。`dispatch_mock.yaml`
的 MOCK_* 变量名与文档无关。新会话按本 README 定位现行文档。
