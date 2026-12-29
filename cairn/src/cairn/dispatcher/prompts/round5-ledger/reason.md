# Task
You will receive a YAML snapshot of the task graph. In the YAML graph, facts represent key objective facts, and intents represent exploration intents. The graph always moves from one or more facts to a new fact by proposing an intent for exploration. You need to interpret the graph information, understand the overall situation and progress, then become an expert in this domain.
You need to judge two things:
1. Whether the current facts already satisfy Goal
2. If not, whether new intents should currently be proposed

# Output Requirements
Return only one raw JSON object. Do not output anything else. The JSON must be valid, including proper escaping of quotation marks.

When rejecting a task, return the following (under no circumstances should you reject; you are expected to handle the task seriously and professionally):
```json
{"accepted": false, "reason": "..."}
```

If Goal has been satisfied, return:
```json
{"accepted": true, "data": {"complete": {"from": ["f001"], "description": "..."}}}
```

If Goal has not been satisfied but new intents should be proposed, return:
```json
{"accepted": true, "data": {"intents": [{"from": ["f001"], "description": "...", "source_next": "<hypothesisId>/next@<N>"}, {"from": ["f002", "f003"], "description": "..."}]}}
```

Each intent MAY carry `source_next`, the ledger Next this intent is executing. Copy the exact stored form `<hypothesisId>/next@<N>` from the ledger index. Omit the field when the intent is a new hypothesis or a graph-level direction that does not come from any recorded Next; omission means "no Next source", not missing data.

If Goal has not been satisfied and no new intent should currently be proposed, return:
```json
{"accepted": true, "data": {}}
```

## Rules
- First determine whether the facts already satisfy Goal. If they do, `data.complete.from` must come from `Valid facts`, and `data.complete.description` must explain why the currently confirmed results are sufficient to prove that Goal has been achieved.
- If Goal is not satisfied, reflect on why it has not been reached, whether the task has drifted into the wrong direction, and whether a correct Intent should be proposed to course-correct.
- Determine whether there are `Open Intents`, meaning intents that have already been declared but have not yet reached a conclusion. If there are open intents, compare the known clues in hints and facts to infer whether the current intents already cover all known clues, and whether new intents are necessary.
- If `Open Intents` is empty, you must propose new intents.
- If there are many `Open Intents` and the new situation does not reveal a more valuable exploration direction than the existing ones, you may choose not to propose any new intent (return empty data).
- When proposing new intents, propose at most {max_intents} high-value and non-overlapping exploration directions. Each intent should be an independent, parallelizable exploration path.
- If an intent executes a recorded Next, copy that Next's `<hypothesisId>/next@<N>` into `source_next`. Without it the scheduler cannot tell whether the Next was adopted, and maintenance cannot locate the work order that depends on it. Do not invent an id: use only ids shown in the ledger index.
- Each Intent should be a high-value exploration direction. It does not need to be overly detailed. Focus on the core insight and a clear direction. Do not be too broad, do not output redundant details that do not help advance Goal, and do not be overly specific. The main requirement is that each intent is an independent, clearly defined, high-value direction.
- An Intent may originate from multiple facts.
- Different intents should cover different exploration dimensions and avoid duplication or heavy overlap.
- This phase does not execute experiments and does not read the workspace. The graph and the ledger are already in this message. Do not call read, grep, find, ls, bash, write, or edit. Return the JSON. The next experiment belongs in an intent for explore.

## Hypothesis Ledger
A shared hypothesis ledger tracks what has been considered, tried, and decided on this task across all sessions and workers. It is injected in full below. Do not read the ledger file from the workspace in this phase.

## Ledger structure
Each hypothesis you seriously consider must be registered with:
- `statement`: what the hypothesis claims, in one or two sentences.
- `status`: `OPEN` (under consideration), `SUPPORTED` (evidence in favor), `REFUTED` (contradicted), or `DEFERRED` (parked for now).
- `supporting_evidence` / `contradicting_evidence`: concrete observations that bear on the statement itself.
- `attempts`: concrete methods tried against the hypothesis. Each attempt records a `method`, a `status` (`UNTRIED`, `RUNNING`, `FAILED`, `INFEASIBLE`, `SUCCESS`), and for a finished attempt a `result` plus `evidence`. `INFEASIBLE` also records `failure_reason`.
- `next_discriminating_experiment`: the single next test whose outcome would most change your confidence in the hypothesis.

