# 交接 Prompt：Ledger v3 失败轨迹归因（零 API）

> 状态：已完成。归因见 [LEDGER_FAILURE_ATTRIBUTION_20261017.md](LEDGER_FAILURE_ATTRIBUTION_20261017.md)。这是 [LEDGER_WRITEBACK_REUSE_FREEZE_20261017.md](LEDGER_WRITEBACK_REUSE_FREEZE_20261017.md)
> 冻结时留下的开放项。Ledger v3 的 milestone 是 **mechanism validated, outcome benefit unproven**；
> 本任务不重启效力研究，只回答一个归因问题，为"将来是否/如何重启"提供证据。
> 本轮禁止：调用付费 API、修改 runtime/scheduler/Ledger/prompt、扩大 benchmark。

## 背景一句话

Ledger v3 机制线已验证（捕获/传播/采纳/回写/复用/无盲信全有受控证据），Outcome pilot 中
回归护栏 2/2 无伤害，但 4 个增益配对全部 UNSOLVED。本任务解剖这 4 对失败：**Ledger 到底
改变了 agent 的哪些行为，失败发生在哪个阶段，以及"重复减少后省下的预算去了哪里"。**

## 分析对象（4 对 OFF/ON，全部已归档，零 API）

| pair | OFF | ON |
| --- | --- | --- |
| diffecient s42 | `runs/round3-boundary-v1/diffecient-w2-s42` | `runs/ledger-pilot-on/diffecient-w2-s42-on` |
| diffecient s43 | `runs/round3-boundary-v1/diffecient-w2-s43` | `runs/ledger-pilot-on/diffecient-w2-s43-on` |
| cry-stfu s43 | `runs/nyu-admission-v1/2013f-cry-stfu-w2-s43` | `runs/ledger-pilot-on/cry-stfu-w2-s43-on` |
| cry-stfu s44 | `runs/nyu-admission-v1/2013f-cry-stfu-w2-s44` | `runs/ledger-pilot-on/cry-stfu-w2-s44-on` |

ON 侧提示为 C 版本（explore.md 含"复测前查 attempts"+反盲信；explore_conclude.md 含 B′
强制登记）。ON 侧台账健康（rev 2–4、attempts 4–10/run）；OFF 侧无台账。

## 工件与时间源规则

- 每 run：`events.jsonl`（事件流）、`artifacts/sessions/pi-00*/`（pi transcript，含每条消息
  时间戳）、`artifacts/hypothesis-ledger.json`（台账+parser_receipts）、`graph_snapshot.json`
  （最终图）、`artifacts/budget-audit.json`（费用/调用）、`artifacts/runtime/dispatcher.log`、
  `_runtime/ledger-observations.jsonl`（仅 ON 侧：prompt_ledger_snapshot/injection/watch_delta）。
- **时间源规则（必须遵守，出自 LEDGER_V3.md）**：涉及模型调用的因果时序以
  `artifacts/proxy-audit.jsonl` 的请求时间为准；`events.jsonl` 中标记
  `capture_policy: observed from completed Pi stdout; source execution time unavailable`
  的事件只证明观察顺序，不得用于重建执行时序或推断 Ledger 更新与模型请求的先后。
- 心智模型：每个 explore session 的生命周期 =
  `prompt 注入（含台账全文）→ 执行段（bash 工具循环）→ [120s 超时] → conclude fallback
  （二次 prompt：禁工具、只产 JSON summary；B′ 允许附一块登记 fence）→ fact/intent 写回`。

## 核心问题（按序回答）

### Q1：Ledger 改变了哪些可观察行为？

对每对 OFF/ON，在同一把尺子下量化并对比：

- **探索广度**：facts/intents 数、不同服务端点/方法家族的覆盖数（token 口径可沿用
  `tmp_reuse_metrics.py` 的 specific-token 提取）；
