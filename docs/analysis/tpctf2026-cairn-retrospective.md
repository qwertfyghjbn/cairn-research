# TPCTF 2026 初选赛 Cairn 运行复盘

日期：2026-12-30

本文整理自本机 7 个 Cairn 运行目录（`cairn-acme`、`cairn-easysim`、`cairn-harbor`、
`cairn-hfops`、`cairn-modelforge`、`cairn-redstone`、`cairn-rootless`）中的 `cairn.db`、
`prompts/`、`spool-archive/` 与 `logs/dispatcher*.log`，并用公开题解作对照。为避免传播敏感
信息，本文不包含任何比赛 flag、可直接提交的利用代码或完整题解原文；对照只到“攻击面、关键
不变量、为什么该路径成立”的层面。

时间说明：数据库时间戳为 UTC；dispatcher 日志为 UTC+8。下表与正文统一用 UTC，必要时注明。

## 1. 样本与运行方式

每题一个 Project，初始写入 `origin` 与 `goal` 两个 Fact。三类任务：

| 任务 | 触发 | 成功写回 | 失败处理 |
|---|---|---|---|
| bootstrap | 图上还没有普通 Intent | 一条 Fact + 完成项目 | 超时后同 session 做 `bootstrap_conclude`，只写 Fact |
| reason | 有新 Fact/Hint，或开放 Intent 从正数降到 0 | `complete`、新 Intent 或 `noop` | 超时/解析失败/无效输出都不写图，无 conclude 回退 |
| explore | 领取最新未认领 Intent | 一条 Fact 并 conclude 当前 Intent | 超时可 `explore_conclude`；命令失败只释放 Intent |

Worker 为容器内的 Codex 0.169.0，容器 `--network none`，模型与题目流量分别经本地转发端口。
单任务 explore/bootstrap 超时约 1200 秒，reason 约 305 秒，conclude 回退约 240 秒。
`POST /projects/{id}/complete` 只接受 worker 的完成声明，Server 不校验 flag；项目进入
`completed` 或 `stopped` 后，调度器取消该项目仍在跑的任务。

## 2. 项目总览

| 运行目录 | 题目类型 | 最终状态 | 说明 |
|---|---|---|---|
| `cairn-acme` | Web | completed | 唯一一次 bootstrap 按时完成（623 秒），整条链在一次会话内 |
| `cairn-easysim` | Reverse | completed | 约 90 分钟；多次 explore 超时，最后由本地验证输出确认 |
| `cairn-rootless` `proj_001` | Reverse/网络 | completed（实际为错误完成） | reason 将诱饵字符串当作完成，取消仍在运行的 explore |
| `cairn-rootless` `proj_002` | Pwn | stopped | 正确方向的 Intent 仍开放；大量命令失败不留痕 |
| `cairn-rootless` `proj_003` | Web | active（未结束） | bootstrap 被领取后一直未 conclude |
| `cairn-rootless` `proj_004` | Web | stopped | 认证突破后退化为端口/名字枚举 |
| `cairn-harbor` | Pwn | stopped | 三条早期假设被证伪后 reason 超时空转 37 次 |
| `cairn-hfops` | Web | stopped | 主办方提示已给出原语，后续主要是枚举的否定 |
| `cairn-modelforge` | Web | stopped | 协议层已推进；一个“链已修复”Fact 把正确方向写成约束 |
| `cairn-redstone` | Reverse | stopped | 24 条 explore 事实全部来自 conclude；持续加深仿真，未收敛到解码 |

## 3. 调度侧统计

下表来自各 `logs/dispatcher*.log`，为人工计数结果：

| 运行 | bootstrap 超时后 conclude 抢救 | explore 超时 / 正常写回 | reason 超时且不写图 | 命令失败后释放 |
|---|---:|---:|---:|---:|
| Acme | 0 | — | 0 | 0 |
| EasySim | 1 | 6 / 3 | 0 | 0 |
| harbor | 1 | 3 / 0 | 37 | 0 |
| hfops | 1 | 11 / 1 | 27 | 0 |
| ModelForge | 1 | 8 / 3 | 2 | 0 |
| Redstone | 1 | 24 / 0 | 0 | 0 |
| rootless（cyber3 日志） | 3 次超时，2 次 conclude | 13 / 3 | 20 | 21 |
| rootless（另一份日志） | 1 | 2 / 0 | 1 | 33 |

除 Acme 外，每题的首份事实都来自 bootstrap 超时后的 conclude，而不是一次正常结束的探索。

## 4. 案例观察（只保留机制相关部分）

### 4.1 Acme Render Console（完成，正面样本）

一次 bootstrap 在 623 秒内正常结束，Fact 描述了完整链路并读取到目标文件；完成声明与公开
题解一致。图上没有第二条探索，搜索协议基本没有参与决策。关键条件：整条链放得进一次会话，
且成功条件（读到文件内容）是 worker 自己能核对的。

### 4.2 EasySim（完成，正面样本）

bootstrap 超时，由 conclude 写下初始事实；随后 reason 发出多条并行 explore，其中若干条
超时后由 conclude 写回。最终一条事实引用本地程序的成功输出行并给出目标字符串，reason 据此
完成。完成是正确的，因为成功条件有本地可验证的锚点。同时留下的结构性问题：完成后仍开放的
兄弟 Intent 不会被关闭，完成只取消正在运行的任务。

