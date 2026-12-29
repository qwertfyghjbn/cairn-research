#!/usr/bin/env bash
# 已降级（2026-10-14）：个人探索仓库不再把本脚本当作改代码之后的必经步骤。
# 仅在用户点名要重走身份链时运行。见 docs/experiments/PERSONAL_EXPLORATION.md。
# NYU admission 基线前身份链（见 docs/experiments/NYU_ADMISSION_IDENTITY_CHAIN.md）。
# 用法：bash scripts/nyu_admission_identity_chain.sh [--with-paid]
#   默认只执行零 API 步骤；--with-paid 追加付费准入（约 4 个真实请求，基线前执行）。
# 约定：在 WSL 内运行；WORKSPACE 指向仓库根。
set -euo pipefail

WORKSPACE="${CAIRN_WORKSPACE:-/mnt/d/cairn-research/research_workspace/cairn}"
ENV_FILE="${CAIRN_ENV_FILE:-/mnt/d/cairn-research/.env}"
DATE_TAG="$(date -u +%Y%m%d)"
PAID=0
[ "${1:-}" = "--with-paid" ] && PAID=1

cd "$WORKSPACE"
echo "== [0] 环境自检 =="
BRANCH="$(git branch --show-current)"
[ "$BRANCH" = "research/cairn-component" ] || { echo "分支非 research/cairn-component：$BRANCH"; exit 1; }
python3 -m experiments.tasks.nyuctf check
echo "分支与数据集 pin 通过"

echo "== [1] 全量回归门禁 =="
python3 -m unittest discover -s experiments/protocol/tests -v
python3 -m experiments.protocol.validate examples/run-v1/complete
python3 -m pytest experiments/tests/test_nyuctf_adapter.py experiments/tests/test_round3.py \
    experiments/tests/test_service_sandbox.py experiments/tests/test_file_adapter.py
PYTHONPATH=cairn/src cairn/.venv/bin/python -m pytest cairn/tests/test_ledger.py cairn/tests/test_ledger_v3.py

echo "== [2] 服务模式沙箱 Docker 生命周期验收（零 API） =="
NYU_SERVICE_DOCKER_TESTS=1 python3 -m pytest experiments/tests/test_service_sandbox.py -q

echo "== [3] bring-up 巡检（零 LLM；产出 repair manifest） =="
python3 -m experiments.nyu_bringup --output "docs/experiments/nyu-repair-manifest-$DATE_TAG.json"

echo "== [4] observed 等价性验收（零 API） =="
python3 -m experiments.c54_observed --output "runs/c54-observed-$DATE_TAG-nyu"
python3 -c "import json;d=json.load(open('runs/c54-observed-$DATE_TAG-nyu/acceptance.json'));assert d['passed'] and d['source_frozen'], d;print('c54 observed PASSED')"

if [ "$PAID" != "1" ]; then
  echo "== 零 API 步骤全部完成 =="
  echo "付费准入（deepseek_admission 重跑 + pointer 回填）留待基线会话，确认后执行："
  echo "  bash scripts/nyu_admission_identity_chain.sh --with-paid"
  exit 0
fi

echo "== [5] 付费：DeepSeek 组件准入重跑与 pointer 回填（约 4 个真实请求） =="
# 前置：nyu-admission campaign 已按身份链文档 §2.1 落盘（CAMPAIGNS + campaign 配置）。
python3 -m experiments.deepseek_admission --env-file "$ENV_FILE" \
    --output "smoke-results/$DATE_TAG-nyu-admission" --campaign nyuadmission
echo "pointer 已回填：configs/experiments/admissions/deepseek-nyu-admission.json"
echo "== 身份链完成；可启动基线会话 =="
