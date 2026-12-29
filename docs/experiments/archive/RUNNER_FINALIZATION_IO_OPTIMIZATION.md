# Runner 收尾与证据 I/O 优化（2026-10-04）

本轮只修改研究侧 runner 的证据与发布合同，不修改 Cairn prompt、scheduler、Fact–Intent 或 Bootstrap conclude 重试逻辑。既有未提交工作和旧 run 保留。测试证据集中在 `runs/io-optimization-20261004/`，活动数据使用 WSL `~/cairn-runtime/`。

## 1. 修改前瓶颈

中央 events、artifact index、Dispatcher observations、driver commands 和代理 requests 都逐条 open/append/fsync/close。artifact 写入后立即回读计算 SHA-256，结束验证再回读一次。活动目录在 `/mnt/d`，路径解析、stat、打开和复制小文件都触发 Windows 文件系统往返。旧 `time_to_flag_ms` 包含离线收尾。

开始前检查确认分支为 `research/cairn-component`；Windows Docker Desktop engine 不可连接，WSL 无 Docker 命令，未发现活动实验进程。使用已有 Python 3.14.4 venv，不安装依赖、不调用 DeepSeek。源码对照保存在本轮新建的 `baseline-source/`，`status-before.txt` 记录原有改动。

## 2. active run 的 ext4 设计与任务一验收

`RunStorage` 默认根目录为 `~/cairn-runtime`，可用 `--runtime-root` 或 `CAIRN_RUNTIME_ROOT` 配置。包含 `active-runs/`、`finalized-runs/`、`temp/`、`states/`。实际启动拒绝 9p/drvfs 等共享文件系统作为 runtime root。

`--output` 现在表示最终归档目录。trace、artifact、SQLite、workspaces、进程日志和 TMPDIR 都位于活动 ext4 run；Docker 容器内部 mailbox/relay/session 位于 Linux 容器层或 Docker volume，恢复 journal 位于 ext4 活动根。原有 `/tmp/cairn-prompts` 仍是 WSL ext4，不属于 `/mnt/d`。

协议验证通过后原子移动到 finalized，再一次性二进制复制到新 Windows staging 目录，检查文件大小并发布目录。归档不改源目录，失败 staging 保留，新一轮重试使用新 staging。已有目标（含空目录）拒绝覆盖。WSL `/mnt/d` 不支持 `RENAME_NOREPLACE`，采用独占 mkdir 空目录 reservation 后发布，只替换本次创建的空目录。

重试命令：

```bash
python -m experiments.runtime.storage ~/cairn-runtime/finalized-runs/<run_id>
```

任务一 storage 单元测试 2 项通过；真实 Server/Dispatcher 的双 Worker mock 迁移前后均 SOLVED、协议有效、资源清理通过。真实 9p 归档遇到不支持的 rename 标志时保留 finalized，修复后重试成功。

相同旧 writer/full validator、2k events / 500 artifacts / 537,690 字节的 synthetic 路径对照（秒）：

| 路径 | 写入阶段 | drain | validate | archive | total finalization |
| --- | ---: | ---: | ---: | ---: | ---: |
| `/mnt/d` | 33.0685 | 0.0805 | 20.8993 | 30.2324 | 51.2123 |
| ext4 | 6.4986 | 0.0152 | 0.6392 | 15.2104 | 15.8649 |

两次小规模 synthetic 测试存在部分时间重叠，只用于路径验收；最终大规模比较顺序执行。旧 run 是就地完成，本对照显式复制同一份目录，使 archive 数字可比较；不要把复制时间解释成旧 runner 本来独立统计的阶段。

## 3. 长期 append writer 与任务二验收

`AppendJsonlWriter` 每文件只打开一次，UTF-8/LF 二进制缓冲追加，锁保护整行与顺序。默认每 256 events 或 1 秒 flush，每 4096 events 或 5 秒 fsync；后台线程保证无新事件时也按时落盘。`AppendPolicy` 以及 `CAIRN_FLUSH_EVENTS/SECONDS`、`CAIRN_FSYNC_EVENTS/SECONDS` 提供配置。final close 无条件 flush/fsync/close。

