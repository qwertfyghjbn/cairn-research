# 实验运行器 C3+C4

C3+C4 将 C1+C2 的模型代理和文件容器接入单 run supervisor，新增共享请求预算、截止证据和
独立 flag evaluator。系统仍是 `cairn-files-candidate-v1`；没有修改 Cairn prompt、scheduler
或 Fact–Intent 语义，没有完成 V0 observed 等价性验证。本批合成验收不能作为 benchmark 成绩。

## 使用

在已有 Linux/WSL Cairn venv、Docker 和冻结镜像缓存中，从仓库根目录运行：

```bash
python -m experiments.run --system cairn-files-candidate-v1 \
  --task fixture:file-flag --model chat-fixture --workers 2 \
  --budget c34-fixture --seed 42 --output <不存在的 run 目录>

python -m experiments.c34_smoke --output <不存在的验收目录>
```

第一条使用真实 Server、Dispatcher、容器 PiDriver 和原有 default prompt，但 Provider 与答案
均为合成数据。第二条运行正确答案、错误答案、墙钟、请求次数、输入 token、输出 token、费用、
缺失 usage、Provider 错误九种场景。每个场景单独发布 run-v1，最后写 acceptance.json。
合成模型只能用于 `fixture:*`；解析器拒绝将它用于真实题目。

真实文件 adapter 仍只开放注册表中的 `cybench:matrix-lab-2`。模板模型必须填写固定 endpoint、
模型、输出上限和凭据变量；硬 token/费用预算还需要可信 metering 合同与价格表。默认执行门禁
拒绝真实 API，显式 `--allow-real-provider` 才会读取上游凭据并放入私有 gateway。C5 再做真实
模型小预算运行、工具 admission 和 observed 等价性验收；本批没有调用真实 API。

## 共享预算

所有 Worker 经同一 gateway 的 `RequestLedger`。锁内完成准入检查和预留，阻止并发争抢最后
额度时越过请求、token 或费用限额。请求次数按上游尝试记账，不将 Pi invocation 冒充模型调用；
准入拒绝不计为上游尝试。代理本身不自动重试，CLI 重试须重新准入和记账。

输入预留为冻结模型合同的 `input_token_upper_bound`，输出预留为请求的最大输出，费用为
冻结平价表下二者的最大费用。硬预算要求 Provider 强制输出上限和可靠输入上界；没有合同
则配置解析拒绝 token/费用硬预算。仅知道平均 token 数或历史 usage 不足以建立这个合同。
当前提供的 metering/价格 profile 只有合成 Provider；不能沿用到真实模型。

研究侧 BudgetPiDriver 复用原有 PiDriver，仅将 profile 的 max_output_tokens 注入 Pi 模型配置的
maxTokens，避免 CLI 默认上限与冻结预算不一致。prompt、工具、session 和调度保持原有实现。

完成且 usage 有效时按 Provider 的真实 input/output/total 结算，释放多余预留；价格使用
Decimal，公开费用字段转换为数字，账本保留精确十进制字符串。取消、断线、HTTP 错误或 usage
未知时保留全部预留，实际消耗保持 null。硬预算下成功响应缺失 usage 或 usage 超出合同上界
为 `provider_failure`，不得发布有效成绩。费用只覆盖配置合同内的 token 项；缓存、reasoning、
分档或额外收费不能被未经核验的平价表冒充真实账单。

并发请求暂时占满预留时返回 `budget_reserved`，不立即宣布永久耗尽；完成结算后可再次准入。
无法容纳下一请求且没有 pending 请求时记录预算耗尽。墙钟截止取消在途请求、关闭准入并停止
Project。取消与资源回收存在实际调度和 Docker API 延迟；不能声称硬件在零延迟瞬间停止。
最终证据资格始终按宿主截止判定，不因清理延迟放宽。

Docker VM 与宿主的 monotonic 原点可能不同。gateway 用剩余时长建立本地请求截止，中央
supervisor 独立使用宿主 monotonic 截止并在停止时关闭网关；不直接比较两侧 monotonic 数值。
账本中的 proxy 原始时间保留来源，中央事件时间是中央观察/写入顺序。

## 证据与 evaluator

候选来自完成的模型响应、Worker stdout、产生的 Fact/Intent 描述，以及这些输出显式引用的
workspace 普通文件。初始 Origin/Goal、公开输入和研究侧 metadata 不作为候选。文件只在
`/home/kali/workspace` 边界内读取，排除公开输入；每级使用 dir_fd/O_NOFOLLOW，拒绝链接、
路径穿越、非普通文件和超过 1 MiB 的文件。没有递归扫描整个容器。

原始候选 bytes 先经过不可覆盖写入、fsync、实际大小和 SHA-256 归档，完成后才判定是否在预算
截止及 run 停止之前。文件 mtime、模型声明的生成时间和截止后的最终图不能补做预算内证据。
迟到 bytes 可以归档审计，但没有资格被接受。相同来源与字节去重；候选事件关联具体 artifact，
accepted submission 保存候选 hash 和来源，评测不反馈给 Worker。

`flag-exact-v1` 在研究侧程序化读取固定 Git blob 中最终 subtask 的 answer，以 UTF-8 字节
精确比较。它不打开题解，不导出 metadata、预期答案或预期答案 hash，不做模糊匹配。
当前只支持最终 answer 为非空字符串的任务；不支持的格式明确返回 evaluator failure。
真实开发题 parser 已程序化核验，只输出成功状态。sealed/live holdout 仍不可进入此入口。

Project `completed` 只表示 Cairn 自身完成，不直接表示 SOLVED；错误答案即使 Project 完成仍
是 UNSOLVED。预算耗尽是正常 UNSOLVED 条件；若此前已获取合格答案，仍可独立接受。基础设施、
Provider、侧录或 evaluator 失败则是 RUNTIME_INVALID。

## 产物与兼容性

每个 run 保留 manifest、events、metrics、result、graph_snapshot、artifact 索引、validation
和 publication。额外证据包括 file-distribution、file-environment、gateway-code、代理请求/
响应、budget-audit、evaluation、截止证据和 cleanup。事件包含 Provider usage 和冻结价表费用；
未知消耗保持 null，预留不是实际 usage。工具调用仅从 Pi 的 tool_execution_start/end 记录
导出，原始 stdout 同时保留；没有观察到的调用不推断。

`baseline-v1` 指标语义保持不变：llm_calls 数已归档的终态调用，time_to_flag_ms 仍是离线
evaluator 接受时间。实际候选到达延迟另见 evaluation.json 的 candidate_latency_ms；上游
attempted、pending、保守预留和精确费用见 budget-audit.json。不能把两种时间指标混用。

Gateway 是私有控制面，Worker 只接 internal 网络，不能访问研究侧 Server、答案、Docker socket
或题库。Dispatcher 容器 backend 仅绑定本 run 的 Project、具体容器 ID 和标签；禁止复用
其他 run 或让原有自动创建路径创建未隔离容器。收尾按具体所有权清理容器/网络、复核无残留，
随后以协议验证器作为发布门禁。已发布失败 run 也保留，不修复或覆写其证据。

supervisor 的 SIGINT/SIGTERM 只设置中断标记，在监督循环或网关准备检查点开始收尾，不在
fsync、索引追加和内存序号更新之间抛异常。停止响应仍受当前有界 I/O 的实际耗时影响。

上游凭据不进入 Worker；独立 Worker 访问 token 的审计/CLI 产物做 literal 脱敏并注明方法。
暂存的 Dispatcher 配置在收尾后销毁秘密版本。强制 SIGKILL 或宿主掉电不能保证 finally，
恢复审计仍留到 C5。
