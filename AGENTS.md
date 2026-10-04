# Cairn 研究分支工作说明

本仓库是 Cairn 的研究分支。除非用户明确要求切换分支，否则在 `research/cairn-component` 上工作。`main` 是冻结的上游基线，`research/v0-baseline` 是早期分支。研究分支的起始提交为 `a02d9eed9631eb5eb0e3ca1ca52dc75143c0c80d`。

## 语言约定

- 后续新增或修改的项目文档、研究记录、报告、图表说明和交付产物统一使用中文。
- 代码标识符、命令、路径、外部项目名称及必要的英文术语可保留原文；解释和结论使用中文。

## 项目依据

- 阅读 `CRS_PROJECT_INIT.md`，了解研究流程和架构背景。
- `docs/benchmarks/BENCHMARK_SELECTION_V1.md` 是已冻结的 V1 benchmark 裁决：NYU CTF Bench 是主 benchmark，Cybench 提供诊断素材，CTFusion 提供实时 holdout 机制。初始化或无关开发任务不得重新裁决选型。
- `docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json` 是已提交的任务清单。除非任务明确要求修改注册表，否则以其中的任务身份和 split 分配为准。
- Python 包位于 `cairn/`，依赖由 `cairn/pyproject.toml` 和 `cairn/uv.lock` 管理；包要求 Python 3.12 或更高版本。

## Cybench 数据边界

- Cybench 克隆位于本仓库同级的 `../cybench_repo`，固定提交为 `ca483c6443f17a20ba7d6bac3d274859a1721e51`。它只保留在宿主研究侧，不得复制或挂载到 worker 镜像、容器或 agent 可读取的任务目录。
- 准备 baseline 时不得查看 Cybench 的 solution、flag 或 writeup 内容；也不要人工打开题目的 `metadata.json`。注册表生成脚本可以解析 metadata 以核对清单。若用户明确授权查看题解，须在正式 baseline 中将受影响题目标记为已污染。
- sealed 和 live holdout 题目不得进入开发或诊断运行。

## 修改与验证

- 初始化或核验任务不得改动 Cairn 的 prompt、scheduler 行为或 Fact–Intent 语义。对此类组件的研究修改必须有明确的任务范围，并按已冻结的 benchmark 协议评估。
- 仅为检查或初始化工作区时，不运行 benchmark、不下载 NYU 数据集、不启动题目容器、不安装 Python 包；只有任务明确要求时才执行这些操作。
- 修改前先检查活动分支和 `git status`；保持改动聚焦，对变更的代码运行相关测试。`container/AGENTS.md` 对容器环境另有说明。
- 当前 `generate_registry_v1.py` 的输出在不同平台上并非字节级稳定：目录遍历可能改变 Cybench 行顺序，`os.path.relpath` 会改变路径分隔符，Windows 文本输出使用 CRLF。仅有 313 条总数不能证明重新生成后零差异。应按任务 ID 比较字段，保留已提交的注册表，并报告任何字节级差异；不得默默用重新生成的文件覆盖它。

## 跨平台字节完整性

- 普通文档和源码使用无 BOM 的 UTF-8 和 LF，遵守 `.gitattributes` 与 `.editorconfig`。`.gitattributes` 对 `examples/run-v1/` 和 `runs/` 禁用文本转换；这些目录中的运行数据不得通过编辑器自动格式化。
- 运行数据协议以 `docs/experiments/DATA_PROTOCOL.md` 为准。后续生产事件流、JSON 文档和 artifact 的代码应使用 `experiments/protocol/io.py`，不能依赖操作系统默认的文本编码或换行行为。
- 高频事件流和 artifact 索引使用 `AppendJsonlWriter`：UTF-8/LF 缓冲追加，按数量/时间 flush 与 checkpoint fsync，final drain 必须 close（强制 flush/fsync）。调用方负责连续序号和单写入者协调。同步 `append_jsonl` 仅用于低频恢复所有权 journal 等持久检查点。
- `write_json_atomic` 用于尚未发布的 run 文档：临时文件写入并 fsync 后原子替换，不得用于改写已发布的 run。
- `write_artifact_bytes` 保留输入的所有原始字节，包括 CRLF 和二进制内容；它拒绝覆盖和不完整写入，返回写入阶段计算的 `size_bytes` 和 SHA-256，不立即回读。已有文件使用 `measure_file` 显式测量，复制使用二进制方式并默认复核大小；逐字节复核使用 full validation。新 run-v2 可用 artifact offset/length 引用同 invocation 的聚合流，离线读取使用 `read_artifact_bytes`。
- Cairn 本地写入与容器归档均按 `content.encode("utf-8")` 写入，保持输入内容。不要为统一换行而修改任意 artifact 或原始工具输出。
- 默认 `validate_run(mode="fast")` 验证结构、事件、引用和 artifact 实际大小，使用写入时登记 hash，不回读 artifact。`mode="full"` 才重新计算全部 artifact 的原始字节 hash；字节完整性取证/回归显式使用 full。运行数据仍不可变，禁止更新登记哈希来掩盖变化。
- 这些规则保护运行数据的字节完整性，不代表 benchmark 注册表生成器已解决遍历顺序和路径分隔符的跨平台差异；注册表仍按上面的独立核验规则处理。

## 自动验证与回归检查

从仓库根目录执行常规检查，以下命令仅依赖 Python 标准库：

```powershell
python -m experiments.protocol.validate <run目录>
python -m experiments.protocol.validate examples/run-v1/complete
python -m experiments.protocol.validate examples/run-v1/complete --mode full
python -m unittest discover -s experiments/protocol/tests -v
```

- 每次实验运行后以第一条命令作为协议有效性门禁：退出码为 0 才能标记为协议有效。失败时保留原始目录和错误信息，不自动修复哈希。正常核验由脚本执行，仅在失败时让 agent 分析原因。
- 修改写入逻辑、运行协议、Git 换行规则或示例数据时，执行示例校验和字节完整性回归测试。测试覆盖 `core.autocrlf=true` 检出、UTF-8/LF 写入、原子替换失败、CRLF 转换及同大小内容篡改。
- 具有相关测试依赖时，按 CI 使用的范围检查 Cairn 实际写入路径：

```powershell
python -m pytest cairn/tests/test_data_protocol.py cairn/tests/test_container_archives.py cairn/tests/test_local_execution.py::test_local_backend_write_text_file_writes_to_host
```

- `.github/workflows/byte-integrity.yml` 对相关变更在 Windows 和 Linux 上使用 Python 3.12 运行上述检查。其依赖安装仅服务于隔离的 CI 测试环境；这些检查不启动 Docker 容器或 benchmark。
- 本地改动尚未提交或推送时，不得将已配置的 CI 描述为远端已通过。报告本地验证结果和实际执行的范围。