中央 events/index、Dispatcher observations、driver commands、ProxyAudit requests 使用此 writer。中央 event hash 随写入增量计算，metrics 不再另读 event 文件。采集失败进入 sticky 状态，后续不继续写；observer 保留 `.failed` 信号，代理关闭新准入。正常异常退出注册 atexit 收尾；SIGKILL/断电仍可能损失尚未 flush 的缓冲，已 flush 内容保留，不能声称逐事件崩溃持久性。

低频恢复所有权 journal 仍保留同步 `append_jsonl`，它在创建进程/资源边界保证恢复信息持久，并非每条 trace 的 fsync。独立 artifact 暂时保留写入时 fsync。

单元测试覆盖 10k 顺序/数量/哈希、4 线程追加、空闲 flush/checkpoint fsync、sync 故障 sticky、异常退出 atexit。代理与 recording 回归 17 项通过，旧字节完整性回归通过，双 Worker mock SOLVED、协议有效、清理通过。

10k/50k/100k writer 对照的完整结果见本轮 `task2-append-results.json`，每一对 event count、文件大小和 SHA-256 完全一致，逐行解析和 sequence 检查通过。

| events | old 秒 | new 秒 | old fsync | new fsync |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 20.4713 | 0.0758 | 10,000 | 3 |
| 50,000 | 96.1969 | 0.3912 | 50,000 | 13 |
| 100,000 | 189.5551 | 0.7373 | 100,000 | 25 |

## 4. fast validate_run 与任务三验收

默认 `validate_run()` / CLI 为 `mode=fast`，保持 schema、事件 sequence/ID/parent、event→artifact 引用、manifest/result/run_id、最终 run_finished、run 状态、指标与图结构检查。验证实际 artifact 文件存在且大小匹配，拒绝独立 artifact 的重复物理路径、符号链接、`.partial`/`.tmp` 和未结束 JSONL 行；聚合路径允许多个连续且互不重叠的 extent。解析 events 的同时计算 hash，不为 event hash 再读一遍日志。

artifact hash 在写入 payload 阶段计算并登记；成功写入检查完整长度并 fsync，之后不回读 artifact。fast 不检出同大小内容篡改，这是明确的性能/可靠性取舍，不声称 forensic 完整性，也不做隐式抽样。

显式 `python -m experiments.protocol.validate <run目录> --mode full` 才重算全部 artifact 的原始字节 hash。既有证据不修改登记值；旧字节完整性回归的篡改用例改为显式 full。`validation.json` 保存实际 mode 和 `artifact_hash_readback=false`。

协议测试 22 项、recording/storage 7 项通过，完整示例 full 验证通过。测试覆盖不调用 artifact hash 回读、同大小篡改 fast 通过而 full 拒绝、缺失/错误大小、非法 ID/sequence/重复/悬空引用、缺最终 marker、未关闭 run 和 partial 文件。

## 5. artifact 来源分析、聚合与任务四验收

只读分析两份真实 round1 索引和 evaluation 来源标签，未读题解或旧 artifact 内容，未转换旧 run。完整分布见 `task4-artifact-analysis.json` 和补充 projection 文件。

| run | 逻辑 artifact | bytes | <1KiB 比例 | evidence 文件 | worker stdout 提取片段 | stdout/stderr 文件 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| matrix-w1-s42 | 31,466 | 592,541,075 | 32.52% | 31,292 | 31,223 | 5 / 5 |
| matrix-w2-s42 | 15,121 | 254,780,293 | 42.93% | 14,881 | 14,841 | 40 / 40 |

两份 run 的 p50/p90/p99 artifact 大小分别为 1951/8394/12139、1361/8029/13043 字节。主要生产者是 `evidence/`，分别占 99.45% 和 98.41%；主要 worker 是 pi-001、pi-002。stderr 全为空；真正文件膨胀不是原始 stdout/stderr 文件，而是 `pi_output_evidence` 提取的数万片段。

| artifact 类型 | w1 数量 | w2 数量 |
| --- | ---: | ---: |
| other | 31,387 | 14,963 |
| prompt | 5 | 40 |
| model_response | 63 | 37 |
| command_output | 10 | 80 |
| evaluator_output | 1 | 1 |

