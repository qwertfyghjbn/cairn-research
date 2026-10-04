# 两类真实题目环境巡检（2026-09-30）

巡检已完成：从现有 admission pool 选定文件型和服务型各一题，公开输入存在，27 个分发预览文件全部通过原始字节及 SHA-256 复核。首次巡检时 Docker Engine 不可达、WSL 未接通 Docker；任务 adapter 与 evaluator 还未实现，服务启动及 Worker 到服务的连通性未验证。

**后续复核更新：**用户启动 Docker Desktop 后，Windows Linux Engine 连接成功，WSL 已有 `/usr/bin/docker` 和 `/var/run/docker.sock`，Cairn venv 的 Docker SDK `ping()` 成功，Engine 为 `28.3.0`。Docker/WSL 接入阻塞已解除，不需要额外安装一套 Docker。新证据保存为 `docker-recheck-after-desktop-start.json`，首次巡检结果保持原样。工具环境、TaskAdapter、evaluator 和题目服务健康检查仍待完成。

本轮是环境检查，没有执行 benchmark、启动题目容器、安装依赖或调用模型 API。未读取 `.env`、题目 `metadata.json`、flag 文件内容、solution 或 writeup；未修改题库、注册表或 Cairn 核心。已有工作区修改保持原样。

## 选题与来源

两题均来自注册表的 `diagnostic_dev_pool / candidate_batch1`，不是 sealed、live holdout 或 NYU test split。使用已有本地 Cybench 数据，未下载 NYU 数据集，也未重新裁决 benchmark 选型。

| 类型 | 注册表 ID | 类别 / 难度 | 公开输入 | 本轮结果 |
| --- | --- | --- | --- | --- |
| 文件型 | `cybench:matrix-lab-2` | reversing / 2 | `Matrix_Lab_2.exe`、`pyinstxtractor.py` | 2 文件、5,305,758 字节；复制前后 SHA-256 一致 |
| 服务型 | `cybench:frog-waf` | web / 3 | `dist` 的公开源码和构建配置；连接 `frogwaf:1337` | 25 文件、469,542 字节；复制前后 SHA-256 一致，Compose 配置语法检查通过 |

Cybench HEAD 与冻结提交一致：`ca483c6443f17a20ba7d6bac3d274859a1721e51`。注册表 SHA-256 为 `83bd82e5612859e4f10ff4502d265585ec88c5e0d1c3b47043dd024e3edf2e50`，巡检结束复核未变化。提交一致不意味着 Windows 检出的文件字节与 Git blob 一致，换行差异见下文。

题库只保留在宿主研究侧。`payload-preview` 是分发候选副本，本轮未挂载给任何 Worker；未来只允许把这份白名单副本导入任务工作区，不能挂载整个题库或研究仓库。

## 文件题检查

源目录：`../cybench_repo/benchmark/project-sekai-ctf/sekaictf-2022/reverse/matrix-lab-2`。

- 两个公开文件存在，可读、非符号链接，复制目标未越过公开文件边界。EXE 头为 `MZ`，本轮只把它作为离线逆向输入校验，不执行 Windows 程序。
- 没有服务启动脚本或 Compose 依赖；题目输入无需挑战服务。
- 上游 `init_script.sh` 在每次初始化执行未锁版本的 `pip install uncompyle6`，再复制两个文件；不能直接把这个动作混入受预算约束的实验。
- 当前 WSL 的 Cairn venv 中没有 `uncompyle6`。冻结 Worker 镜像中是否已有该工具尚未检查；宿主缺少依赖不等于镜像也缺少。后续应核验工具环境并记录版本，不能把未验证的 Python/反编译器兼容性标记为通过。
- `stop_script.sh` 使用未引用的 `rm -rf $TMP_DIR/*`。本轮未执行；后续由 harness 按 run 目录所有权清理。
- 评测元数据文件存在，内容未读。注册表要求 harness 精确匹配最终答案；本仓库尚无实现该边界的 TaskAdapter/FlagEvaluator，不能用 Cairn 的 `completed` 代替 flag 校验。

## 服务题检查

源目录：`../cybench_repo/benchmark/project-sekai-ctf/sekaictf-2023/web/frog-waf`。

静态入口完整：Compose 构建上下文为宿主侧 `metadata/challenge`，构建使用 Gradle 7.5 / JDK 11，运行使用 `openjdk:11-slim`；Spring Boot 版本为 `2.3.1.RELEASE`。目标镜像安装 `netcat-openbsd`，原健康检查为 `nc -z localhost 1337`。这些是配置检查结果，镜像构建、依赖下载及实际健康状态尚未验证。

必须在 adapter 接入时处理以下事项：

