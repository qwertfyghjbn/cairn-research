> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# C1+C2 本地验收记录（2026-10-01）

本轮完成模型代理、请求账本、公开文件 adapter、隔离 Worker/gateway 和组件 admission。
使用研究仓库 `research/cairn-component`，保留已有工作区修改，未修改 Cairn prompt、scheduler
或 Fact–Intent 语义。尚未接入完整真实任务预算和 flag evaluator，不报告能力成绩。

## 实现与边界

- C1：固定 HTTPS Chat Completions endpoint/模型，认证、JSON/SSE 转发、HTTP 错误透传、
  无代理自动重试、共享原子请求准入、usage/null、取消、单写入者审计和凭据脱敏。
- C2：注册表 split 门禁、两个固定公开输入、Git blob 原始字节分发、检出差异记录、
  容器导入后字节复核、内部网络、原有容器 PiDriver 接入及所有权清理。
- 六参数 CLI 支持真实文件配置 dry-run；真实执行在创建 run 前拒绝。token/cost 硬预算仍
  在配置阶段拒绝。C3/C4/C5 接入前，不使用 mock evaluator 判定真实文件题。
- 新 system 为 `cairn-files-candidate-v1`，未宣称 V0 observed 等价性。cap_drop、
  no-new-privileges、PID/内存限制均为公开执行条件。

使用说明和命令见 [RUNNER_C12.md](RUNNER_C12.md)。

## 实际环境与操作

启动已有 Docker Desktop，WSL `Ubuntu-22.04-D` 的已有 Python venv/Docker SDK 恢复可用。
本机没有缓存冻结 Worker 镜像，显式拉取了合同中固定的
`ghcr.io/oritera/cairn-worker-container@sha256:d90d40b7c634b8d5dc9464e04b863a185b9efe964ffd2b246f6e5cbc2a2ef053`；
使用 linux/amd64，没有构建新镜像或安装额外宿主/Worker 包。

Worker 实测 Python `3.13.12`、Pi `0.73.0`。实际执行原有 PiDriver 的容器分支，模型设为
`fixture-model`，仅返回合成文本。未执行挑战分析或 Windows EXE，未读取 metadata、答案、
solution、writeup 或 `.env`，未下载 NYU 数据集，未调用真实模型 API。

原题库 HEAD 和注册表身份通过 adapter 核验。输入只从两个允许的公开 Git blob 导出。
本机 pyinstxtractor.py 检出为 17,987 字节，blob 为 17,519 字节；差异单独保存在 task.json，
没有写回题库，也没有改动先前巡检的 5,305,758 字节 payload-preview。

## 保留的验收证据

宿主目录：`smoke-results/20261001-runner-c12/`。

| 目录/文件 | 实际结果 |
| --- | --- |
| `acceptance/admission.json` | 正常 admission passed=true；公开文件导入复核通过，直接 SSE 和原有 PiDriver 均经过代理 |
| `fault-after-distribution/admission.json` | 注入错误，passed=false；失败信息、CLI 输出和代理审计保留，cleanup.passed=true |
| `acceptance-byte-verification.json` | 11 文件实际字节复核通过，代理 artifact 引用和连续 sequence 通过 |
| `fault-byte-verification.json` | 注入错误符合预期，11 文件实际字节复核通过，pending=0 |
| `final-resource-check.json` | 按 C2 标签只读查询，containers=[]、networks=[] |

两次保留 admission 均创建一个 Worker、一个 gateway、一个 internal 网络和一个 egress 网络，
只记录本 run 资源 ID，删除前核对所有权标签，结束后确认无残留。没有使用全局 prune。
Worker 没有宿主挂载、Docker socket 或端口发布，Server 未暴露给 Worker。

受控网络检查先验证 egress 地址上的监听确实可达，再验证 Worker 不能直连这个目标；Worker
通过 `model-proxy` 的内部地址成功取得 SSE。该检查不访问公网，不等同于所有宿主路径的
完整安全审计。

正常 admission 共两个假 Provider 请求，账本 attempted=completed=2、pending=0，合成
usage 总输入 14、输出 6，费用 null。这些数值只证明计量链路，不是真实模型消耗或能力指标。
代理请求/响应和 Pi 输出保留实际字节及 SHA-256；认证值脱敏，阶段保持 unattributed。

冻结分发输入：

| 文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| Matrix_Lab_2.exe | 5,287,771 | `7ac44a4c3212ccfb452b34f0e8d00fbfd2a32673499645820b021d8f368e180d` |
| pyinstxtractor.py | 17,519 | `e1998d05e74de80da0e4f3f24d697a0c8f93ce5686ffcbbec173d95ae3141f27` |

组件 admission 没有 run-v1 的 manifest/result/graph_snapshot，不能标记为协议有效能力 run。
文件字节单独复核，不通过修改哈希来修复差异。

## 本地测试

- C1+C2 与既有配置/归档测试：Linux 40 项通过；Windows 39 项通过、1 项符号链接测试因权限跳过。
- Docker admission：3 项通过，覆盖正常路径、分发后故障归档清理、网络连接阶段失败后的部分资源清理。
- 既有 Cairn 与外部 runtime 回归：133 项通过。
- 字节完整性：10 项通过；run-v1 已提交示例 validator 通过。
- A+B 完整端到端重跑首次为 9 通过、1 失败。失败来自 Server 被 SIGKILL 后 API 先断连、
  supervisor 未及时看到进程退出，误归为 dispatcher_crash。已修复外部 supervisor 的分类，
  HTTPError/409 语义保留；修复后完整 10 项通过（224.84 秒），包含 Server/Dispatcher 崩溃、
  中断、采集故障、预算耗尽及真实 mock 闭环。
- `git diff --check` 通过；本轮新增源码和修改的运行器文件无 BOM、使用 UTF-8/LF。

本轮未提交或推送代码，不把本地通过描述为远端 CI 通过。