| 大小分布 | w1 数量 | w2 数量 |
| --- | ---: | ---: |
| 0 bytes | 8 | 43 |
| 1–1023 bytes | 10,225 | 6,449 |
| 1KiB–4KiB | 11,938 | 4,536 |
| 4KiB–64KiB | 9,189 | 4,047 |
| 64KiB–1MiB | 99 | 42 |
| ≥1MiB | 7 | 4 |

除 evidence 外，w1 的主要生产路径是 proxy=126、run-documents=21、workers=15；w2 是 workers=120、proxy=74、run-documents=21。w1 pi-001 产生 31,430 条记录；w2 pi-002 为 14,846、pi-001 为 228。原始 stdout 总量分别为 219,481,855、93,611,855 bytes，stderr 均 0 bytes，空 stderr 文件仍作为独立调用证据保留。

只将 `source=worker-stdout:<invocation>:<number>` 的片段追加到 `evidence/streams/<invocation>.stdout.bin`。每片段仍有唯一逻辑 artifact ID、写入 hash、size、producer、source，以及 `offset/length`；artifact_created event 同样登记 extent。原始完整 stdout、prompt、model response、重要文件、graph 和 session 仍独立保存。逻辑 event/artifact 数量不刻意减少，显著减少的是物理文件数。

`AppendBytesWriter` 复用长期 writer 的缓冲/flush/fsync 生命周期；final close 写入 `artifacts/streams.json`，记录物理流总大小、增量 hash、chunk count 和 closed。fast 检查所有 extent 的边界、连续覆盖、event/index 一致和物理大小，仅对同一路径 stat 一次；full 每流一次打开、顺序读，复核各片段与整流 hash。离线读取使用 `read_artifact_bytes(run_dir, record)`，按 offset/length 恢复原字节。片段是原有提取逻辑产生的 canonical JSON bytes；原始 Pi stdout 另外完整保存，来源标签可追溯到 invocation 与提取序号。

由于 artifact 相对路径和 size/hash 现在可描述流中的逻辑 extent，新生产 run 使用明确的 `schema_version=2.0` 和 `schemas/run-v2/`。历史 run-v1 Schema 保持原样，验证器按 manifest 自动选择。`writer-finalized.json` 是 v2 的必需 closed checkpoint，不得将未 flush 的 writer 当作完成 run。

新增 5 项聚合测试通过，覆盖 exact bytes/CRLF/binary、独立重要 artifact、跨 invocation 不混合、extent 损坏、缺 closed metadata、同大小篡改 full 拒绝，以及未登记的残留文件。2k events / 500 逻辑片段的 local synthetic：聚合前 500 物理文件，聚合后 1；总 payload 均 537,690 字节。聚合前任务三收尾 21.6755 秒（archive 21.0805），聚合后 0.9936 秒（archive 0.3963）；非同时运行，但不同时间文件系统负载会影响精确倍率。

来源 metadata 推算两份旧 run 聚合后的物理文件分别为 248（5 invocation）、317（37 invocation），保留的提取片段 bytes 分别为 97,183,387、40,792,046。此项是索引推算，不是假称已转换旧 run。

## 6. 运行结束状态与任务五

`RunLifecycle` 的状态持久写入 runtime `states/<run_id>.json`，记录单向转换历史和四阶段时间；completed run 本身保持不可变。

| 状态 | 条件 | 对 runner 的意义 |
| --- | --- | --- |
| RUNNING | ext4 活动目录独占创建 | 准备或执行 |
| EXECUTION_COMPLETE | 原终止条件满足、预算耗尽或中断/故障 | 立即记录实际执行结束单调时间；随后清理和 drain |
| TRACE_FINALIZED | writer 最终 flush/fsync/close、fast 验证完成、active→finalized rename | run 可返回，允许下一个实验；包含 SOLVED/UNSOLVED/RUNTIME_INVALID 的协议完整结果 |
| ARCHIVE_COMPLETE | 完成向最终目录的一次性复制并持久写 receipt | 归档完成，与执行结果独立 |