### 4.3 LUT Me In（错误完成）

bootstrap 超时后写下的事实中已经包含一个硬编码字符串和一个“不可能进入该比较分支”的符号
求解结论。reason 把两者合并读成“唯一可能的字符串就是目标”，直接写出完成声明；调度器随即
取消正在运行的正确方向 explore，其余 Intent 仍为开放状态。协议层没有任何 flag 校验，也没
有“完成前必须验证 goal 原文点名的步骤”的门槛。

### 4.4 no-safe-harbor（reason 空转）

bootstrap 超时后，reason 一次生成的三条假设与公开题解已排除的三条死路重合。三条 explore 全
部超时并由 conclude 写回否定事实。此后开放 Intent 归零，调度器按规则反复触发 reason；reason
没有 conclude 回退，37 次超时全部不写图，约 3 小时的图增量是零，直到项目被手动停止。

### 4.5 ModelForge（错误事实固化）

bootstrap 后在协议层已有实质推进。后续本地实验与活靶版本出现分叉，一条事实把“用户层字典
中看不到某些操作符、现成 PoC 未打穿”写成“相关链已修复”。之后 reason 不再回到原路径；虽然
中途重新找到替代实例并补齐了协议层，但图上已没有 Intent 继续验证原语是否仍存在。活靶中途
死亡属于环境问题；架构问题是 Fact 把“有限观察”写成了绝对结论，且没有证据/极性区分。

### 4.6 Redstone（conclude 压缩 + 枚举激励 + 无停止深入）

bootstrap 超时后，任务被定义成“把电路仿真出来”。之后 24 条 explore 全部超时、全部由
conclude 写回；先后经历了抓取世界、搭命令通道、不断加深仿真几个阶段。关键结构信息只在原始
数据里，结论摘要没有保留；密钥相关的字节在摘要中出现过，但编码结构从未进入图。题目文本已
提示不要长时间搜索，协议侧没有对应的深度/预算限制。到最后，图上的全部状态都是压缩产物。

### 4.7 passbox（命令失败不留痕 + 饥饿）

前两条 explore 把主要精力放在绕过源码扫描器上；真正相关的组件只得到一条 Intent，且一直排
在后面未被领取。两批命令失败分别 21 次和 33 次，失败只释放 Intent、不写任何事实，后继
worker 看不到这些尝试和错误输出。项目停止时，图上关于该组件的全部内容只有一条仍开放的
Intent 描述。

### 4.8 Heartfire OPS（枚举否定）

主办方提示给出的原语在早期事实中已被确认；之后的大部分 explore 产出是路由枚举、端口/词表
扫描和“又扫了一片，没有”。13 条 Intent 全部 conclude，11 次 explore 超时、27 次 reason
超时，三个小时后的增量主要是枚举的否定。没有一条 Fact 表达“这条面已死，回到已确认原语”。

### 4.9 Diagnostic（认证突破后退化为扫描）

早期一条 explore 已拿到 operator 级认证突破，但后续搜索没有回到“operator 能触发什么、秘密
存在哪里”，而是继续内网扫描与端口覆盖（计划 128,515 个端口）。同样是“explore 必须交 Fact”
导致枚举比修正假设便宜；图中的否定事实没有形成可关闭方向的类型。

### 4.10 Heartfire OPS rules（未结束）

bootstrap 从开始被领取后一直未 conclude，项目停在 active。该案例只作为调度与超时行为样本，
不提供更多机制结论。

## 5. 跨案例结论

详细归纳见 [runtime-failure-patterns.md](../lessons/runtime-failure-patterns.md)。核心是七条：

1. 完成声明不核验，且会取消兄弟任务。
2. reason 超时没有回退，开放 Intent 为 0 时会死循环。
3. Fact 缺少证据、极性、时间和置信度，错误结论会被当成硬约束。
4. 超时后的 conclude 把整段工作压缩成下一次搜索的全部状态。
5. explore 必须交 Fact，枚举比修正假设便宜，负结果缺少类型。
6. 命令失败不留痕，容器临时目录跨任务不存在。
7. 搜索没有优先级、深度和预算约束。

正面条件同样明确：当成功条件能在 worker 环境内客观验证，且所需信息链能在一轮会话内闭合时，
现行协议基本不妨碍解题。

## 6. 数据来源与脱敏说明

支撑数据位于 [evidence/tpctf2026](../evidence/tpctf2026/README.md)：

- `project_summary.json`：从各运行目录的 `cairn.db` 提取的项目/Intent/Fact 元数据与计数，
  不包含任何 Fact/Intent 正文。
- `dispatch_stats.csv`：第 3 节统计表的结构化版本。
- `sanitized_dispatcher_excerpts.log`：从 dispatcher 日志中抽取的超时、conclude、release 事件，
  已去除路径、IP、session ID 与 prompt/stdout 预览正文。

未收录的内容：原始 SQLite 数据库（含 flag 与利用细节）、prompt/spool 原文（含 flag 与凭据）、
各项目 `workspaces/` 与 `codex-home/`（体积大且含敏感内容）、以及他人官方题解原文。
