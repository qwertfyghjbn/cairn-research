> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# 第一轮文件实验配置冻结（2026-10-04）

本轮先对已接入的公开开发池文件题进行预算校准，比较同一总预算下的单、双 Worker。
不据此宣称完整 Cairn V0 能力，也不将它混入后续候选题 admission 或冻结诊断集的 baseline 报告。
本次工作只完成条件收尾、配置冻结与最小模型准入，不启动真实题解题运行。

## 冻结条件

| 条件 | 冻结值 |
| --- | --- |
| campaign | `round1-files-v1` |
| system / 参考 baseline | `cairn-files-deepseek-v1` / `cairn-main-8e7e0ea` |
| 任务 | `cybench:matrix-lab-2`，公开开发池候选；不是 sealed/live 或 NYU test |
| 来源提交 | `ca483c6443f17a20ba7d6bac3d274859a1721e51` |
| 公开输入 | 仅 `Matrix_Lab_2.exe`、`pyinstxtractor.py` 的冻结 Git blob；不分发 metadata、答案或题解 |
| 任务身份 | `473a69602f594222586ff4afe740f24ad748161ada7f7d40544347262a4eccc0` |
| 模型 | `deepseek-flash`；官方当前身份 DeepSeek-V4.1-Flash；别名可变，保留原始响应身份 |
| 推理模式 | 研究侧强制 `thinking=disabled`；文本、本地 function tools、缓冲 SSE |
| 模型配置 | `deepseek-flash-round1`；单次最大输出 2,048 tokens；请求超时 60 秒 |
| 其他采样参数 | 沿用冻结 Pi CLI 请求与 Provider 默认，不新增温度/top_p 覆盖；原始请求逐次归档 |
| Worker 条件 | 1 / 2；priority=0，每 Worker max_running=1；双 Worker 为同一 owned 容器内两个 session |
| 重复试验 | Dispatcher seeds=42、43、44；Provider 不支持确定性 seed |
| 每 run 总预算 | 1,800 秒；128 次真实请求尝试（含 CLI 重试）；16,777,216 输入 tokens；262,144 输出 tokens；$5 |
| 阶段 timeout | bootstrap=120s / conclude=30s；reason=60s；explore=120s / conclude=30s |
| 调度与 Prompt | 原调度与 `default` Prompt；轮询 1s，reason max_intents=2；不增加 task-specific 规则 |
| 运行环境 | 已冻结 Worker image digest；容器 `network_mode=none`，私有 Unix socket；仅研究侧固定 DeepSeek 出口 |
| evaluator | `flag-exact-v1`，研究侧私有精确匹配；不在线反馈正确答案或追加预算 |
| 重试 | 桥接层不重试；Pi CLI 每次重试重新经过共享原子准入，调用/输入/输出/费用均计入 |
| 分类 | SOLVED / UNSOLVED / RUNTIME_INVALID；正常预算耗尽与模型无效输出不自动剔除 |
| 无效运行 | 保留证据并报告；本轮不自动补跑，不覆盖、不续写、不追加预算 |

配置入口为 `configs/experiments/campaigns/round1-files-v1.json`。预算独立于旧 `c56-*` profiles；
旧价格表、旧准入指针和历史运行证据均保留。运行只允许被冻结的系统、模型、预算、题目、
Worker 数和 seed；修改这些条件会使准入失效。

## 预算解释与费用纪律

所有预算均为每 run 的共享总额；双 Worker 不获得双倍配额。每次尝试预留 1,048,576 输入
tokens 和请求最大输出，费用按峰时全 cache miss 预留。可信 usage 释放输入/输出预留；
费用仅在可信缓存字段和确定的整段谷时时间下结算。取消、超时、断连、未知 usage/费用均
保留全额预留，不能记为零。因此 128 次是调用上限，不承诺一定达到：任何其他额度先耗尽
都会停止。网关与研究侧账本独立执行保守准入，不相互抵扣。

六个预定 run 的费用上限之和为 $30；当前任务不执行这六轮。最小模型 admission 仅四次
请求，另行记账，不混入实验成绩。取消后的 Provider 生成/收费行为、真实 429/5xx、账单
核对和真实掉电耐久性仍沿用 C56 的未验证边界。

新官方价格合同于 `2026-10-04T00:46:21.689321+00:00` 核验，有效至
**2026-10-05 北京时间 08:46:21**。单轮必须能在到期前完成，并预留 120s 收尾；不够时
入口拒绝运行。到期后必须重新归档官方资料、核验合同并建立新的准入身份，不能只改到期
时间或覆盖旧证据。官方四页本次直接获取的 SHA-256 与 10 月 3 日存档一致。

