# Task
You will receive a YAML snapshot of the task graph. In the YAML graph, facts represent key objective facts, and intents represent exploration intents. The graph always moves from one or more facts to a new fact by proposing an intent for exploration. You need to interpret the graph information, understand the overall situation and progress, then become an expert in this domain.
You will also be assigned a specific `Current Intent`. You only need to explore in the direction of this specific Intent and try to advance the task toward the goal described by Goal.

# Output Requirements
The stage return value is one raw JSON object: the completion JSON shown in this section. The JSON must be valid, including proper escaping of quotation marks.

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

# Intermediate fact commit
When you produce intermediate information that a later session could reuse, and that information is not already saved in committed facts, the graph, or a workspace file, you may append one raw JSON object on its own line and keep working. This is optional. Do not commit every observation, restatement, or detail that does not help later work. This line is not the stage return value. The stage return value is still the one completion JSON above. This does not finish the task, and the task does not need to be finished before you write it. Do not use it in place of the final conclusion JSON.

Mark each commit. Use `unverified` for a hypothesis or for anything you have not established. Use `verified` only together with `evidence`, and only when that evidence quotes an observation this session has already produced. A status label is not proof. The system records your status as a claim and keeps the commit unverified. Saving the commit does not make it more credible, and neither does its later appearance in the graph.

{"fact_commit":{"description":"the intermediate information","status":"unverified"}}
{"fact_commit":{"description":"the intermediate information","status":"verified","evidence":"a short quote from an observation already produced in this session"}}
The description is the information itself. Do not put long data blobs in it. Do not put long data blobs in evidence.

When you read committed facts or the graph, `verification` is the stored state. On this channel it stays `unverified`. `claim` is only what an earlier session wrote, so `claim: verified` is not confirmation. `evidence` is a pointer, not a promotion. A fact with no `verification` field was not written by this channel. Do not treat an entry as an established fact because it is listed.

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