默认 `archive_mode=background`：独立进程归档，runner 不等待复制。`deferred` 只完成 ext4 trace；`inline` 用于显式验收/调试。首次返回时 `archive_time/total_finalization_time=null` 表示未测得；后台成功或失败后在 sidecar 更新实际 archive time，不能用 0 冒充完成。`trace_finalization_time` 是清理/drain/validation/封存总耗时。sidecar 保留所有 `archive_attempts`，`archive_time` 累加有测量值的成功和失败尝试；`total_finalization_time=trace_finalization_time+archive_time`，不把等待手工重试的闲置时间当作处理开销。若复制已发布但 receipt 丢失，恢复时历史复制耗时未知，相关总耗时保持 null，另记本次 `archive_retry_time`，不虚构历史数据。

归档失败仍停在 TRACE_FINALIZED，SOLVED/UNSOLVED/RUNTIME_INVALID 的实验结果不改变；可直接调用 storage CLI 重试。归档使用 flock 串行协调同一个 run；进程退出释放锁。恢复覆盖 rename 成功但 sidecar 未更新、归档发布成功但 receipt 未写入两个窗口，凭不可变 checkpoint 和复制后的大小核对恢复，不重新执行实验。

v2 `time_to_flag_ms` 从预算开始计时，取 evaluator 最终认可的预算内证据在执行阶段的 host 观察时间。accepted event 的 envelope 仍按真正追加顺序递增，payload 单独记录 `execution_elapsed_ms/evidence_run_monotonic_ms`；不能把结束后写入 accepted event 的日志时间当成解题耗时。离线 evaluator 的实际 evaluated_at/accepted_at 仍保留。v1 旧指标含准备/收尾，不与 v2 直接混算。

新增 lifecycle 测试覆盖禁止回退/跳级、rename 崩溃窗口、归档失败与 receipt 恢复、归档阻塞时下一任务创建，以及 accepted event 延迟 10 秒写入仍使用 40ms 的执行证据时间。本地 integration 连续运行两个 deferred mock，第一份尚未归档时第二份可执行。

另一个真实 integration 在同一个 Python supervisor 中持有第一轮 archive 的 flock，使默认后台归档一直等待，再执行第二轮 mock。第二轮仍 SOLVED、资源清理与协议有效；释放锁后两轮均到 ARCHIVE_COMPLETE。为此 registry 仅登记本进程实际启动的 archive PID/启动时间，并在下一轮 process scope 中豁免这些直接子进程；PID 身份不匹配或其他既有子进程仍被原隔离规则拒绝。后台归档不被下一轮 worker 清理误杀，退出后由 reaper 回收。

## 7. 本地测试结果与运行方法

按任务一到五依次实现和验收后，WSL 本地综合回归 **64 passed / 11 subtests passed**（323.88 秒），包括 runner integration、lifecycle、ProxyAudit、Unix proxy、recording、storage、协议与流片段。随后 deferred 闭环复验 **1 passed**（73.90 秒）；生命周期/恢复/local contract/实际字节写入/容器归档纯本地测试 **32 passed**（5.24 秒）。这不是远端 CI 结果，也没有启动 Docker 或真实模型。

最终纯本地单元回归 **107 passed / 28 subtests passed**（14.36 秒）；归档 receipt 计时回归 **5 passed**（1.30 秒）；同 supervisor 默认后台归档阻塞的真实 integration **1 passed**（77.10 秒）；原孤儿进程、TERM→KILL、PID 身份与无关子进程边界，加 storage/lifecycle 回归 **13 passed**（3.84 秒）。JUnit 记录保存在本轮目录。启动早期失败用例 **1 passed**（19.03 秒），execution_time=0，仍完成资源清理与协议封存。后续 Windows 标准库协议回归 **27 passed**；`git diff --check` 通过。

默认后台归档的双 Worker mock 最终验证：run 返回 TRACE_FINALIZED 后，独立归档达到 ARCHIVE_COMPLETE；源 ext4 和 Windows archive 均显式 full 验证通过。execution=13.4788s，drain=7.2544s，validate=0.0561s，archive=1.4537s，处理总收尾=8.7710s。源代码导入与身份检查仍在 `/mnt/d` 读取，mock 的数秒清理开销不是 artifact 落盘本身。

实际运行（已有 WSL venv、无真实 Provider）：