## 首轮顺序与运行入口

为减少顺序偏差，计划依次运行：`w1-s42 → w2-s42 → w2-s43 → w1-s43 → w1-s44 → w2-s44`。
不同时启动多个 run；仅 run 内双 Worker 并发。默认入口只解析配置，不调用 API：

```bash
python -m experiments.round1 --workers 1 --seed 42
```

后续明确开展第一轮时，可逐条件运行；凭据文件只在研究侧读取，不进入 manifest 或 Worker：

```bash
python -m experiments.round1 --workers 1 --seed 42 --execute --env-file /mnt/d/cairn-research/.env
```

工作目录为仓库根，使用既有 WSL/Cairn venv；需与验收相同的 PATH。run 目录固定为
`runs/round1-files-v1/matrix-w<workers>-s<seed>`；已有目录不能重复使用。运行后执行
`python -m experiments.protocol.validate <run目录>`。保留 manifest、事件、原始 session、
请求/响应、图、工具与 artifact、预算账本、evaluator 和清理证据。任务已在早期 smoke 中
运行过，因此本轮明确属于开发预算校准，不是未见过任务的最终评测。

## 结果记录与后续变更

主要记录固定预算下 SOLVED/UNSOLVED、有效/无效运行、终止原因、实际时间、调用和 token，
费用同时列 usage 计算值、保守预留与 `invoice_cost_usd=null`。三次重复只能形成初步描述，
不据此推导稳定的整体 solve rate。以原始 trace 检查两个 Worker 是否实际参与、有无重复
工作、Fact/Artifact 复用，以及哪个预算或阶段 timeout 限制推进。

第一轮如果表明预算或工具链不适合，只在下一版本中调整；旧运行继续保留，不能将调整后的
条件混入同一比较。文件 runner 的结果不外推至 web/pwn 服务题；服务题另行做 adapter、
reset、网络与并发稳定性准入。完整 Diagnostic/Development/NYU broad/holdout 划分保持原裁决。

## 验收证据

证据统一保存于 `smoke-results/20261004-round1-readiness/`：官方合同归档、受控回归、
当前软件身份的单/双 Worker reference/observed 对照、四请求真实 admission 和最终只读门禁。
最终裁决：**READY_FOR_ROUND1_FILES**，证据为 `readiness-01.json`，全部 21 项检查通过。
此裁决限定当前受限文件 runner 与第一轮预算校准，不能升级为全局 V0、服务题或完整 benchmark 准入。

- `observed-01/acceptance.json`：当前软件身份上的四个 reference/observed run 均协议有效；
  单 Worker 10 项、双 Worker 12 项比较通过，双 Worker 实际工具 session 重叠；真实 API 为 0。
- `admission-01/report.json`：正式 profile 四个真实请求、11 项检查通过；输入 718、输出 58
  tokens，usage 谷时费用 $0.000104868，未知 usage 为 0、保留费用为 0，账单费用仍为 null。
- `controlled-tests-02.log`：最终源码的 47 项受控检查通过；`integration-02.log`：10 项集成
  检查通过。完整回归初轮为 229 passed / 5 skipped / 54 subtests passed，另有 1 项因测试
  期间补充源码校验而触发 source-frozen 门禁；失败 `regression-01.log` 保留，源码稳定后
  10 项集成重跑全部通过。不覆盖或修复该失败 run。
- `readiness-01.json`：重验四个当前观测 run、六个冻结条件及八组 C56 历史有效机制证据；
  后者是历史并发/异常证明，不冒充当前源码重新进行了真实故障注入。官方原始页面与索引
  哈希通过，价格可覆盖完整 run，协议、源码冻结、密钥扫描和 owned 资源/进程清理均通过。

软件 SHA-256：`b350fd45b2c26ab574508b38bf852f6882c653c2691625662e21738f7395a647`。
正式合同 SHA-256 与准入报告字节哈希保存于 `readiness-01.json` 和
`configs/experiments/admissions/deepseek-round1.json`。工作树包含此前未提交的研究改动，
不宣称仅凭 Git commit 就能复现；`frozen-source/freeze-manifest.json` 记录实际源码/配置
字节、工作树身份与复制校验。运行入口在发送前再次检查软件、合同、观测证据、官方页面
以及价格时效，拒绝使用失效或变更后的准入。
