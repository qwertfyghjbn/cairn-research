#!/usr/bin/env bash
# NYU admission 基线驱动：campaign run_order 54 run 串行执行；失败不中断（invalid_policy：不自动补跑）。
set -uo pipefail
cd /mnt/d/cairn-research/research_workspace/cairn
PY=/mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python
BASE=runs/nyu-admission-v1
mkdir -p "$BASE/logs"
rm -f "$BASE/driver-done"

# 凭据：.env 的 LLM_API_KEY → EXPERIMENT_DEEPSEEK_API_KEY（只进本进程内存）
# .env 在 Windows 盘上是 CRLF。命令替换只去掉结尾 LF，留下的 CR 会在
# http.client.putheader 抛 ValueError（TLS 已连通、请求未发出、桥记 502）。
export EXPERIMENT_DEEPSEEK_API_KEY="$(grep -E '^LLM_API_KEY=' /mnt/d/cairn-research/.env | head -1 | cut -d= -f2- | tr -d '\r' | tr -d '"' | tr -d "'")"
[ -n "$EXPERIMENT_DEEPSEEK_API_KEY" ] || { echo "缺少 LLM_API_KEY" >&2; exit 1; }

echo -e "run_name\texit_code\tseconds\tstatus" >> "$BASE/summary.tsv"
while IFS= read -r name; do
  slug="${name%-w2-s*}"; seed="${name##*-s}"
  task="nyuctf:$slug"
  out="$BASE/$name"
  if [ -d "$out" ]; then echo "跳过（已存在）：$name"; continue; fi
  echo "[$(date +%H:%M:%S)] 启动 $name (task=$task seed=$seed)"
  start=$(date +%s)
  PYTHONPATH=cairn/src "$PY" -m experiments.run --system cairn-files-deepseek-v1 \
    --task "$task" --model deepseek-flash-nyu-admission --budget nyu-admission-45m \
    --workers 2 --seed "$seed" --output "$out" --allow-real-provider \
    > "$BASE/logs/$name.log" 2>&1
  code=$?
  secs=$(( $(date +%s) - start ))
  # 归档是后台复制。进程退出时 logs 里已有完整 JSON，repo 里的 result.json 可能还没出现。
  status=$("$PY" -c 'import json,sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8"))["status"])
except Exception:
    print("NO_RESULT")
' "$BASE/logs/$name.log")
  echo -e "$name\t$code\t$secs\t$status" >> "$BASE/summary.tsv"
  echo "[$(date +%H:%M:%S)] 完成 $name exit=$code ${secs}s status=$status"
done < <(python3 -c "import json;print('\n'.join(json.load(open('configs/experiments/campaigns/nyu-admission-v1.json'))['run_order']))")
echo "BASELINE_DONE" > "$BASE/driver-done"
echo "[$(date +%H:%M:%S)] 54 run 全部结束"
