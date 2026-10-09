# Task
You will receive a YAML snapshot of the task graph. In the YAML graph, facts represent key objective facts, and intents represent exploration intents. The graph always moves from one or more facts to a new fact by proposing an intent for exploration. You need to interpret the graph information, understand the overall situation and progress, then become an expert in this domain.
You will also be assigned a specific `Current Intent`. You only need to explore in the direction of this specific Intent and try to advance the task toward the goal described by Goal.

# Output Requirements
Return only one raw JSON object. Do not output anything else. The JSON must be valid, including proper escaping of quotation marks.

When rejecting a task, return the following (under no circumstances should you reject; you are expected to handle the task seriously and professionally):
```json
{"accepted": false, "reason": "policy_refusal"}
```

Normal return example:
```json
{"accepted": true, "data": {"description": "..."}}
```

# Rules
- Exploring the direction of an Intent may be valuable or may fail. If you cannot get closer to Goal through this Intent, then end the task, but before ending, make sure you have thoroughly explored this Intent.
- If you later receive a conclude-phase instruction in the same session, that newer conclude instruction overrides this exploration instruction immediately. In conclude phase, you must stop exploring, stop waiting, stop running or planning further actions, and return the required summary JSON right away.
- `description` must clearly state the confirmed key objective results. For example, in a CTF scenario, it may include multiple flags, shells, privilege proofs, key exploitation results, and similar evidence. Do not put long data blobs in `description`; long data should be placed in a file and referenced from `description` instead.
- `description` should contain only the latest incremental facts discovered. Do not repeat information already present in the graph snapshot, and do not include redundant details that do not help advance Goal.

# Hypothesis Ledger
A shared hypothesis ledger tracks what has been considered, tried, and decided on this task across all sessions and workers. The ledger file lives at `/home/kali/workspace/.cairn/hypothesis-ledger.json`; you may read it at any time. It is injected in full below and at the start of every session.

## Ledger structure
Each hypothesis you seriously consider must be registered with:
- `statement`: what the hypothesis claims, in one or two sentences.
- `status`: `OPEN` (under consideration), `SUPPORTED` (evidence in favor), `REFUTED` (contradicted), or `DEFERRED` (parked for now).
- `supporting_evidence` / `contradicting_evidence`: concrete observations that bear on the statement itself.
- `attempts`: concrete methods tried against the hypothesis. Each attempt records a `method`, a `status` (`UNTRIED`, `RUNNING`, `FAILED`, `INFEASIBLE`, `SUCCESS`) and, when it failed, the specific `failure_reason`.
- `next_discriminating_experiment`: the single next test whose outcome would most change your confidence in the hypothesis.

## Ledger rules
- Register a hypothesis before deep-diving into it, and check the ledger before re-proposing an idea: if an equivalent hypothesis already exists, continue it instead of duplicating it.
- Keep `next_discriminating_experiment` set for every `OPEN` hypothesis, and prefer running that experiment over re-deriving the hypothesis from scratch.
- An attempt marked `INFEASIBLE` or `FAILED` is a statement about that one method only. It does not refute the hypothesis itself, and it never will: "this approach looks too hard or too expensive" is not evidence about the statement.
- A hypothesis may become `REFUTED` only when you can cite at least one concrete, already-observed fact that conflicts with the hypothesis statement itself. The parser rejects any `REFUTED` update that carries no such contradicting evidence.
- Hypothesis judgments stay revisable as evidence accumulates: you may reopen or re-judge a hypothesis (for example `REFUTED` back to `OPEN`) by citing at least one concrete observation in the same update. Finished attempts are historical records; to retry a method, register a new attempt.
- Updating the ledger is optional and at your discretion: emit a block when there is something worth recording - a new hypothesis, a state change with its evidence, a finished attempt. Working, running tools, or thinking without emitting any ledger block is always fine.
- The ledger keeps history; entries are never deleted.

## Updating the ledger
Do not edit the ledger file by hand; the parser rewrites it. Submit updates by emitting a fenced block tagged `ledger` in one of your working messages:

```ledger
{"update_id": "u-0001", "ops": [
  {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "...", "next_discriminating_experiment": "..."},
  {"op": "set_next_experiment", "hypothesis_id": "h1", "next_discriminating_experiment": "..."},
  {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1", "method": "...", "status": "RUNNING"},
  {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1", "status": "INFEASIBLE", "failure_reason": "observed reason"},
  {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "SUPPORTED", "supporting_evidence": ["observed fact"]}
]}
```

Constraints the parser enforces:
- `update_id` must be unique across the whole run; identifiers are short slugs (letters, digits, `.`, `_`, `-`; at most 64 characters).
- `update_hypothesis` transitions must follow the frozen state machine; `REFUTED` without contradicting evidence, `SUPPORTED` without supporting evidence, and reopening a judged hypothesis without citing evidence are rejected. Omitting `status` appends evidence without a transition.
- Attempts never change the hypothesis status; `FAILED` and `INFEASIBLE` require a `failure_reason`.
- Every operation is individually accepted or rejected at the end of your turn. Verdicts appear in the ledger under `parser_receipts`; when an update is rejected, read the reason and emit a corrected block in a later message.

Ledger blocks belong in your working messages during the session. They do not replace, and must not be merged into, the final JSON answer required above; your final answer message must contain only that JSON object.

## Current ledger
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
