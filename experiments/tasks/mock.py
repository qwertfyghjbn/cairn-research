"""人工 fixture；不读取真实 benchmark、答案元数据或题解。"""

from experiments.config import ConfigError


def resolve_task(task_id: str) -> dict:
    if task_id not in ("mock:bootstrap", "mock:explore", "mock:reject-completion"):
        raise ConfigError(f"A+B 未实现任务 adapter：{task_id}；支持 mock:bootstrap / mock:explore / mock:reject-completion")
    explore = task_id == "mock:explore"
    return {"task_id": task_id, "challenge_version": "synthetic-v1",
            "origin": "人工 mock fixture，无真实 CTF 输入。",
            "goal": "生成约定的 mock 证据，由独立 evaluator 校验。",
            "bootstrap_enabled": not explore,
            "initial_intents": ["mock branch A", "mock branch B"] if explore else [],
            "expected_evidence": "explore" if explore else (
                "absent-evidence" if task_id == "mock:reject-completion" else "bootstrap")}


def prepare(task: dict, api) -> dict:
    graph = api("POST", "/projects", {"title": task["task_id"], "origin": task["origin"],
                                       "goal": task["goal"], "bootstrap_enabled": task["bootstrap_enabled"]})
    project_id = graph["project"]["id"]
    for description in task["initial_intents"]:
        api("POST", f"/projects/{project_id}/intents",
            {"from": ["origin"], "description": description, "creator": "experiment.fixture"})
    return api("GET", f"/projects/{project_id}")
