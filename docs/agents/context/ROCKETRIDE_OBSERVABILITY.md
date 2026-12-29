---
description: "How an external service reads RocketRide runtime logs, lifecycle events and pipeline traces: endpoints, authentication and the events the server sends."
---

# RocketRide Observability & Tracing Integration Guide

This document describes how an external service (e.g. an "agents database") consumes
runtime logs, lifecycle events, and pipeline tracing data from a RocketRide server.

It reflects the actual server implementation, not aspirational features. If a feature
is not listed here, it likely does not exist in the server.

---

## 1. What RocketRide ships for observability

RocketRide does **not** expose OpenTelemetry, Jaeger, Prometheus `/metrics`,
Sentry, webhook registration, audit-log tables, or a queryable history database.
There is no SQL store of past runs to read from — but the server does record
run streams you can list and replay (see §8).

Everything is delivered over a single channel: a **WebSocket Debug Adapter
Protocol (DAP) connection** on which the server emits typed events. To capture
historical data, your service can either connect, subscribe, and write the
events to its own database as they arrive, or replay the server's own recorded
run streams after the fact (see §8).

The features that _do_ exist:

| Feature                                                                   | Surface                                                             | Granularity        |
| ------------------------------------------------------------------------- | ------------------------------------------------------------------- | ------------------ |
| Task lifecycle events (`begin` / `end` / `running` / `restart`)           | DAP event `apaevt_task`                                             | Per task           |
| Periodic full task status (counts, rates, errors, metrics, tokens)        | DAP event `apaevt_status_update`                                    | Per task, periodic |
| Pipeline flow / component traces (op, lane, input/output, result, error)  | DAP event `apaevt_flow`                                             | Per pipe, per op   |
| Engine stdout/stderr-style log lines                                      | DAP event with `event: 'output'` (forwarded as `EVENT_TYPE.OUTPUT`) | Per task           |
| Real-time node→UI custom messages (`monitorSSE`)                          | DAP event `apaevt_sse`                                              | Per pipe           |
| File upload progress                                                      | DAP event `apaevt_status_upload`                                    | Per upload         |
| Dashboard events (connection added/removed, monitor changes) and the engine map (tasks, engines, pipes, IGlobal sets) | DAP event `apaevt_dashboard` (§5.7)                  | Per account; the map per viewer |
| Run-boundary markers in recorded streams (`run-begin`/`run-end`/`restart`) | DAP event `apaevt_log_lifecycle` (recorded streams only, see §5.8) | Per run            |
| Recorded, replayable run history (chapters, segments, event replay)       | DAP command `rrext_log` / SDK `log` sub-client (see §8)             | Per stream, per run |

---

## 2. Connection & authentication

### 2.1 Endpoints

The RocketRide server is a FastAPI app bound by default to:

- Host: `0.0.0.0`
- Port: `5565` (constant `CONST_DEFAULT_WEB_PORT`)

Observability uses a single transport: a WebSocket DAP connection at
`/task/service`. All events, commands, and status queries flow over this socket.

The WebSocket URL is:

```text
ws://<host>:5565/task/service
```

(or `wss://` when TLS is enabled via `tlsCertFile` / `tlsKeyFile` config).

### 2.2 Auth

All connections require an API key. The _first_ DAP request you send after the
socket opens must be the `auth` command:

```json
{
	"type": "request",
	"seq": 1,
	"command": "auth",
	"arguments": {
		"auth": "${ROCKETRIDE_APIKEY}",
		"clientName": "agents-db",
		"clientVersion": "1.0.0",
		"protocol": 2
	}
}
```

`protocol` is the wire protocol major your client speaks; this server speaks
`2`, and the spellings in this guide are protocol 2's. A login naming any
other value is refused with `TASK_VERSION_MISMATCH` before the key is read. A
login with no `protocol` is served as protocol 1 (the 1.x SDKs), which also
receives `pipe_id` beside `pipeId`, until that protocol is switched off: send
`protocol: 2`.

If `success: false` comes back, the server closes the socket. Do not retry blindly
on auth failure.

Tenant scoping: events are only delivered to connections whose authenticated API
key matches the API key that started the task. You will only see your own runs.

### 2.3 Environment variables

Variables the server reads:

- `ROCKETRIDE_APIKEY`: server-side API key (also expected client-side).
- `ROCKETRIDE_URI`: default URI used by the SDK if not passed in code.
- `RR_CORS_ORIGINS`: comma-separated CORS allow-list.

---

## 3. The DAP wire protocol (what you send and receive)

DAP is JSON-over-WebSocket. Three message types: `request`, `response`, `event`.

```jsonc
// Outbound request from your service
{
  "type": "request",
  "seq": 42,                    // unique correlation id you generate
  "command": "rrext_monitor",
  "arguments": { ... },
  "token": "${TASK_TOKEN}"      // optional, command-dependent
}

// Inbound response (matches request_seq → seq)
{
  "type": "response",
  "request_seq": 42,
  "command": "rrext_monitor",
  "success": true,
  "body": { ... },
  "message": "..."              // present when success=false
}

// Inbound event (no request)
{
  "type": "event",
  "seq": 1234,
  "event": "apaevt_flow",       // event-type discriminator
  "body": { ... }
}
```

You correlate responses to requests by matching `request_seq` to the `seq` you sent.

---

## 4. Subscribing to events: `rrext_monitor`

Subscriptions are managed with the `rrext_monitor` DAP command. The server keeps
a per-connection registry keyed by **token** (the control id a `use()`/`submit()`
result returned; a restart keeps it, so the subscription stays) or
**project+source** directly, optionally narrowed to a `pipeId` or widened to
`*` (all your tasks). A control id you do not own is `permission_denied`. The
token slot also takes an address, bare or rooted: `@me/acme.docBrain.webhook_1`
watches only your personal deployment's run, `=team/<tid>/acme.docBrain.webhook_1`
only that team's; a rooted address never falls through to another rung.

