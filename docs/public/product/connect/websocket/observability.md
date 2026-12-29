---
title: WebSocket Events
description: "Live RocketRide observability over the engine WebSocket: task lifecycle, periodic status, resource metrics and per-component flow traces."
---

# WebSocket Events

RocketRide exposes runtime observability (task lifecycle, periodic status,
resource metrics, and per-component flow traces) as a **live event stream over
the same [WebSocket](/connect/websocket) the engine already speaks**. You open a
socket, subscribe to the event types you care about, and the engine pushes events
as a run unfolds. There is no external metrics endpoint to scrape: it is **not**
OpenTelemetry, Prometheus, Sentry, or webhooks. The engine does keep a persistent
run-log continuum queryable over this same socket (the `rrext_log` command and its
subcommands; SDK `LogApi`); you can also connect, subscribe, and persist the
events yourself as they arrive.

The [TypeScript](/clients/typescript) and [Python](/clients/python) SDKs frame all
of this for you (`getTaskStatus()`, `onEvent`, `setEvents()` / `add_monitor`), so
you rarely touch the wire directly. This page documents the protocol surface so you
can debug it, build a dashboard, or write your own ingester.

<!-- Maintainers: docs/agents/context/ROCKETRIDE_OBSERVABILITY.md restates this same wire
     protocol (rrext_monitor, the bitmask table, the apaevt_* schemas) because it
     is bundled into .rocketride/docs/ for offline use by AI assistants and cannot
     be reduced to a link. Change the protocol and both files must move together. -->

## Subscribing: `rrext_monitor`