```bash
PYTHONPATH=/mnt/d/cairn-research/research_workspace/cairn/cairn/src:/mnt/d/cairn-research/research_workspace/cairn \
  cairn/.venv/bin/python -m experiments.run --system cairn-mock-v1 \
  --task mock:explore --model mock-concurrent --workers 2 --budget 20s --seed 42 \
  --output runs/<不存在的新归档目录>
```

仅完成 ext4 trace：加 `--archive-mode deferred`。检查返回的 `state_file`；手工归档使用 storage CLI。验收脚本读取 `summary.directory` 的 finalized 源目录，不等待 Windows 归档来开展下一个实验或离线检查。`publication.json.published` 在 v2 表示不可变 ext4 trace 发布，Windows 归档状态以 runtime sidecar 为准。

## 8. 完整规模压力测试与性能对比

最终顺序执行同一生成脚本，旧版从开始时冻结的 `baseline-source/` 导入 writer/validator，活动目录与副本均在 Windows `/mnt/d`；新版活动目录为 ext4 `~/cairn-runtime/temp/scale-after`，Windows 副本为本轮 `scale-after-copy/`。使用 `--final-batch` 将全部 80k events/30k 片段视为结束时待处理积压，使写入开销明确计入 final drain。此处不是实际题目的 solve benchmark；execution_time 仅为 fixture 初始准备（旧 0.0280s、新 0.0031s）。

| 指标（秒） | before | after |
| --- | ---: | ---: |
| final_drain_time | 1701.4107 | 5.7263 |
| validation_time | 1683.5918 | 23.8786 |
| archive_time | 1879.5830 | 3.7871 |
| total_finalization_time | 5264.5890 | 33.3925 |

总收尾由 87.74 分钟降到 33.39 秒，本机本次约 157.7 倍。旧路径每个阶段 CPU 时间仅占 wall 的约 8–10%，主要耗时为共享文件系统 I/O 等待；新版 validation 约 23.88 秒，其中 CPU 23.84 秒，剩余主要开销已转为 schema、解析与引用检查。

| 规模与资源 | before | after |
| --- | ---: | ---: |
| events | 80,000 | 80,000 |
| 逻辑 artifact | 30,000 | 30,000 |
| 物理 artifact 文件 | 30,000 | 30 |
| artifact payload bytes | 32,316,890 | 32,316,890 |
| drain CPU 秒 | 162.2102 | 5.5301 |
| validation CPU 秒 | 163.1214 | 23.8447 |
| archive CPU 秒 | 147.6785 | 0.3682 |
| 总 CPU 秒 | 473.4447 | 29.7614 |
| 最大 RSS（KiB） | 418,220 | 427,448 |
| process read syscalls（syscr） | 240,109 | 483 |
| process write syscalls（syscw） | 200,025 | 1,521 |
| process rchar | 259,448,548 | 131,005,065 |
| process wchar | 159,198,452 | 163,295,527 |

physical 文件减少 99.9%，逻辑 ID 和每片段 size/hash/type 保持。聚合的 event/index 增加 extent 与版本字段，metadata 字节数略增是预期行为；没有通过减少记录数取得性能数字。内存没有明显改善，仍约 400MiB；本轮优化对象是 I/O 延迟。

I/O 数字来自本 Python 进程的 `/proc/self/io` 与 rusage，不是 Windows 磁盘或系统级性能计数。9p 的旧版 `write_bytes=0` 并不表示没有实际写入（wchar 超过 159MB）；不同 filesystem 的 read/write_bytes 与 block accounting 不直接解释为磁盘吞吐倍率。原始完整 counters 保存在两个 `scale-*-benchmark.json` 中。

大规模两次测量顺序执行；旧版长测量期间有少量本地回归检查，非完全隔离的微基准。归档计时使用同一 `shutil.copytree`，只比较一次性复制阶段；生产 staging/大小复核/独占发布机制另外由 storage 和 mock 验收。该 workload payload 是 32,316,890 bytes，低于真实 w1 的约 592MB，结论适用于小文件数量和 metadata 成本，不能外推所有真实运行的绝对耗时。

压力测试命令（WSL；均使用不存在的新目录）：

