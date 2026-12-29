#!/bin/bash
# round5 步骤7 最终身份链：observed（带重试）→ 重钉 → 3×admission → 逐项验证。
set -u
ROOT=/mnt/d/cairn-research/research_workspace/cairn
EV="$ROOT/smoke-results/20261009-round5-hypothesis"
cd "$ROOT"
export PYTHONPATH="$ROOT"
PY=cairn/.venv/bin/python

sed -i 's|observed-0[0-9]/acceptance.json|observed-05/acceptance.json|' experiments/round5.py
grep -n 'OBSERVED_RELATIVE =' experiments/round5.py | head -1

ok=0
for attempt in 1 2; do
  dir="$EV/observed-05"
  rm -rf "$dir"
  $PY -m experiments.c54_observed --output "$dir" > "$EV/observed-05-console-attempt$attempt.log" 2>&1
  code=$?
  passed=$($PY -c "import json;print(json.load(open('$dir/acceptance.json'))['passed'])" 2>/dev/null || echo missing)
  echo "observed attempt=$attempt exit=$code passed=$passed"
  if [ "$passed" = "True" ]; then ok=1; break; fi
done
[ "$ok" = "1" ] || { echo "OBSERVED_FAILED_TWICE"; exit 2; }

$PY - <<'EOF'
import sys
sys.path.insert(0, ".")
from pathlib import Path
from experiments.round5 import retarget_observed_placeholder, pin_observed
retarget_observed_placeholder()
print("repinned:", pin_observed(Path("smoke-results/20261009-round5-hypothesis/observed-05/acceptance.json").resolve()))
EOF
[ $? -eq 0 ] || { echo "PIN_FAILED"; exit 3; }

fail=0
for entry in "round5pilot admission-03-pilot" "round5b0 admission-04-b0" "round5b1 admission-04-b1"; do
  set -- $entry
  campaign=$1; name=$2
  rm -rf "$EV/$name"
  $PY -m experiments.deepseek_admission --campaign "$campaign" --output "$EV/$name" --env-file /mnt/d/cairn-research/.env > "$EV/${name}-console.log" 2>&1
  code=$?
  status=$($PY -c "import json;print(json.load(open('$EV/$name/report.json'))['status'])" 2>/dev/null || echo no_report)
  echo "admission $campaign -> $name exit=$code status=$status"
  [ "$status" = "PASSED" ] || fail=1
done
[ "$fail" = "0" ] || { echo "ADMISSION_FAILED"; exit 4; }
echo FINAL_CHAIN_OK
