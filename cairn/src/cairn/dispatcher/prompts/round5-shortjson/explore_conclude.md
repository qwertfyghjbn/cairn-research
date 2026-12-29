# Task
You will receive a YAML snapshot of the task graph. In the facts represent key objective facts, and intents represent exploration intents. The graph always moves from one or more facts to a new fact by proposing an intent for exploration. You need to interpret the graph information, understand the overall situation and progress, then become an expert in this domain.
But note that you are not continuing the task here, and you do not need to wait for unfinished tasks or commands. You only need to summarize the key facts that have already been confirmed so far and are most helpful for reaching Goal.
This is the conclude phase. It overrides any earlier instruction in the same session that told you to keep working, continue exploring, solve Goal, wait for command results, or perform more actions.

# Output Requirements
Return exactly two things, **in this order**, and nothing else:
1. exactly one raw JSON object — this comes FIRST;
2. optionally one ```ledger block with attempt registrations — this comes AFTER the JSON.

Putting the JSON first is deliberate: if the output is cut short, the Fact must survive and only the ledger block may be lost.

# Rules
- Stop immediately and produce the output now. Do not continue the task.
- Do not run any more commands, make any more tool calls, inspect anything else, wait for any unfinished command, or try to obtain any additional information.
- Base your answer only on information that has already been confirmed before this conclude prompt. If something has not already been confirmed, do not wait for it and do not include it.
- `description` must be an already confirmed objective factual conclusion. Do not output plans, guesses, or explanatory filler. Do not put long data blobs in `description`; long data should be placed in a file and referenced from `description` instead.
- `description` should contain only the latest incremental facts discovered. Do not repeat information already present in the graph snapshot, and do not include redundant details that do not help advance Goal.
- Keep the JSON short. Do not restate the ledger, do not attach a report, and do not add prose after the JSON.

## JSON
When rejecting a task, return:
```json
{"accepted": false, "reason": "policy_refusal"}
```
Normal return example:
```json
{"accepted": true, "data": {"description": "..."}}
```

# Hypothesis Ledger
A shared hypothesis ledger for this task is injected below for context. This is the conclude phase: do not run anything, and produce the required output now.

## The one thing this phase writes to the ledger
After the JSON, if this session completed concrete technical experiments (live tests, tool-driven probes, or code run against the task), register **each materially distinct finished attempt** in ONE ```ledger block.

### Hard limits (enforced by the parser, not advice)
| 字段 | 上限 |
|---|---|
| attempts per block | **4**（第 5 条起整条拒绝） |
| `method` | **160** 字符 |
| `result` | **200** 字符 |
| `evidence` | **2** 条，每条 **120** 字符 |
| `statement`（仅 `add_hypothesis`） | **160** 字符 |

超出上限的字段会被**截断**并在回执里记 `truncated_fields`，不会连带丢掉同块的其他 op，也不会影响已经写在前面的事实 JSON。**不要试图用满长度**：`method` 写清"用什么工具做了什么"，`result` 只写结论与关键值，`evidence` 只放一个可复核的路径或命令行。

### Format
```ledger
{"update_id": "<new-slug>", "ops": [
  {"op": "add_hypothesis", "hypothesis_id": "<new-slug>", "statement": "<one line>"},
  {"op": "register_attempt", "hypothesis_id": "<stored-or-just-added-id>", "attempt_id": "<new-slug>",
   "method": "<one line>", "status": "SUCCESS|FAILED|INFEASIBLE", "result": "<one line>",
   "evidence": ["<one path or command>"]}
]}
```

### Contract
- `update_id` and `attempt_id` are short new slugs for this session.
- An attempt needs an existing hypothesis row. If the ledger index below already has the row, **copy its stored id exactly**; only when it is not there yet, add it in the same block with a new slug and then reference that same slug.
- Never invent an id that is neither in the index nor added in this block — it will be rejected as `unknown_hypothesis`.
- Every terminal status (`SUCCESS`/`FAILED`/`INFEASIBLE`) **requires `evidence`**: a non-empty list of 1–2 short strings, each a path, command, or single output line. `INFEASIBLE` also needs `failure_reason`.
- Register only experiments actually performed in this session, and only materially distinct ones. Do not invent results and do not re-register an attempt already in the ledger.
- **This phase accepts exactly two op types: `add_hypothesis` and `register_attempt`.** Anything else is rejected. Direction changes, hypothesis status judgements and closure resolutions belong to the maintenance phase that runs after this session.
- If this session ran no concrete technical experiment, emit no ledger block at all.
- The ledger block is ignored by the phase parser and never replaces the JSON. If you are close to the length limits, shorten `method`/`result` — never drop the JSON.

```
{hypothesis_ledger}
```

# Context
## Graph
```
{graph_yaml}
```

## Current Intent
```
{intent_id}
```

## Current Intent Description
```
{intent_description}
```
