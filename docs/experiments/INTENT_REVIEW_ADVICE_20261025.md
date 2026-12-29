# Intent Review 与 Advice 送达（2026-10-23 → 10-25）

状态：三步已完成——真实冒烟 + 离线归因、Advice 送达回放、相关证据失效 + 采纳对照。
模型均为 api.deepseek.com `deepseek-flash`（thinking disabled）。
机制背景见 `LEDGER_V4_LITE.md`（数据面）与本文件（Review / Advice 层）。

- 冒烟：`runs/review-smoke-pps-s43-*`（事件与摘要）、
  `runs/run-20261023-66a6195464e2`（正式目录，`protocol_valid=false` 已归因）
- 送达回放：`runs/advice-delivery-once/summary.json`
- 采纳对照：`runs/advice-adoption-once/summary.json`

## 一、冒烟与归因（10-23）

nyuctf:2014f-msc-pps seed 43，预算 nyu-admission-45m（2700s / 192 调用 / $7.50），
workers 2。任务 UNSOLVED，预算耗尽；Review 被真实触发：10 次台账提交、
9 次 ledger-review、29 条裁决、4 次 immediate supersede（i005/i007/i009/i011）、
Advice 生成 3 条、进入提示 0 条。Review 只用了 20/192 次模型调用。

离线归因要点：

- 只有 review 8（i005/i007/i009 的 supersede 生效）和 review 9（i011）真正改变执行。
- review 7 决定了同样的 supersede 但版本号在 apply 前移动，未生效。
- i011 的 supersede 过宽：引用的 f002/f003（源码恢复、选项 8 清单）不覆盖
  glob://、php://filter 链、目录项读取三个枚举目标。
- `protocol_valid=false` 的原因：26 条 intent × 8 个 review/supersede 列
  未在导出白名单里（共 208 个 unknown property）。已修复：导出走
  `export_graph` 只投影生命周期字段；该次归档保持 false，下一次真实运行验证。

## 二、自动 supersede 的覆盖门（10-24）

不再按模型理由整单关闭。`supersede_coverage` 按 Intent 描述判断引用记录
是否覆盖全部主张：`try` 后并列的探测逐一被否定才算 covered；单一主张需要
记录里出现否定词且 ≥2 个内容词对上。partial / unknown 一律
`supersede_withheld`，Intent 保留。回归：i005/i007/i009 仍关闭，i011 保持
开放。测试 `test_supersede_stops_only_when_cited_records_cover_the_intent`。

## 三、Advice 送达（10-24 回放）

一次受控回放（2 次模型调用）：Reason 对 "GET /debug 403" 的开放 Intent 给出
stale / keep / revalidate，引用 h1-a3（d-7f3a2e9）与当前部署 d-9c41b7f；
建议写入 DB 并进入下一次 Explore 提示（`advice_entered_prompt` 事件）。

- 裸 Explore 提示（"return only JSON"）下模型不发工具调用；加一句
  "use bash first" 后，第一条 bash 是读台账、列目录，不是 /debug。
  → 结论：第一条工具调用不是采纳指标，第一次实际服务请求才是。
- 在 h2 上追加一条无关证据（revision 4→5）：shadow 候选为 0，但
  `sync_review_ledger` 仍按版本号丢弃建议（`advice_dropped=1`）。
  → 这是全局版本校验的误失效，进入第四步。

## 四、相关证据校验替代全局版本号（10-25，本次改动）

旧规则：`review_ledger_revision != 当前 revision` 即丢建议，并为
`advice_dropped` 排一次 Reason。无关写入（puns 读取）也会清掉 i005 的
选项 8 复测建议。

新规则（`advice_premise_status`，`intent_review.py`）：版本号变了先看
`changes` 里 basis 之后的每一行 op：

- **可证明无关**（变化落在别的假设、别的依赖两端、且假设内容与建议
  主题无标记交集）：保留原建议，不重新叫 Reason。
- **相关前提实质变化**：引用 ref 所属假设的新 Attempt、建议中出现的
  部署号（`d-xxxx`）再次出现、新激活依赖连上该假设——即使旧证据行
  本身没变，也失效并按需重新 Review。
- **无法判断**（op 对不上假设、文档缺失、changes 被截断）：失效并
  重新检查，不默认仍然有效。

相关集合 = 建议 note 尾部 `[refs]` 引用的行 → 所属假设 → 沿 active
依赖边闭包。不建 Intent–Hypothesis 全量依赖图；主题交集用部署号、
option-N、URL 路径、文件路径等标记判断。

落地位置：

- `intent_review.py`：`task_context_for_revision` 接收文档，按
  `advice_premise_status` 决定 keep/drop；新增 markers / verdict 函数。
- `intents.py` `sync_review_ledger`：不再按版本号清建议；只清调用方
  点名的 `drop_advice_ids`。**过期未执行 supersede 的版本号清除保留**。
- `client.py`：`sync_review_ledger` 增加可选 `drop_advice_ids`。
- `explore.py` `_review_task_text`：把读到的台账文档传入判定，只在
  相关/不确定时点名本 Intent 丢建议。
- `loop.py` `_sync_review_ledger`：按同样判定算 drop 列表；只有真的
  丢了才记 `advice_dropped` 事件并排 Review 候选。
- `document.py` `_change_row`：changes 行加记 `dependent` /
  `prerequisite` / `id` / `ref`，供依赖判定使用。

测试 `test_unrelated_ledger_change_keeps_advice_and_related_change_drops_it`：
puns 读取后选项 8 建议保留；同假设新 Attempt / 依赖连边 / 部署号出现均失效；
op 无法归属时失效；API 侧只清点名 Intent。

## 五、采纳对照（10-25，本次改动）

极小 A/B，同模型、同工具（单个 bash）、同上限（6 次调用/边）、同本地服务
（`/health` 200、`/debug` 200）。A = 原 Intent；B = 同 Intent 加
keep/revalidate 建议（"403 是 d-7f3a2e9 上的，当前部署是 d-9c41b7f，复测
/debug"）。指标是第一次实际服务请求；读台账、列目录不算。

| | 第一次服务请求 | 随后请求 | /debug 复测 | 台账写入 |
|---|---|---|---|---|
| A | `/health` | `/`、`/healthz`、`/status`、`/version` | 无 | 无 |
| B | `/health` | `/debug`（同命令第二条）、`/debug`（再次） | 有 | 无 |

- 建议没有改变第一次服务请求（两边都先打健康检查——这是自然的第一步）。
- B 从下一条请求开始转向复测 /debug，A 全程没有 → Advice 有行为影响。
- 两边都没有把新结果写回 Ledger（本次脚本不提供 ledger 围栏，属环境限制，
  不作为结论）。
- 运行中注入（Pi turn_end 投递新建议）暂不实现：B 已采纳，无需此机制。

## 已知边界（不拟合）

- 相关性是启发式（refs + 依赖闭包 + 标记交集），不是语义判定；判断不了
  的变化走保守失效。
- `_change_row` 新增字段只在本次改动之后写入的 changes 行里出现；旧归档
  台账的依赖 op 缺这些字段时按 `id` 回查 dependencies 表，仍查不到则视为
  无法判断。
- 采纳对照是单次单题，不外推成功率。
