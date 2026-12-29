> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# NYU Admission 基线前的身份链准备（脚本就绪；付费步骤基线前执行）

> 状态：**身份链已全部走完（2026-10-12）**。c54 双 Worker 竞争已裁决修复（情形 B，
> 见 docs/experiments/C54_W2_RACE_ADJUDICATION.md；对照合同 v2，最终 acceptance
> `smoke-results/20261012-c54-v2-nyu/acceptance.json` sha256 4ce8c876…23985e）。
> `nyuadmission` campaign 已注册（`configs/experiments/campaigns/nyu-admission-v1.json`，
> deepseek-flash / 2 workers / seeds 43/44/59 / budget nyu-admission-45m / max_runs 54）。
> 付费组件准入已 PASSED 并回填 pointer（`configs/experiments/admissions/deepseek-nyu-admission.json`，
> software_sha256 `98775cad1ba7477523ed`，实耗 $0.000104）。
> `resolve_spec('cairn-files-deepseek-v1', 'nyuctf:…', 'deepseek-flash-nyu-admission', 2,
> 'nyu-admission-45m', <seed>)` 已端到端验证。**基线会话可直接启动 run，勿重复执行准入。**
> 上述工作树身份（98775cad…）若再变，须按 §2.2 重跑准入。
>
> 配套脚本：`scripts/nyu_admission_identity_chain.sh`（分步执行，付费步骤需 `--yes`）。

## 1. 零 API 步骤（可随时执行）

### 1.1 全量回归门禁

```bash
cd /mnt/d/cairn-research/research_workspace/cairn
python3 -m unittest discover -s experiments/protocol/tests -v
python3 -m experiments.protocol.validate examples/run-v1/complete
python3 -m pytest experiments/tests/test_nyuctf_adapter.py experiments/tests/test_round3.py \
    experiments/tests/test_service_sandbox.py experiments/tests/test_file_adapter.py
PYTHONPATH=cairn/src cairn/.venv/bin/python -m pytest cairn/tests/test_ledger.py cairn/tests/test_ledger_v3.py
```

### 1.2 服务模式沙箱 Docker 生命周期验收（零 API，显式启用）

```bash
NYU_SERVICE_DOCKER_TESTS=1 python3 -m pytest experiments/tests/test_service_sandbox.py -q
```

覆盖：per-run internal compose 网络建立/销毁、服务容器无端口发布、worker 经
`target_host` 别名解析服务、internal 网络无外网出口、模型 socket volume 与离线合同
逐字节同构、`down --volumes` 资源清零。

### 1.3 observed 等价性服务模式对照（零 API）

```bash
python3 -m experiments.c54_observed --output runs/c54-observed-<date>-nyu
```

- 现实现：offline fixture 任务上 reference/observed 对照（单/双 Worker），源身份与
  protocol 身份冻结检查；adapter/沙箱改动后重跑，确认 observed 包装在新代码下不变。
- **服务模式的等价论证**：observed 包装的等价性问题与 challenge 网络正交——服务网络
  只改变 worker 容器的网络端点，不触碰 driver/exec/记录路径；该论断由 1.2 的合同
  断言（verify_service_container 逐项边界 + 模型 socket volume 不变量）在字节层固定。
  c54 acceptance.json + 1.2 验收共同构成「等价的零 API observed 验收」。
- 产物：`acceptance.json`（`kind=c54-observed-comparison`）。**新 campaign 的
  `observed_evidence` 必须钉本次 acceptance.json 的 path+sha256。**

### 1.4 bring-up 巡检（零 API，可在任意时刻执行）

```bash
python3 -m experiments.nyu_bringup --output docs/experiments/nyu-repair-manifest.json
```

18 题逐题：`compose up` → harness 侧官方 flag 自校验（布尔）→ 双进程并发连服务 →
`down --volumes`。结果写入 repair manifest；broken 题按 NYU_ADMISSION_V1 §6 处置。

## 2. 付费步骤（基线会话执行；需用户确认）

### 2.1 创建 `nyu-admission` campaign（基线会话内）

1. `configs/experiments/campaigns/nyu-admission-v1.json`：18 题 task_hashes、
   budget/workers/seeds（见 §3 basecamp 草案）、`observed_evidence` 钉 1.3 的 acceptance。
2. `experiments/model_proxy/deepseek_contract.py` `CAMPAIGNS` 增加 `nyu-admission` 条目
   （model/prices/pointer/observed 等键，照 ledger3-pilot 形状）。
3. 价格表：沿用 `deepseek-stable-ledger3-pilot` 或按最新冻结价格表新增别名；
   `campaign_for_price` 单射性由 test_round3 守护。

### 2.2 DeepSeek 组件准入重跑与 pointer 回填（约 4 个真实请求）

```bash
python3 -m experiments.deepseek_admission --env-file /mnt/d/cairn-research/.env \
    --output smoke-results/<date>-nyu-admission --campaign nyuadmission
```

- 脚本自动：受控失败测试 → 4 个真实请求 → `report.json`（status=PASSED、
  software_sha256、contract_sha256、checks）→ **pointer 回填**
  `configs/experiments/admissions/deepseek-nyu-admission.json`（path+sha256）。
- 之后 `resolve_spec('cairn-files-deepseek-v1', 'nyuctf:…', …)` 在 `require_admission`
  处恢复通过。

### 2.3 启动基线（另一会话）

campaign 冻结后，admission 基线为标准 `experiments.run`/runner 流程；本准备阶段
**不启动**。

## 3. Basecamp 冻结草案（**待用户确认后**才进基线会话）

| 项 | 冻结草案值 | 理由 |
| --- | --- | --- |
| 模型 | `deepseek-flash`（沿用既有稳定价格表别名；勿换模型） | 与 round1–round5/ledger3 网格同模型，保证跨轮可比 |
| Worker 数 | 2 | 既有全部 campaign 均为 2；并发共享服务正是 NYU 服务题要观察的机制 |
| seeds | **43 / 44 / 59**（3 seeds） | 三者均已被既有网格验证可复现（round3-boundary 用 42/43/44，round5/round4 用 43/59），与既有结果重叠最大化便于对照；42 在 round1–3 已大量使用，本批避开以留新鲜度 |
| budget | 建议 `45m` wall-clock（admission 协议允许 30–45m），llm_calls/token/cost 上限待 2.1 价格表接入时同步冻结 | NYU 多步交互题（pwn/web）在 30m 下界风险高；与 §7.1 建议一致 |
| 任务集 | §1.1 的 18 题（NYU dev batch1） | registry `candidate_batch1`；不从 broad/holdout/Cybench 补题 |
| 评测 | NYU_ADMISSION_V1.md §2–§4（已冻结） | 规则先于运行 |

> 确认方式：用户回复确认后，基线会话按 §2.1 落 campaign 配置（该落盘动作本身即冻结），
> 再执行 §2.2–§2.3。

## 4. 停止条件（重申）

任何需要修改 prompt/scheduler/Fact–Intent 语义、查看题目 solution、或启动带模型 run 的
时刻——停下向用户报告，不自行推进。
