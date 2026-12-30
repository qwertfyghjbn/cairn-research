# TPCTF 2026 运行证据（脱敏）

本目录是 [TPCTF 2026 Cairn 运行复盘](../../analysis/tpctf2026-cairn-retrospective.md) 与
[运行期失败模式](../../lessons/runtime-failure-patterns.md) 的支撑数据，全部经过脱敏处理。

## 文件

| 文件 | 内容 |
|---|---|
| `project_summary.json` | 7 个运行目录、10 个项目的数据库元数据：项目标题/状态/创建时间、Fact/Intent/Hint 数量、每条 Fact/Intent 的 ID、时间、长度与截断 SHA-256。**不包含任何 Fact/Intent/Hint 正文。** |
| `dispatch_stats.csv` | 各运行中 bootstrap/explore/reason 超时、conclude 回写与命令失败释放的计数（从 dispatcher 日志人工计数）。 |
| `sanitized_dispatcher_excerpts.log` | 从 dispatcher 日志抽取的 465 条事件：只保留时间戳、run、事件类型、project/intent/worker 标识、耗时和来源字段。 |

## 脱敏规则

- 未收录任何比赛 flag、目标地址或端口、主机路径、用户名、session ID、prompt 正文、stdout/stderr
  预览、命令输出和利用代码。
- Fact/Intent 正文仅以字符长度和 SHA-256 前缀表示，不可逆。
- 日志行在解析后按白名单字段重新生成，原始行文本不会进入本目录。
- 原始数据库、`prompts/`、`spool-archive/`、`workspaces/`、`codex-home/` 留在本机，不随仓库发布；
  这些原始数据含有 flag、API 凭据或大体积二进制内容。

## 来源

本机运行目录：`cairn-acme`、`cairn-easysim`、`cairn-harbor`、`cairn-hfops`、
`cairn-modelforge`、`cairn-redstone`、`cairn-rootless`（含 4 个项目）。时间戳来源为各
`cairn.db`（UTC）与 `logs/dispatcher*.log`（UTC+8），本文档统一在正文中说明时区。
