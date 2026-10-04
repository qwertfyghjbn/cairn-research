# 桥邮箱读取瞬态容忍修复（2026-10-04）

## 触发证据

round2 验证 run 1（`run-20261004-f8fce0131fd3`，matrix-lab-2 w1-s42 条件，commit aa56e86）
于执行 903 秒后以 RUNTIME_INVALID(provider_failure) 终止。
`deepseek-egress.json` 的 `health.reason=thread_failed`、
`thread_exceptions[0]`：poll 线程在 `deepseek_bridge.py` 对 `exec_run(DRAIN)` 的
rc=0 **空输出**执行 `json.loads` 抛 `JSONDecodeError("Expecting value: line 1 column 1 (char 0)")`。

阶段四健康检测按设计工作：异常带完整 traceback 持久化、心跳停滞判死、
runner 以 provider_failure 干净终止（protocol_valid=true、清理通过、证据完整），
没有复现 w2 的 19 分钟死循环。真实出口首验暴露的残余缺陷只剩一处：
**单次 docker exec 通道瞬态（rc=0 空输出）不应是致命错误**。
DRAIN 无请求时至少输出 `[]`，空输出只能是通道丢失，且属可重试瞬态。

## 修复语义

`DeepSeekBridge.poll()`：读取失败（rc≠0、空输出、JSON 不可解析）计入
`poll_failures` 连续计数与 `poll_transient_total` 累计计数，跳过本周期（0.1s 间隔）；
成功读取清零连续计数。连续超过 `poll_transient_limit`（默认 25，约数秒量级）
才抛 `RuntimeError` 走既有 thread_failed 语义。`health()` 新增
`poll_failures/poll_transient_total` 遥测字段。

不变量：DRAIN 邮箱条目先读后删，毒条目（超大/坏 JSON）在首次失败时已被移除，
重试不会重复消费；持续坏通道仍由连续上限 + 心跳停滞双路径兜底。
桥接层"不重试上游请求"的冻结语义不变——本修复只容忍**读取**瞬态。

## 测试

`test_bridge_health.py::PollTransientTolerance`（新）：
- rc=0 空输出 / 非 JSON 输出 / rc=1 各一次 → 线程存活、无 thread exception、
  `poll_transient_total=3`、成功后连续计数清零、health 健康；
- 连续空输出超过上限（limit=1）→ RuntimeError、traceback 持久化、
  `health.reason=thread_failed`。

## 后续

按协议链重走：observed-03（新身份）→ campaign observed 钉更新 → 全量回归
regression-03 → 提交冻结 → admission-03 重签 → w1-s42 重跑与 w2-s42 验证。
run-20261004-f8fce0131fd3 归档移入 `runs/round2-files-v1/invalidated/`（round1 先例），
证据不可变、不删除。
