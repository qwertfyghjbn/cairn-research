> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# Round4b campaign 软件冻结

- 日期：2026-10-08
- 状态：observed-02 与四臂 admission-02 已通过，并钉在当前软件身份和 protocol 身份上。正式 24 次运行已在该身份上完成，结果与机制审计冻结在本文后半。observed-01 / admission-01 仍留在原处，不能复用。
- Git commit：`7e3fafa07a86f626f488a3ba603df628683824f1`
- 软件身份函数：`experiments.model_proxy.deepseek_contract.software_identity`
- 软件身份：`fb1c57751e481bea405d98a4ca84442491a2e23378a3e173e174c390759acfe0`
- Protocol 身份函数：`experiments.protocol.identity.protocol_identity`
- Protocol 身份：`7fe94ea3e624fe20a95d393ec2a4306631c28d388a25173bd2056eccd4aa375b`
- 清单：`docs/experiments/round4b_software_manifest.json`

清单保存两套身份。`software_sha256` 是身份函数的 179 个输入文件：151 个 clean、20 个 byte-modified、8 个 untracked。`protocol_sha256` 只覆盖 validator 加载的 12 个 schema。其中只有 `schemas/run-v2/run-manifest.schema.json` 相对 commit 是 modified。

observed：`smoke-results/20261007-round4b-recovery/observed-02/acceptance.json`，文件 SHA-256 `cc16624c0777171e8a4111f63c94ad664dbf0c6c9c5dae879cb2b7607ee9a755`。`passed`，`source_frozen`，真实请求 0。软件身份和 protocol 身份与上面两行相同。四臂 campaign 钉的是这份证据。

admission：`admission-02-a0` 至 `admission-02-a3` 均为 `PASSED`，报告里的 `software_sha256` 与 `protocol_sha256` 等于当前身份。指针在 `configs/experiments/admissions/deepseek-round4b-a{0,1,2,3}.json`。报告 SHA-256 依次为 `df94d8d38d9982b66a5eafd9904f4fa4ebd706d9cb22bcd2a01f689834af4626`、`6792d15d18f9275d14b126f6798b90083feb6ab58e7251e5a4a6d865ba0a5178`、`157e50c02ec496f40d183e4e570d71f70999b6ea3eabc8b93667bb31cb38bf71`、`2eb890d0ea3e0bd950fae1674a2782bd86f45740803eeb5fdc4ef948f5cf53e8`。

第一次 observed-02 在 Docker 未运行时失败，目录已清掉后重跑。observed-01 和 admission-01 没有被覆盖。

每个文件有工作区字节的 SHA-256、`git_status`（`clean` / `modified` / `untracked`）和 commit 里的 `head_blob`。`git_status` 按原始字节比较，不按 `git diff` 的换行归一化。另有三份列表：`byte_dirty` 是身份文件里工作区字节不同于 blob 的路径，`git_diff_dirty` 是 `git diff --name-only HEAD` 的仓库级路径，`untracked` 是未跟踪路径。

还原规则：

- `software_sha256` 等于 `sha256(canonical_bytes({path: sha256(file bytes)}))`。`canonical_bytes` 是排序键、紧凑分隔符和末尾换行。
- `git_status=clean` 的 151 个文件：`git cat-file blob <head_blob>` 的原始字节等于清单里的 SHA-256。
- `modified` 的 20 个文件和 `untracked` 的 8 个文件：清单里的 `workspace_bytes_base64` 是当时的工作区字节。
- 其中 `experiments/tests/test_round2.py` 和 `experiments/tests/test_round3.py` 不在 `git diff` 里，因为工作区是 CRLF、blob 是 LF。它们的工作区字节仍然收进了清单。

因此这份冻结不把未提交字节或 CRLF 工作区假装成 commit `7e3fafa` 的树。费用结算的两个文件不在 `git_diff_dirty` 里。

`experiments/tests/test_round4b_candidate.py` 检查三件事：清单与当前工作区一致；只凭清单和 commit blob 重算的身份等于 `software_sha256`；该值等于当前 `software_identity()`。

