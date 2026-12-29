# 架构清单冻结（2026-11-07）

本文件冻结 Closure 前瞻 A/B 与其离线审计这一轮的结果，并给出当前架构的精简清单。
此后架构讨论以本文件为准；`ARCHITECTURE_TRADEOFFS_20261106.md` 只保留作删除过程的记录，
`LEDGER_V4_LITE.md` 的依赖边描述早已失效。本轮没有改运行时代码，没有新建基线或身份链。

## 冻结的运行

- 前瞻配对：`runs/palo-s43-closure-pair3/a`（run-20261107-b0c98a22bad5，Closure 开）与
  `runs/palo-s43-closure-pair3/b`（run-20261107-3682ab65bf87，`closure_obligations=false`）。
  配置只差这一个开关：palo_alto、seed 43、deepseek-flash、2 workers、round5-shortjson、
  gate=enforce、nyu-budget384。provider 不支持 seed，只对齐配置。
- 两臂均 UNSOLVED / VALID。A 耗尽调用预算（379 调用 / 909 秒）；
  B 在 370 次成功调用后遇 provider_error 熔断，以 settlement_unavailable 预算耗尽收尾（7170 秒）。
- 早前的三次启动因 DeepSeek HTTP 500 中断，档案在 `runs/palo-s43-closure-ab` 与
  `runs/palo-s43-closure-pair2`，均为 INVALID / provider_failure，不进入比较。
- 离线审计脚本是临时脚本，用后已删除；结论记录在本文件，不另留证据链。

## 本轮结论

- Closure 没有显示净收益。Next 的可证实效果是多发 4 次同地址仿真，不是停止重复；
  A 停止反汇编 `0x8054280` 跟随的是新的 Reason Intent，与 Next 无可证实绑定。
- 分类合同拒绝（`classify_target:unknown_attempt` 等）只在 A 出现（5 次）；
  两臂共有的 `register_attempt:unknown_hypothesis` 是 Conclude 没照抄完整 id，与 Closure 无关。
- 维护层成本很小（A：4 轮 Planner，输入中位数约 3.4k tokens），但也没有换来行为差异。
- 裁决：暂停 Closure 研究。不再修补分类协议，不再为 Closure 做前瞻配对。

## 架构清单

| 类别 | 组件 |
|---|---|
| 核心数据 | Fact、Hypothesis、Attempt、Next |
| 执行与协作 | Worker、Reason、PhaseGate |
| 辅助规划 | Advice、Intent |
| 待裁决机制 | Closure、独立 Planner |
| 已删除机制 | Dependency 图、recheck Turn |
| 已取消通道 | Reason/Planner 工具访问、Reason 分类指令 |

补充两条代码事实，避免误读清单：

- "待裁决"不等于已停用。Closure 代码在库，默认开启；`hypothesis_ledger.settings.closure_obligations`
  置 false 即为消融态（B 臂行为：不建义务、不分类、不跑 Closure Planner，Detail 仍按终态 Attempt 渲染）。
- 独立 Planner 与 Closure 绑定同一裁决：它的维护入口只在 enforce 且有未决义务时触发。
  若 Closure 最终删除，Planner 的独立调用随之消失，不需要第二次裁决。

## 重开 Closure 的条件

只有一种结果值得再跑配对：新的机制候选能让 Worker 依据已有 Attempt 自己停止重复探索，
且该能力无法用更简单的手段（例如 Conclude 合同里一句话、或 Reason 的既有改派）实现。
在此之前，Closure 与独立 Planner 都不再消耗实验预算。

## 顺延的未决问题

- Next 与 Intent 的文本回退匹配仍在（无 `source_next` 的旧 Intent 靠词面）。
- Conclude short / full 对照仍是 n=1，不足以改 Conclude。
- Explore / Bootstrap 的 `ledger_read_changes` 是这两个阶段的正当读取工具，不在取消范围。
