#!/bin/bash
# round5 步骤 8：主网格 12 + 哨兵 4，串行，真实 API。
# 墙钟顺序冻结在 configs/experiments/heldout/round5-execution-order.json
# （设计 §6：分析按 (task, seed) 跨臂配对；执行按 (arm, task, seed) 洗牌）。
# 每个 run 的门禁就是 experiments.round5 的退出码：protocol_valid 且非
# RUNTIME_INVALID 才算通过（入口内会再核一次当前软件身份的 admission）。
# 失败不自动补跑、不改预算。已有运行目录则跳过，便于中断后续跑。
# 单格预算由运行器执行。本脚本不跨 run 累计费用，也不因费用读数停止后续格。
set -u
ROOT=/mnt/d/cairn-research/research_workspace/cairn
cd "$ROOT"
export PYTHONPATH="$ROOT"
PY=cairn/.venv/bin/python
ENVF=/mnt/d/cairn-research/.env
ORDER=configs/experiments/heldout/round5-execution-order.json
EV=smoke-results/20261011-round5-grid
mkdir -p "$EV"
LOG="$EV/batch.log"
TSV="$EV/order.tsv"

$PY - "$ORDER" > "$TSV" <<'PY'
import json, sys
doc = json.loads(open(sys.argv[1], encoding="utf-8").read())
if doc.get("schema") != "round5-execution-order-v1" or len(doc["runs"]) != 16:
    raise SystemExit("执行顺序清单不符合 round5-execution-order-v1 / 16 run")
if doc["workers"] != 2:
    raise SystemExit("workers 与预注册不一致")
for row in doc["runs"]:
    print("\t".join([
        str(row["index"]), row["arm"], row["task"], str(row["seed"]),
        row["role"], row["campaign_id"], row["run_name"],
    ]))
PY

ok=0
fail=0
skip=0
echo "=== round5 grid start $(date -u +%FT%TZ) ===" | tee -a "$LOG"

while IFS=$'\t' read -r index arm task seed role campaign run_name; do
  [ -n "${index:-}" ] || continue
  out="runs/$campaign/$run_name"
  echo "=== [$index] $arm $task seed=$seed role=$role $(date -u +%FT%TZ) ===" | tee -a "$LOG"
  if [ -e "$out" ]; then
    echo "SKIP exists $out" | tee -a "$LOG"
    skip=$((skip + 1))
    continue
  fi
  $PY -m experiments.round5 --arm "$arm" --task "$task" --workers 2 --seed "$seed" \
      --execute --env-file "$ENVF" > "$EV/${arm}-${run_name}.log" 2>&1 < /dev/null
  code=$?
  tail -c 400 "$EV/${arm}-${run_name}.log" | tee -a "$LOG"
  echo | tee -a "$LOG"
  echo "=== [$index] exit=$code $(date -u +%FT%TZ) ===" | tee -a "$LOG"
  if [ "$code" -eq 0 ]; then
    ok=$((ok + 1))
  else
    fail=$((fail + 1))
  fi
done < "$TSV"

echo "=== round5 grid end ok=$ok fail=$fail skip=$skip $(date -u +%FT%TZ) ===" | tee -a "$LOG"
[ "$fail" -eq 0 ]