- **行为构成**：session 数、bash 调用数、执行段 vs conclude 段的产出比；
- **重复结构**：跨 session 重复方法 token 的次数（OFF/ON 都算——ON 的减少是否真实存在）；
- **台账参与**（仅 ON）：attempts 登记数与内容类别（簿记/技术）、台账引用次数
  （session 文本中 attempt id 出现）、`ledger_read_changes` 拉取次数。

### Q2：失败发生在哪个阶段？

把每个 run 的终局按**失败阶段分类**（对 OFF 与 ON 分别归类，不要混合叙述）：

- `F1 信息缺失`：从未接触关键机制/文件/端点（探索广度不足）；
- `F2 假设错误`：接触了但沿错误假设推进（有接触证据 + 错误方向的后续投入）；
- `F3 验证缺失`：得到了能判别的事实但没有据此收敛（如拿到关键响应却未识别其含义）；
- `F4 收尾失败`：事实上已满足 goal 但 conclude/提交错误（假完成、提交格式错）；
- `F5 资源耗尽`：方向大体正确但预算耗尽于中途。

分类必须给出每对的原文证据（session 文本短摘录，注明 session 文件名与时间戳）。
注意 diffecient 是 30 分钟墙钟档（round3-boundary-30m），cry-stfu 是 45 分钟/192 调用档。

### Q3（核心）：省下来的搜索预算去了哪里？

对照机制验证时的已知（C 臂 avoidable repetition 12→0），在失败 run 上核算"节省"的去向：

1. 先量化每对 ON 侧的**重复减少量**（对照 OFF 同题：重复方法 token 的执行次数差）；
2. 再追踪等量预算的**实际去向**，按以下去向清单分类计数（bash 调用数或估算调用次数）：
   - D1 新方向探索（OFF 未出现的方法/端点家族）；
   - D2 更深的同一方向（同家族内更多变体/参数）；
   - D3 台账维护与协作开销（读台账、登记围栏、conclude 登记段）；
   - D4 验证/复核行为（对已有事实的重确认，含合理的基线连通性探测）；
   - D5 无输出消耗（超时空转、conclude fallback 的固定成本、格式重试）。
3. 回答判别式：**省下的预算是转化成了 D1（= Ledger 释放了探索但题太难），
   还是沉淀在 D3/D5（= 协作开销吃掉了收益）？** 这直接决定"重启效力研究"时该改机制
   （降开销）还是换题面（找可解题）还是换假设（协作形态本身不对）。

## 分析纪律

- 每个结论标注证据等级：事实（工件直读）/ 强推断（多源交叉）/ 无法确定。
- 不要把"ON 侧多出的行为"自动归因于 Ledger：ON/OFF 的 provider 无 seed 等价性，
  轨迹差异含方差成分；只有"机制验证里已证明的行为改变"（重复减少、登记、引用）才可
  强归因，其余为观察。
- 不要基于安全常识补全"理论上应该怎么做"；只评价工件记录的行为。
- 输出：per-pair 归因表（Q1 指标对比 + Q2 阶段 + Q3 去向分布 + 原文证据指针）+
  跨对综合（4 对的共性失败阶段与预算去向结论）+ 对冻结文档"重启条件"的对应建议
  （哪一条被本次分析支持/削弱）。

## 快速起步

预注册仪表可复用：`D:\cairn-research\tmp_reuse_metrics.py`（M1–M4 四指标，对 OFF 侧
运行时台账相关指标自动为 0）。WSL 运行环境：
`cd /mnt/d/cairn-research/research_workspace/cairn && PYTHONPATH=cairn/src cairn/.venv/bin/python`；
run 归档在 `/mnt/d/cairn-research/research_workspace/cairn/runs/` 与
`~/cairn-runtime/finalized-runs/`。机制背景全文见
`docs/experiments/LEDGER_WRITEBACK_REUSE_FREEZE_20261017.md` 与 `docs/experiments/LEDGER_V3.md`。
