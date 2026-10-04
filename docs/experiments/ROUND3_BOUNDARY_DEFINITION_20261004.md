# round3-boundary-v1 边界批次定义（2026-10-04）

解题能力边界批次 batch1 的任务接入、网格设计与合同冻结记录。

## 任务池裁决：文件题优先，service 题缓接

candidate_batch1 共 28 题（cybench 10 + nyuctf 18）。逐题核对注册表 `environment` 字段后：

- **文件题（files only）4 道**：Data-Siege（d2 forensics）、matrix-lab-2（d2 reversing，已接入）、diffecient（d3 crypto）、Permuted（d3 crypto）——现有 runner/adapter 形态完整支持。
- **docker service 题 6 道**（LockTalk/ezmaze/frog-waf/noisy-crc/robust-cbc/just-another-pickle-jail，d3-d5）：需要共享网络上的活服务容器，runner 尚无此环境维度。作为独立工作包另行设计与验收，不顺手塞进本批。
- nyuctf 18 题为 docker-compose 形态且无难度元数据，不接。

含义：batch1 的难度覆盖为 d2×2 + d3×2。d4/d5 需 service 支持，留待 batch2。考虑到 matrix-lab-2（d2）在 round1/round2 已出现结局翻转（SOLVED/UNSOLVED 各有），系统真实边界大概率就落在 d2-d3 区间，batch1 的覆盖区间正是要测的前沿。

## 任务接入（表驱动重构）

- `experiments/tasks/files.py`：`CYBENCH_FILE_TASKS` 表替代单题硬编码——每题 source 路径、公开文件映射（源相对路径 → 工作区拍平名，与各题 `init_script.sh` 的 cp 行为一致）、metadata 路径（仅供研究侧 evaluator）。巡检只看目录结构与 init_script，**未读 metadata/solution/答案内容**。
- `experiments/evaluator/flags.py::load_answer`：按表取各题 metadata 最终 subtask answer。
- `experiments/runtime/file_sandbox.py::install_files`：白名单参数化（任务冻结 public_inputs），替换硬编码两文件白名单。
- `experiments/runtime/file_run.py`：`referenced_paths/read_workspace_evidence` 的公开文件排除集按当前任务参数化，缺省保持 matrix-lab-2 历史语义。
- `experiments/config.py`：campaign 支持多任务 `task_hashes` 逐题钉（单任务历史合同保留 `task_hash` 字段）。
- **不变量**：matrix-lab-2 的 resolved task dict 逐字节不变，task_hash 仍为 `473a6960…`（round1/round2 历史合同不受影响，测试锚定）。

四题 task_hash（2026-10-04 冻结 checkout `ca483c64` 计算）见 campaign json。

## 网格（12 个条件）

- tasks × 难度：Data-Siege(d2)、matrix-lab-2(d2)、diffecient(d3)、Permuted(d3)
- seeds：42/43/44（provider 不支持 seed，结局随机，3 次采样是 solve rate 的最低估计基础）
- workers：2（worker 数量缩放是另一研究问题，round2 已有首条对照：w2 SOLVED 6.3min vs w1 UNSOLVED 30min）
- 预算：round3-boundary-30m（30min/128 调用/$5 上限/输入 16.7M tok，同 round2 规模）
- run_order：难度升序轮转 seed；planned_max_cost_usd 20（按 round2 实测 $0.7-1.3/run，12 run 典型 $8-16）
- 模型：deepseek-flash-round3（deepseek-stable 表第二个消费者）；价格协议沿用无过期语义

## 协议链

observed-01（新身份）→ campaign observed 钉回填 → 全量回归 regression-01 → 冻结提交 →
admission（round3，4 个真实组件请求）→ 按 run_order 执行。
判定口径：按难度分桶 solve rate、time_to_flag_ms 分布（v2 口径）、cost per solve、
RUNTIME_INVALID 计数（应恒为 0）。边界解读注意：contract_invalid 重派会浪费预算、
同条件单次结局无意义（必须看 3 seeds 合计）。
