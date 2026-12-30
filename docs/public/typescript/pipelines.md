---
title: "Run Pipelines (TypeScript SDK)"
sidebar_label: Running Pipelines
description: "Start a pipeline from TypeScript with use(), watch its progress and stop it: the workflow behind the pipeline execution methods."
sidebar_position: 3
---

# Running Pipelines

Start a pipeline, watch its progress, and stop it. Method tables live in the
[API reference](/clients/typescript/reference#pipeline-execution); this page covers
the workflow.

## Start with `use()`

`use()` starts a pipeline from a file (Node only) or an in-memory config and
resolves to an object whose `token` field carries the **control id** — every
data and control call takes it. The task's **address** rides beside it as
`address`.

```typescript
const { token, address } = await client.use({ filepath: './pipeline.pipe', ttl: 3600 });
// token === '=control/1234abcd1234abcd1234abcd1234abcd'   (the control id)
// address === 'acme.docBrain.chat_1'                       (the address)
```

The control id is an opaque, transient handle: the server mints it when it creates
the control, it is valid for the life of that control, and it dies with it — a
`terminate()` ends it, and a `restart()` keeps it. Never persist it (not in
storage, not in a URL); hold it in memory and recover it with `getTaskToken()`
after a reload. The address is `developerId.pipelineId[.source]`: your
organization's developer id, the pipe's `project_id`, and the source component,
each a single dot-free segment. The server derives it; it is a name, not a secret,
and it is the stable identity you log, share and resolve by. Authority comes from
the account on the request: every call carries your `rr_` API key (or your
session), and the server checks on every call that this account owns the control
it names (a control id you do not own is `permission_denied`).

Beyond `filepath`/`pipeline`, the options accept `source`, `threads` (`1`..`64` on an isolated run, which refuses a value outside that range with `TASK_INVALID_ARGUMENT`),
`useExisting`, `args`, `ttl`, `pipelineTraceLevel` (trace verbosity for the
[run log](/clients/typescript/logs)), `name` (a display name for the task),
`appId` (the app the pipeline is run for,
below), and `token`, which overrides the pipeline-id
segment of the address (the pipeline's `project_id`). Pass the pipeline config
**as-is** — do not wrap it in `{ pipeline: ... }`; the client sends it to the
server with no environment values. Nothing fills a `${...}` placeholder: it
is text like any other in its setting (a setting that takes a number refuses it). A secret is a field of the
connection the node names in its config (`"connection": "<name>"`; see
[Connections](/clients/typescript/credentials)), any other value is written in the
node's setting, and a per-request value is a pipeline parameter (`params` on
`submit()` and `send()`). No node holds a key in its settings, so the `.pipe` file
holds none. The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` only for its own connection.
The config's `project_id` is **required**: a spec without one is refused with
`invalid_argument` naming the field.

`use()` resolves once the run has started. A source that runs by itself (a
scan, such as a folder or object-store reader, or a listener) counts as started
when its run already finished cleanly before it was seen running, as a scan of a
small folder does. A request source (webhook, chat, dropper, tools) whose run
finished before it could take data rejects with code `TASK_COMPLETED`, and a run
that failed rejects with its own failure.

**Running a pipeline for an app.** An app that runs its own pipeline passes its
id as `appId`: the full registry name, `developerId.slug` (in an app on the
shell, `useWorkspace().activeAppId`). It is attribution only: the server checks
that the id is well formed (`TASK_INVALID_ARGUMENT` otherwise) and stamps the
run's usage with it, and you pay for the run exactly as without it. The run
lives in the **app's** namespace, so its `address` begins with the app's
developer id and an organization with no developer id of its own can run a
store app's pipeline. A control started for an app is that app's alone:
`useExisting` attaches only inside the same app, and `getTaskToken()` does not
find it, so keep the control id or call `use()` again with the same `appId`.
`submit()` takes `appId` for a spec the same way; a name call ignores it and
lists it in `ignored`.

```typescript
const { token, address } = await client.use({ pipeline, useExisting: true, appId: 'acme.brandy' });
// address === 'acme.<project_id>.<source>'
```

**One run of yours per pipe.** A pipeline you send runs as your own run, on
`@me`, like any other run of yours. The server answers each `use()` with what
already serves that pipe for you:

- **Nothing serves it.** A new run of yours starts. The reply has
  `converged: 'started'` and `reused: false`.
- **Your run of the pipe runs the same pipeline.** It answers as it is, and the
  same control id comes back.
- **Your run of the pipe runs another pipeline.** Unless it is your Play run
  (below), it is restarted in place with the one you sent, and takes this call's `ttl` and `pipelineTraceLevel`. It
  keeps its control id and your monitors, and requests already open finish on
  what they opened on. If you reached that run by name from a published pipe,
  it becomes your own run of the pipeline you sent: a later call by name gets
  it, until it ends and the published version answers again.

In the last two cases the reply has `converged: 'none'` and `reused: true`.
Only your own run is ever changed by what you send: other people's runs of the
same pipe, and the published version, are never touched. An admin of your
organization sees the runs of pipelines you send as they see your published
ones.

"The same pipeline" compares the resolved configuration, the roots, the
parameters, the pipeline's shape and the version of every node it uses. The
name, description, layout, notes, `ttl` and `pipelineTraceLevel` are not
compared, so changing only those restarts nothing.

To run two copies of one spec at once, give the copy its own pipeline id:
either a different `project_id` in the config, or `token`, which does the same
without editing the config:

```typescript
const { address } = await client.use({ filepath: './pipeline.pipe', token: 'runB' });
// address === 'acme.runB.chat_1'
```

**Engines are shared.** Runs of the same pipeline shape and node versions share
one engine, whoever started them; each run is still its own, with its own
control id. A shared engine runs on standard settings: the `threads` and `args`
you pass for a run on it are not applied, and the reply lists them in `ignored`. On a shared
engine your run pays for the CPU its own requests used. A pipeline whose source
drives itself (a scan or a listener) keeps an engine of its own, paid by its
owner.

**Play.** The builder's Play runs your pipeline on an engine of its own, where
the task arguments and thread count apply. While your Play run of a pipe is
live, it answers your other calls for that pipe as it is, except a call by
name that names a version: a `use()` that sends another pipeline gets the Play
run, with `pipeline` in `ignored`. A Play run is
kept while you watch it (a monitor of yours on it) or profile it; once you stop
watching, it ends on its idle ttl.

**Credit and limits.** Every start and restart checks your organization's
credit, whatever started it, and is refused with `OUT_OF_CREDITS` when there is
none left. An organization's plan also sets how many runs it may have active at
once. A call that would start a new run past that limit is refused with
`TASK_ENGINE_UNAVAILABLE`, and the message names the limit; using, restarting
or attaching to a run that is already yours is never refused for it. An idle
run counts until its ttl ends, so `terminate()` a run you are done with. Open
source sets no limit.

The value is one address segment (letters, digits, `_` and `-`); anything else
is refused the way an invalid `project_id` is. It is a name inside your own
namespace, not a credential: the developer id and the owner still come from your
account, and the returned `token` is the control id as always. Terminate a run you
started this way when you are done with it.
`getTaskToken({ projectId, source })` returns the control id of a run for that
pipe and source and starts nothing: it looks through your rungs in order (`@me`
first, then your teams, `@org`, `@public`) for a run, a live one before one
that has just finished (pass `teamId` to look only at that team's deployed
run). After an
override the run's pipeline id is the `token` value, so look it up with
`projectId: 'runB'`; the config's original `project_id` finds the run started
without an override, if any.

**Check `ignored` before trusting the result.** `useExisting` validates and
resolves the submitted pipeline first, then attaches to your run that serves
that `(project_id, source)` as it runs, whatever its configuration, rather than
applying the one you sent: `reused` is `true`, and `ignored` lists `pipeline`
when the running pipeline differs. An attached run keeps its configuration (the
pipeline in this call is not applied, edits included) along with whatever state
it has accumulated. Benchmarks and A/B comparisons are where an unnoticed attach
costs the most. Call `restart()` to apply new configuration to a running task
by its control id: it puts the
pipeline on the same control, so the control id you hold stays valid. Nothing is
started by the restart: when the new configuration needs another engine, the
control's next request starts it (or joins it, when it already runs for another
holder), and requests already open finish on what they
opened on. Until then the control reads stopped and says why: its status carries
`awaitingRequestAfterRestart: true`, and `task` listeners get an `apaevt_task`
`end` with `reason: 'restart'` (see [Watch progress](#watch-progress)). No
environment values go with a restart, as none go with `use()`.

**Why a control id:** the server runs each control on an engine shared by every
pipeline of the same shape. The control id targets `send()`, `sendFiles()`,
`pipe()`, `chat()`, `getTaskStatus()`, and `terminate()` at your control, and
nothing else; the address is what names and resolves the pipe.

The data calls (`send()`, `sendFiles()`, `pipe()`, `chat()`) also take an
address in place of the control id. The open resolves it the way `submit()`
resolves a name (below), starting a rung's publication where it comes first, and answers
with the control id that every later frame of the pipe names. This is how the
webhook door and the chat and dropper apps reach a pipe they know only by name.
The server tells the two apart by form: a control id always starts with
`=control/`, which no address can.

An address may start with a **root** that names one rung: `@me/acme.docBrain`
(your personal deployment, or your own run of a pipeline you sent),
`@public/acme.docBrain` (the store), `@Production/acme.docBrain` (a team of
yours by name, in any case), `=team/<tid>/acme.docBrain` (by id, which
survives a rename) or `@org/acme.docBrain` (your active organization). A
rooted address walks only that rung and never falls
through: nothing serving there is `TASK_NOT_REGISTERED` naming that one rung.
A bare address is resolved rung by rung, in order: `@me`, your teams in team
order, `@org`, `@public`. On each rung, your run there answers as it is (on
`@me`, a pipeline you sent included); if you have none there, that rung's
publication starts one. A later rung is looked at only when an earlier one has
neither, so your `@me` publication starts even while you have a live run on a
team rung. There is no per-call `team` option: write the root instead.

A `:<version>` suffix (`acme.docBrain:12`) asks for that published version,
and a run of that version always answers it: a pipeline you sent (your Play
run included) never answers a call that names a version, and is left as it is
for your calls that name none.

An address without a source (`acme.docBrain`) means the pipe's **default
source**: the `source` of the version the rung publishes, or its one marked
source. If your run of that source is live it answers; if not, the publication
starts it. Another source that is running answers only when you name it
(`acme.docBrain.chat_1`), and the same holds when you monitor or look up a
run by name. A pipe with several sources and no default needs the source
named: several live sources are refused with `TASK_SOURCE_REQUIRED`, which
lists them. A pipeline you sent has no publication and so no default: one live
run of it answers a source-less address, and several need the source named. An API
key scoped to a source other than the default reaches its run only by the
full address: the source-less address means the default, which is outside
the key's scope, and is refused.

## Calls from other systems

A webhook caller that can set a request header (a CI job, script, n8n, or
partner system) authenticates the same way as the SDK: with an `rr_` API key in
the `Authorization` header, never in the URL. Post to `/webhook/<address>` (or
`/task/data/<address>`):

```bash
curl -X POST "https://your-server/webhook/acme.docBrain.parsePDF" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -F "file=@document.pdf"
```

A native provider webhook that cannot add a custom `Authorization` header (such
as Stripe or GitHub, which sign requests with their own secret) needs an HTTPS
relay (or n8n/Zapier) that verifies the provider's signature, adds the
endpoint-scoped key, and forwards the request; the server does not check
provider signatures.

The query string sets the pipeline's public parameters, each value converted
to the type the parameter declares, a repeated key making a list; see
[Parameters](/examples/webhook-pipeline#parameters).

The path takes the whole address grammar, roots included: post to
`/webhook/@Production/acme.billing.webhook_1` for that team's publication only,
or `/webhook/=team/<tid>/acme.billing.webhook_1` for a URL that survives a team
rename (`@` and `=` are legal in a URL path).

For a key that lives in another system, create a **scoped** key on the owner's
account rather than handing over a full one: permissions `['task.data']` and
endpoints `['acme.docBrain.parsePDF']` (or `['acme.docBrain.*']` for every source
of that pipe). The key can then send data to that address and nothing else, and
the owner pays for its calls. A key scoped to exactly one exact address (not a
`.*` pattern) may post to the bare `/webhook`, since the key already names it. A connected client can
read its key's scope from `ConnectResult.endpoints`
([Connection](/clients/typescript/connection)).

## Watch progress

Poll `getTaskStatus(token)` — it returns `completedCount`, `totalCount`,
`completed`, `state`, `exitCode`, and more. A per-call
`{ timeout }` option defaults to 15000 ms; pass `false` to disable the bound.
`completed` turns true only when the run's engine has ended: a source that
ends by itself (a scan) ends it, but a webhook, chat or dropper source keeps
running for its next request and reads `completed` only after it is terminated
or stops on its idle `ttl`. Use this loop for a run that ends by itself; for
the others, read the counts once your own `send()` or `sendFiles()` calls have
resolved:

```typescript
while (true) {
	const status = await client.getTaskStatus(token);
	console.log(`Progress: ${status.completedCount}/${status.totalCount}`);
	if (status.completed) break;
	await new Promise((r) => setTimeout(r, 2000));
}
```

A control a `restart()` moved to another engine also reads `completed`, with
`state` CANCELLED and `status` `'Stopped'`, but nothing of it has run yet:
`status.awaitingRequestAfterRestart` is `true` until its next request starts or
joins the new engine. The field is absent from every other status.

### Events

For push-style progress instead of polling, add a monitor subscription; events
arrive at your [`onEvent` callback](/clients/typescript/configuration#callbacks):

```typescript
await client.addMonitor({ token }, ['summary', 'task']);
// ... later:
await client.removeMonitor({ token }, ['summary', 'task']);
```

The `types` are event **categories**, not event names, and are not case
sensitive:

| Type | Delivers |
| --- | --- |
| `summary` | `apaevt_status_update`: the periodic full task status |
| `task` | `apaevt_task`: start, stop and state changes |
| `flow` | `apaevt_flow`: the per-component trace; only for a run started, or a request sent, with a `pipelineTraceLevel` other than `none` |
| `output` | console output from the task |
| `sse` | `apaevt_sse`: progress messages from nodes, such as an agent's steps |
| `detail` | per-object processing events (`apaevt_status_*`) |

A name the engine does not know, such as an `apaevt_...` event name, is ignored
without an error, so nothing arrives. File upload progress
(`apaevt_status_upload`) is raised by `sendFiles()` itself and reaches your callback
without a subscription. The full list is in
[WebSocket Events](/connect/websocket/observability).

`addMonitor(key, types)` / `removeMonitor(key, types)` are reference-counted —
adding the same key merges types, removing unsubscribes a type only when its count
reaches zero. The `MonitorKey` is `{ token }` for a running task, or
`{ projectId, source, pipeId?, teamId? }` (a team ID addresses that team's deployed
run). The older `setEvents(token, eventTypes, pipeId?)` still works but is
deprecated in favor of the monitor pair.

To keep a list of running pipelines, subscribe the `task` class on every task
(`addMonitor({ token: '*' }, ['task'])`): `apaevt_task` sends a `running`
snapshot, then a `begin` when a control's run begins and an `end` when it
ends (the `TaskEvent` union). Each `begin` and `end` carries `name`,
`projectId`, `source` and `controlId`, the control it is about (the
`TaskEvent` union does not declare `controlId`; read it from the body). Key
the list by `controlId`: several controls of one `projectId` + `source` can
run at once (each person's own run, a team's deployed run), so those
two name a pipeline, not a control. Add the entry on `begin` and drop the one
whose `controlId` an `end` names, whatever its `reason`, if it has one (such
as `'user'`, `'ttl'`, or `'restart'` when a restart moved the control off its
engine: a restart keeps the control id, and the control's next request sends
a `begin` for it). The
`running` snapshot lists each active task by `id` (the control's address)
with `projectId` and `source` and no `controlId`, so its rows cannot be
matched to later events: to bring a list seeded from it up to date, remove
the `task` monitor and add it again, which sends a new snapshot
(`removeMonitor` unsubscribes a type only when its count reaches zero).

## Validate before you run

`validate({ pipeline, source? })` checks a pipeline config server-side without
starting it and returns errors and warnings — cheap insurance before `use()`. Its
`credentials` lists each node that takes a connection and whether the name it gives
finds one you may use; see
[Connections](/clients/typescript/credentials#before-a-run-validation).

## Stop with `terminate()`

`terminate(token)` stops the pipeline and frees server resources. A task started
without `ttl` stops after 15 minutes idle (the server default, 900 s); pass
`ttl: 0` for a task that runs until you terminate it. On RocketRide Cloud, a pipeline
with a custom node that waits for requests goes to sleep after 5 idle minutes,
also with `ttl: 0`, and its next request wakes it; one request may run for an
hour. Its `ttl` still counts: a task idle that long stops and is not woken, so
one with a `ttl` under 5 minutes stops before it would sleep. All this holds
for a node that runs with its whole pipeline: one in a
container of its own ends 60 seconds after its last request, and its pipeline
keeps its `ttl`. Reusing an existing control
with `useExisting: true` keeps that control's original `ttl` — to change an
existing control to `ttl: 0`, call `terminate()` first and start a new one with
`ttl: 0`.

## Discover services

`getServices()` returns lightweight **summaries** of every service the server
supports (plus a deduplicated icon table and the server version). A summary says
what its node needs to run: `credentials` (the type of the connection it runs on,
which its config names, and the `when` under which it takes one) or, for a node
without one, `secrets` (the settings of its own config that hold a secret), so the
list alone tells which nodes need a connection. For a
full definition — the resolved `properties` (every leaf with its stored `path`)
and the `params` descriptors included — fetch one by name with
`getService(name)`, which returns a `ServiceDefinition` and **throws** on failure
(it never resolves to `undefined`).

```typescript
const { services } = await client.getServices();
const needConnection = Object.entries(services).filter(([, s]) => s.credentials);
const ocr = await client.getService('rocketride.ocr'); // throws if unknown
```

## Liveness

`ping(token?)` performs a liveness check and throws on failure; the optional token
scopes the ping to a task.

> Deploying a pipeline so it persists server-side and runs on a schedule is a
> separate surface — see [Deployments](/clients/typescript/deploy).
