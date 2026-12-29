# C5-5：固定 DeepSeek 推理出口的小预算文件 smoke

用户于 2026-10-02 明确允许 DeepSeek 推理 API，同时要求 Cairn 与题目环境正常使用，
禁止额外危险网络访问。本路线独立于 `offline-ipc-v1`，不把本地 Qwen 的 BLOCKED 改成通过。
是否通过与实际结果见同日期验收记录。

## 隔离和推理通路

```text
Pi Worker (network=none)
  → loopback HTTP relay → 每 run 专用 Unix socket
  → Gateway (network=none) → 私有文件邮箱
  → 研究侧固定 HTTPS 请求 → api.deepseek.com/chat/completions
```

两个容器仍无 IPv4/IPv6 出站、外部 DNS、宿主挂载、Docker socket 或发布端口。研究侧通过
Docker API 读写 Gateway 自己的 `/tmp/c34/deepseek-mailbox`，该目录不挂载到 Worker。
研究侧进程只构造固定官方 host/443/POST/path；TLS 使用系统证书校验，不读取代理环境变量，
不跟随重定向、不自动重试、不接受模型提供的 URL 或认证 header。真实密钥只在研究侧内存，
Gateway 使用占位凭据，Worker 使用每 run 独立 token；模型只获得本地 function tools。

请求限制 256 KiB、响应限制 8 MiB、输出不超过 2048 tokens、thinking 固定 disabled。
原请求经审计保留，派生上游请求注入 thinking 与流式 usage 参数。桥接有界缓冲 SSE 原始
bytes，结束后再交给 CLI，不承诺逐 token 实时延迟。断连/租约丢失会关闭准入，邮箱取消
触发关闭研究侧连接；不能声称第三方服务立即停止计算或取消收费。

Cairn Server/Dispatcher 继续使用原有宿主 loopback 通信和 owned container 执行；
无新联网工具。任务只包含人工文件和注册表中的 diagnostic_dev_pool Matrix Lab 2；
未接入服务题、sealed/live holdout，没有访问真实第三方渗透目标。

## 准入与预算范围

`deepseek_admission` 在无网络容器里执行四个真实请求，覆盖 JSON、SSE、输出截断、
read 工具调用、实际人工文件返回后模型续答及真实 usage。模型解码正确性单独记录，
不作为 API 工具协议的判定；正式 smoke 由原有私有 evaluator 判断答案。
另执行受控假响应测试验证非法联网扩展、错误/redirect、缺失 usage、未知预留和取消。
这些受控检查不是对真实 DeepSeek 超时、断连后收费、CLI 重试的完整实测结论。

准入指针绑定原始报告 SHA、关键软件 SHA 和系统/镜像/模型/网络/预算合同 SHA。
解析配置和准备正式运行均检查；软件变化后需要新的证据目录重新准入。

`c55-deepseek` 冻结每轮墙钟 180 秒、最多 4 次共享请求和 8192 输出 token。
CLI 每次重试都重新经过代理的原子准入；研究侧桥另有独立 4 次尝试上限。
取消或失败保留输出预留，未知 usage 不记成零。seed=42 固定 Dispatcher 随机源，
不向 Provider 发送 seed，不保证模型或并发逐次复现。

本批次不提供可靠的 tools/chat-template 输入预计数，输入 token 按 Provider usage 事后记录；
输入硬预算配置被拒绝。费用存在缓存与分时价格，本批次未实现完整结算合同，
`cost_usd=null`，费用硬预算和价格表配置被拒绝。不能将 null 描述为免费或零费用。
请求体大小、调用次数和输出限额会限制 smoke 的规模，但不构成输入/费用硬预算。

官方来源核验日期 2026-10-02：
[模型与价格](https://api-docs.deepseek.com/quick_start/pricing/)、
[usage 说明](https://api-docs.deepseek.com/quick_start/token_usage/)。当前 `deepseek-flash`
映射 DeepSeek-V4.1-Flash，Provider alias 可变；保留实际响应 model/system_fingerprint。
没有下载 tokenizer、模型权重或工具依赖。

## 命令

WSL repo 根目录，凭据只通过文件或环境变量读入内存：

```bash
cairn/.venv/bin/python -m experiments.deepseek_admission \
  --env-file /mnt/d/cairn-research/.env --output smoke-results/<新目录>/admission

cairn/.venv/bin/python -m experiments.c55_smoke \
  --env-file /mnt/d/cairn-research/.env --output smoke-results/<新目录>/smoke
```

已有当前准入和 `EXPERIMENT_DEEPSEEK_API_KEY` 时，一条命令运行单轮：

```bash
cairn/.venv/bin/python -m experiments.run \
  --system cairn-files-deepseek-v1 --task cybench:matrix-lab-2 \
  --model deepseek-flash-c55 --workers 1 --budget c55-deepseek --seed 42 \
  --allow-real-provider --output runs/<新目录>
```

`c55_smoke` 顺序为人工 w1、Matrix w1、人工 w2、Matrix w2。每轮完成后校验 run-v1，
协议失败、RUNTIME_INVALID 或出口/预算失败会停止推进。UNSOLVED 可作为有效 smoke。
声明两个 Worker 配置不等于每轮两个工具 session 必然重叠，实际活动另行记录。
所有失败证据保留，不续写、不重算旧 artifact hash。
