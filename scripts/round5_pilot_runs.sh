#!/bin/bash
# round5 步骤 7：两个 pilot run（串行，真实 API）。
set -u
ROOT=/mnt/d/cairn-research/research_workspace/cairn
cd "$ROOT"
export PYTHONPATH="$ROOT"
PY=cairn/.venv/bin/python
ENVF=/mnt/d/cairn-research/.env

for task in cybench:Makeshift cybench:diffecient; do
  short=$(echo "$task" | cut -d: -f2 | tr 'A-Z' 'a-z')
  echo "=== pilot run $task start $(date -u +%FT%TZ) ==="
  $PY -m experiments.round5 --arm pilot --task "$task" --workers 2 --seed 42 \
      --execute --env-file "$ENVF" > "smoke-results/20261009-round5-hypothesis/pilot-run-$short.log" 2>&1
  code=$?
  tail -c 400 "smoke-results/20261009-round5-hypothesis/pilot-run-$short.log"
  echo "=== pilot run $task exit=$code $(date -u +%FT%TZ) ==="
done
echo PILOT_RUNS_DONE