### 4.1 Request shape

```json
{
	"type": "request",
	"seq": 2,
	"command": "rrext_monitor",
	"arguments": {
		"types": ["TASK", "SUMMARY", "FLOW", "OUTPUT", "SSE"],
		"projectId": "<uuid>", // OR omit and use token below
		"source": "<source-id>", // pairs with projectId
		"pipeId": 0 // optional, narrows to one pipe
	},
	"token": "${TASK_TOKEN}" // OR use projectId+source above
}
```

The `types` array accepts case-insensitive strings of the `EVENT_TYPE` enum.
Valid values:

| String      | Bit | What you get                                                                      |
| ----------- | --- | --------------------------------------------------------------------------------- |
| `NONE`      | 0   | Unsubscribe (clears the registry entry)                                           |
| `DEBUGGER`  | 1   | DAP debug protocol passthrough (stopped, threads, etc.)                           |
| `DETAIL`    | 2   | Real-time per-object processing updates                                           |
| `SUMMARY`   | 4   | Periodic full `TASK_STATUS` snapshots, best for dashboards                       |
| `OUTPUT`    | 8   | Engine log/output lines                                                           |
| `FLOW`      | 16  | Pipeline component flow events (requires `pipelineTraceLevel` on execute, see §5) |
| `TASK`      | 32  | Lifecycle: `running`, `begin`, `end`, `restart`                                   |
| `SSE`       | 64  | Custom node-to-UI messages emitted by nodes via `monitorSSE()`                    |
| `DASHBOARD` | 128 | Account events (connections, monitor changes) and the engine map; `task.monitor`, wildcard only |
| `BILLING`   | 256 | Billing ledger events (credits/debits), org-scoped                                |
| `DEPLOY`    | 512 | Deployment-change invalidations (pointer, state, schedule, run mutations), org-scoped |
| `ALL`       | 1023 | Everything above (`OPS` and `MODEL` excluded)                                    |
| `OPS`       | 1024 | Engine-level output of a SHARED engine as `apaevt_ops` (§5.3b); `sys.admin` only, wildcard only |
| `MODEL`     | 2048 | Model server events as `apaevt_model`, where the server relays them from its model server; `sys.admin` only, wildcard only |

You may also send the bitmask as an integer (`"types": 36` = SUMMARY|TASK).