Subscriptions are managed with the `rrext_monitor` [DAP
request](/connect/websocket#requests). The engine keeps a per-connection registry
of which event types you want and which tasks they cover. Send it once the
connection is authenticated (the initial `auth` handshake described on the
[WebSocket](/connect/websocket#connection) page):

```json
{
	"type": "request",
	"seq": 2,
	"command": "rrext_monitor",
	"arguments": {
		"token": "*",
		"types": ["TASK", "SUMMARY", "FLOW", "OUTPUT", "SSE"]
	}
}
```

`token: "*"` subscribes to every task your API token owns: the recommended scope
for an ingestion service. Subscriptions are per-connection and not durable: on
reconnect, resubscribe. If a monitor or opener connection does not consume
pushed events within 5 seconds, the server closes that connection so a slow
subscriber cannot stall other clients; reconnect and resubscribe to resume.
A slow connection can also lose events: once 256 events are waiting for it,
the server drops a non-critical event (telemetry such as `FLOW` or `OUTPUT`),
either the new one or the oldest waiting one to make room for a critical event
(a `TASK` lifecycle event, a workspace change, or any event sent to the
connection that opened the run). It closes the connection only when all 256
waiting events are critical. A client that needs every event can fill the gaps
from the run log (`rrext_log`).

### Event types

`types` accepts case-insensitive `EVENT_TYPE` strings (or the equivalent integer
bitmask, e.g. `36` = `SUMMARY | TASK`):

| String      | Bit  | What you get                                                         |
| ----------- | ---- | -------------------------------------------------------------------- |
| `NONE`      | 0    | Unsubscribe (clears the registry entry)                              |
| `DEBUGGER`  | 1    | DAP debug-protocol passthrough (stopped, threads, …)                 |
| `DETAIL`    | 2    | Real-time per-object processing updates                              |
| `SUMMARY`   | 4    | Periodic full `TASK_STATUS` snapshots, best for dashboards           |
| `OUTPUT`    | 8    | Engine log / output lines                                            |
| `FLOW`      | 16   | Pipeline component flow events (requires a trace level, see below)   |
| `TASK`      | 32   | Lifecycle: `running`, `begin`, `end`, `restart`                      |
| `SSE`       | 64   | Custom node-to-UI messages emitted by nodes via `monitorSSE()`       |
| `DASHBOARD` | 128  | Account events (connections, monitor changes) and the engine map; `task.monitor`, on `*` only |
| `BILLING`   | 256  | Billing ledger events (credits/debits), org-scoped                   |
| `DEPLOY`    | 512  | Deployment-change invalidations (`apaevt_deploy`: pointer, state, schedule, and run mutations), org-scoped — re-fetch on receipt, the body carries identity only |
| `ALL`       | 1023 | Everything above (`OPS` and `MODEL` excluded)                        |
| `OPS`       | 1024 | Engine-level output of a shared engine as `apaevt_ops` (below); `sys.admin` only, on `*` only |
| `MODEL`     | 2048 | Model server events as `apaevt_model`, on a deployment whose server relays them from its model server; `sys.admin` only, on `*` only |

`OPS` and `MODEL` are platform-wide: subscribing either of them on the `*`
wildcard requires `sys.admin` and is otherwise refused with a permission
error, and `OPS` or `MODEL` on any other scope is refused for everyone.
Neither is part of `ALL`: an operator names them. `DASHBOARD` on the `*`
wildcard requires `task.monitor`: it carries the events of your own account
and the engine map of the tasks you may see (see `apaevt_dashboard` below).
`ALL` includes `DASHBOARD`, so a credential without `task.monitor` subscribing
`*` with `ALL` is refused: name the types you want, as in the example above.

`MODEL` is served by a deployment, not by the server itself: the server checks
the subscription and tells the relay the deployment registered for it, which
sends the new subscriber the current state. A server with no such relay
accepts an operator's `MODEL` subscription and sends nothing on it.

### Subscription scope

Replace `token: "*"` to narrow or widen what you receive. A `projectId` +
`source` subscription selects one run by `teamId` and `runKind`:

- With `teamId`, it addresses a DEPLOYED run: a team id (or `=team/<tid>`)
  is that team's run, `=org/<oid>` the org's (its admins only), and your own
  `=user/<uid>` your personal (`@me`) published run. A deployment row's
  `teamId` can be passed back unchanged. `runKind` is ignored.
- Without `teamId`, it addresses your own runs: omitting `runKind` (or
  `"dev"`) selects your run of a pipeline you sent, and `runKind: "deploy"`
  your run of your personal (`@me`) publication.

| Scope                      | Set with                                    | Receives                                       |
| -------------------------- | ------------------------------------------- | ---------------------------------------------- |
| One running control        | `token` (the control id; a restart keeps it) | Events for that control only |
| Your sent run (any restart) | `projectId` + `source`                     | Your own run of that pipeline, as you sent it  |
| Your personal published run | `projectId` + `source` + `runKind: "deploy"` | Your run of your `@me` publication of the pipeline |
| A team's deployed run      | `teamId` + `projectId` + `source`           | That team's deploy run of the pipeline         |
| One pipe within a pipeline | `projectId` + `source` + `pipeId`           | That one pipe                                  |
| All sources in a project   | `projectId` + `source: "*"` (+ `teamId` or `runKind`) | Project-wide within the chosen scope |
| All your tasks             | `token: "*"`                                | Everything your token owns                     |

Without `teamId`, a project/source subscription only ever receives YOUR OWN
runs — another user's run of the same pipeline is watchable only via its
task token.

### Seeded on subscribe

You don't poll for the initial state: subscribing seeds it. Turning on `TASK`
triggers an immediate `apaevt_task` with `action: "running"` listing the active
tasks; turning on `SUMMARY` triggers an immediate `apaevt_status_update` with the
current status (or an empty "not running" placeholder).

### Flow traces need a trace level

`apaevt_flow` events fire only when the task was **started** with a
`pipelineTraceLevel`. If you don't control the executor, flow is silent for that
run. When you start the pipeline (`use()` / `execute`), pass:

| Level            | Captured                          |
| ---------------- | --------------------------------- |
| `none` (default) | No flow traces                    |
| `metadata`       | Component / lane structure only   |
| `summary`        | Structure plus the final answers  |
| `full`           | Every lane write and invoke call  |

`summary` is the practical default: structure, sizes and the final answer
without per-call noise. Lane payloads such as intermediate answers, and invoke
data, need `full`.

## Events

The engine pushes [events](/connect/websocket#events) whose `event` field is the
type discriminator and whose `body` carries the payload. Authoritative type
definitions live in the SDK type modules
(`packages/client-typescript/src/client/types/events.ts`,
`packages/client-python/src/rocketride/types/events.py`, and the matching `task`
modules -- `packages/client-typescript/src/client/types/task.ts` and
`packages/client-python/src/rocketride/types/task.py`).

| Event                  | Subscribe to | Fires on                                          |
| ---------------------- | ------------ | ------------------------------------------------- |
| `apaevt_task`          | `TASK`       | Lifecycle: `running` / `begin` / `end` / `restart`|
| `apaevt_status_update` | `SUMMARY`    | Periodic full `TASK_STATUS` snapshot              |
| `apaevt_flow`          | `FLOW`       | Component entry / exit, per pipe, per op          |
| `output`              | `OUTPUT`     | Engine stdout/stderr-style log lines              |
| `apaevt_sse`           | `SSE`        | Node-emitted custom messages (`monitorSSE()`)     |
| `apaevt_status_upload` | — (SDK-local) | File-upload progress, synthesized by the client SDK during file sends |
| `apaevt_dashboard`     | `DASHBOARD`  | Account events, and the engine map (tasks, engines, pipes, IGlobal sets) |

### `apaevt_task`: lifecycle

`body.action` is one of `running`, `begin`, `end`, or `restart`. `begin` /
`end` / `restart` carry `name`, `projectId`, `source` and `controlId`, the
control the event is about: the server sends one copy per receiving control,
stamped with that control (an engine's `begin` also carries `beginSeq`, the
run's chapter key in the run-log continuum, to a control that keeps a run
log; `end` carries a `reason` when a stop reason exists). One `projectId` +
`source` can have several live controls at once (each person's development
run, a team's deployed run, a control per configuration), so `projectId` +
`source` names a pipeline, not a run. `controlId` names the control, which a
restart keeps, so it does not name one run either: a control's runs follow
one another, each from a `begin` to the next `end` for its `controlId`,
since a control runs nothing between its `end` and its next `begin`.
Identify a run by the `beginSeq` of its `begin` event, the key of its
chapter in the control's run log, when it carries one: the `begin` the
server sends for a control that joined a running engine (below) carries
none. An `end` carries no `beginSeq`; it closes the open run of its
`controlId`. A control's `begin`, `end` and `restart` go out one at a time:
each reaches every subscriber before the next is sent. The `running`
snapshot, sent once when `TASK` is subscribed, lists each active task by
`id` (the control's address) with `projectId`, `source` and `controlId`, so
a list seeded from it keeps up with later events. A server that predates the
row's `controlId` sends none; to bring a list seeded from it up to date,
remove the `TASK` subscription and add it again, which sends a new snapshot.

```json
{ "action": "running", "tasks": [{ "id": "…", "name": "…", "projectId": "…", "source": "…", "controlId": "=control/…", "runKind": "…", "teamId": "…" }] }
{ "action": "begin", "name": "…", "projectId": "…", "source": "…", "beginSeq": 42, "controlId": "=control/…" }
{ "action": "end", "name": "…", "projectId": "…", "source": "…", "reason": "restart", "controlId": "=control/…", "runKind": "dev", "eventTime": 1764500000.5 }
{ "action": "restart", "name": "…", "projectId": "…", "source": "…", "engineKey": "…", "controlId": "=control/…", "runKind": "dev", "eventTime": 1764500000.5 }
```

`reason` on an `end` is the stop's reason (`user`, `ttl`, …), or `restart` in
two cases: a restart released an engine's last hold, or a restart moved a
control off its engine. The server, not an engine, sends a control's `end`
in two cases, because its engine's own `end` would not reach it: a restart
moved the control off its engine, or the control was removed while its run
was going (a terminate, its idle expiry, the connection that launched it
closing, its deployment unpublished), with the removal's reason, while its
engine goes on serving other holders or stops only once the control is
gone. That `end` carries the control's identity (`controlId`, `runKind`,
`eventTime`, and `teamId` / `userId` / `audience` where the control has
them) and no `engineKey` or `logSeq`, so no run log records it. A moved
control runs nothing until its next request, which sends `begin`. A request
that starts the engine gets the engine's own `begin`, sent to every holder.
A control that joins an engine already running for another holder gets one
from the server instead, once: a new control whose start attaches to that
engine, and a control whose engine stopped on its idle timer or crashed once
running, or that a restart moved, and whose request moves its hold onto that
running engine (only that request sends it; concurrent requests of the same
control send no second one). That `begin` carries the control's identity
and the `engineKey` of the engine it joined, and no `beginSeq` or `logSeq`,
so no run log records it. A list of running controls drops the entry whose
`controlId` an `end` names, whatever its reason; another control of the same
`projectId` + `source` keeps running until its own `end`.

A restart that keeps the control on the engine it runs on (its new spec runs
there: only its global settings changed, or nothing the engine runs did)
sends `restart` instead of an `end`: the run goes on, now with the new spec,
so a list of running controls keeps the entry. It is the server's too: it
carries the control's identity and the `engineKey` of the engine it runs on,
and no `logSeq`. A restart of a control whose run had already ended (its
engine stopped, or an earlier restart moved it) sends nothing; its next
request sends `begin`.

### `apaevt_status_update`: full status

`body` is a `TASK_STATUS` snapshot: the same shape the SDKs return from
`getTaskStatus()`. Key groups:

- **Identity / lifecycle:** `name`, `project_id`, `source`, `state`
  (`0` NONE · `1` STARTING · `2` INITIALIZING · `3` RUNNING · `4` STOPPING ·
  `5` COMPLETED · `6` CANCELLED), `completed`, `startTime`, `endTime`.
- **Activity:** `status`, `currentObject`, `currentSize`.
- **Counts:** `totalCount` / `completedCount` / `failedCount`, the matching
  `*Size` fields, `wordsCount` / `wordsSize`.
- **Rates:** `rateCount`, `rateSize` (instantaneous).
- **History:** `errors`, `warnings`, `notes`; `errors` and `warnings` are
  **capped at the last 1000 entries**, so persist them as they arrive or older
  ones are lost on long runs.
- **Termination:** `exitCode`, `exitMessage`.
- **Pipeline flow:** `pipeflow.{totalPipes, byPipe}`, where `byPipe` maps each pipe
  id to its currently-active component stack (a live snapshot of what is running).
- **Resource metrics:** `metrics.{cpu_percent, cpu_memory_mb}` plus
  `peak_*` and `avg_*` variants of each. The `gpu_*` fields are deprecated: the
  server no longer samples the GPU, so the memory fields read 0 and
  `gpu_percent` is `null`.
- **Billing tokens:** `tokens.{cpu_utilization, cpu_memory, gpu_memory, total}`
  (100 tokens = $1).
- **Awaiting its next request:** `awaitingRequestAfterRestart: true`, present
  only on a control a restart moved off its engine. Such a control reads
  stopped (`state` 6, `completed: true`, `status: "Stopped"`,
  `engine.availability: "stopped"`) because nothing of it has run yet; its next
  request starts or joins the engine of its new pipeline. The server sends this
  status to the control's `SUMMARY` monitors when the restart moves it, beside
  the `end` with `reason: "restart"` on `TASK`, and `rrext_get_task_status`
  answers the same body until the next request. Every other status leaves the
  field out.

### `apaevt_flow`: execution trace

The data that lets you reconstruct *why* a pipeline produced what it did: each
component's entry and exit with its lane data and any error.

```ts
{
  id: number,                              // the pipe SLOT (reused by the next request once a binding closes)
  op: "begin" | "enter" | "leave" | "end",
  pipes: string[],                         // current component stack for this pipe
  component?: string,                      // component this op refers to (on "leave", the leaving one) — pair enter/leave by identity, not stack position
  traceId: string,                         // the request tree (never reused; opaque)
  traceLevel?: string,                     // the level this request ran at
  trace: { lane?: string, data?: object, result?: string, error?: string },
  result?: PIPELINE_RESULT,                // on op === "end", level >= summary
  controlId: string,                       // the receiving control
  engineKey: string,                       // the engine that emitted it
  project_id: string,
  source: string
}
```

`trace` is free-form and varies by node and trace level, store it as JSON, don't
flatten it. Group frames by `traceId`, not `id`: a slot serves many requests in
turn. The trace level is per control, so on an engine several controls hold,
each receives flow only for its own requests and at its own level.

Three places name a trace level, and each says something else:

- `traceLevel` on the `run-begin` event: the level the run was started with. It never changes.
- `traceLevel` on an event that carries a `traceId`: the level that one request ran at, its own or else the
  run's. It is left out when the server cannot tell the request: more than five seconds after it closed, or, until
  it is answered, when its engine was started again just before it was sent.
- `traceLevel` of a chapter: the level the run was started with, or a higher one that a request in it was recorded
  at. It rises while the run is live and never falls.

The lifecycle lanes (`open`, `closing`, `close`) are dispatched from the pipe head in
dependency order — `closing`/`close` upstream-first, `open` downstream-first — so their
`enter`/`leave` frames appear as siblings under the head rather than nested per branch.
`enter`/`leave` pairs still balance; pair them by `component` identity, not by nesting
depth. Data-lane writes emitted while a component flushes still nest inside that
component's `closing` frame.

A control node's inline sub-pipeline (for example `tool_pipe`) is dispatched the same way,
but from that control node rather than the pipe head: the sub-pipeline's lifecycle frames
appear as siblings under the control node, once per invocation. To confirm each node runs
its lifecycle exactly once per pass, count `open`/`closing`/`close` `enter` frames per
`component` within one dispatch pass — each appears once (a control node's sub-pipeline
repeats once per invocation, each invocation being its own pass).

### `apaevt_sse`: node-to-UI messages

Nodes call `self.instance.sendSSE(type, **data)` to send custom updates
("thinking", "tool_call", progress, …) to the caller. The body is
`{ pipeId, traceId, traceLevel?, type, data }`, delivered to the control whose request
produced it and to no other; correlate by `traceId`. The schema of `data` is
intentionally open: interpret it per node type.

Agent nodes add `run_id` to the `data` of every event they send. It identifies one
agent run and matches `meta.run_id` in that run's result, so it tells a parent agent
from a worker it calls as a tool: both run inside one request, so their events carry
the same `traceId`, and on one pipe the same `pipeId`. It does not say which run called
which, and it is not an id for the pipeline run. Read how a run ended from its result:
a worker refused after its last status event sends no new event, so that event can
still say `done`.

### `output`: log lines

The engine's DAP `output` events are re-emitted to subscribers. The body carries an
`output` string plus the DAP-standard output fields (`category`, …).

### `apaevt_status_upload`: upload progress

`{ action: "begin" | "write" | "complete" | "error", filepath, bytes_sent?, file_size? }`.
Synthesized locally by the SDK during file sends and delivered to your own event
callback; the engine never emits it on the wire.

### `apaevt_dashboard`: account events and the engine map

Delivered through a `*` subscription that names `DASHBOARD`, to a credential
holding `task.monitor`. The body's `action` says what it is.

**Account events.** Connection lifecycle and monitor changes
(`connection_added`, `connection_removed`, `connection_updated`,
`monitor_changed`), `task_removed` and `task_error`, each sent to the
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

### `apaevt_ops`: engine-level output of a shared engine

On an engine shared across users, the engine-level events (counts, errors,
warnings, downloads, exit codes, plain output, and events for a request tree
that is unknown or was released more than `CONST_BINDING_GRACE_SECONDS`
(5 seconds) ago) belong to no single caller, so no holder receives them. An
event of a tree released within those 5 seconds still reaches its request's
control, with `late: true` in its body. They leave the server as `apaevt_ops` with body
`{ engineKey, kind, ... }`, where `kind` is the original event name, on the
`OPS` type of a `*` subscription (`sys.admin` only). Each holder still
receives the engine's status, projected to its own counts, and the task
lifecycle. On a private engine the same output reaches the owner's controls
as the ordinary events. `apaevt_ops` is live only; no run log records it. See
[where events come from](/connect/websocket#where-events-come-from-the-engines-lines).

## Related commands

Besides `rrext_monitor`, sent the same way over the socket:

| Command                 | Uses                                  | Returns       | Purpose                                          |
| ----------------------- | ------------------------------------- | ------------- | ------------------------------------------------ |
| `rrext_get_task_status` | `token` (the control id)              | `TASK_STATUS` (carries `controlId` and `address`) | Fetch current status synchronously |
| `rrext_get_token`       | `projectId` + `source` (+ `teamId`)   | `{ token, address }` | Resolve a run's control id; starts nothing and finds a control another session started. With `teamId` (a deployment row's `teamId` passed back unchanged: `=team/<tid>`, your own `=user/<uid>`, your organization's `=org/<oid>` or the store's `@public`; or a team id) it looks only on that row's place: that team's run, your personal (`@me`) one, the organization's, or on `@public` only your own run (one a schedule or a run-now started there is found only on a local install, where you and the organization have one id). `projectId` is the pipeline's own id or its full name `developerId.pipelineId`, as the row has it (needed for your run of another publisher's store pipeline). Without it, it walks your rungs in order (`@me`, each of your teams in team order, `@org`, `@public`) and answers with the first run found: on each rung your own run there (on `@me`, a pipeline you sent or your run of your personal publication), else, on `@me`, a team or `@org`, a run with no caller (a schedule or run-now) you may watch. A live run anywhere on the ladder comes before a run that has just finished, and the id may be a deployment's; nothing found is `TASK_NOT_REGISTERED` |
| `execute`               | `{ pipeline, pipelineTraceLevel?, … }`| `{ token, address }` | Start a pipeline; `token` is the control id (transient, never persist it), `address` the stable identity; `pipeline.project_id` is required (`invalid_argument`). Sets the trace level that gates `FLOW` |
| `restart`               | `{ token, projectId, source, pipeline, teamId?, env? }` | `{ token, address, ... }` | Put the pipeline on the same control in place: the same control id comes back in `token`, and `token`-keyed monitors stay; nothing is started, the next request starts the engine the new pipeline needs, or joins it when it already runs (until then the control's status carries `awaitingRequestAfterRestart: true`, and `TASK` listeners get an `end` with `reason: "restart"`). `token`, the control id, is required: a restart without it is refused (`permission_denied`); with only the project and source, read it with `rrext_get_token` first. A run that belongs to a person is restarted with a changed pipeline only by that person (the user, in the run's org); anyone else (a teammate, an org admin, sys.admin) restarts it with the pipeline it runs, compared field by field, or is refused (`permission_denied`). Such a restart keeps the run's own `env` values, threads, args, trace level and ttl: the request's `env`, `threads`, `args`, `pipelineTraceLevel` and `ttl` are ignored, and the reply names the ones it carried in `ignored`. A run with no person (a team, org or public run-now or schedule) is restarted with a change by anyone who may restart it |
| `rrext_engine_stop`     | `{ engineKey, reason? }`              | -             | Stop an engine outright, whoever holds it: `sys.admin`, or the OWNER of an engine whose key carries their owner id (every rung today). Each holder's next request fails with `engine_unavailable` |
| `rrext_log`             | `subcommand: "streams"` + `projectId` + `source` | `{ streams }` | Every run-log continuum of that source you may read, each tagged with `teamId`, `teamName`, `runKind`, `ownerKind` and carrying its `chapters` body — the one subcommand that spans the scopes above |

## Notes

- **No global run id.** There is no `event_id`, but task-built event bodies are
  stamped with `eventTime` and `logSeq` — a per-task sequence, strictly monotonic
  across normal runs, seals, and engine restarts (it may restart from `1` only
  after the stream is wiped with `delete(all=True)`) — and an engine's `apaevt_task` `begin` body
  carries `beginSeq` as the run's chapter key. Give each `begin` a run id of
  your own and close it on the next `end` of its `controlId`: one control can
  send several `begin`s without a `beginSeq`. Order within a task by
  `body.logSeq` (the DAP envelope `seq` is only per-connection monotonic). The
  status and the `end` the server sends for a control a restart moved, the
  `end` it sends for a control removed while its run was going, the `begin`
  it sends for a control that joined a running engine, and its `restart`,
  carry `eventTime` but no `logSeq` (and that `begin` no `beginSeq`): they
  are not part of any run's stream.
- **No dead-letter queue.** If your consumer is offline it misses that window; the
  next `running` snapshot is the live crash-recovery handle. It lists tasks by
  address with their `controlId`: an open run whose `controlId` it no longer
  lists ended in that window. (From a server whose rows carry no `controlId`,
  `rrext_get_task_status`, sent an open run's `controlId` as `token`, returns
  that control's `address` to look for in it.) A task it lists may have ended
  and begun again in that window.
- **Tenant scoped.** You only receive events for tasks started with your own API
  token.

## Related

- [WebSocket](/connect/websocket): the protocol this stream rides on.
- [TypeScript SDK](/clients/typescript) · [Python SDK](/clients/python): clients
  that wrap subscriptions behind `getTaskStatus()`, `onEvent`, and `setEvents()` /
  `add_monitor`.
- [Execution model](/concepts/execution-model): how a run streams once started.