```bash
cairn/.venv/bin/python scripts/benchmark_finalization.py \
  --source runs/io-optimization-20261004/baseline-source \
  --output runs/io-optimization-20261004/scale-before \
  --archive runs/io-optimization-20261004/scale-before-copy \
  --events 80000 --artifacts 30000 --final-batch

cairn/.venv/bin/python scripts/benchmark_finalization.py \
  --source . --output ~/cairn-runtime/temp/scale-after \
  --archive runs/io-optimization-20261004/scale-after-copy \
  --events 80000 --artifacts 30000 --mode fast --pack --final-batch
```

上述均在仓库根目录并设置已有 PYTHONPATH 后执行。额外 full 取证结果与归档字节比较单独记录在 `scale-acceptance.json`，不计入默认 fast pipeline 的 33.39 秒。 新源 full=25.95s、Windows 副本 full=31.62s，均通过；80k sequence/唯一 ID、30k 逻辑记录的 ID/size/hash/type 一致及源/副本所有文件逐字节一致。最终 checkpoint 的 event fsync=20、index fsync=8，与 80k/30k 行数相比已明确消除逐事件 sync。

## 9. 剩余限制

- fast 明确不识别同大小内容损坏；有取证需要时显式 full。恢复已发布副本也使用 checkpoint 与大小检查，而不是重新 hash 全部数据。
- 非逐事件 fsync 带来有界的缓冲持久化窗口，SIGKILL/断电不能保证最后未 flush 的事件保留；正常收尾与可处理异常强制 sync。硬终止后的 active run 保留原目录，不能冒充 TRACE_FINALIZED。
- ext4 finalized 与失败 staging 不自动删除，仍需后续独立设计容量策略。本轮没有清理旧 run、旧 WSL 目录或执行 Docker prune。
- `/mnt/d` 的 trace/artifact/DB/mailbox/worker log 高频写入已迁出；源码导入、身份 hash 和最终 Windows 复制仍访问 `/mnt/d`。现有小 mock 的清理还需约 6–7 秒，不能将全部端到端开销都归因于 artifact I/O。
- 低频资源恢复 journal、原子 JSON 文档、独立重要 artifact 仍会 fsync。热 trace 每事件 fsync 已移除，不声称所有调用点完全没有同步写入。
- event/index 的逻辑行数保持，schema/引用校验及列表内存仍随数据量增长。原始 stdout 与 runtime 副本重复存储、现有 audit polling 的重复解析尚未改造。
- 大规模 synthetic 覆盖 80k events/30k 逻辑 artifact，但 payload 小于真实 w1 的约 592MB。它复现小文件与 metadata 成本，不代表真实模型/任务能力、完整大字节吞吐或所有机器的固定倍率。
- 测试期间工作区另一组 Cairn 核心、预算结束与 Bootstrap 改动继续出现。本轮不覆盖它们；mock 结果对应各自启动时的源码身份，不作为另一组修改的语义验收。大型 I/O 对照使用开始时冻结的旧 writer/validator 与新 writer/validator，源码差异可检查。
- Docker 不可用，未做真实 Pi/DeepSeek 题目运行；容器恢复 smoke 只做适配与编译检查。真实 benchmark 前应重新冻结源码身份、按已有 admission 流程重验，不沿用旧 fingerprint。

## 10. 是否继续优化及范围边界

本轮目标是降低个人实验证据收尾成本，五项顺序验收已完成，完整规模总收尾已降为 33.39 秒。暂不建议立即扩展持久化或归档设计；新版最大的剩余阶段是约 23.88 秒的 metadata 校验。后续只在实际运行显示新瓶颈时继续：若 schema/引用检查占主要 CPU，可对 metadata 验证做流式处理或缓存编译后的 schema；若源码身份检查仍占主要壁钟时间，可单独评估 ext4 源码缓存；若大 stdout 内存/重复副本成为问题，可独立设计增量读取。

这些属于后续任务，本轮停止在 I/O、证据协议和完成状态优化。没有修改 prompt/scheduler/Fact–Intent，没有顺手修 Bootstrap conclude 循环，没有改写旧证据，没有提交或清理其他未提交工作。
