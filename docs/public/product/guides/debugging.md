---
title: Debug a Pipeline
description: Where to look, in order, when a pipeline fails or answers wrongly. Status, trace levels, the run log, live events, and the event names that actually work.
---

# Debug a pipeline

Most failures are in a node's settings or the wiring, and most nodes are Python
files you can open, so you do not need to touch the C++ engine to find or fix
them. Look in this order.

## 1. Check the wiring before you run

`validate()` checks a pipeline on the engine without starting it:

```python
report = await client.validate(pipeline=pipeline)
print(report['errors'])
# [{'ccode': 40, 'message': 'Component text_1 input references unknown component id: webhook_typo'}]
```

## 2. Read the task status

The status holds the state, counts, errors, warnings and the exit message
(`getTaskStatus` in TypeScript):

```python
status = await client.get_task_status(task['token'])
for key in ('state', 'completed', 'errors', 'warnings', 'exitCode', 'exitMessage'):
    print(key, status.get(key))
```

A healthy run shows empty `errors` and `warnings` and an `exitCode` of `0`.

## 3. Re-run with a trace level

`pipelineTraceLevel` is set when the run starts. For a run started with `use()`,
the default is `none`, which records no trace. A `use()` with the same
`project_id` and configuration as a live run returns that run at its old trace
level, so terminate the earlier run first (or change `project_id`), and check
that the result's `reused` is false. As measured on an agent run:

| Level | Flow events | What they hold |
| --- | --- | --- |
| `none` (default) | None | |
| `metadata` | Yes | Components and lanes, with sizes (text length, document count), no payloads |
| `summary` | Yes | The same, plus JSON sizes, classification counts and the final response on the last event |
| `full` | Yes | Payloads, including model requests, tool input and output, and answers; text and table lanes are cut at 2,000 UTF-8 bytes (answers, questions and invoke data are not), audio, image and video show only type and size, classifications only a count. Live, a trace payload over 1,000,000 bytes is replaced by a `truncated` marker with a preview; in the run log, any event over 64 KB has its trace data replaced by a `__truncated` marker, except the final response on the last event, which is kept whole, and a trace already cut to the live `truncated` marker, whose preview (up to about 1 MB) stays in the run log |

Use `summary` to find the earliest node whose output is empty, from text
lengths and document counts; errors after it are usually consequences. Answer
lanes show no content or count below `full`, so use `full` to find an empty
answer, to see what a node wrote, or what a tool was sent.

## 4. Watch an agent step by step

There are two ways, and they do not need each other.

**Progress messages, at any trace level.** Pass `on_sse` (`onSSE` in
TypeScript) to `chat()`. You get a message for each planning step and tool wave
and the stop reason:

```python
async def on_step(kind, data):
    print(kind, data.get('message'), data.get('tools'), data.get('stop_reason'))


response = await client.chat(token=token, question=question, on_sse=on_step)
```

```text
thinking Planning step 1... None None
thinking Running: py_1.execute ['py_1.execute'] None
thinking Step 1 complete None None
thinking Generating final answer... None done
```

**Flow events: which tool, with what input.** Start the run with
`pipelineTraceLevel='full'` and subscribe to `flow`:

```python
import json


async def on_event(event):
    if event['event'] != 'apaevt_flow':
        return
    body = event['body']
    param = ((body.get('trace') or {}).get('data') or {}).get('param') or {}
    if body['op'] == 'enter' and param.get('tool_name'):
        print(f'{body["component"]}.{param["tool_name"]}', json.dumps(param.get('input')))


async with RocketRideClient(on_event=on_event) as client:
    task = await client.use(pipeline=PIPELINE, pipelineTraceLevel='full')
    await client.add_monitor({'token': task['token']}, ['flow', 'task'])
    ...
```

For an agent asked to compute 17 times 23 and then add 1000, this printed:

```text
py_1.execute {"code": "result = 17 * 23\nprint(result)"}
mem_1.put {"key": "...", "value": {"exit_code": 0, "result": 391, ...}}
py_1.execute {"code": "result = 391 + 1000\nprint(result)"}
mem_1.put {"key": "...", "value": {"exit_code": 0, "result": 1391, ...}}
```

### Subscription names

`add_monitor` takes event categories, not event names, and they are not case
sensitive. For a pipeline run they are `flow`, `task`, `summary`, `detail`,
`output` and `sse`. Names it
does not know, such as `apaevt_flow`, are ignored without an error, so nothing
arrives and nothing tells you why. Flow events also need a trace level other
than `none`. `chat()` returns `answers`, `name`, `path`, `result_types` and
`objectId`; it does not return a trace. See
[WebSocket Events](/connect/websocket/observability).

## 5. Read the run log

Every run is recorded under its `project_id` and source, so you can read it
after the run is gone:

```python
timeline = await client.log.chapters(project_id, 'webhook_1')
for track in timeline['chapters']:
    print(track['beginTime'], track.get('endTime'), track.get('outcome'))
```

Run-log age limits are 7 days on a dev stream and 30 days on a deployment
(these are upper age limits, not guaranteed retention durations: byte or
segment-count budgets may evict older segments sooner); age eviction runs when
the stream seals a new segment (there is no background store sweeper, so idle
streams rely on `client.log.delete()` or bucket lifecycle policies). See
[Run logs](/clients/python/logs) and [Observability](/guides/observability).
To send traces and metrics to your own tooling, use the
[OpenTelemetry bridge](/clients/python/otel-bridge).

## When a node misbehaves

Most nodes are Python. Open `nodes/src/nodes/<name>/` in the repository to read or
change one, and run its tests with `nodes:test`; see
[Testing nodes](https://github.com/rocketride-org/rocketride-server/blob/develop/docs/development/nodes/testing.md).
You can also write a node of your own in Python, expose a function through an
MCP server, or call an HTTP endpoint from a pipeline.

## When the engine crashes

Rare, and mostly a concern for engine developers. Crash dumps are off unless
the engine starts with `--dumps`; see
[Crash reporting](https://github.com/rocketride-org/rocketride-server/blob/develop/docs/development/engine/crash-reporting.md).

## When you want to change the engine

The engine is C++ and builds with `./builder`. See
[CONTRIBUTING.md](https://github.com/rocketride-org/rocketride-server/blob/develop/CONTRIBUTING.md)
and the
[engine notes](https://github.com/rocketride-org/rocketride-server/blob/develop/docs/development/engine/index.md).
Ask on [Discord](https://discord.gg/PMXrtenMsY) or in a GitHub issue.

## For coding agents

An error table for agents that debug RocketRide is at
[`docs/agents/skills/rocketride-debugging-pipelines`](https://github.com/rocketride-org/rocketride-server/tree/develop/docs/agents/skills/rocketride-debugging-pipelines).

## Related

- [Troubleshooting](/support/troubleshooting)
- [Test your pipelines](/guides/testing-pipelines)
- [Agents & tools](/concepts/agents-tools-skills)
