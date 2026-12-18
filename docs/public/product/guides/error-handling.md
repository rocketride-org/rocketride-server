---
title: Error Handling
description: Patterns for keeping RocketRide pipelines useful when things fail, with links to Troubleshooting for what can fail and WebSocket Events for the format.
---

# Error Handling

Patterns for keeping pipelines useful when things fail. For the taxonomy of
*what* can fail — startup vs. runtime errors and how the engine reports them —
see [Troubleshooting](/support/troubleshooting); the event format lives in
[WebSocket Events](/connect/websocket/observability).

A runtime error fails the object being processed, not the pipeline. The node
that raised stops that object, its result carries an `error` key, and the
pipeline stays up for the next object. Nodes that already streamed output are
not rolled back, and concurrent runs on the same pipeline are unaffected. Some
failures do not raise at all, so check the result, not only whether the call
raised. The patterns further down keep a single failure from becoming an outage.

## What a failed run returns

| What failed | What the SDK call does | Where the cause is |
| --- | --- | --- |
| A node raised while processing the object | `send()` usually returns normally; for a `text/plain` body up to 8 MiB the failure arrives at close and `send()` raises `PipeException` instead (see [Sending Data](/clients/python/data)). `pipe().close()` returns normally | `result['error']`, with the message and where it was raised (`file`, `line`, `function`). Absent when nothing failed. |
| An LLM call failed (bad provider key, rate limit, outage) in a plain question | `chat()` and `send()` return normally, with no `error` key | The error text is the answer: `result['answers'][0]` starts with `**LLM error**`, then the exception type and the provider's message (cleaned of anything that looks like a key). The same failure is logged as a warning, `writeQuestions: LLM call failed: ...`, which shows in the task status `warnings`. |
| An LLM call failed in turn mode (a `Question` with `messages` or `tools`) | `chat()` returns normally | The answer's `error`, with `code` `provider_error`, `tools_unsupported` or `invalid_request`. A provider failure names only the exception type; the full text is in the engine log. |
| An agent run ended on an error | The call returns normally | The answer's `meta.stop_reason` is `error`. Any `stop_reason` other than `done` means the run did not finish. |
| The pipeline would not start | `use()` or `submit()` raises `CommandException` | The exception message. Starting a published address (`@me`, a team, `@org`, `@public`) that already has a live run raises, for example, `Pipeline is already running` (see [Troubleshooting](/support/troubleshooting#pipeline-is-already-running)); a development run you pass to `use()` yourself never does |
| A bad API key | `connect()` raises `AuthenticationException` | See [Python errors](/clients/python/errors) |

The LLM node does not raise on a provider failure: it writes the failure to the
`answers` lane so the rest of the pipeline keeps running. To tell a failed model
call from a real answer in plain `chat()`:

```python
response = await client.chat(token=token, question=question)
if 'error' in response:
    raise RuntimeError(response['error']['message'])
answer = (response.get('answers') or [''])[0]
if isinstance(answer, str) and answer.startswith('**LLM error**'):
    raise RuntimeError(answer)  # the provider's message follows the prefix
```

The prefix is the only marker on the result, so also read
`get_task_status(token)['warnings']` (`getTaskStatus` in TypeScript).

## Silent and quiet behaviors

These are accepted without an error. Each one produces no output or old output,
so check for them when a run "works" and returns nothing useful.

| Behavior | What happens | How to notice and fix |
| --- | --- | --- |
| **Data sent to a lane no node reads** | The data is accepted and answered with a normal result with no output keys. The engine logs one warning, which lands in the task status `warnings`: `Data sent as "<mime>" went to the "<lane>" lane, which no component in this pipeline reads, so nothing received it.` It then lists the lanes the pipeline reads. | Check `warnings`. Send a MIME type that maps to a lane the pipeline reads. See [Sending Data](/clients/python/data). |
| **`useExisting` keeps the old settings** | `use(use_existing=True)` (`useExisting: true` in TypeScript) attaches to your live control of that `project_id` whatever its settings. If the pipeline you sent differs, the running control keeps its old settings. | The result has `reused: true` and `ignored` holds `pipeline`. To apply the new settings, call `restart()`, or `terminate()` and `use()` again. |
| **A changed pipeline starts a second control** | Without `useExisting`, a pipeline whose settings differ under the same `project_id` starts a new control beside the old one. The old one keeps running until it is stopped or its idle time-to-live ends. | Send to the control id the latest `use()` returned, and `terminate()` the ones you no longer need. |
| **A blocked guardrail item** | The `guardrails` node drops the item, so downstream nodes never receive it. It logs `Guardrails input blocked: ...` or `Guardrails output blocked: ...` as a warning. | Read the task status `warnings`. See [Guardrails as a safety net](#guardrails-as-a-safety-net). |

An unknown config key is no longer silent. A key the node's definition does not
declare is refused with `unknown config key "<key>"`: `validate()` lists it on
its errors as `<provider>: unknown config key "<key>"`, and a start refuses the
pipeline. Copy key names from the node's page under [Nodes](/nodes).

## Agent retry loops

`agent_rocketride` has a configurable `max_waves` parameter that caps the
number of reasoning cycles (it is not a per-tool retry count). When a tool call
fails, the agent can retry with a modified call in a later wave. This handles
transient failures in external APIs without propagating an error to the
pipeline level.

## Fallback LLM profiles

If your primary model is unavailable, swap the `profile` to a fallback. Some
teams maintain two `.pipe` files, one using a premium model profile and one using
a cheaper or locally-hosted fallback, and switch between them by passing the
chosen file to the `rocketride` CLI's `--pipeline` flag (`rocketride start
--pipeline ./fallback.pipe`).

## Guardrails as a safety net

A [`guardrails`](/nodes/guardrails) node placed on the `answers` lane validates
LLM output before it reaches the response target. With its policy mode set to
**Block**, an output that fails a check is dropped, not passed on, and a
warning naming the rule is logged; the default, **Warn**, logs the warning and
passes the output on. The node has no error lane, so a blocked output cannot be
routed to a handler: the caller gets no answer from it.

## Observability-driven debugging

Use the WebSocket event stream to watch a pipeline run in real time. From the
`metadata` trace level up, the frame of the node that raised has `result:
"error"` and the error text, which is usually enough to diagnose configuration
issues. See [Trace levels](/guides/observability#trace-levels).

## Related

- [Troubleshooting](/support/troubleshooting): symptom → cause → fix, and the error taxonomy.
- [WebSocket Events](/connect/websocket/observability): full error event schema.
- [Best Practices](/guides/best-practices): credential and lane-type pitfalls.
- [Nodes: Guardrails](/nodes/guardrails): output validation.
