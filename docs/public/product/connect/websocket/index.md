---
title: WebSocket protocol
description: "The RocketRide engine's native WebSocket protocol: connection, message format, lanes by MIME type, keepalive and timeouts, for debugging or custom clients."
sidebar_label: WebSocket
---

# WebSocket protocol

The RocketRide [engine](/concepts/runtime-engine) speaks a native **WebSocket**
protocol. Every consumer (the [TypeScript](/clients/typescript) and
[Python](/clients/python) SDKs and the [MCP server](/connect/mcp/http)) connects
over this one socket to start pipelines and stream results. You rarely touch it
directly; the SDKs frame the messages for you. This page documents what they
send so you can debug, trace, or build your own client.

## Connection

- **Endpoint:** `ws://<host>:<port>/task/service`. The engine listens on port
  **5565** by default, so a local engine is `ws://localhost:5565/task/service`.
- **Cloud:** managed engines are reached at `https://api.rocketride.ai`; the
  client upgrades to a WebSocket from there. See [Cloud](/operate/cloud).
- **Encoding:** JSON messages framed per the engine protocol (described below).
- **Auth:** the first frame on the socket is an `auth` request carrying your API
  key and the wire protocol you speak
  (`{ "auth": "$ROCKETRIDE_APIKEY", "clientName": "...", "clientVersion": "...", "protocol": 2 }`);
  the SDKs read the key from the `ROCKETRIDE_APIKEY` env var (engine URI from
  `ROCKETRIDE_URI`). If `auth` fails the request errors. Once authenticated, each
  task request carries the `token` returned by `execute` (the SDK's `use()`) in
  its `arguments`: the CONTROL ID, an opaque transient handle valid for the life
  of the control (never persist it; `execute` returns the task's `address` beside
  it).
  Cloud requires a key. The SDKs and the CLI also need one for a local engine;
  an engine started without a key (no `RR_APIKEY`) accepts any non-empty value,
  and only starts that way on `127.0.0.1` or `localhost`.

The default port is applied only when the URI omits one, point the client at a
different host or port to reach a remote or self-hosted engine.

### Protocol version

Compatibility is decided by one number, the wire protocol major. This server
speaks protocol **2**: it advertises `protocol: 2` in `rrext_public_probe`,
and the 2.x SDKs send `protocol: 2` in the `auth` arguments. The spellings on
this page are protocol 2's (camelCase: `pipeId`, `traceId`).

- A login naming a protocol the server does not speak is refused with the
  code `TASK_VERSION_MISMATCH` before its credential is looked at; the
  message names both protocols.
- A login with no `protocol` (the 1.x SDKs) is served as protocol 1: the
  connection adds `pipe_id` beside `pipeId` in data-op responses, SSE events
  and recorded SSE events, and renames an inbound `pipe_id` to `pipeId`.
  Nothing else changes for it. Protocol 1 is temporary and will be switched
  off; a client of your own sends `protocol: 2`.
- **Removed in 4.0:** `PUT /task` and the DAP `launch` command are removed
  (`Unsupported command: launch`) — start runs with `POST /task` or DAP
  `execute` (the SDKs' `use()`). The `publicToken` field is also removed from
  task-list and status payloads.

### Pre-auth probe (`rrext_public_probe`)

Before authenticating, a client may open a public connection and send
`rrext_public_probe`. The response body carries `version`, `protocol` (the
wire protocol major, see [Protocol version](#protocol-version)),
`capabilities`, `features` (server features a client checks before using
them, such as `submit`), `platform`, the public `apps` list,
`stripePublishableKey` (when billing is
configured), `posthogPublishableKey` + `posthogHost` (when product telemetry
is configured; absent means telemetry is off), and `endpoints` — the server's
public addresses:

```json
{ "endpoints": { "api": "origin", "ui": "origin" } }
```

Each value is an absolute URL or the literal `origin`, meaning "the address
you probed me at" (the SDKs substitute it client-side before returning, so
callers always see absolute URLs). The server reads `RR_BACKEND_ORIGIN` /
`RR_FRONTEND_ORIGIN` for the two values; unset means `origin`, correct for
any single-host deployment. They differ only on split deployments — e.g. a
CDN-served UI whose live traffic should connect directly to the API host.

## Message format

The engine protocol is a DAP-style (Debug Adapter Protocol) message exchange.
Every frame is a JSON object with a `type` of `request`, `response`, or `event`,
and a monotonically increasing `seq` used to correlate replies with the requests
that triggered them.

### Requests

The client sends a **request** naming a `command`. Arguments (including the auth
`token`) travel in `arguments`; raw file bytes, when a command carries a
payload, travel in `data` -- but never as an in-JSON value. The SDK strips
`data` out of `arguments`, appends a single `\n` byte after the JSON header,
then the raw bytes, so the frame on the wire is `<json-header>\n<binary-payload>`.

```json
{
	"type": "request",
	"seq": 1,
	"command": "rrext_process",
	"arguments": { "subcommand": "open", "object": "...", "mimeType": "...", "provider": "...", "token": "$TASK_TOKEN" }
}
```

This particular request -- opening a data pipe -- carries a `token` that is
either the control id returned by `execute` or an address. An address resolves
through your rungs the way `submit` does: its live control answers, or a
published pipe that is not running is started. The open's response returns the
control the pipe was opened on, as `controlId` (and its `address`). Every later
request on the pipe (`write`, `close`, ...) carries that control id as its
`token` in `arguments`, never an address, so a frame cannot land on another
control the address resolves to by then. It also carries the `traceId` the
open answered with, beside the `pipeId`: a slot is reused once its pipe ends
(an idle reap included) but a request tree never is, so a frame of a pipe that
has ended is refused instead of reaching the request that took the slot. A late
frame of a pipe the server took back after it sat idle fails with the code
`PIPE_RECLAIMED`, for as long as the server remembers the pipe: the frame did
not run, and what the pipe held (a database transaction, for one) was rolled
back. A frame whose `traceId` names no pipe you opened on the control is refused
with `permission_denied`, and so is a `write_stream` frame once the slot serves
another request. On protocol 1 (1.x SDKs), a frame that names no `traceId` is
checked by its slot alone; protocol-2 connections require `traceId` whenever
the open returned one.

The open may also carry `pipelineTraceLevel` (`none`, `metadata`, `summary` or
`full`): the level the engine binds this pipe at for its whole transaction, open
to close, so its FLOW events follow it even on an engine shared by every caller
of a published pipe. Without it the control's own level applies (`none` on a
published pipe); any other value is refused with `TASK_INVALID_ARGUMENT`. A later
frame cannot change it. For example:

```json
{
	"type": "request",
	"seq": 3,
	"command": "rrext_process",
	"arguments": { "subcommand": "write", "pipeId": 1, "traceId": "...", "token": "$TASK_TOKEN" }
}
```

followed immediately by the `\n` byte and the raw payload bytes -- `data` never
appears in the JSON itself.

Reserved keys such as `_caller` are stripped from client `arguments` on every
data subcommand, and per-call `params` reach the pipeline only for parameters it
declares (undeclared keys are denied by default).

### Responses

The engine answers each request with a **response** that echoes the original
`command` and points back at the request via `request_seq`. `success` tells you
whether the command worked; a successful response carries a `body`.

```json
{
	"type": "response",
	"seq": 2,
	"request_seq": 1,
	"command": "rrext_process",
	"success": true,
	"body": { "pipeId": 1, "traceId": "...", "controlId": "...", "address": "..." }
}
```

On failure, `success` is `false` and the frame carries a `message` plus a
`trace` (`file`, `lineno`) instead of a body. A failure the engine can name
also carries a machine-readable `code`:

```json
{
	"type": "response",
	"seq": 2,
	"request_seq": 1,
	"command": "rrext_process",
	"success": false,
	"message": "Your pipeline is not running",
	"code": "TASK_NOT_REGISTERED",
	"trace": { "file": "task_server.py", "lineno": 722 }
}
```

`message` is written for a person and may be reworded or translated; `code` is
the contract. Classify a failure on `code` and never on the message text.
Absent `code`, the failure has no named class — treat it as unclassified rather
than inferring one from the prose. A code may carry structured fields of its
own beside `message`, so a client never reads them out of the prose:

```json
{
	"type": "response",
	"seq": 4,
	"request_seq": 3,
	"command": "execute",
	"success": false,
	"message": "The pipeline needs a credential for \"llm_openai_1\" (openai: no OpenAI connection called \"OpenAI\" is available to you)",
	"code": "TASK_AUTH_REQUIRED",
	"missing": [
		{
			"node": "llm_openai_1",
			"type": "openai",
			"label": "OpenAI",
			"name": "OpenAI",
			"reason": "name_not_found",
			"text": "no OpenAI connection called \"OpenAI\" is available to you"
		}
	],
	"authUrl": "https://<your RocketRide web address>/..."
}
```

A `TASK_AUTH_REQUIRED` reply lists every node that cannot run on the connection
it names (`"connection": "<name>"` in the node's config, in the pipeline file),
one `missing` entry each: `{ node, type, label, name?, reason, level?, credentialId?, scopes?, text }`.
`authUrl` opens the Agent Connections page (absent on a server with no public web
address). `reason` at the top level is set only when no node is to blame:
`publisher_left`, with an empty `missing`. The reason codes and their fixes are
in the SDK pages' [Error Handling](/clients/python/errors#connection-refusals).

| `code` | Meaning |
| --- | --- |
| `TASK_NOT_REGISTERED` | A project/source (or address) lookup names no live control of yours: never started, terminated, restarted, or the server restarted (the control registry is in-memory and rebuilt at boot). A request that names a CONTROL ID never gets this code: an id that is not yours, or that no longer exists (terminated, or issued before a server restart; a restart keeps it), is `TASK_PERMISSION_DENIED` either way, so the registry is no existence oracle. Recover by resolving the id again (`rrext_get_token`) or starting the pipeline. |
| `TASK_PERMISSION_DENIED` | The address or control id resolved, or would, to something the caller may not reach: a control id that is not yours or no longer exists, a run you hold no permission on (or not the one the request needs), a team root you are not a member of (or, for a key scoped to endpoints, not its own team), another organization's root, an address outside the key's endpoints, a pipeline that is not free (for a key scoped to endpoints), or a `:<version>` you may not run. Asking again does not help until your permissions change. |
| `TASK_AMBIGUOUS` | An unscoped lookup matched several running tasks; retry with a scope. |
| `TASK_COMPLETED` | The task finished before the request could be served. A start (`execute`, a run-now, a scheduled fire) of a source that runs by itself (a scan or a listener) whose run finished cleanly before it was seen running is not refused: it counts as started. A request source that finished before it could take data still gets this code. |
| `TASK_STOPPED` | The task was stopped or cancelled before the request. With `mayHaveRun: true`, its engine ended (a crash, a kill, a stop) while it had the request, or before a later frame of a pipe open on it: the request may have run in part, and the server never sends it again by itself. |
| `TASK_ENGINE_UNAVAILABLE` | No engine took the request, so nothing of it ran; the message says which case and what to do: its engine stopped before it took the request (send it again), an operator stopped its engine (the control is dropped, so a frame on the same pipe is refused: call again by address, which opens a new pipe), the organization is at its limit of active runs (stop one or wait for an idle one to time out, then start again), or the server is stopping and starts no more runs (call again once it is back). With `mayHaveRun: true`, the run was withdrawn (unpublished or disabled, a consent revoked, its publisher gone, its team or organization deleted) while the caller's pipe was open on it, or the server's stop ended the run of a scan or listener source as it started: the message says which, and it may have run in part, so whether to send it again is the caller's call. |
| `OUT_OF_CREDITS` | The org is out of credit, so the task refuses a new pipe; clears when it tops up. |
| `TASK_AUTH_REQUIRED` | One or more nodes cannot run on the connection they name; `missing` lists each, with its reason and sentence. |
| `TASK_PARAM_REJECTED` | The call's `params` name a parameter the pipeline does not expose, or give one a value its setting does not take; nothing ran. `errors` lists each, `{ name, reason }`: the public name the call gave it, and a sentence naming it by that name with the choices, bounds or type it takes (`"linkValidity" must be one of [300, 900, 3600]`), never the setting inside the pipeline or the value sent. |

These codes ride command replies. A task key rejected while the connection is
still being established — on the HTTP request or the WebSocket upgrade — is
answered by the web layer with a generic `400 Bad request` carrying neither a
message nor a code, deliberately, so that a rejected credential reveals nothing
about why it was rejected. A client therefore cannot tell an invalidated task
key from any other bad credential at connect time; the codes above appear only
once a command is in flight.

### Per-connection limits

The server bounds the work one connection can hold at once, so a single client
cannot pipeline unbounded requests or large frames into its memory:

| Lane | At once | Waiting | Applies to |
| --- | --- | --- | --- |
| Work | 64 | 64 | Every request and event not in the lanes below. |
| Large frames | 2 | 4 | Frames of 4 MiB or more; each also takes a work place. |
| Control | 16 | 16 | `terminate` and `rrext_process` with `subcommand: "cancel"`. |

The control lane is separate, so a stop or a pipe cancel is read and run even
while the work lane is full, and never waits behind the work it stops.

A request that arrives while its lane and the lane's waiting places are full is
not queued. It is answered at once with `success: false` and the message
`Too many concurrent requests on connection`, with no `code`; send it again
once earlier requests have been answered. An event (a frame with no `seq` to
answer) over the limits is dropped. If the server falls 16 such error replies
behind on one connection, it closes the connection.

Stream frames (`rrext_write_stream`, below) are not refused when the work lane
is full: they wait for a place, since a dropped frame would fail the whole
streamed write. They have a bound of their own per connection, 1024 waiting
frames and 256 MiB of them. A connection over it is closed with code `1008`
and the reason `Too many queued stream frames on connection`. A client that
keeps the stream's acknowledgement window, as the SDKs do, does not reach it.

### Streamed writes (`rrext_write_stream`)

A server that names `stream` in the `serverFeatures` list of its `auth` response
takes a pipe's data as a **stream of frames**. Most frames are events, which have
no response, so a large payload does not pay one round trip per chunk. The SDKs'
`send()` uses this by itself for a payload it sends through a pipe; `write_streamed()` /
`writeStreamed()` on a pipe does the same for one buffer.

A frame is an event whose fields are in its `body`, followed by the `\n` byte and
the frame's bytes, as a request's payload is:

```json
{
	"type": "event",
	"seq": 7,
	"event": "rrext_write_stream",
	"body": { "token": "$CONTROL_ID", "pipeId": 1, "traceId": "...", "streamSeq": 0 }
}
```

- **`streamSeq`** is the frame's place in the pipe's stream: 0 for the pipe's first
  frame, then 1, 2, ... across every streamed write on that pipe. The server may
  forward frames in any order; the task writes them to the pipeline in `streamSeq`
  order.
- **An acknowledged write** is an ordinary `write` request that also names its
  `streamSeq`. Its response comes once every frame before it has been written to
  the pipeline, so it is the sender's flow control and its word on everything
  sent so far. The SDKs send one after every 32 events, go on sending, and wait
  only while two are unanswered.
- **`streamEnd: true`** on a `write` marks the last frame of one streamed write.
  The last frame is always a `write`, never an event. A lane that takes one value
  per write (`json`, `questions`, `tags`) receives the frames since the previous
  end as one value at that point, at most 250 MB; the byte lanes and `text` receive
  each frame as it comes in order. An ordinary `write` sent after the response
  therefore lands after the streamed one. A sender that learns of the end only
  after its last data ends the streamed write with an empty frame, which a byte
  lane or `text` does not receive.

```json
{
	"type": "request",
	"seq": 40,
	"command": "rrext_process",
	"arguments": { "subcommand": "write", "pipeId": 1, "traceId": "...", "streamSeq": 33, "streamEnd": true, "token": "$CONTROL_ID" }
}
```

**Errors are reported late.** Nothing answers an event, so an error on one
shows on a later acknowledged write:

- A frame the task takes and the pipeline fails on, or a `streamSeq` sent twice,
  fails the stream. That first error is the answer to every acknowledged write
  from then on, and to the pipe's `close`.
- A frame the server refuses before it reaches the task (a wrong `traceId`, a
  pipe that is not yours) is dropped, and its refusal is not kept. The next
  acknowledged write is usually refused for the same reason. When it is not, it
  waits on the frame that never arrived and fails as incomplete, with that
  error and not the original refusal.
- An acknowledged write that waits on a missing frame fails as incomplete once
  30 seconds pass in which the stream does not move. On a byte lane or `text`,
  the frames in order before the gap have already reached the pipeline; the
  failure does not undo them, it keeps the object from being finished. On a lane
  that takes one value per write, the frames of the unfinished value were being
  held for its `streamEnd` and are not written.
- Two limits apply to one pipe, each 250 MB, the size one ordinary write may be,
  and a frame past either fails the stream. One is on the frames waiting their
  turn: those that arrived ahead of a missing one, or faster than the pipeline
  takes them. The other is on the value a `json`, `questions` or `tags` lane is
  putting together. Neither counts the frames being written at that moment, so
  250 MB is not the most memory one pipe can hold.

**A close finishes only a whole stream.** A `close` on a pipe with a frame
missing, or with a streamed write begun and no `streamEnd` frame written, fails,
and the object is failed, not finished: what arrived is part of the object, not
the object. The task can only check the frames it saw: a stream whose every
frame was refused before the task (see above) is one it never knew, and the
`close` is then an ordinary one. A sender that cannot finish a stream sends
`cancel`, then `close` to release the pipe.

**Send the `close` after the last write's answer.** A `close` that arrives while
a write or a stream frame is still being written on the pipe waits for it, for
at most 60 seconds (the pipe idle timeout). Work still running then is
cancelled, the `close` fails with a timeout error, and the pipe is released
only when that work ends. Cancelling is cooperative: after a `cancel` the work
stops at its next node boundary, so a node that is blocked inside its own work
is not interrupted, and the pipe stays held until the node returns. A `close`
that arrives before
a stream's first frame finds no stream: it closes the object as it stands, and
the frames that follow name a pipe that is gone, so the events are dropped and the stream's
acknowledged `write` is refused, since its pipe is no longer open. The SDKs
send a pipe's `close` after its writes for this reason.

### Validation (`rrext_validate`)

Validation accepts a full pipeline or a `{version, component}` payload and
returns the config as submitted, not normalized; a full pipeline gets only its
`version` and resolved `source` added.

`structureOnly: true` in the arguments checks the pipeline's structure, wiring,
settings and the credentials its nodes declare, without looking up the caller's
connections for each node. Use it to check a pipeline that will run under
someone else's connections. It must be a boolean when given; another type is
refused with `TASK_INVALID_ARGUMENT` naming the field `structureOnly`.

A `${ROCKETRIDE_...}` placeholder, like any `${...}`, is ordinary text:
nothing fills it, and its setting takes it as it takes any other text (a setting
that must be a number refuses it). A secret is a field of the connection the
node names (`"connection": "<name>"`), and any other value is written in the
node's setting.

The reply carries `credentials`: one entry per node that takes a connection with
its config as it is, `{ node, type, label, name, status, reason?, message?, level?, connection?, missing? }`,
with `status` `bound` (the name finds an active connection that allows what the
node asks for), `insufficient` (`not_allowed` or `connection_mismatch`),
`unchecked` (`no_keyring`) or `unbound` (any other reason). Validation writes
nothing, needs no project id, and checks a `{version, component}` payload the
same way as a full pipeline. A deprecated setting or choice is reported under
`warnings`.

### Events

The engine pushes **events** that are not replies to any request: this is how
pipeline output streams back. An event names an `event` and carries a `body`;
the client matches it to the task it started.

```json
{ "type": "event", "seq": 7, "event": "apaevt_sse", "body": { "pipeId": 1, "traceId": "...", "type": "...", "data": {} } }
```

The engine can also push a dedicated monitoring stream (task lifecycle, periodic
status snapshots, resource metrics, and per-component flow traces) over this same
socket. See [Observability](/connect/websocket/observability).

### Where events come from: the engine's lines

Each engine process reports to the server in single lines on its standard
output: a `>`, a three-letter tag, then `*`-separated fields, integers in hex.
Clients never see these lines, but their field names carry through to the
events built from them, so they are the vocabulary to read the events by:

| Line | Fields | Becomes |
| --- | --- | --- |
| `>DBG*op*pipeId*componentId*traceId*trace` | `op` (`begin`, `enter`, `leave`, `end`); `pipeId`, the pipe slot; `componentId`, the component (an entry name on `begin`/`end`); `traceId`, the request tree; `trace`, JSON | `apaevt_flow`: `id` (the slot), `op`, `pipes`, `component` (the author's component id), `traceId`, `trace`. Emitted only for a binding whose own trace level asked for it |
| `>SSE*{json}` | `pipeId`, `traceId`, `type`, `data` | `apaevt_sse` with that body |
| `>OBJ`, `>CNT`, `>ERR`, `>WRN`, `>DL`, `>EXIT`, and plain output | no request: engine-level | status, warning and `output` events (see below) |

On the wire a `traceId` is a string (`nodeId.engineId.n`), opaque and never
reused, while a `pipeId` is a slot the next request reuses once a binding
closes: correlate by `traceId`. Every event body a control receives also
carries `controlId`, the receiving control, and `engineKey`, the engine that
emitted it. The exception is what the server says about a control itself
rather than relays from an engine: when a restart moves a control off its
engine, its `apaevt_status_update` and its `apaevt_task` `end` (with
`reason: "restart"`) carry `controlId` and no `engineKey` (see
[Observability](/connect/websocket/observability)).

**Pipe-tagged and engine-level events.** An event with a `traceId` belongs to
the request that produced it: the server delivers it to that request's
control (its monitors and run log) and to no other holder of the engine. An
engine-level line carries no request. On a private engine (one owner) it goes
to the engine's own controls. On an engine shared across users it belongs to
no caller: each holder still receives the status, projected to its own
counts, and the task lifecycle, but counts, errors, warnings, downloads, exit
codes and plain output leave the server as **`apaevt_ops`**, body
`{ engineKey, kind, ... }` (`kind` is the original event name), on the `OPS`
event type (`1 << 10`). Only `sys.admin` may subscribe `OPS`, on the `*`
wildcard only, and `ALL` does not include it.

A request tree is released when its pipe closes. For
`CONST_BINDING_GRACE_SECONDS` (5 seconds) after that, an event of the tree
still goes to that request's control, with `late: true` in its body, so a
consumer waiting for a request's final events reads the request's own stream
and checks `late`. An event whose tree is unknown, or was released longer ago
than the grace period, is delivered like an engine-level line: to the
engine's own controls on a private engine, as `apaevt_ops` on a shared one.

## A session, end to end

A typical run is one request/response/event conversation over a single open
socket, opened with the `auth` handshake above. The SDK methods map onto engine
commands:

1. **Start**: `use()` starts the pipeline (`execute`) and gets back the
   control id in `token` (and the address beside it).
2. **Feed**: `send()` / `pipe()` push input (`rrext_process` / `write`), with
   file bytes in the request's `data` field; `chat()` drives a streaming,
   conversational exchange.
3. **Stream**: the engine emits `event` frames as nodes produce output, so
   responses arrive incrementally rather than in one block (see the
   [Execution model](/concepts/execution-model)).
4. **Stop**: `terminate()` closes the task (`terminate`) and releases its
   resources; closing a data pipe (`rrext_process` / `close`) returns that
   pipe's result.

The pipeline JSON sent over the socket is identical to the JSON you author
visually or by hand, the protocol just transports it.

## MIME type selects the lane

Every write carries a MIME type — the `mimeType` argument of `rrext_process` /
`open`, which the HTTP `/webhook/{address}` route fills in from the
request's `Content-Type` header. That MIME type is **routing, not metadata**: it
picks which lane the body is delivered on.

The choice is made against the pipeline's live wiring, not a fixed table. A
branch is taken only when the MIME type matches **and** some component actually
reads that lane; anything unmatched falls through to the raw/tags lane.

| MIME type | Lane, when a component reads it |
| --- | --- |
| `application/json` | `json` |
| `text/*` | `text` |
| `application/json`, `application/xml`, `application/x-ndjson`, `application/yaml`, `application/*+json`, `application/*+xml`, when nothing reads their own lane or raw (`tags`) | `text` |
| `image/*`, `video/*`, `audio/*` | `image`, `video`, `audio` |
| `application/rocketride-question+json` | `questions`; with no `questions` reader it goes to raw, never `text` |
| `application/rocketlib-tag` | `tags` |
| anything else, or no reader above | raw, delivered on `tags` |

The prefix `lane/<name>` bypasses detection and targets a lane directly.

On the `json` lane the body is one JSON object or one JSON array; a body whose
top level is a bare number, string, boolean or `null` fails the request, as a
body that does not parse does. A body nested deeper than 256 levels (objects
and arrays inside one another) fails the request. A number written without a
fraction or exponent from -9223372036854775808 to 18446744073709551615 (the
64-bit ranges) is kept exactly; one outside them is kept only when a 64-bit
double holds it exactly (it then comes back in floating-point form), and any
other fails the request. A number with a fraction or exponent is a double. Send
identifiers as strings.

On the `text` lane the body is decoded as UTF-8 and delivered as **one** text when
the pipe closes, however many `write` calls carried it. A node such as `question`
makes one question per text, so a webhook body that arrives in two chunks still
makes one question. A body over 8 MiB is not held whole: what has arrived is
written as one text when the limit is crossed, and each later chunk as its own
text. Invalid UTF-8, including a body that ends inside a character, fails the
request.

A text request therefore does its work while its `close` is in flight, and a
`cancel` reaches the request until that close returns. Cancellation is
cooperative: a cancel that arrives while the pipeline is still working on the
text stops it at the next node, and the close fails with `TASK_CANCELLED`;
once the pipeline has taken the whole text, a cancel no longer changes how the
close answers, and it returns its result as usual. A request cancelled before
its close takes no more data (a later `write` fails with `TASK_CANCELLED`) and
the text still held for it is never run. A cancel does not undo work already
dispatched: the text a body over 8 MiB sent on when it crossed the limit has
reached the pipeline.

### When nothing reads the chosen lane

The write still succeeds. The object is accepted, counted as completed and
answered `200 OK`; only `resultTypes` comes back empty, because no component
received the body. Nothing about the response, the HTTP log line or the task
counters distinguishes this from a successful run.

Because that outcome is indistinguishable from success, the engine emits a task
**warning** naming the lane the data went to and the lanes the pipeline reads.
It is a warning rather than an error: a source may legitimately offer several
lanes while a pipeline wires up one, so an unread lane is not by itself a fault
— but *this object reaching nobody* is never what the sender intended, and the
warning is the only signal that separates the two.

Read the warnings from `get_task_status(token)['warnings']`, or subscribe to
`apaevt_status_warning` (see [Observability](/connect/websocket/observability)).

The fallback in the table covers one direction only. `application/json` into a
pipeline that reads `text` and neither `json` nor raw is delivered on `text`.
`text/plain` is never parsed into the `json` lane: with no `text` reader it
falls through to raw, so it reaches a component only if one reads `tags`, and
a pipeline that reads `json` alone receives nothing. There is no single header
that is correct for every pipeline, which is why the endpoint panel offers one
example per lane and preselects the one the running pipeline reads.

## Keepalive & timeouts

The connection is long-lived: a task stays open while it streams. The SDK
clients keep it healthy with WebSocket pings and a periodic `rrext_ping`
command.

| Setting             | Default | Meaning                                                 |
| ------------------- | ------- | ------------------------------------------------------- |
| Ping interval       | 15 s    | How often a ping frame is sent.                         |
| Ping timeout        | 60 s (TypeScript) / 300 s (Python) | No pong within this window → the connection is closed. |
| Socket timeout      | 180 s   | Connection open/close timeout in both SDKs; Python also applies it to sends. |

## Related

- [Observability](/connect/websocket/observability): monitoring events and
  metrics over this socket.
- [MCP](/connect/mcp/http): the engine's built-in MCP server, to build, run and
  observe pipelines.
- [TypeScript SDK](/clients/typescript) · [Python SDK](/clients/python): the
  clients that speak this protocol.
- [Pipeline JSON Reference](/reference/pipeline-reference): the `.pipe` payload shape.
- [Execution model](/concepts/execution-model): how a run streams once started.