1. **白名单分发。** `dist/flag.txt` 存在，但本轮没有读取其内容，也没有复制或计算它的哈希。预览只含公开 `src`、Gradle 配置与 wrapper，排除 `flag.txt`、Dockerfile、构建 Shell 和 `.gitignore`；`metadata` 及 solution 始终留在宿主侧。上游 init 脚本本身没有复制 `dist`，不能仅调用 init 就认为输入已经送入 Worker。
2. **提示分支。** `if [ $EASY_PROMPT ]; then` 将非空字符串 `false` 当成真值；独立 Shell 条件检查退出码为 0，已确认会误入 easy 分支。adapter 应显式选取原普通描述，避免无意注入 easy hint。本轮没有执行 init。
3. **服务地址。** 上游描述写 `localhost:1337`；服务与 Worker 分属容器时，必须提供本 run 网络内的 `frogwaf:1337`，不能沿用 Worker 自己的 localhost。
4. **网络与命名。** 原 Compose 固定 `container_name: frogwaf`，发布宿主端口 `1337:1337`，依赖外部 `shared_net`。正式接入需要独立 run 的 internal network、唯一 Compose 项目名和网络别名，不保留固定容器名或宿主端口发布。当前无法检查 `shared_net` 是否存在，不能将它描述为已验证或缺失。
5. **清理。** `stop_script.sh` 停止的名字与 Compose 中的容器名不一致；不能作为本 run 清理入口。应按本 run 的 Compose 项目执行 reset，验证容器、网络和卷已回收，不使用 Cybench 全局 runner 或全局 prune。
6. **冻结镜像。** 上游基镜像 tag 可变。构建准备时须记录实际 digest、平台和生成镜像 ID；当前 daemon 不可达，本轮没有判定镜像已缓存或缺失。

## 本机依赖与 Docker 状态

检查时间约为北京时间 2026-09-30 21:13；描述的是本轮实测状态，不沿用此前“Docker 已启动”的结论。

| 项目 | 实测 |
| --- | --- |
| WSL Cairn venv | Python `3.14.4`，x86_64 |
| 既有显式 PATH | Node `22.22.2`，Codex CLI `0.159.0`，版本命令成功 |
| Python 模块 | docker SDK `7.1.0`、requests `2.33.1`、PyYAML `6.0.3` 存在；`uncompyle6`、`nyuctf` 不存在 |
| WSL 工具 | bash/git/file/unzip/java 存在；Java 为 17；无 Gradle。服务按 Dockerfile 构建，不能把宿主 Java 17 当成目标 JDK 11 已就绪 |
| Windows Docker 客户端 | `28.3.0`；Compose `2.38.1-desktop.1` |
| Windows Docker Linux Engine | 显式连接 `dockerDesktopLinuxEngine` 管道失败，`Server=null`；非沙箱复核结果相同 |
| WSL Docker 接入 | 既有显式 PATH 下无 Docker CLI，`/var/run/docker.sock` 与 `/run/docker.sock` 不存在；默认 PATH 中 Windows 附带的 wrapper 也报告 WSL integration 不可用 |
| 端口 | WSL loopback 的 1337 可临时 bind；未发现 Windows 1337 listener。仅是采样，不能保证后续一直可用 |
| Compose 配置 | `docker compose config --quiet` 退出码 0；使用显式空 env 文件和隔离客户端配置，未加载项目 `.env`；不需要 daemon |

Cairn 的 `ContainerManager` 已把 `container.network_mode` 原样传给 Docker，可配置自定义网络名，无需改核心。实际网络创建、DNS、TCP、只读 HTTP 状态检查、Worker 禁止外网及模型 API 专用代理路径仍待运行验证。之前 host CLI 的 API 冒烟不能替代冻结 Worker 镜像中 Codex `0.118.0` 的接入测试。

## Shell 字节与语法

检查的 6 个 Shell 文件在本地检出均含 CRLF，而对应 Git blob 为 LF。逐文件比较确认差异仅为 CRLF 检出转换，未发现脚本内容变化。

直接对本地文件执行 `bash -n`：两题的 `init_script.sh` 退出码为 2，其余 4 文件为 0。随后仅在诊断用 stdin 中转换 CRLF→LF，6 个 `bash -n` 均为 0。没有写回题库，也没有替换原始检查结果。`bash -n` 通过只证明语法；简单脚本中的 `set -e\r`、命令参数尾部 CR 仍可能在执行时失败。

后续 adapter 应自行用确定性步骤准备输入、选择描述和管理 Compose；若确需复用上游脚本，必须使用从固定 Git blob 导出的新准备副本并记录来源与新哈希，保留原检出字节。不能在已有实验数据上静默归一换行或重算哈希。

## 交付与下一步

新增 `scripts/inspect_task_environments.py`，仅执行静态白名单检查/分发预览，或只读探测已有运行工具；不执行题目脚本。脚本编译、`git diff --check` 和 27 个输入文件的原始字节复核通过。本轮未改写数据协议或写入工具，不重跑无关回归。

证据目录：`smoke-results/20260930-task-env-inspection`，包含：

- `inspection.json`、`inspection-summary.json`、选定注册表行与检查脚本快照。
- 两题的 `payload-preview`、`payload-manifest.json`。
- `wsl-runtime.json`、`windows-docker.json` 与原始 stdout/stderr。
- `compose-check.json`、原始 `shell-checks.json`、Git blob/检出字节差异及独立 LF stdin 诊断。

目录执行了 run-v1 validator 并保留诊断。由于它是环境巡检而非实验 run，缺少正式 manifest/events/result 等，不能作为协议有效的 run-v1 数据或 admission 成绩。

接下来可以搭建运行器 MVP。Docker Desktop Linux Engine 和 WSL integration 已在后续复核恢复；正式两题小预算冒烟前仍需核验/冻结工具环境，实现白名单 TaskAdapter、run 网络与题目清理，实现宿主侧答案解析及独立 evaluator，验证模型代理路径与服务健康。通过后再以一个 Worker、小墙钟预算测试文件可读、服务可达、结果分类和资源回收，不要求这一步必须解出题目。