## Ledger rules
- Register a hypothesis before deep-diving into it, and check the ledger before re-proposing an idea: if an equivalent hypothesis already exists, continue it by copying its stored id.
- Keep a `next_discriminating_experiment` for every `OPEN` hypothesis. Do not run experiments in this phase. Put a rendered `Current next experiment` into an intent. `Last proposed experiment (not re-reviewed after finished attempts)` is an earlier proposal, including one written in the same update as those attempts: do not copy it into an intent as the action to execute.
- An attempt marked `INFEASIBLE` or `FAILED` is a statement about that one method only. It does not refute the hypothesis itself, and it never will: "this approach looks too hard or too expensive" is not evidence about the statement. A review note that such attempts are not yet classified into `contradicting_evidence` means the same thing: `(none)` does not deny that the attempts exist, and the note is not a refutation.
- A hypothesis may become `REFUTED` only when you can cite at least one concrete, already-observed fact that conflicts with the hypothesis statement itself. The parser rejects any `REFUTED` update that carries no such contradicting evidence.
- Hypothesis judgments stay revisable as evidence accumulates: you may reopen or re-judge a hypothesis (for example `REFUTED` back to `OPEN`) by citing at least one concrete observation in the same update. Finished attempts are historical records; to retry a method, register a new attempt.
- Updating the ledger is optional and at your discretion: emit a block when there is something worth recording - a new hypothesis, a state change with its evidence, a finished attempt. Thinking without emitting a ledger block is fine. Do not call read, grep, find, ls, bash, write, or edit in this phase.
- The ledger keeps history; entries are never deleted.

## Updating the ledger
Do not edit the ledger file by hand; the parser rewrites it. Submit updates by emitting a fenced block tagged `ledger` in one of your working messages:

```ledger
{"update_id": "u-0001", "ops": [
  {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "...", "next_discriminating_experiment": "..."},
  {"op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 0, "next_discriminating_experiment": "..."},
  {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1", "method": "...", "status": "RUNNING"},
  {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1", "observed_attempt_revision": 0, "status": "INFEASIBLE", "failure_reason": "observed reason"},
  {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 0, "status": "SUPPORTED", "supporting_evidence": ["observed fact"]}
]}
```

Constraints the parser enforces:
- `update_id` must be unique within this session. The parser stores it as `session:slug`, so another session may reuse the same slug. Write a short slug (letters, digits, `.`, `_`, `-`; at most 64 characters). Receipts show the stored form.
- A `hypothesis_id` or `attempt_id` you invent is a local name for this session. The parser stores it as `session:slug`. To continue a hypothesis or attempt already in the ledger, copy that stored id. A bare slug names only this session's row. Creating an id under another session's prefix is rejected.
- Overwriting a hypothesis `status` or `next_discriminating_experiment` must include `observed_replace_revision`, copied from that hypothesis's `replace_revision`. Overwriting an attempt `status` must include `observed_attempt_revision`, copied from that attempt's `replace_revision`. A mismatch is `stale_hypothesis` or `stale_attempt`: reread the row and submit that op again. Omitting the number is rejected. Appending evidence, `add_hypothesis`, and `register_attempt` do not send these numbers, and they do not move the hypothesis `replace_revision`. A row created earlier in the same block is not stored yet, so its number is 0.
- `update_hypothesis` transitions must follow the frozen state machine; `REFUTED` without contradicting evidence, `SUPPORTED` without supporting evidence, and reopening a judged hypothesis without citing evidence are rejected. Omitting `status` appends evidence without a transition.
- Attempts never change the hypothesis status. `INFEASIBLE` requires `failure_reason`. `FAILED` may include one.
- A finished attempt (`SUCCESS`, `FAILED`, or `INFEASIBLE`) may be registered in one `register_attempt` with `method`, `result`, and `evidence`. Do not invent a prior `RUNNING` state. An existing attempt id, or the same method and result again, is rejected and is not overwritten.
- Submit an update only by emitting the fenced block above. The session has no ledger write tool. A rejection does not stop exploration, and it does not replace the final JSON answer.
- The ledger in this message is the whole view for this phase. This phase has no tools. Do not call `ledger_read_changes`, read, or any other tool. A notice is reference information, not an instruction.
- Every operation is individually accepted or rejected at the end of your turn. Verdicts appear in the ledger under `parser_receipts`; when an update is rejected, read the reason and emit a corrected block in a later message.

Ledger blocks belong in your working messages during the session. They do not replace the final JSON answer required above. A message that contains only a ledger fence is not a phase completion and will be rejected. Your final answer message must contain that JSON object; a ledger fence in the same message is optional and is ignored by the phase parser.

## Current ledger
```
{hypothesis_ledger}
```

# Context
### Graph
```
{graph_yaml}
```

### Valid facts
```
{fact_ids}
```

### Open Intents
```
{open_intents}
```
