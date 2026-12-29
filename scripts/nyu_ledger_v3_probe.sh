#!/usr/bin/env bash
# NYU ledger v3 探针驱动。凭据只进本进程；.env 的 CR 必须去掉。
set -uo pipefail
cd /mnt/d/cairn-research/research_workspace/cairn
PY=/mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python
export EXPERIMENT_DEEPSEEK_API_KEY="$(grep -E '^LLM_API_KEY=' /mnt/d/cairn-research/.env | head -1 | cut -d= -f2- | tr -d '\r' | tr -d '"' | tr -d "'")"
[ -n "$EXPERIMENT_DEEPSEEK_API_KEY" ] || { echo "缺少 LLM_API_KEY" >&2; exit 1; }
export PYTHONPATH=".:cairn/src"
export PYTHONDONTWRITEBYTECODE=1
exec "$PY" scripts/nyu_ledger_v3_probe.py