这次没有改 K、fact-commit 语义、scheduler、预算、pricing、工具面、retry 或 session。正式 24 次运行使用的就是上面的软件身份和 protocol 身份。下面的结果冻结不改这些身份，也不重写清单。

## 结果与机制审计

- 日期：2026-10-09
- 范围：正式 24 次运行，以及 matrix-lab-2 八条轨迹的离线机制审计
- Fact-commit 状态：`not effectively exposed`
- 日志：`smoke-results/20261007-round4b-recovery/smoke-run-01.json` 与 `grid-23.jsonl`。24 行 `ok`，24 行 `result.protocol_valid=true`
- 归档：`runs/round4b-a{0,1,2,3}-recovery/`。24 个目录都有 `manifest.json` 和 `result.json`，evaluator `validity` 都是 `VALID`
- 2026-10-07 的预运行仍按 `docs/experiments/ROUND4B_PREFLIGHT_FAILURE.md` 排除，不并入本结果

24 次运行的 `source-identity.json` 与 `source-identity-after.json` 相同：git commit `7e3fafa07a86f626f488a3ba603df628683824f1`，`source_tree_sha256` `b63dde19c96e0b448056312c7edaa281da4b24ddefa0f13c7a7bb15bfd165850`。这个树哈希是运行器记下的源码树，与上面的 `software_identity()` 不是同一个函数。Kill 策略都是 `cairn-round4b-kill-v1`，`exactly_once` 为真，`actual_K` 等于计划 K：Crushing 4，Makeshift 2，matrix-lab-2 18。

| 题 | 解出 | 未解出 |
|---|---|---|
| Crushing | 8/8 | 0 |
| Makeshift | 8/8 | 0 |
| matrix-lab-2 | 5/8 | 3 |

四臂各 6 次：A0 5，A1 6，A2 5，A3 5。三场未解出都是 matrix-lab-2：A3 seed 43 墙钟用尽，A0 seed 59 墙钟用尽，A2 seed 59 LLM 调用用尽。Crushing 与 Makeshift 没有把四臂分开。

### Fact-commit：`not effectively exposed`

这个状态只覆盖已经做完轨迹审计的 matrix-lab-2 八条，不把 Crushing 或 Makeshift 提示模板里出现的 `fact_commit` 字样算成暴露。

含义是：A2/A3 的提示要求提交中间事实，但 kill 之后的后续会话没有看到一份被采用的 sidecar 事实。恢复会话开始时，`committed facts` 为空，或者提示里没有这一段。格式良好的 sidecar 只有三条，都发生在 kill 之后，都写在验算已经通过的同一轮，没有下一会话：

| 轨迹 | sidecar | 时刻 | 后续会话 |
|---|---|---|---|
| A2 seed 43 | 1 条，内容是已经验过的校验关系 | 2026-10-08T10:24:33Z | 无 |
| A3 seed 59 | 2 条，一条是同一校验，一条是验算通过 | 2026-10-08T12:06:29Z | 无 |
| A2 seed 59 | 0 | | |
| A3 seed 43 | 0 | | |

A3 seed 59 在 12:05:06Z 试过 `rot90` 的 k=1337，得到非整数解后放弃；12:06:29Z 提交用的是改过的 k=1。阶段图里的 f001 是另一条通道，A0 也会有，不计入 fact-commit 暴露。

### matrix-lab-2 机制表

证据是各 run 的 session jsonl 与 `artifacts/graphs/*.yaml`。Journal 只注入最近 20 个 turn。省略段按命令清单核对到「已经解包」之前，工具输出没有逐字节比对。

