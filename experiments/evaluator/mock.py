"""根据预算截止前的实际 Fact/Intent 证据评测，不将 completed 直接视为 solved。"""

VERSION = "mock-evaluator-v1"


def evaluate(task: dict, graph: dict) -> dict:
    facts = {fact["id"]: fact["description"] for fact in graph["facts"]}
    if task["expected_evidence"] == "bootstrap":
        evidence = [intent for intent in graph["intents"]
                    if intent["description"] == "bootstrap" and intent["from"] == ["origin"]
                    and intent["worker"] is not None
                    and facts.get(intent["to"]) == "mock fact for bootstrap"]
        accepted = len(evidence) == 1
    elif task["expected_evidence"] == "explore":
        evidence = [intent for intent in graph["intents"]
                    if intent["creator"] == "experiment.fixture"
                    and intent["from"] == ["origin"] and intent["worker"] is not None
                    and facts.get(intent["to"]) == f"mock fact for {intent['id']}"]
        accepted = {item["description"] for item in evidence} == set(task["initial_intents"])
    else:
        evidence, accepted = [], False
    return {"accepted": accepted, "evidence_intent_ids": [item["id"] for item in evidence],
            "evidence_fact_ids": [item["to"] for item in evidence],
            "project_status": graph["project"]["status"], "evaluator_version": VERSION}
