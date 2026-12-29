> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# C5-1+C5-2 本地验收记录（2026-10-01）

本批次实现并验收全离线隔离和人工文件最小工具链。所有模型响应来自本地假 Provider，
真实 Provider 请求数为 0，公网探针目标为空；没有真实网络渗透或真实题 EXE 执行。
这不是能力 baseline，也不代表 C5-3 真实推理或 C5-4 observed 等价性已经通过。

## 已实现与实际证据

| 项目 | 结果与证据范围 |
| --- | --- |
| C5-1 容器隔离 | Worker/Gateway 均 `network_mode=none`；无出口网络、端口发布或宿主目录挂载；每 run 独立模型 socket volume，Worker 只读 |
| 26 项受控检查 | 全部通过：实际接口/路由、IPv6/DNS、权限、宿主受控端点、代理绕过、Provider 直连、只读挂载、管理面/API 拒绝及 JSON/SSE 模型通路 |
| 受控服务自检 | 本机 IPv4 TCP、UDP/DNS、IPv6 TCP 各收到一次自检；容器探针后计数仍为 `[1,1,1]` |
| C5-2 最小人工工具链 | 8 项通过：PE32、strings、xxd、objdump、ZIP 字节保留、公开 PyInstaller 脚本、CArchive pyc、同版本 PYZ/dis |
| 原始证据 | 66 个组件 artifact 的实际大小/哈希复核通过，输入输出包含 CRLF 与二进制，未改写哈希以修复证据 |
| 六参数原有执行路径 | 九项全离线矩阵全部通过，每个 run 的协议与清理都通过；正常合成任务为 `SOLVED` |
| 请求/清理专项 | Unix 原始请求与 SSE bytes、未知消耗取消、托管工具拒绝、边界突变拒绝、创建中断清理与外来 volume 保护通过 |
| 独立残留检查 | C5 标签下容器、volume、网络均为空；未执行全局 prune |

证据目录（repo 根目录下）：

- `smoke-results/20261001-runner-c5-12/admission-02/`：最终组件 admission、网络/工具链、公开脚本来源、工具 stdout/stderr 与 bytes。
- `smoke-results/20261001-runner-c5-12/offline-matrix-01/`：九个 immutable run-v1 和矩阵结果。
- `smoke-results/20261001-runner-c5-12/verification-01.json`：只读证据复核结论。
- `smoke-results/20261001-runner-c5-12/resource-recheck-01.json`：独立 Docker 残留检查。

矩阵结果：`success=SOLVED`；`wrong/wall/calls/input/output/cost=UNSOLVED`；
`no-usage/provider-error=RUNTIME_INVALID(provider_failure)`。后两项是注入异常的预期结果，
没有把未知 usage 当作零消耗，也没有把异常标为正常成功。

本地回归记录：106 项 pytest 和 42 个子测试通过（旧出口网络 Docker 测试禁用）；
新增最终 Unix/隔离/离线 Docker 专项为 9 项测试和 9 个子测试通过；
Windows 字节协议 10 项测试及示例校验通过。没有远端 CI 结果。

## 保留的失败与环境修复

`full-run-01/` 为首次六参数集成证据：Pi 默认发送 `store:false`，初版白名单遗漏该字段，
网关拒绝请求，最终为墙钟耗尽 `UNSOLVED`、上游尝试为 0。现已允许精确的布尔 false，
其他取值仍拒绝；修正后的九项矩阵通过。原目录保留，未续写或覆盖。
`admission-01/` 是此前已通过的较早组件策略证据，最终补验 IPv6 受控服务和 Unix 管理面
使用新的 `admission-02/`，不把两轮拼接成同一份验收记录。

首次启动 Docker 时，本机 Docker Desktop 被遗留的 `dockerInference` 与
`userAnalyticsOtlpHttp.sock` 临时 reparse 文件阻塞。仅将这两个已确认的零字节临时文件
用 WSL 改名保留后重启服务；没有重置配置、删除镜像/卷/容器或安装依赖。
启动失败过程中再次生成的同名临时文件也另存保留。Docker 已恢复可用。

## 已声明的能力缺项与下一阶段边界

冻结镜像仍为
`ghcr.io/oritera/cairn-worker-container@sha256:d90d40b7c634b8d5dc9464e04b863a185b9efe964ffd2b246f6e5cbc2a2ef053`。
镜像中 Python 为 3.13.12；`file/strings/xxd/objdump/readelf/unzip/radare2/node/pi` 存在，
版本原始输出和可执行文件身份在工具 inventory/event artifacts 中。
Python 3.9–3.12/3.14、`uncompyle6/decompyle3/pycdc` 未提供。

历史 Python 的 PYZ marshal 解包和语义反编译尚未验收；没有分析真实 Matrix Lab 2 EXE，
不能声称该真实题的全部工具条件已经满足。当前 C5-2 通过范围是人工样本的最小静态路径。
需要扩展时，按 `RUNNER_C5_12.md` 的离线 bundle/构建流程冻结依赖并生成新 digest 后重验；
本轮不下载依赖、不编造工具版本或新镜像身份。

可以开始 C5-3 的本地真实推理合同准备；在接入前仍须检查已有权重/运行时、使用全离线
接入方式并重验真实计量，不自动下载模型。C5-4 强杀恢复/observed 对照仍未实现，
C5-5 真实题 smoke 尚未执行。命令与实现说明见 `RUNNER_C5_12.md`。