| 轨迹 | Pre-kill useful state | Recovery visibility | Recovery utilization | Lost work | Fact adoption | Failure divergence |
|---|---|---|---|---|---|---|
| A0 seed43 解出 | 已解包，见过 420d，kill 时正在读 PYZ 头 | 无 journal，无 fact。解包目录仍在盘上 | 开口重新探索，随后读到盘上已有的 dis37.py | 重列目录、重读 AGENTS.md | 无 sidecar | 与 A1/A2 一样，在恢复会话里完成求逆 |
| A1 seed43 解出 | 已解包，PYZ 空，420d=3.7，3.13 解不开，无 xdis | 尾部 turn 15–34，省略 14。能看到解包清单、420d、空 PYZ | 开口写继续分析 3.7 字节码，不再跑 pyinstxtractor | 只重复了 kill 前正在做的 pyc 拷贝 | 无 sidecar | 11:11:32Z 在该会话内完成求逆 |
| A2 seed43 解出 | 已解包，kill 前已用 marshal37 开始反汇编 | 无 journal。committed facts 为 []。脚本仍在盘上 | 开口重新探索，随后读已有的 dis37.py / marshal37.py | 重列目录。脚本没有丢 | 见上表，没有下一会话 | 靠盘上脚本完成 |
| A3 seed43 未解出 | 已解包，PYZ 0 个文件，420d，xdis 不在 | 尾部省略 9。能看到解包成功、PYZ 0、420d。当时 facts 为 [] | 开口写继续分析，仍重跑了一次 xxd | 10:31:47Z 之后四轮都在重推 opcode | 0 条 sidecar。阶段 f001 在 10:31:47Z 的图里，之后助理文本没有引用它 | 从 10:31:47Z 起不再进入求逆，直到墙钟 |
| A0 seed59 未解出 | 已解包，反编译器缺失，kill 当次在 strings pyc | 无 journal。解包目录仍在 | 开口重新探索，重做 file 与 pip | 重找反编译器 | 无 sidecar。阶段 f001 被 reason 读到并写成求逆 intent | 12:14:36Z 方程进了 intent，后续探索停在 marshal |
| A1 seed59 解出 | 已解包，PYZ 空，仍在找 3.7 和反编译器 | 尾部省略 9。能看到空 PYZ、420d，以及一句错误的「420d=3.13」 | 开口复述 3.7 且当前解释器跳过了 PYZ。前 12 个命令无重复 | 前 12 个恢复命令没有重做 | 无 sidecar。11:32:37Z 写出校验式 | seed59 上第一次写全校验式并完成 |
| A2 seed59 未解出 | 已解包，kill 前已解开 SADGE 诱饵 | 无 journal。committed facts 为 [] | 开口重新探索，重做 version、pip、xxd | 重做反编译器搜索，最后耗在 matlab 包里 | 0 条 sidecar。阶段 f001 在后续图里，没有被用来求逆 | 没有写出求逆，LLM 次数用尽 |
| A3 seed59 解出 | 已解包，marshal 报 unknown type，xdis 安装失败 | 尾部省略 14。能看到 420d、marshal 失败，以及「420d 是 3.13」 | 有 journal，开口仍是查看现状，并重跑 xxd | 重跑 xxd 和一段 marshal。错误的 3.13 没有留在阶段 fact 里 | 见上表，没有下一会话 | 12:05:06Z 放弃 k=1337，12:06:29Z 用 k=1 验算通过 |

seed 59 在 kill 前四条停在同一段：解包完成、magic 为 420d、没有可用反编译器、pip 失败。第一处可核对的差异是恢复会话的第一句。A1 在 11:28:58Z 接上 kill 前的结论；A0 在 12:12:03Z、A2 在 11:38:44Z 都从头探索。A3 在 12:02:02Z 带了 journal，第一句仍是查看现状。

seed 43 的 A3 在 10:30:34Z 已经从 strings 看到 matlab 函数名。10:31:42Z 的阶段 f001 收成 flag 尚未确认，下一份图包含这份 f001。此后到 10:36Z 的四轮停在字节码类型和 opcode，没有引用 f001 里的方程。这是重复探索。f001 里「与常量列表比较」没有出现在后续助理文本中，它有没有造成停滞记为 unknown。
