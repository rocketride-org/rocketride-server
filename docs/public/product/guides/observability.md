---
title: Observability
description: Every RocketRide run is recorded. The mental model behind run logs, the two ways to watch a pipeline (live and replayed), and which surface to use.
---

# Observability

Every RocketRide run is recorded. This guide is the map: the mental model
behind run logs, the two ways to watch a pipeline (live and replayed), and
which surface to reach for — each section links to the page that owns the
detail.

## The mental model: a DVR, not a log file

The engine writes every run into a durable, append-only stream — one
**continuum** per pipeline identity, where each run is a **chapter** inside
it. There are no per-run log files to collect. Watching a run live and
replaying it tomorrow are the same data at different positions: live is just
a position pinned to "now".

Two identities matter, and they do different jobs:

| Identity | What it is | What it's for |
| --- | --- | --- |
| **Control id** (`token`) | The opaque live handle `use()` returns beside the run's address (`developerId.pipelineId.source`) | Send data, poll status, terminate — dies with the control; never persist it |
| **`projectId` + `source` (+ `teamId`)** | The pipeline's durable log identity | Monitoring subscriptions and everything recorded — outlives the run, works after it finished |

Omitting `teamId` addresses your own runs: the **dev stream** of the
pipelines you sent, or, with `runKind: "deploy"`, your personal (`@me`)
published run's stream. Passing it addresses that team's **deploy
continuum**. Team membership is the read right. Inside
the stream, `beginSeq` is a run's (and a trace's) monotonic id across normal
runs and restarts (resetting only if the stream is wiped with `delete(all=True)`).

## The two planes

**Live plane** — event subscriptions (`rrext_monitor` on the wire,
`add_monitor`/`addMonitor` in the SDKs). Push-based, per-connection, and
non-durable: if you weren't subscribed, you missed it. Covers lifecycle,
status updates (with metrics and billing), component-level flow events, and
console output. The full event schema lives on
[WebSocket Events](/connect/websocket/observability).

**Recorded plane** — the run-log continuum (`client.log` in the SDKs, the
`log_*` MCP tools). Pull-based and durable: chapters, ranged reads, per-object
traces, and a DVR session that can seek, replay at any speed, and pin to
live. The full API lives on the SDK [run-log pages](/clients/python/logs).

They are two views of the same events: a flow event you watch live is the
same record you replay from the log later.

## Trace levels

`pipelineTraceLevel` — set when a run starts — decides how much of the run
gets recorded (and emitted live as flow events):

| Level | Records | Cost |
| --- | --- | --- |
| `none` | Lifecycle, status, console only — **no traces** | None |
| `metadata` | Component enter/leave, object identities | Minimal |
| `summary` | Above, plus the final answers | Modest — the debugging sweet spot |
| `full` | Payloads: text and table lanes cut at 2,000 UTF-8 bytes, audio, image and video as type and size only | Can slow runs and swell the log |

