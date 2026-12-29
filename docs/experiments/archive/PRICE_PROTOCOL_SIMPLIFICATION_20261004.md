# 价格核验协议简化（2026-10-04）

个人研究裁决：DeepSeek 费率低、批次规模小（token 硬预算 + planned_max_cost 已封顶），
"每个运行日重新核验官方价格 + 重建 official-docs + 新版本表 + 重新准入"的仪式
超出了它保护的利益。本轮删除**自动过期**语义；冻结价格表本身与版本一致性检查保留。

## 修改内容

1. 新增 `configs/experiments/prices/deepseek-stable.json`
   （`experiments/budget/pricing.py::DEEPSEEK_STABLE_TABLE`）：
   费率与 `deepseek-official-20261004-round1-v1` 核验值逐项相同，
   `expires_utc: null` 表示无上界——只被重新核验后的新版本取代，不自动失效。
   供下一轮 campaign（round2）的 model/budget profile 引用。
2. `DeepSeekPrice.valid_at`：`expires_utc` 为 null 时只要求 `stamp >= verified_utc`；
   历史表（20261003/round1）保持原有效期语义，旧运行证据含义不变。
3. `experiments/round1.py`：删除 run 启动时的价格有效期时间门
   （原"价格有效期不足以覆盖完整 run 和收尾"检查）。

## 未修改（明确保留）

- **冻结价格表与版本一致性**：`config.py` 的"预算 price_table_version 必须等于模型
  metering 解析出的表版本"检查不变；cost_usd 硬预算仍有确定计算基准。
- **账本保守行为**：预留一律 peak 全 miss；谷时结算仍要求整个请求区间可判定为谷时；
  未知 usage 保留全额预留。stable 表不改变任何结算规则，只去掉上界。
- **round1 历史合同**：`deepseek-flash-round1` / `round1-files-30m` / campaign 配置
  一律未动（纪律：不混入 round1-files-v1）。round1 入口的时间门删除后，
  恢复 round1 条件仍需新一轮 campaign 合同与准入，不能直接沿用旧指针。
- **准入时的 official-docs 快照核验**：属于一次性准入步骤，不是逐日仪式，保留。
  重新核验的触发条件改为**批次后账单核对发现实际扣款与计算上界明显偏离**。

## 残余风险（接受）

DeepSeek 中途调价时，cost_usd 预算与报告的 $ 指标会与账单静默漂移，上界为
几美分到几美元（flash 费率 × 批次规模），且事后账单一眼可见。发现漂移后
建新版本表并重新准入即可；跨表版本的 $ 数字不直接混算。

## 测试

`experiments/tests/test_price_stable.py`（新，6 项）：JSON 文件与代码常量逐值一致、
无上界 valid_at、历史表过期语义不变、同一远期时间点 stable 表可 admit 而 round1 表
被 `price_contract_expired` 拒绝、费率与谷时结算与 round1 核验值一致、篡改表被拒。
`test_round1.py` + `test_deepseek_budget.py` 回归 15 项通过（Windows 3.12，2026-10-04）。
