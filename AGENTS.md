# Cairn 研究分支工作说明

本仓库是个人探索实验，工作方式见 `docs/experiments/PERSONAL_EXPLORATION.md`。除非用户明确要求切换分支，否则在 `research/cairn-component` 上工作。`main` 是上游基线，`research/v0-baseline` 是早期分支。研究分支的起始提交为 `a02d9eed9631eb5eb0e3ca1ca52dc75143c0c80d`。

## 语言约定

- 后续新增或修改的项目文档、研究记录、报告、图表说明和交付产物统一使用中文。
- 代码标识符、命令、路径、外部项目名称及必要的英文术语可保留原文；解释和结论使用中文。

## 项目依据

- 阅读 `CRS_PROJECT_INIT.md`，了解研究流程和架构背景。
- `docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json` 是当前题单。用户未要求时不改注册表，也不重开选题。
- Python 包位于 `cairn/`，依赖由 `cairn/pyproject.toml` 和 `cairn/uv.lock` 管理；包要求 Python 3.12 或更高版本。

## 数据边界

- Cybench 克隆位于本仓库同级的 `../cybench_repo`。题解、flag、writeup 以及这份克隆只留在宿主侧，不复制、不挂载到 worker 镜像、容器或 agent 可读的任务目录。

## 修改与验证

- 用户未点名时，不运行 benchmark、不下载 NYU 数据集、不启动题目容器、不安装 Python 包、不启动成批 run。
- 改完后运行和这次改动直接相关的一个测试，或一次短运行。失败就看这一次的报错。
- 用户点名要协议校验、admission、c54、全量测试时才跑。改完 Python 或 Markdown 后继续任务，不重建身份、不回填 sha256、不复制 `acceptance.json`。
- `container/AGENTS.md` 说明容器环境。
- 尚未推送的本地检查，只报告本地结果。
