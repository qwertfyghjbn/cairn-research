> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# Round4 谱系审计与跨代绑定清理

- 日期：2026-10-07
- 范围：只读核对 `e5910e52d070f3ac7c1fda4ceb6811b67c3ee05e3ad2671ba8f387c4ad91d4c1` 的来源，并去掉「Round4 历史 observed 必须等于当前工作区源码」这一种测试绑定。
- 未改：fact-commit 语义、K、kill 时机、scheduler、预算、pricing、工具面、retry、session。未生成新的 observed 或 admission，未启动 live run。未改写任何已有 `acceptance.json`。

## 1. `e591…` 是怎样生成的

`experiments/c54_observed.py` 在写 `acceptance.json` 之前调用 `software_identity()`，把返回值记入 `software_sha256`。`source_frozen` 只表示这次对照开始和结束时两次调用结果相同，不是「该哈希已归档到某个 commit」。

`software_identity()` 的输入是当时工作区里这些路径的原始字节：

- `deepseek_contract.FILES` 里列出的实验模块
- `experiments/` 与 `cairn/src/` 下全部 `.py` 和 `.md`（含未跟踪文件）
- `cairn/pyproject.toml`、`cairn/uv.lock`、`scripts/verify_round1_readiness.py`

每个文件先取 SHA-256，再按路径排序做成 canonical JSON，对这份 JSON 再取 SHA-256。函数不保存参与哈希的路径清单，也不保存各文件字节。

`e591…` 出现在：

- `smoke-results/20261007-round4-recovery/observed-05/acceptance.json`（文件 SHA-256 为 `2f9fa23cefd93ce28694cadbb8d60e6de04578a074d71b61eb952250e0e294fb`）
- `admission-03-a0` 至 `admission-03-a3` 的 `report.json`

这些文件都在被 gitignore 的 `smoke-results/` 里。HEAD 上的 campaign 钉的是更早的 `observed-01`（文件 SHA-256 `573d7762…`，内部软件哈希 `88901b25…`）。当前工作区的 campaign 改指 `observed-05`。两份 acceptance 都没有被提交。

## 2. 24 个 run 有什么，没有什么

四臂各 6 个 run，共 24 个。每个 `manifest.json` 的 `system.git_commit` 都是 `5fbd91d0a3d29436b1a571cf02ad5ac34e0d3b08`。manifest 不记录 `software_sha256`。

该 commit 的 Git 树按同一函数算出的身份是 `93510921c8dc5b78768d1ea632e811865cbedae063604eff6bc01656b835e2b2`，不是 `e591…`。对 `HEAD` 的全部 88 个 commit 用 Git blob 重算，命中次数为 0。`HEAD`（`7e3fafa`）的树身份是 `5a3bf7b6…`。

因此不能从 commit、run manifest 或 observed 目录里的文件清单重新构造 `e591…`。当时若工作区有未提交修改或未跟踪文件，它们会进入哈希，而这次扫描看不到那些字节。

## 3. 历史缺口

缺口代码：`workspace_bytes_not_archived`。

登记文件：`docs/experiments/round4_provenance_gap.json`。

没有可恢复的 Round4 archived identity。测试改为检查两件事：campaign 钉住的 acceptance 字节未被改写；该文件里的 `software_sha256` 在缺口登记中，且登记写明不可复原。测试不再要求它等于当前 `software_identity()`。

## 4. 同类约定的分类

| 约定 | 类别 | 处理 |
|---|---|---|
| campaign `observed_evidence.sha256` 等于 acceptance 文件字节 | 历史证据完整性 | 保留 |
| `source_frozen`、`passed`、`real_provider_requests == 0`、单/双 worker 用例 | 历史证据完整性 | 保留 |
| 四臂与 pilot 共用同一份 observed 钉 | 同一代 Round4 合同 | 保留 |
| `require_observed` / `require_admission`：要启动某个已命名 campaign，其自身 observed/admission 必须对应当前软件 | 当前 campaign 的运行时冻结门 | 保留。它约束的是该 campaign 能否再启动，不是 Round4b 的源码身份 |
| `verify_round1_readiness` 与 `c54_observed` 的运行前后哈希相同 | 单次生成过程内的冻结 | 保留 |
| 官方文档页、task hash、kill plan 文件哈希 | 合同与输入完整性 | 保留 |
| 本地 adapter 的 `adapter_sha256` | 运行时合同 | 保留 |
| Round2/Round3 测试只断言钉等于字节，并把身份时效留给 `require_admission` | 历史完整性，不绑当前源码 | 保留 |
| `test_shared_observed_bytes_match_current_software` 要求 Round4 observed 的 `software_sha256` 等于当前工作区 | 跨代绑定 | 替换为「钉不可变 + 缺口已登记」 |

## 5. 对后续流程的影响

Round4 的 acceptance、admission 和 24 个 run 目录都没有被改写。

Round4b 不再被这条单元测试要求继承 `e591…`。随后的 candidate 树见 `ROUND4B_CANDIDATE_TREE.md`：费用结算已回到基线 commit，Round4b 的 K 是独立策略 `cairn-round4b-kill-v1`。该身份仍是 candidate，不是 observed。

回到原流程：fact-commit 的 unit/mock 条件已经有测试并通过。跨代断言已替换。2026-10-07 在本机执行

`PYTHONPATH=cairn/src python -m pytest cairn/tests/test_contracts_and_drivers.py cairn/tests/test_recovery.py experiments/tests/test_round4_campaign.py experiments/tests/test_round1.py experiments/tests/test_round2.py experiments/tests/test_round3.py`

退出码 0（54 passed，22 subtests passed）。通过后才冻结 Round4b，再改 K，然后做新的 observed、admission 和 24 run。同一次 `cairn/tests` 与 `experiments/tests` 全量里另有 16 个失败，原因是 Windows 上找不到 `python3`（退出码 9009）和临时文件被占用，与这次谱系清理无关。