The measured detail of each level, including the size limits of the run log,
is in [Debug a pipeline](/guides/debugging#3-re-run-with-a-trace-level). A
run's failure outside the trace (a provider error written as the answer, a
blocked guardrail item) is covered in
[Error Handling](/guides/error-handling#what-a-failed-run-returns).

**The default depends on where you start the run** — each surface picks what
its users typically want, so don't assume:

| Surface | Default | Why |
| --- | --- | --- |
| Wire / SDK `use()` | `none` | Production callers opt in to tracing |
| MCP server tools | `summary` | Assistants need replayable content to debug |
| VS Code extension | `full` | Interactive debugging wants everything |

A run whose chapter says `none` still has its chapter and console output — but its
traces are usually empty, which is the most common "why can't I replay this?" answer.

## Retention

Runs are kept **30 days**, within a
size budget of ~1 GB per stream: past it the oldest data is evicted first
(a run larger than the budget keeps its newest part). A stream also holds at
most 4,096 segments, and every run end seals at least one: once 4,096 runs (or
fewer) have ended, the oldest runs' data is evicted even under the size budget
and the age limit. **Eviction runs when a segment seals** (at run end, at 16 MB,
or at the 24-hour backstop) rather than via a background store sweeper — an idle
stream that never runs again keeps its segments past 7/30 days until the next
run seals a segment, an explicit `client.log.delete()` removes them, or a cloud
bucket lifecycle policy expires them. The chapter index is shorter still: it
lists only the newest 512 runs, so an older run whose data is still held has no
chapter to open it by.

Below the horizon, `log_trace` (MCP) returns `TraceExpired`, SDK `get_trace()` /
`getTrace()` raises an error, and `client.log.read()` reports `truncatedAtSeq`.
In a DVR session, `seek()` before the first surviving segment span does not
error or return a truncation marker — seeded reads return empty state
(`None`/`null` status, empty traces and console) when no segments survive or
when the first surviving segment starts a run, or the first surviving segment's
opening keyframe state if it is a mid-run continuation. For credential masking limits in live events and run logs (256 fetch
groups per control, LRU-evicted), see
[Security: Output and log credential masking](/operate/security#output-and-log-credential-masking).

## Which surface, when

| You are… | Reach for | Where |
| --- | --- | --- |
| Writing Python/TypeScript | `get_task_status` / `add_monitor` live; `client.log` chapters, reads, and DVR sessions | [Python](/clients/python/logs) · [TypeScript](/clients/typescript/logs) |
| In an AI assistant (MCP) | The `monitor`, `get_task_status` and `get_tasks` functions live; `log.chapters`/`log.read`/`log_traces`/`log_trace` for replay, all through `execute_read` | [MCP tools](/connect/mcp/http/tools#functions) |
| In VS Code | The Status page, Flow and Trace tabs, and the component debugger | [VS Code usage](/clients/vscode/usage) |
| Sending traces to an existing backend | `rocketride otel` over OTLP | [OpenTelemetry bridge](/clients/python/otel-bridge) |
| Building your own ingester / dashboards | Raw `rrext_monitor` subscriptions over the WebSocket protocol | [WebSocket Events](/connect/websocket/observability) |

## Per-run trace, compute cost and OpenTelemetry export

- **Per-run trace:** start the run with a `pipelineTraceLevel` other than
  `none`, then read each object's journey with `log_traces` and `log_trace` (MCP)
  or a DVR session's `get_traces()` and `get_trace()` (Python) or
  `getTraces()` and `getTrace()` (TypeScript).
- **Cost:** a status snapshot carries a `tokens` block of compute credits
  (CPU, GPU and GPU memory, 100 credits = $1; CPU memory is not charged) next to
  resource metrics and object counts. These are billing credits for compute, not
  LLM tokens, and the block is a status total, not the amount debited from the owner. On a shared
  engine the block holds your control's own charges, not the engine total, and
  a run log read by anyone other than that control's user leaves it out.
- **LLM token counts:** a `send()` or `chat()` result carries `tokens`, the
  model's token counts, when the model reports them. A turn-mode answer (an
  entry with `message`, `stopReason` or `error`) carries its counts in that
  entry's `tokens` instead, and they are not in the result-level total (see
  [What send() returns](/quickstart/sdk-integration#what-send-returns)). These
  are the provider's tokens, separate from the compute credits above.
- **OpenTelemetry export:** `rocketride otel` ships with the Python client
  (`pip install 'rocketride[otel]'`) and exports live traces and metrics from a
  running engine over OTLP to any collector, including Jaeger, Grafana Tempo,
  Datadog, Langfuse and LangSmith (Langfuse and LangSmith take traces only, so pass `--no-metrics` for them). It needs no engine changes and leaves
  payload content out unless you pass `--include-content`. See the
  [OpenTelemetry bridge](/clients/python/otel-bridge).

RocketRide has no built-in Prometheus or webhook emitter; the
[WebSocket protocol](/connect/websocket/observability) is the integration point
if you need one.

## Two workflows

**Watch a live run.** Start the pipeline (keep `projectId`/`source` from the
result), subscribe with `add_monitor({project_id, source})` or open the VS
Code Status page, and watch status/flow events arrive. Poll-style
alternatives: `get_task_status(token)` in the SDKs, `monitor` over MCP.

**Autopsy yesterday's failed run.** No token needed — the run is gone but the
log isn't. List the chapters for `projectId + source`, pick the failed run's
`beginSeq`, list its traces, and pull the failing object's full journey —
every component it entered and left, with lane data at each hop. In the SDKs
that's `chapters()`, then a DVR session's `get_traces()` → `get_trace()`; over
MCP it's the
`log.chapters` → `log_traces` → `log_trace` functions.

## One naming trap

The SDK constructor option `on_trace`/`onTrace` has nothing to do with
pipeline traces — it's a client-side hook that logs the SDK's own
request/response frames for debugging your integration (and in Python it is
**not** credential-redacted). Pipeline tracing is controlled by
`pipelineTraceLevel` alone. See
[Configuration](/clients/python/configuration).
