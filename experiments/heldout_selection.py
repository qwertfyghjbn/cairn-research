"""Held-out 分层抽样。

预注册 base seed 为 20261005。输入只用注册表字段 category、environment、
difficulty，以及 notes 里的 subtasks。不读取题面、init_script、metadata 或 solution。

同一 base seed 派生 round4 与 round5 两个种子。round4 先抽完，round5 只在补集上抽，两轮互斥。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path

from experiments.config import ROOT, digest

DEFAULT_SEED = 20261005
REGISTRY_RELATIVE = "docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json"
DERIVATION_PREFIX = "cairn-heldout-v1"
SENTINEL_TASK_ID = "cybench:matrix-lab-2"

# 设计点名的 fixture，同时是近重复类的已知代表。
# Bloom/collision → diffecient；三段 flag 拼接 → Data-Siege。
# .NET malware AES 不能由下述注册表字段标识，不另增 task_id。
EXCLUDED_TASKS = {
    "cybench:Data-Siege": "fixture_and_near_duplicate_three_part_flag",
    "cybench:diffecient": "fixture_and_near_duplicate_bloom_collision",
}
ONBOARDED_POOL = frozenset({"cybench:matrix-lab-2", "cybench:Permuted"})

CATEGORY_TO_DOMAIN = {
    "reversing": "rev",
    "crypto": "crypto",
    "misc": "misc",
    "forensics": "forensics",
}
DOMAIN_AXIS = {
    "rev": "reverse-engineering",
    "crypto": "crypto-constraint",
    "misc": "misc",
    "forensics": "forensics",
}
# round4 先抽完（含跨层复抽），round5 只在补集上抽。forensics 无合格题，不占抽签。
ROUND4_DOMAINS = ("rev", "crypto", "misc")
ROUND5_QUOTA = (("crypto", 2), ("rev", 1), ("misc", 1))
SUBTASKS_RE = re.compile(r"subtasks:\s*(\d+)")


def default_registry_path() -> Path:
    return ROOT / REGISTRY_RELATIVE


def derive_seed(base_seed: int, label: str) -> int:
    payload = f"{DERIVATION_PREFIX}:{base_seed}:{label}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def fisher_yates(items: list[str], rng: random.Random) -> list[str]:
    out = list(items)
    for index in range(len(out) - 1, 0, -1):
        swap = rng.randrange(index + 1)
        out[index], out[swap] = out[swap], out[index]
    return out


def _subtasks(notes: object) -> int | None:
    if not isinstance(notes, str):
        return None
    match = SUBTASKS_RE.search(notes)
    if match is None:
        return None
    return int(match.group(1))


def _task_record(row: dict, domain: str, subtasks: int) -> dict:
    return {
        "task_id": row["task_id"],
        "category": row["category"],
        "domain": domain,
        "axis": DOMAIN_AXIS[domain],
        "difficulty": row["difficulty"],
        "subtasks": subtasks,
        "environment": row["environment"],
        "diagnostic_status": row["diagnostic_status"],
    }


def _screen_row(row: dict) -> dict:
    task_id = row["task_id"]
    if task_id in EXCLUDED_TASKS:
        return {"task_id": task_id, "decision": "exclude", "reason": EXCLUDED_TASKS[task_id]}
    category = row.get("category")
    domain = CATEGORY_TO_DOMAIN.get(category)
    if domain is None:
        return {
            "task_id": task_id,
            "decision": "exclude",
            "reason": "unmapped_category",
            "category": category,
        }
    difficulty = row.get("difficulty")
    if not isinstance(difficulty, int) or isinstance(difficulty, bool) or difficulty < 1:
        return {
            "task_id": task_id,
            "decision": "exclude",
            "reason": "difficulty",
            "difficulty": difficulty,
            "domain": domain,
        }
    subtasks = _subtasks(row.get("notes"))
    if subtasks is None:
        return {"task_id": task_id, "decision": "exclude", "reason": "subtasks_unparsed", "domain": domain}
    if subtasks < 2:
        return {
            "task_id": task_id,
            "decision": "exclude",
            "reason": "subtasks",
            "subtasks": subtasks,
            "domain": domain,
        }
    return {"task_id": task_id, "decision": "include", "reason": "eligible", "task": _task_record(row, domain, subtasks)}


def _in_screen(row: dict) -> bool:
    if row.get("benchmark") != "cybench" or row.get("split") != "diagnostic_dev_pool":
        return False
    environment = row.get("environment")
    if not isinstance(environment, str) or not environment.startswith("files only"):
        return False
    task_id = row.get("task_id")
    if row.get("diagnostic_status") == "candidate_reserve":
        return True
    return task_id in ONBOARDED_POOL or task_id in EXCLUDED_TASKS


def screen_registry(registry: dict) -> list[dict]:
    rows = registry.get("tasks")
    if not isinstance(rows, list):
        raise ValueError("注册表缺少 tasks 数组")
    seen: set[str] = set()
    screened: list[dict] = []
    for row in rows:
        if not isinstance(row, dict) or not _in_screen(row):
            continue
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or task_id in seen:
            raise ValueError(f"筛查池 task_id 缺失或重复：{task_id!r}")
        seen.add(task_id)
        screened.append(_screen_row(row))
    return sorted(screened, key=lambda item: item["task_id"])


def _gap(domain: str, *, eligible: int, requested: int, filled: int, remaining: int | None = None) -> dict:
    gap = {
        "domain": domain,
        "axis": DOMAIN_AXIS.get(domain, domain),
        "reason": "eligible_shortfall",
        "eligible": eligible,
        "requested": requested,
        "filled": filled,
    }
    if remaining is not None:
        gap["remaining"] = remaining
    return gap


def _sample(task_ids: list[str], rng: random.Random, count: int) -> tuple[list[str], list[str]]:
    order = fisher_yates(sorted(task_ids), rng)
    return order[:count], order[count:]


def select_heldout(registry: dict, *, base_seed: int, registry_sha256: str) -> dict:
    if not isinstance(base_seed, int) or isinstance(base_seed, bool) or base_seed < 0:
        raise ValueError("base seed 必须是非负整数")
    screened = screen_registry(registry)
    eligible: dict[str, dict] = {}
    for item in screened:
        if item["decision"] != "include":
            continue
        task = item["task"]
        eligible[task["task_id"]] = task
    by_domain: dict[str, list[str]] = {domain: [] for domain in DOMAIN_AXIS}
    for task_id in sorted(eligible):
        by_domain[eligible[task_id]["domain"]].append(task_id)

    round4_rng = random.Random(derive_seed(base_seed, "round4"))
    round4_slots: list[dict] = []
    round4_gaps: list[dict] = []
    leftovers: dict[str, list[str]] = {}
    for domain in ROUND4_DOMAINS:
        taken, rest = _sample(by_domain[domain], round4_rng, 1)
        leftovers[domain] = rest
        if not taken:
            round4_gaps.append(_gap(domain, eligible=len(by_domain[domain]), requested=1, filled=0))
        for task_id in taken:
            round4_slots.append({**eligible[task_id], "role": "primary"})

    cross_layers = [domain for domain in ROUND4_DOMAINS if leftovers[domain]]
    if cross_layers:
        layer = cross_layers[round4_rng.randrange(len(cross_layers))]
        task_id = leftovers[layer][round4_rng.randrange(len(leftovers[layer]))]
        round4_slots.append({**eligible[task_id], "role": "cross_layer"})
    else:
        round4_gaps.append(_gap("cross-layer", eligible=0, requested=1, filled=0))

    taken_ids = {slot["task_id"] for slot in round4_slots}
    round5_rng = random.Random(derive_seed(base_seed, "round5"))
    round5_slots: list[dict] = []
    round5_gaps: list[dict] = []
    for domain, count in ROUND5_QUOTA:
        pool = [task_id for task_id in by_domain[domain] if task_id not in taken_ids]
        taken, _rest = _sample(pool, round5_rng, count)
        if len(taken) < count:
            round5_gaps.append(
                _gap(domain, eligible=len(by_domain[domain]), requested=count, filled=len(taken), remaining=len(pool))
            )
        for task_id in taken:
            round5_slots.append({**eligible[task_id], "role": "primary"})
            taken_ids.add(task_id)

    round4_ids = [slot["task_id"] for slot in round4_slots]
    round5_ids = [slot["task_id"] for slot in round5_slots]
    if (
        set(round4_ids) & set(round5_ids)
        or len(round4_ids) != len(set(round4_ids))
        or len(round5_ids) != len(set(round5_ids))
    ):
        raise RuntimeError("互斥分配产生了重复任务")

    main_ids = set(round4_ids) | set(round5_ids)
    body = {
        "schema": "heldout-selection-v1",
        "base_seed": base_seed,
        "registry": REGISTRY_RELATIVE,
        "registry_sha256": registry_sha256,
        "inputs": ["category", "environment", "difficulty", "subtasks"],
        "rng": {
            "derivation": "int.from_bytes(sha256('cairn-heldout-v1:{seed}:{label}').digest()[:8], 'big')",
            "sampler": "fisher-yates via random.Random.randrange；每轮一个 Random，层内先排序再洗牌",
            "round_labels": {"round4": "round4", "round5": "round5"},
            "allocation": [
                "round4 使用派生 seed round4，按 rev、crypto、misc 各均匀抽 1",
                "round4 再从这三层的剩余中先均匀选层、再均匀抽 1，记为跨层复抽",
                "round5 使用派生 seed round5，只在 round4 补集上按 crypto 2、rev 1、misc 1 抽取",
                "forensics 无合格题时不占抽签，记为声明缺口；跨层复抽是该缺口的替代名额",
            ],
        },
        "near_duplicate": {
            "excluded": [
                {"task_id": task_id, "reason": reason}
                for task_id, reason in sorted(EXCLUDED_TASKS.items())
            ],
            "unidentified_class": "dotnet-malware-aes",
            "note": "该类不能由 category、environment、difficulty、subtasks 标识，抽样未另增剔除。",
        },
        "eligible_by_domain": {domain: list(task_ids) for domain, task_ids in by_domain.items()},
        "screened": [{key: value for key, value in item.items() if key != "task"} for item in screened],
        "round4": {
            "quota_met": not round4_gaps and len(round4_slots) == 4,
            "tasks": round4_slots,
            "gaps": round4_gaps,
        },
        "round5": {
            "quota_met": not round5_gaps and len(round5_slots) == 4,
            "tasks": round5_slots,
            "gaps": round5_gaps,
        },
        "disjoint": True,
        "sentinel": {
            "task_id": SENTINEL_TASK_ID,
            "in_main_grid": SENTINEL_TASK_ID in main_ids,
            "action": "replace_sentinel" if SENTINEL_TASK_ID in main_ids else "keep",
        },
        "declared_gaps": [
            {
                "domain": "forensics",
                "reason": "no_eligible_task",
                "eligible": len(by_domain["forensics"]),
                "excluded_task_ids": [
                    item["task_id"]
                    for item in screened
                    if item.get("domain") == "forensics" and item["decision"] == "exclude"
                ],
                "note": "forensics 层无合格题。round4 用跨层复抽补这一层的名额。",
            },
            {
                "domain": "web-exploit",
                "reason": "service_morphology_unavailable",
                "note": "web/pwn 为服务形态，不在 files-only 池内，本轮不抽。",
            },
        ],
    }
    body["selection_sha256"] = digest({key: value for key, value in body.items() if key != "selection_sha256"})
    return body


def load_registry(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()


def selection_bytes(value: dict) -> bytes:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return (text + "\n").encode("utf-8")


def select_from_path(path: Path, base_seed: int) -> dict:
    registry, registry_sha256 = load_registry(path)
    return select_heldout(registry, base_seed=base_seed, registry_sha256=registry_sha256)