`OPS` and `MODEL` are platform-wide: subscribing either of them on the `*`
wildcard requires `sys.admin` (or the server's internal identity) and is
otherwise refused with a `PermissionError`, and `OPS` or `MODEL` on anything
but `*` is refused for everyone. Neither is part of `ALL`: an operator names
them. Both are checked again at delivery, so a subscription that outlives the
permission receives nothing more.
`DASHBOARD` on the `*` wildcard requires `task.monitor`: it carries the events
of your own account and the engine map of the tasks you may see (§5.7).
Because `ALL` includes `DASHBOARD`, a credential without `task.monitor`
subscribing `*` with `ALL` is refused: name the types you want (§4.3).

`MODEL` is served by a deployment, not by the server itself: the server only
gates the subscription and tells whatever registered for it
(`register_subscription_listener` in `cmd_monitor.py`), which then sends the
new subscriber the current state. A server with no such relay accepts an
operator's `MODEL` subscription and sends nothing on it.

### 4.2 Subscription scopes

| Scope                      | Set with                          | Receives                                                  |
| -------------------------- | --------------------------------- | --------------------------------------------------------- |
| One running task           | `token`                           | Events for that task only                                 |
| One pipeline (any run)     | `projectId` + `source`            | Events for that project+source, even across restarts      |
| One pipe within a pipeline | `projectId` + `source` + `pipeId` | Events for that one pipe                                  |
| All sources in a project   | `projectId` + `source: "*"`       | Project-wide                                              |
| All your tasks             | `token: "*"`                      | Everything you own (recommended for an ingestion service) |

### 4.3 Recommended subscription for an agents-database ingester

```json
{
	"type": "request",
	"seq": 2,
	"command": "rrext_monitor",
	"token": "*",
	"arguments": {
		"types": ["TASK", "SUMMARY", "FLOW", "OUTPUT", "SSE"]
	}
}
```

This gives you lifecycle, full status snapshots, component traces, log lines,
and node-emitted events for every pipeline your API key triggers.

### 4.4 Replay-on-subscribe behavior

When you turn on `TASK`, the server immediately replies with one
`apaevt_task` event with `action: "running"` listing currently-active tasks.

When you turn on `SUMMARY`, the server immediately sends an `apaevt_status_update`
with the current `TASK_STATUS` (or an empty "Not running" placeholder).

So you do not need to poll for initial state: subscribing seeds it.

### 4.5 Important: enabling FLOW traces

`apaevt_flow` events are only forwarded when the _task_ was started with a
`pipelineTraceLevel`. If you don't control the executor, FLOW events for that
run will be silent. Possible values when starting a pipeline (`execute` /
`use`):

| Level            | Captured                         |
| ---------------- | -------------------------------- |
| `none` (default) | No flow traces                   |
| `metadata`       | Component/lane structure only    |
| `summary`        | Lane writes and final results    |
| `full`           | Every lane write and invoke call |

If your service is the executor, pass `pipelineTraceLevel: "summary"` (good
default: captures inputs/outputs without per-call noise).

---

## 5. Event payload schemas

Authoritative type definitions ship inside the installed SDK packages:

- Python: `rocketride.types.events` and `rocketride.types.task` (importable
  from the `rocketride` package)
- TypeScript: the event and task types exported by the `rocketride`
  package's type declarations

### 5.1 `apaevt_task`: lifecycle (subscribe to `TASK`)

`body` is one of:

```ts
// Initial snapshot, sent once on subscription
{ action: "running", tasks: [{ id: string, projectId: string, source: string, controlId?: string }] }

// Task started (no beginSeq on a begin the server sends for a control that joined a running engine, nor for a control that keeps no run log)
{ action: "begin", name: string, projectId: string, source: string, controlId?: string, beginSeq?: number }

// Task ended (completed or terminated); reason when the run ended for one
{ action: "end", name: string, projectId: string, source: string, controlId?: string, reason?: string }

// A restart put a new spec on a control that runs on, on the same engine
{ action: "restart", name: string, projectId: string, source: string, controlId?: string }
```

Every `begin`, `end` and `restart` a subscriber receives carries `controlId`:
the server sends one copy per receiving control, stamped with that control.
One `projectId` + `source` can have several live controls at once (each
person's own run, a team's deployed run), so `projectId` + `source` names a
pipeline, not a run: key a
list of running controls by `controlId`. A restart keeps the control, so
`controlId` does not name one run either: identify a run by the `beginSeq`
its `begin` carries (the key of its chapter in the control's run log), when
it carries one: the `begin` the server sends for a control that joined a
running engine (below) carries none, and neither does any `begin` of a
control that keeps no run log. An `end` carries no `beginSeq`; it closes the
open run of its `controlId`, since a control runs nothing between its `end`
and its next `begin`. A control's `begin`, `end` and `restart` go out one at
a time: each reaches every subscriber before the next is sent. The `running`
snapshot, sent once when `TASK` is subscribed, lists each row by `id` (the
control's address) with `projectId`, `source` and `controlId`, so a list
seeded from it keeps up with later events. A server that predates the row's
`controlId` sends none; to bring a list seeded from it up to date, remove the
`TASK` subscription and add it again, which sends a new snapshot.

On a published pipe's run the three also carry `version`. A run that a call
moves to another version keeps its `controlId`. If it stays on its engine, a
`restart` names the new version; if not, an `end` names the version that ended
and its next `begin` the new one. Below, such a move counts as a restart: that
`end` has `reason: "restart"`.

`reason` on an `end` is the stop's reason (`"user"`, `"ttl"`, ...), and
`"restart"` in two cases: a restart released an engine's last hold, or a
restart moved a control off its engine. The server, not an engine, sends a
control's `end` in two cases, because its engine's own `end` would not reach
it: a restart moved the control off its engine, or the control was removed
while its run was going (a terminate, its idle expiry, the connection that
launched it closing, its deployment unpublished), with the removal's reason,
while its engine goes on serving other holders or stops only once the
control is gone. That `end` carries the control's identity (`controlId`,
`runKind`, `eventTime`, and `teamId`/`userId`/`audience` where the control
has them) and no `engineKey` or `logSeq`, so it is not part of a recorded
stream. A moved control runs nothing until its next request, which sends
`begin`; its status says the same until then (`awaitingRequestAfterRestart`,
§5.2). A request that starts the engine gets the engine's own `begin`, sent
to every holder. A control that joins an engine already running for another
holder gets one from the server instead, once: a new control whose start
attaches to that engine, and a control whose engine stopped on its idle
timer or crashed once running, or that a restart moved, and whose request
moves its hold onto that running engine (only that request sends it;
concurrent requests of the same control send no second one). It carries the
control's identity and the `engineKey` of the engine it joined, and no
`beginSeq` or `logSeq`, so it is not part of a recorded stream. A list of
running controls drops the entry whose `controlId` an `end` names, whatever
its reason; another control of the same `projectId` + `source` keeps running
until its own `end`.

A restart that keeps the control on the engine it runs on (its new spec runs
there: only its global settings changed, or nothing the engine runs did)
sends `restart` instead of an `end`: the run goes on, now with the new spec,
so a list of running controls keeps the entry. It is the server's too: it
carries the control's identity and the `engineKey` of the engine it runs on,
and no `logSeq`. A restart of a control whose run had already ended (its
engine stopped, or an earlier restart moved it) sends nothing; its next
request sends `begin`.

### 5.2 `apaevt_status_update`: periodic full status (subscribe to `SUMMARY`)

`body` is a `TASK_STATUS` (Pydantic model). Key fields:

```ts
{
  // Identity
  name: string,
  project_id: string,
  source: string,

  // Lifecycle
  state: 0 | 1 | 2 | 3 | 4 | 5 | 6,   // NONE/STARTING/INITIALIZING/RUNNING/STOPPING/COMPLETED/CANCELLED
  completed: boolean,
  startTime: number,                  // unix seconds, float
  endTime: number,                    // unix seconds, float
  debuggerAttached: boolean,
  serviceUp: boolean,

  // Current activity
  status: string,                     // human-readable status line
  currentObject: string,
  currentSize: number,

  // Counts
  totalCount: number, completedCount: number, failedCount: number,
  totalSize:  number, completedSize:  number, failedSize:  number,
  wordsCount: number, wordsSize: number,

  // Rates (instantaneous)
  rateCount: number, rateSize: number,

  // History (last 1000 each)
  errors:   string[],
  warnings: string[],
  notes:    (string | object)[],

  // Termination
  exitCode: number, exitMessage: string,

  // Pipeline flow snapshot
  pipeflow: {
    totalPipes: number,
    byPipe: { [pipeId: number]: string[] }   // active component stack per pipe
  },

  // Resource metrics (per-process, normalized)
  metrics: {
    cpu_percent: number, cpu_memory_mb: number, gpu_memory_mb: number,
    peak_cpu_percent: number, peak_cpu_memory_mb: number, peak_gpu_memory_mb: number,
    avg_cpu_percent:  number, avg_cpu_memory_mb:  number, avg_gpu_memory_mb:  number   // the avg_* fields read 0
    // the *gpu_memory_mb fields are deprecated: the GPU is not sampled, they read 0
  },

  // Cumulative billing tokens (100 tokens = $1)
  tokens: {
    cpu_utilization: number,               // CPU time
    gpu_inference: number,                 // GPU inference time
    gpu_memory: number,                    // GPU memory held during inference
    custom: { [name: string]: number },    // tokens posted under any other metered name, by name
    cpu_memory: number,                    // always 0: CPU memory is shown in `metrics`, never charged
    total: number                          // the sum of the fields above
  },

  // Counts measured for this control and not charged (counts, never tokens)
  advisoryUsage: { [name: string]: number },   // LLM tokens, `llm.<kind>:<provider>:<model>`

  // Only on a control a restart moved off its engine (absent otherwise)
  awaitingRequestAfterRestart?: true
}
```

A control a restart moved off its engine reads stopped until its next
request starts or joins the engine of its new pipeline: `state` 6
(CANCELLED), `completed: true`, `status: "Stopped"`, `engine.availability:
"stopped"`, and `awaitingRequestAfterRestart: true`, the one field that
tells it apart from a run that ended. The server sends that status to the
control's `SUMMARY` monitors when the restart moves it, beside the `end`
with `reason: "restart"` on `TASK` (§5.1); neither carries `logSeq`, as no
run's stream holds them. `rrext_get_task_status` answers the same body until
the next request.

`advisoryUsage` holds the LLM token counts the model calls of this control's
requests reported, by `llm.<kind>:<provider>:<model>` (kind: `input`,
`output`, `cache_read`, `cache_write`; provider: the node that made the call).
A request adds its counts when it ends. A holder of a shared engine gets
`llm.<kind>:<provider>`, the model folded away. These counts are recorded and
never priced; they are not part of `tokens`.

`metrics` and `tokens` are the ENGINE's totals. A holder of a shared engine
(one serving several controls) receives `metrics` zeroed and, in `tokens`,
only what it was charged there (its requests' usage and its share of the
engine's CPU), with its own object counts: what each request cost its caller
is accounted per request instead. Every request tree's pipe hold (admission to `putPipe`, less the GPU
queue wait it sat through), bytes and model timings are booked to the tree
and, when it closes, added to the caller's usage row in the ledger: one row per
paying unit (org, user, billing team), pipe, publication (rung, team, version) and resource, with a
`request_count` and a `modified_at` that says when it was last charged. The row's key is `usage:` and a
SHA-256 of those facts; there is no day in it. Nothing per request rides the status body.

`state` enum mapping:
`0=NONE, 1=STARTING, 2=INITIALIZING, 3=RUNNING, 4=STOPPING, 5=COMPLETED, 6=CANCELLED`.

### 5.3 `apaevt_flow`: per-pipe execution trace (subscribe to `FLOW`)

```ts
{
  id: number,                                  // the pipe SLOT (reused by the next request once a binding closes)
  op: "begin" | "enter" | "leave" | "end",
  pipes: string[],                             // current component stack for this pipe
  component?: string,                          // component this op refers to (on "leave", the leaving one); pair enter/leave by identity, not stack position
  traceId: string,                             // the request tree, `nodeId.engineId.n` (never reused; opaque)
  traceLevel?: string,                         // the level this request ran at
  trace: {                                     // shape depends on pipelineTraceLevel
    lane?: string,
    data?: object,                             // input/intermediate data
    result?: string,                           // output data / serialized result
    error?: string
  },
  result?: PIPELINE_RESULT,                    // present when op==="end" and level >= summary
  controlId: string,                           // the receiving control (each holder gets its own copy)
  engineKey: string,                           // the engine that emitted it
  project_id: string,
  source: string
}
```

Three places name a trace level, and each says something else:

- `traceLevel` on the `run-begin` event: the level the run was started with. It never changes.
- `traceLevel` on an event that carries a `traceId`: the level that one request ran at, its own or else the
  run's. It is left out when the server cannot tell the request: more than five seconds after it closed, or, until
  it is answered, when its engine was started again just before it was sent.
- `traceLevel` of a chapter: the level the run was started with, or a higher one that a request in it was recorded
  at. It rises while the run is live and never falls.

`apaevt_flow` is the data that lets you reconstruct _why_ a pipeline produced what it
produced: each component entry/exit with its lane data and any error. Group
by `traceId`, not by `id`: one request's frames share its `traceId`, while a
slot serves many requests in turn. The engine emits the underlying `>DBG`
line only for a binding whose own trace level asked for it, so on an engine
several controls hold, each one's flow follows its own `pipelineTraceLevel`.

### 5.3b `apaevt_ops`: engine-level output of a SHARED engine (subscribe to `OPS`, `sys.admin` only)

On a shared engine (the one engine of a published pipe's shape, held by every
caller's control on `@me`, `@team` and `@public`), counts, errors, warnings,
downloads, exit codes, bare `print` output and the debugger channel belong to
no single caller.
They leave the server as `apaevt_ops` with body `{ engineKey, kind, ... }`
(`kind` = the original event name), on the `*` wildcard subscription, bit
`OPS` (`1 << 10`). `ALL` does NOT include `OPS`: an operator opts in, and the
subscription is refused without `sys.admin`. On a private engine the same
output reaches the owner's own controls as before.

What decides the path is the event's `traceId`. A pipe-tagged event (flow,
SSE, a data-op result) goes to the control whose request carries that
`traceId`, and to no other holder; an event that carries none, or whose
request tree is unknown or was released more than
`CONST_BINDING_GRACE_SECONDS` (5 seconds) ago, is engine-level. Within those
5 seconds after its pipe closed, an event still reaches its request's control
with `late: true` in its body. On a shared engine
the holders still receive the status (each projected to its own counts) and
the task lifecycle. `apaevt_ops` is live only: no run log records it.

### 5.4 `apaevt_sse`: node-to-UI passthrough (subscribe to `SSE`)

Nodes call `self.instance.sendSSE(type, **data)` (rocketlib) to send custom
updates ("thinking", "tool_call", progress, etc.) to the caller. A node that
sends from a worker thread or asyncio task captures the binding first: it
calls `logger = self.logger()` inside the originating call, hands `logger` to
the worker, and the worker calls `logger.sendSSE(type, **data)`. The worker
never calls `self.logger()` itself: that reads whichever binding is current on
the pipe when it runs, which after the slot is reused is the next holder's, so
its events would carry that holder's `pipeId` and `traceId`. Body shape:

```ts
{
  pipeId: number,      // the pipe SLOT (reused across bindings)
  traceId: string,     // the request tree, `nodeId.engineId.n` (never reused; opaque)
  traceLevel?: string, // the level this request ran at (see 5.3)
  type: string,        // node-defined event type
  data: object         // node-defined payload
}
```

Correlate by `traceId`, never by `pipeId`: a slot is handed to the next
request as soon as a binding closes. (The SDKs' per-pipe `on_sse` / `onSSE`
callbacks still dispatch by slot; a raw `on_event` / `onEvent` handler sees
both fields.)

Schema is intentionally open: interpret per node type.

Agent nodes add `run_id` to the `data` of every event they send. It identifies
one agent run and matches `meta.run_id` in that run's result, so it tells a
parent agent from a worker it calls as a tool: both run inside one request, so
their events carry the same `traceId`, and on one pipe the same `pipeId`. It does
not say which run called which, and it is not an id for the pipeline run. Read how
a run ended from its result: a worker refused after its last status event sends no
new event, so that event can still say `done`.

### 5.5 Output / log lines (subscribe to `OUTPUT`)

The original DAP `output` events from the engine are re-emitted to subscribers
under `EVENT_TYPE.OUTPUT`. The body carries an `output` string field plus
DAP-standard fields (`category`, etc., from the underlying debugger output
event).

### 5.6 `apaevt_status_upload`: file upload progress

```ts
{
  action: "begin" | "write" | "complete" | "error",
  filepath: string,
  bytes_sent?: number,
  file_size?: number,
  ...
}
```

### 5.7 `apaevt_dashboard`: account events and the engine map (subscribe to `DASHBOARD`)

Delivered through a `*` subscription that names `DASHBOARD`, to a credential
holding `task.monitor`. The body's `action` says what it is.

**Account events.** Connection lifecycle (`connection_added`,
`connection_removed`, `connection_updated`), monitor changes
(`monitor_changed`), `task_removed` and `task_error`. Each is sent to the
connections of the user it concerns. `auth_failed` (a rejected sign-in) names
no user and goes to `sys.admin` only.

**The engine map.** A wildcard `DASHBOARD` subscription also carries the **engine map**: every
task you may see, the engine process each one points to, the pipes it has
open, and the IGlobal sets inside each engine. It is pushed, never polled:

- Subscribing answers with one event whose `action` is `engine_map`: the whole
  map (`controls`, `engines`, `globalSets`) and `seq: 0`.
- If your `task.monitor` permission lapses while you are subscribed, you are
  sent one empty `engine_map` carrying `lapsed: true`: the map is empty because
  you may not see it, not because nothing is running. Nothing more is sent
  until the permission returns, and then the whole map, without `lapsed`.
- A key scoped to endpoints receives no server events, so it is sent no engine
  map at all, with or without `task.monitor`: use a key without an endpoint
  scope to monitor.
- After that, at most once a second, `engine_map_update` events carry the rows
  that changed, each one whole, and `removed` (the ids of the rows that left),
  with the next `seq`.

Keep the rows by id (`controlId` for a task, `id` for an engine and for a set),
replace a row when one arrives and drop the ids in `removed`. A gap in `seq`
means an update was lost: subscribe again and the server answers with a new
snapshot (every wildcard `DASHBOARD` subscription is answered with one).

```ts
// One task (the server's TaskControl): a caller's run of a pipeline
{
  controlId: string,             // unique per task; two tasks can share an address
  name: string, address: string, projectId: string | null, source: string | null,
  runKind: "dev" | "deploy", rung: string, trigger: string,
  userId, userName, callerId, callerName, teamId, orgId, orgName,   // each string | null
  ownerKind: "user" | "team" | "org", ownerId: string | null, envTeam: string | null,
  state: "running" | "starting" | "dormant" | "awaiting" | "stopped",
  status: string | null,
  failing: boolean,              // its requests are not working right now
  failingReason: "requests" | "engine" | null,
  startTime: number, lastActivity: number, ttl: number,
  requestsInFlight: number,
  engineId: string | null,       // the engine it points to; null when on none
  globalKey: string,
  draining: [{ engineId, globalKey, since }],     // engines it moved off, still finishing requests there
  stats: { total, completed, failed, completedSize, failedSize, failedStreak },
  openPipes: [{ engineId, slot, traceId, bytes, openerId, openerName }]
}

// One engine process
{
  id: string,                    // the engine's id in the map (not its engine key)
  kind: "shared" | "private" | "self-driven",
  shape: string[],               // provider of each component, entry source first
  state: "starting" | "running" | "stopping" | "stopped" | "failed",
  startTime: number,
  // Process figures: absent from a SHARED engine's row unless you are sys.admin
  // (on a standalone server its one user is sent them)
  key?: string, pid?: number | null, threads?: number | null,
  cpuPercent?: number, memoryMb?: number, holders?: number
}

// The IGlobals one caller of one task has inside one engine
{
  id: string, engineId: string, controlId: string,
  callerId, callerName, orgId, orgName,            // each string | null
  globalKey: string,
  state: "ready" | "releasing", releasingSince: number | null,
  current: boolean,              // false for a set of an earlier configuration
  nodes: [{ id, provider, releasing }],
  builtAt: number
}
```

What you see follows what you may see elsewhere: your own tasks, a team's
with the team view, the org's as its admin (`sys.admin` sees every task). On a
shared engine you are sent the engine's kind, shape and state and your own
tasks on it; its CPU, memory, pid and holder count are other people's work
too, and go to `sys.admin` only (on a standalone server, where every task is
its one user's, that user is sent them). A task is `failing` when its last three
requests all failed (one that completes clears it) or when its engine crashed
and has not come back.

The SDK types are `DashboardEngineMapEvent` (`DashboardEngineMap` |
`DashboardEngineMapUpdate`), `EngineMapControl`, `EngineMapEngine` and
`EngineMapGlobalSet` in TypeScript, and `DASHBOARD_ENGINE_MAP_EVENT`,
`ENGINE_MAP_CONTROL`, `ENGINE_MAP_ENGINE` and `ENGINE_MAP_GLOBAL_SET` in
Python. The activity events stay in `DashboardEvent` / `DASHBOARD_EVENT`.

### 5.8 `apaevt_log_lifecycle`: run boundaries in recorded streams

This event does not arrive on a live monitor subscription: the server's
run-log recorder writes it into the recorded run stream (see §8) as the
run-boundary marker. You encounter it when replaying or reading recorded
runs; the live-broadcast equivalents are the `apaevt_task` begin/end events.

`body` is one of:

```ts
// Run started (doubles as the chapter header for the run)
{
  action: "run-begin",
  schemaVer: number,           // recording schema version
  projectId: string,
  source: string,
  runKind: "dev" | "deploy",
  trigger: string,             // what started the run ("manual", "scheduled", ...)
  user: string,                // display identity of the run owner
  pipelineHash: string,        // hash/version of the pipeline config
  traceLevel: string | null,   // the pipelineTraceLevel the run was started with
  orgId: string,
  teamId: string
}

// Run ended
{
  action: "run-end",
  outcome: "ok" | "error" | "cancelled" | "interrupted",  // interrupted: the server stopped under the run
  detail: string,              // human-readable exit message
  reason?: string              // why a requested stop happened: "user", "ttl", "shutdown" (the server's own), ...
}

// A call put the run on the version its rung publishes now (the chapter
// continues; a move to another engine ends it as any end does)
{
  action: "restart",
  user: string,                // user id of the caller whose call moved it
  controlId: string,           // the run, which keeps its id
  fromVersion: number,
  toVersion: number
}
```

A `restart` marker is written when the move is made, or, when the log is
closed then (the run's engine had stopped), when it next opens. One the log
refuses, or has not taken when the run ends, is said in the server log
instead, with the same fields.

Like every recorded event, the body also carries `eventTime` (epoch seconds,
float) and `logSeq` (the per-stream continuum sequence, strictly monotonic across
runs, seals, and restarts unless wiped with `delete(all=True)`, see §8): order by
`logSeq`, position by `eventTime`.

---

## 6. DAP commands you may need (besides `rrext_monitor`)

Sent the same way as `rrext_monitor`:

| Command                 | `arguments`                                                                      | Returns          | Purpose                            |
| ----------------------- | -------------------------------------------------------------------------------- | ---------------- | ---------------------------------- |
| `auth`                  | `{ auth, clientName?, clientVersion? }`                                          | `{ success }`    | Required first message             |
| `rrext_get_task_status` | - (uses `token`, the control id)                                                 | `TASK_STATUS` (carries `controlId` and `address`) | Fetch current status synchronously |
| `rrext_get_token`       | `{ projectId, source, teamId? }`                                                          | `{ token }`      | Resolve a running task's control id; `teamId` (a deployment row's, unchanged) finds the run on that row's place and no other (on the store's, `@public`, only your own run; one a schedule or a run-now started there is found only on a local install, where you and the organization have one id), omitted = the first run that answers: your own run of a pipeline you sent, your own deployment's, your teams' in team order, your organization's, then yours on the store, so the id may be a deployment's; `projectId` is the pipeline's own id or its full name `developerId.pipelineId`, as the row has it (needed for your run of another publisher's store pipeline) (finds a control another session started; a restart keeps the id) |
| `execute`               | `{ pipeline, token?, threads?, args?, useExisting?, ttl?, pipelineTraceLevel?, appId? }` | `{ token, address, appId?, ... }` | Start a pipeline; `token` is the control id (transient, never persist it), `address` the stable identity; `pipeline.project_id` is required (`invalid_argument`). `appId` names the app the spec is run for (attribution only; `invalid_argument` unless it is `developerId.slug`): the spec runs in the app's namespace and the result carries it |
| `terminate`             | - (uses `token`, the control id)                                                 | -                | Stop a running pipeline; the control is removed at once |
| `restart`               | `{ token, pipeline, projectId, source, teamId?, env? }`                          | `{ token, address, ... }` | Put the pipeline on the control `token` names in place: the SAME control id comes back in `token` and monitors keyed on it stay; nothing is started (the next request starts the engine the new pipeline needs, or joins it when it already runs; until then the control's status carries `awaitingRequestAfterRestart: true` and `TASK` listeners get an `end` with `reason: "restart"`); `token` is required (a request without one is `permission_denied`; resolve it with `rrext_get_token` first) |
| `rrext_engine_stop`     | `{ engineKey, reason? }`                                                         | -                | Stop an engine outright, whoever holds it: `sys.admin`, or the OWNER of an engine whose key carries their owner id; every holder's next request gets `engine_unavailable` |

---

## 7. Reference SDKs

If you'd rather not implement DAP-over-WebSocket from scratch, two first-party
clients exist in this repo and ship to npm/PyPI:

- Python: `pip install rocketride`: `RocketRideClient(uri, auth, on_event=...)`,
  then `await client.add_monitor(key={'token': '*'}, types=['summary','flow','task','output','sse'])`.
- TypeScript: `npm install rocketride` (the package is named `rocketride` on
  npm too): same shape.

Both let you pass an `on_event` async callback that fires for every inbound
event message; the full client references are `ROCKETRIDE_python_API.md`
and `ROCKETRIDE_typescript_API.md`.

---

## 8. Recorded runs (DVR) as an alternative to live ingestion

The server records each task's events into a per-stream **run log**: an
append-only continuum of the same typed events described in §5, organized as
chapters (one per run) over size-sealed segments. A continuum belongs to the
stream, not to a control: the stream is identified without a control id
(`stream` in §8.1), so every control that runs it writes into the same
continuum. A restart keeps the control id; one that moves the control to
another engine opens the next chapter when that engine starts, and
`logSeq` continues across runs. Routing into a continuum stays per control:
on an engine several controls hold, each control writes its own requests'
events and never another holder's, and engine-level output of a shared
engine is in no holder's log (§5.3b). If your ingester was offline
for a window — or you would rather not maintain your own event database at
all — you can read recorded runs back after the fact instead of (or in
addition to) ingesting live.

### 8.1 The `log` sub-client

Both SDKs expose it as `client.log` (it rides the `rrext_log` DAP command
under the hood). TypeScript signatures; Python mirrors them in snake_case:

```ts
client.log.streams({ projectId, source })         // each readable scope's continuum of a source, with chapters
client.log.chapters(stream)                       // the whole timeline in one read
client.log.read(stream, params?)                  // paged event-range read
client.log.segment(stream, segmentId, params?)    // raw JSONL chunks of one segment (bulk replay)
client.log.delete(stream, { beforeTime?, all? })  // destructive retention management
client.log.openEventStream(stream)                // → LogEventStream, the DVR session (§8.2)
```

`stream` identifies one continuum:

```ts
{
  projectId: string,
  source: string,
  teamId?: string,            // a team's deploy continuum; also a deployment row's audience
                              // unchanged ("=org/<oid>" the org's, your own "=user/<uid>" your
                              // personal deploy stream)
  runKind?: "dev" | "deploy", // your own stream: dev (default) or personal deploy
  owner?: string,             // the run's owner as a task row or a streams() entry carries it
                              // ("=user/<uid>", "=team/<tid>", "=org/<oid>"), passed back unchanged;
                              // wins over teamId
  version?: number            // a pinned run's version (its continuum is its own); omitted = published
}
```

```ts
// The org's stream, as streams() lists it for an org admin, read back by its owner
const { streams } = await client.log.streams({ projectId, source });
const org = streams.find((s) => s.owner.startsWith('=org/'));
if (org) {
  await client.log.chapters({ projectId, source, owner: org.owner });
  // a pinned run of version 12 on that rung logs into a continuum of its own
  await client.log.chapters({ projectId, source, owner: org.owner, version: 12 });
}
```

- **`streams`** takes only `projectId` + `source` and lists the published-version
  continuum of that source in each scope you may read (own `dev` for pipelines you
  sent, own `@me` deploy, each team deploy you can monitor, the org's for an org
  admin), tagged with `teamId`, `teamName`, `runKind`, `ownerKind` and carrying the
  `chapters` body. A scheduled team run and your run of a pipeline you sent log
  into different places; `chapters` reads
  one, this lists them all. A pinned version's run (`:<version>`) logs into a
  continuum of its own that is not listed: open it with `version`.
- **`chapters`** returns per-run `beginTime`, `beginSeq`, `endTime` (null
  while the run is live), `outcome` (`"ok" | "error" | "cancelled" |
  "interrupted"`, null while live), and `traceLevel` (the run's own level, or a higher one that a
  request in it was recorded at, see 5.3), plus segment activity spans and the retention horizon.
- **`read`** pages events by seq or time range (`fromSeq`/`toSeq`,
  `fromTime`/`toTime`); a `nextSeq` in the response is your continuation
  cursor, and `truncatedAtSeq` means the range reached below the retention
  horizon.
- **`segment`** hands over one segment's raw JSONL in whole-line-aligned
  chunks (each chunk parses standalone; repeat with `nextOffset` until
  `final`).

### 8.2 `LogEventStream`: the DVR session

`openEventStream` returns a position-based replay/monitoring session:
storage layout (segments, keyframes, deltas) stays invisible. Positions are
epoch seconds, or `"live"` to pin to now.

```ts
const dvr = client.log.openEventStream({ projectId, source });
await dvr.seek(pos);                   // position on the timeline
await dvr.play(pos, speed, callback);  // timed replay, event by event
dvr.pause();
dvr.position();                        // current position (epoch seconds)
await dvr.getChapters();               // the runs: begin/end/outcome each
await dvr.getStatus();                 // TASK_STATUS as of the position
await dvr.getConsole(n);               // last n console lines at the position
await dvr.getTraces(n);                // last n flow traces at the position
await dvr.getTrace(traceId);           // one full trace, begin → end
dvr.ingestLive(msg);                   // feed live monitor events into the tail
dvr.closeEventStream();
```

Run boundaries appear in the recorded stream as `apaevt_log_lifecycle`
events (§5.8). Every recorded event body carries `eventTime` plus `logSeq`,
the per-stream continuum sequence: strictly monotonic across runs, seals, and
engine restarts (it may restart from `1` only after the stream is wiped
with `delete(all=True)`), so it is the global ordering key the live socket lacks —
use it to de-duplicate a backfill against events you already captured live.

### 8.3 Saved log documents (retired)

The legacy wrappers `saveLog`, `listLogs`, `getLog`, `deleteLog` (Python:
`save_log`, `list_logs`, `get_log`, `delete_log`) wrote and read under
`.logs/<projectId>/` via `rrext_store`. On RocketRide 4.0+, `.logs/` is a
system-owned tree (`SYSTEM_TREES`), so `rrext_store` rejects every non-`sys.admin`
call with `.logs/ is system-owned (use its API)`. Use `client.log.*` (`rrext_log`,
§8.1) to read, replay, and delete server-recorded run logs, or store custom JSON
digests under a regular account-store path (`fsWriteJson` / `fs_write_json`)
outside `.logs/`.

**Retention caveat:** the run log is a window (size + age retention: 30 days for every run), not an
archive: the chapters response carries the horizon, `read` flags
`truncatedAtSeq` when a range falls below it, and `delete` can advance it.
For long-term history, copy what you need into your own store — the DVR is
your backfill and crash-recovery source.

---

## 9. Recommended ingestion design for the agents database

1. Open one long-lived WebSocket to `ws://<rocketride-host>:5565/task/service`.
2. Send `auth` with the service-account API key.
3. Send `rrext_monitor` with `token: "*"` and
   `types: ["TASK", "SUMMARY", "FLOW", "OUTPUT", "SSE"]`.
4. For every inbound `event` message, switch on `event` and write to your DB:
   - `apaevt_task` → `pipeline_runs`: insert a row on every `begin` under a
     run id of your own, storing its `controlId` (and its `beginSeq` when it
     carries one): one control can send several `begin`s without a
     `beginSeq` (§5.1). On `end`, update the open row of that `end`'s
     `controlId`: several controls of one `projectId` + `source` can run at
     once. Record `end`'s `reason`:
     `"restart"` from a moved control ends its run without a crash or a stop
     by anyone, and its next request opens a new run with `begin`. A
     `restart` keeps the open row of its `controlId` open: the run goes on
     with a new spec. The `running` snapshot lists the active controls by
     address with their `controlId` (none from a server that predates it):
     it tells you what runs now and which open rows those are.
   - `apaevt_flow` → append to `pipeline_run_traces` keyed by
     `(project_id, source, id /*pipe*/, op, seq)`. Store `trace.data`,
     `trace.result`, `trace.error` as JSONB.
   - `apaevt_sse` → append to `pipeline_run_node_events`.
   - `output` events → append to `pipeline_run_logs`.
5. Correlate runs: there is no global run id, so the run id step 4 assigns
   is the key. The `controlId` on `apaevt_task` is the `token` your own
   `execute` responses return.
6. Reconnect on disconnect; the SDK handles auto-resubscribe of monitors,
   and the next `running` snapshot lists what runs now by address (each
   entry's `id`) with its `controlId`. An open row whose `controlId` the
   snapshot no longer lists ended while you slept. From a server whose rows
   carry no `controlId`, read an open row's address with
   `rrext_get_task_status`, sending its `controlId` as `token`: the reply
   carries both `controlId` and `address` (§6); an open row whose address
   the snapshot no longer lists ended while you slept, and so did one whose
   lookup is refused, since its control is gone or no longer one you
   may watch. An open row whose control is listed may still have ended,
   and begun again, meanwhile, and the recorded run streams (§8) do not
   hold the server's own `end`, `begin` and `restart` of a control (§5.1):
   mark it uncertain.
7. If you need full per-component data flow, ensure pipelines are launched
   with `pipelineTraceLevel: "summary"` (or `"full"` for debugging). Without
   it `apaevt_flow` does not fire.

---

## 10. Things to NOT assume

- There is no built-in dead-letter queue, if your ingester is offline, you
  miss live events for that window. The next `apaevt_task` `running` snapshot
  is your live crash-recovery handle; the recorded run streams (§8) can
  backfill the missed window, except the server-sent `end`, `begin` and
  `restart` of §5.1 (§9 step 6).
- Live events carry no `event_id` or global ordering key. Use the DAP envelope
  `seq` (per-connection monotonic) plus your own ingest timestamp. Recorded
  streams carry `logSeq` (§8.2).
- `apaevt_flow` `trace` is a free-form dict; schema varies by node and trace
  level. Store as JSONB, do not flatten.
- `errors` and `warnings` arrays in `TASK_STATUS` are capped at 1000 entries
  each: you must persist them as they appear or you'll lose older ones on
  long runs.
- Monitor subscriptions are per-connection, not durable server-side. Reconnect
  → resubscribe.
- A monitor or opener connection that fails to consume pushed events within 5 s
  is closed by the server so a backlogged subscriber cannot stall other
  clients; reconnect and resubscribe (the SDKs replay active monitors on
  reconnect automatically). A slow connection can also lose events:
  once 256 events wait for it, a non-critical event (telemetry such as `FLOW`
  or `OUTPUT`) is dropped, the new one or the oldest waiting one to make room
  for a critical one (a `TASK` lifecycle event, a workspace change, or any event
  sent to the connection that opened the run);
  the connection is closed only when all 256 are critical. Read the run log to
  fill gaps when every event matters.
