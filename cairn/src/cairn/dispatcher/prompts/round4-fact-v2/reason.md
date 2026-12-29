# Task
You will receive a YAML snapshot of the task graph. In the YAML graph, facts represent key objective facts, and intents represent exploration intents. The graph always moves from one or more facts to a new fact by proposing an intent for exploration. You need to interpret the graph information, understand the overall situation and progress, then become an expert in this domain.
You need to judge two things:
1. Whether the current facts already satisfy Goal
2. If not, whether new intents should currently be proposed

# Output Requirements
The stage return value is one raw JSON object: the completion JSON shown in this section. The JSON must be valid, including proper escaping of quotation marks.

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
{"accepted": true, "data": {"intents": [{"from": ["f001"], "description": "..."}, {"from": ["f002", "f003"], "description": "..."}]}}
```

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
- Each Intent should be a high-value exploration direction. It does not need to be overly detailed. Focus on the core insight and a clear direction. Do not be too broad, do not output redundant details that do not help advance Goal, and do not be overly specific. The main requirement is that each intent is an independent, clearly defined, high-value direction.
- An Intent may originate from multiple facts.
- Different intents should cover different exploration dimensions and avoid duplication or heavy overlap.

## Intermediate fact commit
When you produce intermediate information that a later session could reuse, and that information is not already saved in committed facts, the graph, or a workspace file, you may append one raw JSON object on its own line and keep working. This is optional. Do not commit every observation, restatement, or detail that does not help later work. This line is not the stage return value. The stage return value is still the one completion JSON above. This does not finish the task, and the task does not need to be finished before you write it. Do not use it in place of the final conclusion JSON.

Mark each commit. Use `unverified` for a hypothesis or for anything you have not established. Use `verified` only together with `evidence`, and only when that evidence quotes an observation this session has already produced. A status label is not proof. The system records your status as a claim and keeps the commit unverified. Saving the commit does not make it more credible, and neither does its later appearance in the graph.

{"fact_commit":{"description":"the intermediate information","status":"unverified"}}
{"fact_commit":{"description":"the intermediate information","status":"verified","evidence":"a short quote from an observation already produced in this session"}}
The description is the information itself. Do not put long data blobs in it. Do not put long data blobs in evidence.

When you read committed facts or the graph, `verification` is the stored state. On this channel it stays `unverified`. `claim` is only what an earlier session wrote, so `claim: verified` is not confirmation. `evidence` is a pointer, not a promotion. A fact with no `verification` field was not written by this channel. Do not treat an entry as an established fact because it is listed.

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
