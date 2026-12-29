> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# 第二阶段：API 与 Worker CLI 接入冒烟

测试日期：2026-09-30。工作目录：`D:\cairn-research\research_workspace\cairn`，分支为
`research/cairn-component`。本次是接入测试，结果不计入 benchmark 或 admission 数据。

## 结论

DeepSeek API 与 Codex Worker 的接入、真实工具执行、Cairn 输出契约和会话恢复均通过。
但原 Codex adapter 的 thinking 参数与 `.env` 不一致，正式实验前必须明确映射策略。

| 检查项 | 实测结果 |
| --- | --- |
| Chat Completions 最小请求 | HTTP 200，返回预期文本 |
| Responses 最小请求 | HTTP 200，返回预期文本 |
| Responses 函数调用及结果回传 | 两个请求均为 HTTP 200；工具名、参数和最终文本符合预期 |
| API thinking 关闭 | Chat 无 reasoning 内容，Responses 的 reasoning tokens 为 0 |
| 原 adapter 执行 | 真实读取随机文件、复制原始字节、返回合法 Explore JSON |
| 原 adapter 会话恢复 | 从恢复的会话返回此前读取的随机值，退出码为 0 |
| 测试配置关闭 thinking 后执行、恢复 | 两项均通过；实际请求 effort=none，reasoning tokens 为 0 |
| 凭据泄露扫描 | 13 个结果文件中未发现 `.env` 的 API 密钥 |

## 环境与配置

- Provider：`https://api.deepseek.com`；模型：`deepseek-flash`。
- `.env` 声明：`LLM_THINKING_MODE=disabled`。密钥仅用于认证，不记录其值或认证头。
- Worker 环境：WSL `Ubuntu-22.04-D`，Node `22.22.2`，`codex-cli 0.159.0`。
- 使用已经安装的 CLI，未安装新的 CLI 包。
- Python 使用第一阶段建立的 `cairn/.venv`。
- CLI 使用临时的工作目录和配置目录，仅暴露人工随机文件；临时目录在测试后回收。
- CLI 请求经本地转发器发送到官方 API。转发器不改变请求 JSON，仅设置认证头。
  CLI 获得的是测试用占位认证值，真实密钥保留在转发进程内存中。
- 原 adapter 测试通过 `CodexDriver.build_execute/build_conclude` 构造命令，使用
  `extract_response_text/extract_session` 及 Cairn 的 `validate_explore_payload` 验证输出。

这里执行的是容器模式 adapter 构造的命令，在 WSL 主机运行；没有启动 Worker Docker 镜像。
冻结镜像 Dockerfile 中的 Codex 版本是 `0.118.0`，本次 `0.159.0` 的结果不能代替该版本的
验证。Claude Code、Pi、Dispatcher 生命周期和真实题目容器也不在本次验证范围内。

## 配置差异

`cairn/src/cairn/dispatcher/workers/adapters/codex.py` 固定使用
`model_reasoning_effort="high"`。请求记录确认原 adapter 发送 `effort=high`，产生了非零
reasoning tokens，即使 `.env` 设为 `disabled`。原 adapter 的 execute 与 resume 均与预期配置不一致。

独立测试配置在 execute 和 resume 命令上追加 `model_reasoning_effort="none"`。
实际请求与 provider usage 均确认 thinking 已关闭。该覆盖仅用于冒烟脚本；没有修改
Cairn adapter、baseline prompt 或 scheduler，也不能据此宣称生产 adapter 已支持 `.env` 映射。
后续运行器应统一映射 execute 与 conclude/resume 的模型参数，并记录有效配置及相对
baseline 的偏离。

DeepSeek 官方协议依据：
[Responses API](https://api-docs.deepseek.com/guides/responses_api/) 和
[Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/)。

## 请求及用量

- 独立 API 测试：4 次请求，provider 返回的累计用量为 412 tokens。
- CLI 测试：4 次 CLI 调用，触发 6 次 Responses 请求，累计用量为 53,226 tokens
  （输入 52,848、输出 378；累计 token 包含重复上下文和缓存命中）。
- 共 10 次 API 请求，53,638 tokens。没有根据缓存用量猜测费用；费用未计算。
- CLI 转发器限制最多 12 次请求，每次请求 timeout 为 45 秒；每次 CLI timeout 为 100 秒。
  所有实测 CLI 均在 4 秒内完成，无 timeout。

## 证据与重跑

报告与原始输出位于忽略跟踪的 `smoke-results/`：

- `20260930-stage2-api/api-summary.json`：API 判定和 usage。
- `20260930-stage2-api/api-evidence.json`：不含认证头的请求及响应。
- `20260930-stage2-codex/cli-summary.json`：四项 CLI 判定。
- `20260930-stage2-codex/request-evidence.json`：实际模型、thinking 参数、HTTP 状态和 usage。
- 同目录中的 `*.stdout.txt`、`*.stderr.txt`：CLI 输出，包含随机测试值与会话 ID。

这些文件是接入冒烟证据，不是已经满足完整 run-v1 的 benchmark run directory。

重跑 API（从研究仓库根目录执行，结果目录必须不存在）：

```powershell
python scripts/smoke_api_worker.py --env-file D:/cairn-research/.env --output smoke-results/<新的ID>-api
```

重跑 CLI（将 `<新的ID>` 换成未使用的目录名）：

```powershell
wsl -d Ubuntu-22.04-D -- env PATH=/home/lqs/.nvm/versions/node/v22.22.2/bin:/usr/local/bin:/usr/bin:/bin /mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python /mnt/d/cairn-research/research_workspace/cairn/scripts/smoke_codex_worker.py --env-file /mnt/d/cairn-research/.env --output /mnt/d/cairn-research/research_workspace/cairn/smoke-results/<新的ID>-codex
```

脚本的网络目的地限制为 DeepSeek 官方 HTTPS 接口。新建结果目录避免覆盖已有证据；
后续重跑将产生新的模型请求和费用。
