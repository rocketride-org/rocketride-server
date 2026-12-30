---
description: "Agent reference for the RocketRide Python SDK: install, connect, run pipelines, send data, chat, the file store, run logs, deploy and schedules."
---

# RocketRide Client SDK (Python)

A Python SDK for executing RocketRide pipelines using the Debug Adapter Protocol (DAP). This client provides a simplified interface for connecting to RocketRide servers, executing pipelines, managing data transfer operations, and interacting with AI services.

## Features

- **DAP-based communication** for reliable pipeline execution
- **Object-oriented data pipe management** with context manager support
- **Parallel file upload capabilities** with progress events
- **AI chat functionality** with structured JSON responses
- **Event monitoring** for real-time pipeline status
- **Automatic reconnection** with configurable persistence
- **Cloud file store, run-log DVR, deploy/schedule, account, billing, and app publishing APIs**
- **Command-line interface** for pipeline and file-store management

Sections: 1. Install & Configure | 2. Connection & Auth | 3. Pipeline Execution | 4. Sending Data | 5. Chat & Question | 6. Cloud File Store | 7. Templates & Run Logs | 8. Events & Monitoring | 9. Deploy & Schedules | 10. Apps | 11. Account & Billing | 12. Dashboard & Tasks | 13. Database | 14. CLI | 15. Data Types & MIME | 16. Exceptions & Error Handling | 17. Best Practices

## 1. Install & Configure

### Installation

The PyPI `rocketride` can lag the server you work against — when you have
a development server, install its own matching client instead:

```bash
# Install the server-matched client (preferred with a running server).
# The 'latest' filename resolves server-side to the newest wheel.
pip install http://{host}:5565/client/python/rocketride-latest-py3-none-any.whl
```

```bash
# Install from PyPI
pip install rocketride

# Install with development dependencies
pip install rocketride[dev]

# Install with test dependencies
pip install rocketride[test]
```

Requirements: Python 3.10 or higher, a WebSocket connection to a RocketRide DAP server, and a valid API key.

### Uninstalling

```bash
pip uninstall rocketride
```

**Usage:**

```python
from rocketride import RocketRideClient
```

The package includes both the SDK library and a CLI tool.

### Environment Variables

You can configure the client using a `.env` file:

```env
# .env file
ROCKETRIDE_APIKEY=your-api-key-here
ROCKETRIDE_URI=https://api.rocketride.ai
```

The client will automatically parse the `.env` file (in the current working directory) if it exists and use the values as defaults. Values already present in the process environment win over the `.env` file. The priority order is:

1. **Constructor parameters** (highest priority)
2. **Process environment variables**
3. **`.env` file values**
4. **Default values** (lowest priority)

The client automatically reads configuration from the `.env` file, so you typically don't need to pass any parameters:

```python
# Reads ROCKETRIDE_URI and ROCKETRIDE_APIKEY from .env
client = RocketRideClient()
```

You can override `.env` settings by passing parameters directly to the constructor if needed:

```python
# Override for testing or special cases
client = RocketRideClient(uri='https://api.rocketride.ai', auth='your-api-key')
```

The `.env` file is parsed separately and does not modify your system environment variables. The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from it (and from the process environment) only for its own connection: nothing from them is sent with a run.

### Pipeline Settings and Secrets

Nothing fills a `${...}` placeholder: it is text like any other in its setting (a setting that takes a number refuses it). A value reaches a node one of three ways:

- **A secret is a field of the node's connection.** No node holds a key in its settings. A node that needs one names its connection in its config, `"connection": "OpenAI"`; the run finds that name, for the node's type, as the caller's own connection, else their home team's, else the workspace's (§`client.credentials`). A pipeline that writes an `apikey` in a node is refused at validate, start and publish, naming it as a setting the node does not declare.
- **Any other value is written in the node's setting.** That includes a setting the connection narrows, such as an LLM's `model` or Azure Blob Storage's `containers`: the value must be one the connection allows.
- **A per-request value is a pipeline parameter**, passed in `params` on `submit()` or `send()`. A narrowed setting may be one (Qdrant's `collection`): the node refuses a value its connection does not allow. `connection` never is.

A Qdrant node in a pipeline file, naming its connection and a collection the connection allows; the service's server and key are the connection's, kept in the keyring:

```json
{
	"id": "qdrant_1",
	"provider": "rocketride.qdrant",
	"config": { "connection": "Qdrant", "collection": "my_documents" },
	"input": [{ "lane": "documents", "from": "embedding_transformer_1" }]
}
```

## 2. Connection & Auth

### Credentials and the two `.env` pairs

The platform maintains the workspace `.env`; you never construct an auth
flow. Two variable pairs may exist, one per editor-managed connection —
build each client from the pair that matches the verb family:

```python
import os

# Development server — run, validate, iterate (use/send/chat/monitors).
# The constructor reads ROCKETRIDE_URI/ROCKETRIDE_APIKEY itself.
dev = RocketRideClient()

# Deployment target — deploy.*, schedules, publish/submit, build logs.
# Its ABSENCE means no deploy target is configured: stop and ask the user;
# never run lifecycle verbs against the development pair as a guess.
deploy_uri = os.environ.get('ROCKETRIDE_DEPLOY_URI')
if not deploy_uri:
    raise RuntimeError('No deployment target configured - pick one in the editor.')
deploy = RocketRideClient(deploy_uri, os.environ.get('ROCKETRIDE_DEPLOY_APIKEY', ''))
```

A cloud connection's credential is the same persistent key the editor
connects with — usage is identical to a self-hosted key. On
`AuthenticationException`: do not retry or invent a flow; the user
reconnects (or signs in) in the editor, which rewrites `.env`. For headless
automation (CI, external schedulers, daemons), mint a key in Account → Keys
and store it in that system's secret store — never copy `.env` values into
anything long-lived.

### Constructor

```python
RocketRideClient(uri: str = '', auth: str = '', **kwargs)
```

**Parameters:**

- `uri` (str): Server URI (default: `ROCKETRIDE_URI` from env/`.env`, else `https://api.rocketride.ai`). Accepts bare `host:port`, `http(s)://`, or `ws(s)://` forms; non-cloud hosts without a port default to port 5565.
- `auth` (str): API key or access token (default: `ROCKETRIDE_APIKEY` from env/`.env`)
- `on_event` (callable, optional): Handler (plain or async) for server events (see [Events & Monitoring](#8-events--monitoring))
- `on_connected` / `on_disconnected` (callable, optional): Callbacks (plain or async) `on_connected(info: str)` / `on_disconnected(reason: str, has_error: bool)`
- `on_connect_error` (callable, optional): Callback (plain or async) `on_connect_error(message: str)` on each failed connection attempt in persist mode
- `persist` (bool, optional): Enable automatic reconnection (default: False)
- `max_retry_time` (float, optional): **Deprecated** — accepted but ignored. Reconnection uses linear backoff and never gives up (see below).
- `env` (dict, optional): Environment dict to use instead of process env + `.env`, read only for the client's own connection; nothing from it is sent to a run
- `module` (str, optional): Module name for client identification in logs
- `request_timeout` (float, optional): Default timeout in ms for individual requests (default: no timeout)
- `client_name` / `client_version` (str, optional): Display name/version reported to the server at auth time
- `on_protocol_message` / `on_debug_message` (callable, optional): Sync callbacks receiving raw protocol / debug strings for logging
- `on_trace` (callable, optional): Sync callback `on_trace(trace_type: int, message: dict)` observing every typed request/response (`TRACE_REQUEST` = 0, `TRACE_SUCCESS` = 1, `TRACE_ERROR` = 2)

### `async connect(credential: Optional[str] = None, *, timeout: Optional[float] = None) -> ConnectResult`

Establish a connection to the RocketRide server. Optionally pass a `credential` to authenticate; `timeout` bounds the attempt. Internally this wraps the attach + login lifecycle and returns a `ConnectResult` carrying the resolved auth/identity info (most callers can ignore the return value).

**The identity payload is the discovery call** — org, teams, and developer id all arrive on connect; nothing needs a follow-up request. The fields that drive deploy/publish decisions (attribute access, same names on the wire):

- `userId` / `displayName` / `email` — who authenticated
- `devTeam` — the HOME team: the first of `teamOrder`; runs of pipelines you send bill to it
- `teamOrder` — the team ids `@team` resolution walks, first to last (`account.set_team_order()` reorders it)
- `organization` — `None` without an org membership, else: `id`, `name`, `permissions` (ORG-level grants, e.g. `'org.admin'`), `developerId` (the org's publisher slug — first segment of every app id; `None` until the org registers as a developer, always absent on OSS), and `teams` — the user's team MEMBERSHIPS as `{id, name, permissions}` with team-scoped permissions (`'team.admin'`, `'task.control'`, `'task.data'`, `'task.monitor'`, `'task.store'`). There is **no top-level teams list** — memberships live here, under the org.
- `capabilities` — `['oss']` or `['saas']`; `apps` — the user's desktop app entries

### `async disconnect() -> None`

Close the connection to the RocketRide server and stop automatic reconnection. Internally wraps `logout()` + `detach()`.

### Auth / Connection Lifecycle

`connect()`/`disconnect()` are convenience wrappers over two independent concerns: the WebSocket transport (attach/detach) and the DAP auth handshake (login/logout). Use the primitives below when you need to manage them separately: e.g. attach once, then log in and out under different credentials without reopening the socket.

Every login also names the wire protocol the SDK speaks: the auth arguments carry `protocol: 2`, and `get_server_info()` reports the server's own value as `protocol`. That one number decides compatibility; package versions are never compared. A server refuses a login whose `protocol` it does not speak with the error code `TASK_VERSION_MISMATCH` and closes the connection, so `login()`/`connect()` raise `AuthenticationException`. A 1.x SDK sends no `protocol`: the server serves it as protocol 1 and translates the renamed wire fields (`pipe_id` beside `pipeId`) at the connection, until that support is retired.

#### `async attach(uri: Optional[str] = None, *, timeout: Optional[float] = None) -> None`

Open the WebSocket transport without authenticating. If `uri` is provided and differs from the current URI, detaches first; attaching to the same URI is a no-op. `timeout` (seconds) bounds the connect.

#### `async detach() -> None`

Detach from the server: closes the WebSocket and cancels any pending reconnection.

#### `async login(credential: Optional[str] = None, *, uri: Optional[str] = None, timeout: Optional[float] = None) -> ConnectResult`

Authenticate over an attached transport (auto-attaches if not already attached). If `credential` differs from the current one, logs out first (best-effort) before re-authenticating; if already authenticated with the same credential, this is a no-op. Passing `uri` detaches and re-attaches to the new URI first. Returns a `ConnectResult` with the resolved auth/identity info.

#### `async logout() -> None`

Deauthenticate: sends a `deauth` request to the server and clears client-side auth state. The transport stays attached.

#### `def is_attached() -> bool`

`True` when the WebSocket transport is connected, regardless of auth state.

#### `def is_authenticated() -> bool`

`True` when the auth handshake has succeeded on the current connection.

#### `def is_connected() -> bool`

`True` when the client is connected (transport is up). Check before `use()`/`send()` if needed.

#### `def get_account_info() -> Optional[ConnectResult]`

Return the account of the last successful `login()`, as the server last pushed it (a changed name, team or app list), or `None` if not authenticated. `ConnectResult` includes (all optional): `userToken` (durable `rr_` token the SDK reuses for reconnects), `userId`, `displayName`, `email`, `devTeam`, `organization` (with `id`, `name`, `permissions`, `teams`), `apps`, `serverVersion`, and `platformPlan` (`{'appId', 'status', 'plan'}`: the organization's RocketRide plan, `status` `''` and `plan` `None` when it has none; absent on an open-source server, which sells no plans).

#### `def get_apikey() -> Optional[str]`

Return the credential currently in use (after login this may be the durable `rr_` user token the server issued). For debugging only.

#### `def get_connection_info() -> dict`

Return `{'connected': bool, 'transport': 'WebSocket', 'uri': str}` for the current connection.

#### `def set_env(env: Dict[str, str]) -> None`

Replace the client's environment dictionary. From then on its `ROCKETRIDE_APIKEY` is the credential the next `login()` / `connect()` sends when given none, ahead of the client's own `auth`; the server address is not changed (it is read once, when the client is created); nothing from it is sent to a run. A map without the key, such as `set_env({})`, leaves the credential the client holds: its `auth` until a login replaces it, then the credential of its last login or the `userToken` the server answered with, else the process environment's `ROCKETRIDE_APIKEY`. (Note: this is distinct from `client.account.set_env()`, which stores server-side environment layers — see [Account & Billing](#11-account--billing).)

**Example: attach once, log in, run, log out:**

```python
client = RocketRideClient()  # config from .env

await client.attach()
await client.login()  # uses ROCKETRIDE_APIKEY

if client.is_authenticated():
    result = await client.use(filepath='pipeline.pipe')
    await client.send(result['token'], 'hello')

await client.logout()
await client.detach()
```

### Context Manager

```python
async with RocketRideClient() as client:  # connects on entry, disconnects on exit
    result = await client.use(filepath='pipeline.pipe')
    response = await client.send(result['token'], 'Process this text')
```

### Persistent Connection with Auto-Reconnect

```python
async def on_connect_error(error: str) -> None:
    print(f'Connection attempt failed: {error}')


client = RocketRideClient(persist=True, on_connect_error=on_connect_error)
await client.connect()
# ...
await client.disconnect()  # stops reconnection
```

With `persist=True`, a dropped connection reconnects automatically using LINEAR backoff: 0.25s after the first failure, +0.25s per subsequent failure, capped at 15s between attempts — and never gives up on transient failures. If the server REJECTS the credential during a reconnect, the client stops retrying auth (it stays attached and reports via `on_connect_error`). Monitor subscriptions (`add_monitor`) are replayed automatically after a successful reconnect.

### Pre-Auth Server Probe

#### `staticmethod async RocketRideClient.get_server_info(uri: str, timeout: float = None) -> ServerInfoResult`

Probe a server for its capabilities without authenticating. Returns a dict with `version`, `capabilities` (e.g. `['oss']` or `['saas']`), `platform`, `apps` (public apps), optionally `stripePublishableKey`, optionally `posthogPublishableKey` + `posthogHost` (product-telemetry config; absent = telemetry off), and `endpoints` (`{'api': ..., 'ui': ...}` always resolved to absolute URLs).

```python
info = await RocketRideClient.get_server_info('localhost:5565')
```

## 3. Pipeline Execution

### `async use(**kwargs) -> Dict[str, Any]`

Start a RocketRide pipeline for processing data.

> All `use()` parameters are **keyword-only**: pass them by name (e.g. `use(pipeline=...)`), not positionally.

**Parameters:**

- `pipeline` (dict, optional): Flat pipeline configuration dict (`components`, `source`, `project_id` at top level). A dict wrapped as `{'pipeline': {...}}` is automatically unwrapped. `project_id` is REQUIRED: a spec without one is refused with `invalid_argument` (`field: 'project_id'`).
- `filepath` (str, optional): Path to a `.pipe` or JSON/JSON5 file containing pipeline configuration. Files with a top-level `pipeline` key are automatically unwrapped.
- `token` (str, optional): Overrides the pipeline-id segment of the task address (the `project_id` of the spec): the run is addressed `developerId.<token>.source`. One segment of letters, digits, `_` and `-`. Pass a distinct value per instance to run the same pipeline more than once at a time, and terminate what you start. Not a credential, and not what the result's `token` carries: the developer id and the owner still come from your account
- `source` (str, optional): Override the pipeline source (which source component this task runs from)
- `threads` (int, optional): Number of threads for execution, applied on the builder's Play engine of its own (an isolated run), where a value outside `1`..`64` is refused with `TASK_INVALID_ARGUMENT`; on a shared engine it is not applied and is listed in `ignored` (default: None)
- `use_existing` (bool, optional): Validate and resolve the submitted pipeline, then attach to your run already live for this `(project_id, source)` as it runs, whatever its configuration (the result's `reused` flag says it happened; `ignored` lists `pipeline` when it runs another one)
- `args` (List[str], optional): Extra command-line flags for the run's engine process (see the note below), applied on the builder's Play engine of its own; on a shared engine they are not applied and are listed in `ignored`. Not a data channel
- `ttl` (int, optional): Time-to-live in seconds for idle pipelines (server default if not provided; use 0 for no timeout)
- `pipelineTraceLevel` (str, optional): Trace level: `'none'`, `'metadata'`, `'summary'`, or `'full'`. When set to anything other than `'none'`, the run emits flow events (`apaevt_flow`) and records per-object traces, from lane writes to invoke calls; read them with a `'flow'` monitor subscription or the run-log trace calls (the `use()` result has no `_trace` field).
  - `'metadata'` records components, lanes and sizes without payloads.
  - `'summary'` adds JSON sizes, classification counts and the final response.
  - `'full'` adds payloads such as model requests, tool input and output, and answers.
  - A `use()` your running run answers as it is (the same pipeline, or `use_existing=True`) keeps that run's trace level and ignores this one; a `use()` that restarts it in place with another pipeline takes this one.
- `name` (str, optional): Display name for the task. If omitted and `filepath` is given, the file's base name (minus `.pipe`) is used.
- `env` (Dict[str, str], optional): Deprecated and ignored, never sent: a pipeline reads no environment, so a value is typed into the node or comes from the connection the node names. Passing one gives a `FutureWarning` and lists `env` in the result's `ignored`.
- `app_id` (str, optional): The app this pipeline is run for: its registry name `developerId.slug` (sent as `appId`; see "Running a pipeline for an app" below). Omit it outside an app.
- `app` (AppPipeRef, optional): An app's OWN pipe, by reference, in place of `pipeline`/`filepath`: `{'appId', 'pipe', 'version'}` (see "Running an app's own pipe by reference" below). No `token` or `app_id` with it.

#### Running an app's own pipe by reference (`app`)

`use(app=...)`, `submit(app=...)` and `validate(app=...)` name one of the app's deployed `.pipe` files instead of sending a pipeline. The server loads it itself, so the run is verifiably the app's: each node finds the connection the pipe names among the caller's own, their home team's and their workspace's (an app published by another organization asks for consent first), and a body-sent run of the same app never shares its control. The Python client fills nothing: pass all three members.

```python
app = {'appId': 'acme.brandy', 'pipe': 'pipelines/summarize.pipe', 'version': 7}
started = await client.use(app=app, use_existing=True)
answer = await client.submit(app=app, data='Summarize this')
```

- `pipe` is the file's path in the app's deployed source: from the app's own folder (`pipelines/summarize.pipe`), or, for a file an `appManifest.include` brings in from outside it, its path from the workspace root the app was packed from.
- `version` must be a version the server serves you right now (the same check that decides whether the app's bundle loads for you; a subscription app's version needs the subscription). Anything else is refused with one message for a version that is not served to you and one that does not exist.
- Only deployed versions run by reference: the server holds no dev state, so an app's unpublished workspace has no version to name. A dev preview (App Builder) that runs by reference names a deployed version itself, and runs that version's pipe; a `local.<slug>` preview has no registry name and runs its pipes by body only. A call without `appId` or `version` is refused before any request with a `ValueError` that says what to pass.
- The server runs the pipe only when it is one the version recorded at deploy and its bytes are unchanged; otherwise the call is refused (`TASK_INVALID_ARGUMENT`, `field: 'app'`, for a pipe the version did not ship). A version deployed before apps recorded their pipes is refused by reference until it is redeployed; a run that sends its pipeline (`use(pipeline=..., app_id=...)`) keeps working.
- The run is a spec run for the app (`address` in the app's namespace, `appId` in the result), with its own control: `use_existing` attaches only to a by-reference control of that app, never to a body-sent one. `restart()` refuses it (its pipeline is the app's version's): terminate it and `use(app=...)` again.
- `source`, `use_existing`, `ttl`, `threads`, `args` and `pipelineTraceLevel` apply as on any spec call; `token` and `app_id` are refused beside `app`.
- On an OSS server every deployed, built version of the app is servable to every caller (open serving on a single-organization server), so the version check there passes for any built version.

#### Running a pipeline for an app (`app_id`)

Code that runs an app's own pipeline passes the app's id, so the run is attributed to the app. It is attribution only: you pay for the run exactly as without it (your organization, you, your home team). The Python client never adds the id itself, so pass it on every spec call made for an app. (A browser app on the shell gets it added by the TypeScript client the shell hands it.)

```python
started = await client.use(pipeline=pipeline, use_existing=True, app_id='acme.brandy')
```

- The id is the full registry name (`acme.brandy`), never the bare slug. Anything else is refused with `TASK_INVALID_ARGUMENT` (`field: 'appId'`). The grammar is the only check: the server does not look the app up, so there is no permission or subscription to hold for it.
- The spec runs in the **app's** developer namespace: `address` reads `<app developerId>.pipelineId.source`, and the result carries `appId`. An organization that has claimed no developer id can therefore run a store app's pipeline; without `app_id` such a call is refused for the missing developer id.
- A control started for an app is that app's alone. The same spec without `app_id`, or with another app's, is another control (the app never decides the engine: runs of one shape share it), and `use_existing` attaches only inside the same app. Keep the control id (`token`) `use()` returned: `get_task_token()` and a bare address do not find a control started for an app, so recover it with the same `use(..., use_existing=True, app_id=...)`.
- `app_id` is for spec calls. A named pipeline's usage is attributed to its own publication whoever calls it, so `submit(name=..., app_id=...)` ignores the argument and lists `appId` in `ignored`.

A pipeline you send runs as your own run, on `@me`; there is one kind of run. The server answers with what already serves that pipe for you:

- **Nothing serves it:** a new run of yours starts (`converged: 'started'`, `reused: False`).
- **Your run of the pipe runs the same pipeline:** it answers as it is; the same `token` comes back, and its ttl and trace level are unchanged.
- **Your run of the pipe runs another pipeline:** unless it is your Play run (below), it is restarted in place with the one you sent and this call's `ttl` and `pipelineTraceLevel`. It keeps its `token` and your monitors, requests already open finish on the engine they opened on, and the call returns once the run is running again. A run you reached by name from a published pipe becomes your own run of the pipeline you sent: a later call by name gets it until it ends, then the published version answers again.

The last two answer `converged: 'none'`, `reused: True`. Only your own run is ever changed by what you send; other people's runs of the same pipe are never touched. "The same pipeline" compares the resolved configuration, the roots, the parameters, the pipeline's shape and every node's version; the name, description, layout, notes, `ttl` and `pipelineTraceLevel` are not compared. With `use_existing=True` your run is attached as it runs, and the result's `ignored` lists `pipeline` when it runs another pipeline. `restart()` puts a new configuration on a run by its control id. No environment values go with a start: nothing fills a `${...}` placeholder in a pipeline, and a start that still carries a non-empty `env` (this client sends none) gets `env` listed in `ignored`.

**Engines, Play and limits.** Runs of the same pipeline shape and node versions share one engine across callers. A shared engine runs on standard settings: the `threads` and `args` you pass for a run on it are not applied and are listed in `ignored`. On a shared engine your run pays for the CPU its own requests used. A pipeline whose source drives itself (a scan or a listener) keeps an engine of its own, paid by its owner. The builder's Play runs on an engine of its own, where the task arguments and thread count apply; while your Play run of a pipe is live it answers your other calls for that pipe as it is, except a call by name that names a version (a call with another pipeline gets `pipeline` in `ignored`), and it is kept while you monitor or profile it. Every start and restart checks your organization's credit (`OUT_OF_CREDITS` when there is none). A call that would start a new run is refused with `TASK_ENGINE_UNAVAILABLE` when the organization already has as many active runs as its plan allows (the message names the limit; idle runs count until their ttl ends; open source sets no limit). An organization admin sees your runs of pipelines you send as they see your published ones.

**Returns:** Dictionary containing `token` (the CONTROL ID: an opaque transient handle, valid for the life of the control, that `send`/`pipe`/`terminate`/`get_task_status` and the monitor verbs take; never persist it, it dies with the control; a restart keeps the control and its id), `address` (the task address `developerId.pipelineId[.source]`, the stable identity beside the id), `reused`, `converged`, `ignored` and other startup metadata.

**Raises:** `ValueError` (no pipeline/filepath given), `FileNotFoundError` (bad filepath), `RuntimeError` (server refused to start, refused a spec without `project_id`, or returned no control id).

`use()` answers once the run has started. A source that runs by itself (its service declares `sourceKind` `scan` or `listener`, or none, which is a scan) counts as started when its run already completed cleanly before it was seen running, as a scan of a small folder does: `use()` returns as for any start. A request source whose run completed before it could take data raises with code `TASK_COMPLETED`, and a run that failed raises its own failure.

```python
# A document pipeline: webhook source -> parse -> text response
pipeline = {
    'components': [
        {
            'id': 'webhook_1',
            'provider': 'rocketride.webhook',
            'config': {'mode': 'Source', 'type': 'rocketride.webhook'},
        },
        {
            'id': 'parse_1',
            'provider': 'rocketride.parse',
            'config': {},
            'input': [{'lane': 'tags', 'from': 'webhook_1'}],
        },
        {
            'id': 'response_text_1',
            'provider': 'rocketride.response_text',
            'config': {'laneName': 'text'},
            'input': [{'lane': 'text', 'from': 'parse_1'}],
        },
    ],
    'source': 'webhook_1',
    'schema': 2,
    'project_id': '{guid}',  # Replace with your unique GUID
}

result = await client.use(pipeline=pipeline)
print(f'Pipeline started with token: {result["token"]}')
```

#### Runtime engine arguments (`args`)

`args` rides the start request as a plain list of strings and is appended
to the command line of the engine process that runs the task — each entry
becomes one argument (an entry containing spaces is split shell-style).
The arguments configure the run's ENGINE, not your components:

```python
# Verbose component tracing in the run's output feed (applied on an engine of your own):
result = await client.use(pipeline=pipeline, args=['--trace=debugOut'])
# On a shared engine: result['ignored'] includes 'args', and the engine runs on standard settings
```

- Use them for engine runtime flags such as `'--trace=debugOut'`.
- They apply only where the run has an engine of its own, as the builder's Play does. Runs of one shape share an engine on standard settings, so there `args` (and `threads`) are not applied and the result's `ignored` lists them.
- They are **not** a data channel into the pipeline: components never
  receive them as input. Send data with `send()`/`chat()`, configure
  components in the pipeline config itself, and pass per-request values
  as pipeline parameters (`params`).
- They apply at task start only — attaching to an already-running task
  (`use_existing=True`) leaves the running process's arguments unchanged.

### `async submit(*, name=None, pipeline=None, filepath=None, source=None, params=None, data=None, objinfo=None, mimetype=None, on_sse=None, threads=None, args=None, ttl=None, pipeline_trace_level=None) -> SUBMIT_RESULT`

One request through a named or inline pipeline: `use()` plus one `send()`, sharing one resolver. Pass exactly one of `name`, `pipeline`, `filepath` or `app` (an app's own pipe by reference, as on `use()`). `app_id` names the app a spec is run for, as on `use()` (spec calls only; a name call lists `appId` in `ignored`).

- **`name`** is the address `[<root>/]developerId.pipelineId[.source]`. A bare address is resolved rung by rung, in order: `@me` (your run of a pipeline you sent, or of your personal deployment; a name never starts a pipeline you sent), each team in your team order (a key scoped to endpoints uses its own team), your active organization's `@org`, then `@public`. On each rung your run there answers as it is, else that rung's publication starts one, before any later rung is looked at: your `@me` publication starts even while you have a live run on a team rung. A rooted address walks only its root's rung and never falls through: `@me/acme.docBrain`, `@public/...`, `@Production/...` (a team by name, any case) or `=team/<tid>/...` (by id; a scoped key's frozen team refuses any other), and `@org/...` or `=org/<oid>/...` (your active organization only); nothing there is `TASK_NOT_REGISTERED` naming that one rung. `=user/<uid>/...` is refused, and `@team/...` and `@user/...` are retired. A `:<version>` suffix (`acme.docBrain:12`) runs that registry version on the rung that answers (a pipeline you sent, your Play run included, never answers a call that names a version, and is left as it is for your calls that name none): the rung's published version is an ordinary call, any other version needs `task.control` on that rung (an org admin on `@org`), and `@public` serves only `ready` versions; a version whose deploy failed is `TASK_NOT_REGISTERED` on every rung; a pinned run is a control of its own. The per-call `team` option is gone: write the root instead. A rung's publication starts from its artifact. An address without a source (`acme.docBrain`) means the pipe's default source (the `source` of the version the rung publishes, or its one marked source): your live run of that source answers, or the publication starts it; another live source answers only by its full address, for every call that takes a name, monitoring included. A pipe with several sources and no default needs the source named (`TASK_SOURCE_REQUIRED` lists the live ones); so do several of your own live runs of a pipeline you sent, which has no publication and so no default. On a team rung, a pipe whose source runs on its own (a listener or a scan, not a webhook or other request source) is started by name only for a caller holding `task.control` on that team; with `task.data` alone the call is refused. A request source starts on `task.data`. `ttl` is ignored on a name call, and so are `threads` and `args` on a shared engine; each is listed in `ignored`.
- **`pipeline` / `filepath`** run as your own run on `@me`, by the rules of `use()`. `project_id` is REQUIRED (`invalid_argument`, `field: 'project_id'`). Your run of the pipe answers as it is for the same pipeline, and is restarted in place (same `token`) for another, except your Play run, which answers as it runs (`converged: 'none'` either way); with nothing serving you a new run starts (`converged: 'started'`). Only your own run is ever changed. On a shared engine `threads` and `args` are not applied and are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply.
- Data up to `SUBMIT_INLINE_MAX` (1 MiB) travels inline in the one request; larger data streams through a pipe on the control the server answered with (a call with `on_sse` goes inline to a server whose login answer names `process` in `serverFeatures`; to any other it streams). Same result either way.
- No timeout of its own, on either side: the request runs until the pipeline answers or fails (a request timeout configured on the client still applies, as your own bound). To stop a request, stream it through your own `pipe()` and call `cancel()` on it. The pipeline stays up afterwards and expires on its idle ttl.
- **Paid pipes (SaaS).** On the hosted deployment, a published pipe whose store listing is `subscription` or `paywall` serves another org only while that org holds an active (or trialing) subscription to it; an OSS server has no store billing and serves every publication to every org. Without one, `submit` and a pipe's `open()` (from `send` or `pipe`) raise with a `PipeException` whose `code` is `SUBSCRIPTION_REQUIRED`, and a standalone `tool` call raise with an error whose message names the subscription, before anything runs; the HTTP endpoints (`/webhook`, `/task/data`) answer `400` with the code at `error.code` (a form of which only some parts were refused answers `200`, with the code at `data.objects.<name>.error.code`); the message names the plan and the catalog URL to subscribe at. The publisher's own org, a pipeline you sent and your own `@me` rung are never asked; a `free` pipe never is. A key scoped to endpoints is refused on every pipe that is not free (`permission_denied`, the message names the account key it needs): call a paid pipe with your own account key.

Returns the pipe close body plus the stamps `token` (the control id that answered: opaque, transient, valid for the life of the control; never persist it), `address` (the address that answered), `resolved` (`'@me'`, `'@team'`, `'@org'`, `'@public'`; a pipeline you sent answers on `'@me'`), `team` (on `@team`), `version` (not on a pipeline you sent), `engineKey`, `converged` (`'none'`, `'started'`) and `ignored` (what a name call passed that the server did not apply: `threads` and `args` on a shared engine, `env`, `ttl`, `appId`; on a spec call, `threads` and `args` on a shared engine, and `pipeline` when your Play run answered).

```python
result = await client.submit(name='acme.docBrain', data='What is in this file?')
print(result['resolved'], result.get('answers'))

# The zero-publish loop: your own run of a local spec (an edited file restarts it in place)
result = await client.submit(filepath='docBrain.pipe', data=b'...')
```

### `async terminate(token: str) -> None`

Terminate a running pipeline. `token` is the control id; the control is removed at once and its id is dead afterwards. Termination is immediate and final. When no other control holds the pipeline's engine, the server stops the engine at once: it signals the engine process to stop and kills it if it has not exited within 5 seconds. Nothing waits for items in flight, and an object still open on the control (an upload, for example) can no longer be written or closed. When other controls hold the same engine, only this control goes and the engine keeps serving them. Start a new pipeline for further processing.

### `async restart(*, project_id: str, source: str, pipeline: PipelineConfig, token: Optional[str] = None, team_id: str = '') -> None`

Restart a running pipeline with a new configuration: the server puts it on the control `token` names IN PLACE, in one round-trip. **A restart keeps the control and its id**: keep sending to the id you hold and keep your monitors. Nothing is started by the restart: when the new configuration needs another engine, the control's next request starts it, or joins it when another holder already runs it (until then the control reads stopped), and requests already open finish on what they opened on. A control the restart moves off its engine says so twice: its status reads stopped with `awaitingRequestAfterRestart: True` (see `get_task_status()`), and listeners of the `task` event class get an `apaevt_task` `end` with `reason: 'restart'`; its next request sends `begin`: the engine's own when it starts the engine, and one the server sends for the control, once, when it joins an engine already running (that one carries no `beginSeq`). A restart that is refused leaves the control as it was. The IDEs' Restart action is this call (Play is `use()`). All arguments are keyword-only. `token` (the existing control id) is optional in the signature, as it was in SDK 1.x, and required to run: a call without one raises `ValueError` before anything is sent, so resolve it with `get_task_token()` first when you hold only project/source. Pass `team_id` to address the team's DEPLOYED run (omit for your own run of a pipeline you sent). Raises `RuntimeError` on failure (a foreign `token` is `permission_denied`).

No environment values go with a restart, as none go with `use()`. Returns `None`: the control keeps its id.

```python
token = await client.get_task_token(project_id='my-project', source='webhook_1')  # a control another session started
await client.restart(project_id='my-project', source='webhook_1', pipeline=updated_pipeline, token=token)
await client.send(token, 'next request')  # the same id; this request starts the new engine if one is needed
```

### `async get_task_status(token: str) -> TASK_STATUS`

Get the current status of a running pipeline. `token` is the control id. Returns a dict with `state` and `controlId`, plus progress, error, timing, and performance fields when available. `state` is an int, a `TASK_STATE` value (`from rocketride import TASK_STATE`): `0` NONE, `1` STARTING, `2` INITIALIZING, `3` RUNNING, `4` STOPPING, `5` COMPLETED, `6` CANCELLED. A run ends in COMPLETED when its engine exits cleanly, and in CANCELLED when it is stopped or fails (`exitCode`, `exitMessage` and `status` say which). Compare with the enum's value (`status['state'] == TASK_STATE.RUNNING.value`), or read `completed`, which turns true once the run ends.

A control a `restart()` moved off its engine reads stopped until its next request: `state` CANCELLED, `completed` true, `status` `'Stopped'`, `engine.availability` `'stopped'`, and `awaitingRequestAfterRestart: True`, which tells it apart from a run that ended. The field is absent from every other status, so read it with `status.get('awaitingRequestAfterRestart')`; the `TASK_STATUS` model defaults it to `None` and leaves it out of `model_dump()` while it is `None`. The same body reaches `summary` monitors as an `apaevt_status_update` when the restart moves the control.

### `async get_task_token(project_id: str, source: str, *, team_id: str = '') -> str`

Resolve a running task's control id from its project ID and source component. The control id is what `terminate()`, `restart()`, `send()` and the status verbs take. Use it to find a control another session started (the id `use()` or `submit()` gave you stays valid across a restart). **Raises** when there is no such run, and when there is one you may not see: the server resolves the run and checks `task.monitor` through one path, so a missing run and a refused one both come back as an error rather than as a value. There is no "not found" return to read -- a successful answer always carries the control id.

The scope IS the kind: pass `team_id` to resolve the team's DEPLOYED run. Omit it and you get the first run that answers: your own run of a pipeline you sent, your own deployment's, your teams' in team order, your organization's, then yours on the store; on your own place, a team's and the organization's, a scheduled run you may watch answers when you have none there. So without it the id may be a deployment's: check before you stop it. `project_id` is the pipeline's own id, or its full name `developerId.pipelineId` as a deployment row has it; your run of another publisher's store pipeline is found by the full name only. A deployment row's `teamId` is passed back unchanged: a team's (`=team/<id>`), your own (`=user/<id>`), your organization's (`=org/<id>`) or the store's (`@public`) finds the run on that place and no other (on the store's, your own run; one a schedule or a run-now started there is found only on a local install, where you and the organization have one id).

### `async get_task_pipeline(token: str) -> dict | None`

Retrieve the pipeline for a running task, exactly as stored on the task. **Raises** when there is no such task, and when there is one you may not see, for the reason above. `None` means something else: the control carries no pipeline, which is a control's state rather than a lookup failure. A run that serves through a publication runs its publisher's pipeline, and only the publisher's organization reads it: for your run of another organization's published agent the call is refused (the server's `PermissionError`), and the `rrext_get_tasks` row of that run carries `pipeline: None`.

### `async interfaces(address: str) -> dict`

What the publication that answers `address` offers a front end: its callable nodes by address and catalog `classType`. ONE pure read — no engine is started, no hold is taken, nothing is billed. The address resolves the way `submit()` resolves a name (your `@me` publication, your teams in team order, the publisher's `@public` one; a rooted address such as `@Production/acme.docBrain` reads only that rung); the pinned version's spec is projected server-side and never leaves the server. Sources sit under their own address (`acme.docBrain.chat`), every other node under the pipe address (`acme.docBrain`, the default source). Filter with plain equality on the classType word (`chat`, `dropper`, `database`), then call the node with `tool(address=..., node_id=..., tool=...)` — a standalone tool call starts a dormant engine. Your own live run of a pipeline you sent (Play in the Builder, or a `use()`) answers first on `me`, with the spec it runs and `'version': None`; nothing has to be running on any rung. When a team's publication or run answers, `teamId` is the team as a deployment row names it (`=team/<id>`, passed back unchanged) and `handle` is the name to show you (`@Development`). Raises `RuntimeError` (`TASK_NOT_REGISTERED`) when no rung serves you.

```python
answer = await client.interfaces('acme.docBrain')
# databases: [{'nodeId': 'db_main', 'name': 'Ops DB'}]
databases = answer['interfaces'].get('acme.docBrain', {}).get('database', [])
dialect = await client.tool(address='acme.docBrain', node_id=databases[0]['nodeId'], tool='dialect')
```

The answer also carries `parameters`: the pipeline's per-call parameters as a caller sees them, in the publisher's order. Each is `{'name', 'default', 'type'?, 'title'?, 'description'?, 'enum'?, 'minimum'?, 'maximum'?, 'items'?}`: `name` is the key a call sets in `params`, `default` is what a call gets when it omits it (the publisher's configured value, else the node's default), and `items` (`{'type'}`) is the item type of a list parameter whose items are single values. The node and field behind a name are not told.

```python
parameters = (await client.interfaces('acme.docBrain')).get('parameters', [])
# [{'name': 'maxEdge', 'default': 1024, 'type': 'integer', 'minimum': 256, 'maximum': 4096, 'description': 'Largest input edge'}]
```

It also carries `sources`: what each source IS, by the source's own address, from its service's declaration (the classType words cannot tell a Telegram bot from the local file system; both carry `source` alone). Each is `{'nodeId', 'name', 'title', 'kind', 'entry', 'lanes'}`: `kind` is the service's `sourceKind` (`request`: every unit arrives as a caller's request; `listener`: it listens on an outside channel; `scan`: it reads a store on its own; a service that declares none is a scan), `entry` is `tool` for a source that hosts tools or is one, else `data`, and `lanes` are the lanes it declares on `_source`. Only a `request` source is sent to.

```python
sources = (await client.interfaces('acme.docBrain')).get('sources', {})
# {'acme.docBrain.chat': {'nodeId': 'chat', 'name': 'chat', 'title': 'Chat', 'kind': 'request', 'entry': 'data', 'lanes': ['questions']}}
```

### `async validate(pipeline: Optional[PipelineConfig] = None, *, source: Optional[str] = None, app: Optional[AppPipeRef] = None, app_id: Optional[str] = None, structure_only: bool = False) -> VALIDATION_RESULT`

Pass exactly one of `pipeline` or `app` (an app's own pipe by reference, loaded as `use(app=...)` loads it). `app_id` (optional, `developerId.slug`, sent as `appId`) names the app the pipeline is run for, as on `use()`. Pass `structure_only=True` to validate structure, wiring, config, and static credential declarations without looking up any connection (no `credentials` in the answer), for CI and pre-flight checks against engines with empty keyrings.

Validate a pipeline configuration server-side without starting it. It checks what `use()` checks (structure, required fields, component references), then checks a whole pipeline against the services it names: each provider is a service on the engine, each control entry sits on the node being called, and each input's lane is one its upstream node produces and its node takes. A node with no lanes, such as a tool, is not checked for the lanes it takes, and a `"*"` in a node's lanes matches any lane. `use()` does not make those last checks, so a pipeline with a wiring error can still start, then fail or lose data. Source resolution follows the same logic as `use()`: the explicit `source` parameter, else the `source` field in the config, else the single component whose `config.mode` is `'Source'`, else, with none marked, the single source node whose schema has no `mode` (`telegram`, `filestore_source`; its schema refuses `hideForm` and `mode`, so give it only `type`, and name it in `source` when the pipeline has more than one start). Returns a validation result containing errors and warnings; raises `RuntimeError` on a validation failure. A deprecated setting or choice in use is a warning (`<Title> is deprecated`), never an error. `credentials` holds one entry per node that takes a connection with this config: `{node, type, label, name, status, reason?, message?, level?, connection?, missing?}`, `status` `bound` (found, active, allows the node's values), `unbound`, `insufficient` (`not_allowed`, `connection_mismatch`) or `unchecked` (`no_keyring`), with the `reason` and sentence of a refused start (§Error Handling). With `app`, the pipe is the publisher's: the result holds only `errors` and `warnings`, no `credentials`, and each credential error names only its component (`<component>: its credentials declaration is not valid for this caller`). Validation writes nothing, needs no project id, checks the single-component form the same way, and never reports consent.

`pipeline` also accepts the single-component form `{'version': ..., 'component': {...}}` — the shape a node editor sends when it validates one component on save. That payload is passed through unwrapped so the engine's single-component validator runs. It checks the component's provider but skips the control and lane checks, which need the whole pipeline.

```python
result = await client.validate(pipeline, source='webhook_1')
```

A whole pipeline without its format marker (`"schema": 2` at its root: a number with an integer value of at least 2, so `2.0` is the same marker; a fraction, a number below 2, a boolean, a string and `null` do not count) is refused: the call fails with `This pipeline was saved without its format marker: add "schema": 2 to the pipeline`. Nothing converts a pipeline saved in the old node-config format any more; the single-component form carries no marker.

### `async get_services() -> SERVICES_RESPONSE`

Retrieve all service (component/connector) summaries from the server. Returns a dict with `services` (logical type -> summary), `icons` (icon id -> raw SVG, deduplicated; each summary's `icon` field indexes into it), and `version`. A summary carries no configuration schema. On a node that takes a connection it carries `credentials` (`SERVICE_CREDENTIALS`, `{type, label?, scopes?, when?}`): `scopes` names the node's settings a connection may narrow, and `when` (`{'authType': ['connection']}`) the config under which the node takes one at all. So the list alone answers which nodes need a connection, and of which type. `secrets` (`[{path, title, required}]`) names a setting of a node's own config marked secret, on a node that declares one (a node RocketRide ships declares none: its secrets are its connection's). In a full definition a property may carry `deprecated: True` (`SERVICE_PROPERTY`): it still works where it is used, but is never offered and never a default. A node's full definition is requested singly with `get_service()`.

### `async get_service(service: str) -> SERVICE_DEFINITION`

Retrieve one service's FULL definition by name (e.g. `'rocketride.ocr'`, `'rocketride.parse'`, `'rocketride.chat'`) including the configuration schema sections. Raises `ValueError` for an empty name and `RuntimeError` for an unknown service.

```python
services = await client.get_services()
ocr = await client.get_service('rocketride.ocr')
```

### `async tool(*, token: str, tool: str, node_id: str = '', input: dict = None, timeout: float = None) -> Any`

Invoke a `@tool_function` exposed by a pipeline node, bypassing the chat/question flow. When `node_id` is empty the call broadcasts to all tool-lane nodes and the first node owning the tool handles it. Returns the tool's return value (typically a dict); raises `RuntimeError` when no node handles the tool. (The [Database](#13-database) namespace is built on this.)

```python
rows = await client.tool(token=token, tool='search', input={'query': 'invoices'})
```

### `async ping(token: str = None) -> None`

Test connectivity to the RocketRide server. Raises `RuntimeError` if the server does not respond. Time the call to measure round-trip latency.

## 4. Sending Data

### `async send(token: str, data: Union[str, bytes], objinfo: Dict[str, Any] = None, mimetype: str = None, on_sse=None, params: Dict[str, Any] = None) -> Dict[str, Any]`

Send data directly to a pipeline. `token` is the control id, or an address (`[<root>/]developerId.pipelineId[.source]`, a root such as `@Production/` naming one rung) that the open resolves the way `submit()` resolves a name, rung by rung (your run on a rung, else that rung's publication started); the pipe's later frames name the control id the open answered with. `data` is str or bytes; `objinfo` is optional metadata (e.g. `{'name': 'data.txt'}`); `mimetype` overrides the default, which is `text/plain` for a str and `application/octet-stream` for bytes; `on_sse` streams SSE events for this call (see [Streaming Callback](#streaming-callback-on_sse)). Returns the processing result dict. Raises `ValueError` (data is not str/bytes) or `PipeException` (the underlying pipe open/write/close failed).

**Important:** Use this method with pipelines that have `webhook` or `dropper` as the source component. For chat/Q&A systems, use `chat()` instead with a `chat` source component.

### `async send_files(files: List, token: str, max_concurrent: int = 5) -> List[Dict[str, Any]]`

Upload multiple files in parallel, at most `max_concurrent` at once (default 5; a positive integer, or `ValueError`). Each entry can be a file path `'report.pdf'`, a tuple `(filepath, objinfo)`, or `(filepath, objinfo, mimetype)`. MIME types are auto-detected from the extension when not given; `objinfo` defaults to `{'name': <basename>}`.

Returns a list of upload result dictionaries (one per file, in input order) — see [Upload Result](#upload-result). Raises `ValueError` (empty list, missing file, bad entry shape, missing token) or `RuntimeError` (no API key configured). Per-file failures do NOT raise — they come back as result entries with `action: 'error'`.

```python
files = ['doc1.pdf', 'data.csv', ('report.docx', {'department': 'finance'})]
results = await client.send_files(files, token)

for result in results:
    if result['action'] == 'complete':
        print(f'OK {result["filepath"]}: {result["upload_time"]:.2f}s')
    else:
        print(f'FAILED {result["filepath"]}: {result["error"]}')
```

**Note:** Upload progress events are sent through the event system as `apaevt_status_upload` events (`open`, `write`, `close`, `complete`, `error` actions).

### `async pipe(token: str, objinfo: Dict[str, Any] = None, mime_type: str = None, provider: str = None, on_sse=None, params: Dict[str, Any] = None, pipeline_trace_level: Optional[PipelineTraceLevel] = None) -> DataPipe`

Create a streaming data pipe for sending large datasets in chunks. `token` takes a control id or an address (bare or rooted), as for `send()`. `mime_type` defaults to `application/octet-stream`; `on_sse` scopes an SSE callback to this pipe. `pipeline_trace_level` (`'none'`, `'metadata'`, `'summary'` or `'full'`) is the trace level of the pipe's transaction: it rides the open and the engine binds the pipe at it, so its FLOW events follow it even on an engine shared by every caller of a published pipeline; None uses the control's own level (`none` on a published pipeline). Returns a `DataPipe` instance (not yet opened).

### DataPipe

Created via `client.pipe()`. Properties: `is_opened` (bool), `pipe_id` (the server-assigned SLOT after open; reused across bindings), `trace_id` (str, the request tree the pipe started, `nodeId.engineId.n`; never reused, opaque; what every event of the request carries).

- `async open() -> DataPipe` — open the pipe for data transmission; must be called before any `write()`. Raises `RuntimeError` if already opened, `PipeException` if the server rejects the open (common causes: the pipeline is not running, the source is not `chat`/`webhook`/`dropper`, or the MIME type does not match a source lane).
- `async write(buffer: bytes) -> None` — write a chunk. `buffer` must be `bytes` (`ValueError` otherwise); raises `RuntimeError` if the pipe is not open, `PipeException` on server-side write failure.
- `async write_streamed(buffer: bytes) -> None` — write one buffer as a stream of frames (`rrext_write_stream` events, an acknowledged `write` per window of 32, the last frame a `write` with `streamEnd`). One call is one write to the pipeline. Only for a server that names `stream` in `serverFeatures`; `send()` checks that and uses it by itself for a payload it streams through a pipe. One write of a pipe runs at a time, so overlapping calls never mix their frames. A `close()` on a streamed write the server did not take whole fails and finishes no object. After a stream fails the SDK also asks the server to cancel the pipe's request, as a best effort: a refusal is ignored, and when the caller's own task is cancelled the cancel is sent without being waited for.
- `async close() -> Optional[Dict[str, Any]]` — close the pipe and get the processing results. Raises `PipeException` on a server-side failure while finalizing. After an accepted `cancel()`, `close()` raises `PipeException` code `TASK_CANCELLED` instead of returning a result (the object counts as failed); it still releases the pipe. Closing a never-opened or already-closed pipe returns `{}`.
- `async cancel() -> None` — cancel the request in flight. The pending `write()` (or `tool()`) fails at the next node boundary with a `PipeException` whose `code` is `TASK_CANCELLED`. The pipe stays open: call `close()` afterwards to release it. After an accepted cancel, `close()` finishes nothing (what the pipe still held is dropped, and no node's close-time work completes the object) and raises a `PipeException` whose `code` is `TASK_CANCELLED`. A cancel is accepted until the engine's close pass begins: while `close()` frames the end of the object and while the nodes' flush pass runs (where a text body is worked on and the nodes finish their output), it still lands. A cancel sent once the close pass has begun is refused with a `PipeException` saying it is too late, because a node may already have committed the object, and `close()` then returns the object's result as usual. Work a node finished before the cancel landed is not undone. Raises `RuntimeError` if the pipe is not open. Cancellation is cooperative: a node in the middle of its step finishes it first, and a cancel that arrives while the last node runs lets that write complete. Neither the SDK nor the server adds a deadline of its own: this is how a caller stops a request.
- `async tool(*, tool: str, node_id: str = '', input: dict = None) -> Any` — invoke a `@tool_function` on a pipeline node using this pipe's already-borrowed pipeline instance (cheaper than `client.tool()` when you hold an open pipe). Raises `RuntimeError` if the pipe is not open.

**Using the context manager (recommended)** — `async with` opens the pipe on entry and closes it on exit; call `close()` explicitly when you need the results:

```python
import json

async with await client.pipe(token, mime_type='application/json') as pipe:
    for item in data_items:
        await pipe.write(json.dumps(item).encode())
    results = await pipe.close()  # close explicitly to capture the results
```

### Streaming Callback (`on_sse`)

`send()`, `pipe()`, and `chat()` each accept an optional `on_sse` keyword argument: a callback (plain or async) invoked for every Server-Sent Event emitted by the pipeline node for that specific call. Use it to stream incremental output (e.g. token-by-token LLM responses) before the final result resolves.

**Callback signature:** `[async] def on_sse(type: str, data: dict) -> None` — `type` is the SSE event type, `data` the event payload.

```python
async def handle_sse(type: str, data: dict) -> None:
    print(f'[{type}] {data}')


response = await client.chat(token=token, question=question, on_sse=handle_sse)
```

## 5. Chat & Question

### `async chat(*, token: str, question: Question, on_sse=None) -> Dict[str, Any]`

Ask a question to RocketRide's AI and get an intelligent response. All arguments are keyword-only: `token` (the control id a `use()`/`submit()` result returns as `token`, or the pipeline's address), `question` (a `Question` object, never a plain string), and optional `on_sse` for streamed SSE events (see [Streaming Callback](#streaming-callback-on_sse)).

**Returns:** Response dictionary containing answers (typically `response['answers']`, a list with one entry per answer: a string, or for `expectJson=True` questions a parsed dict/list), plus `result_types`, `objectId` and, when the model reports them, `tokens`. A node failure found when the object closes adds an `error` key.

**Raises:** `RuntimeError` if the question is empty or the chat operation fails; `PipeException` when the server refuses or fails the request itself (open, process or close), including a node that raises while the question is written. Check `error` on the result and catch `PipeException` around the call.

**Important:** Use this method with pipelines that have `chat` as the source component. This is for ALL conversational interfaces (web, console, API, mobile), not just web-based UIs. For document processing/uploads, use `send()` or `send_files()` with a `webhook` source instead.

```python
from rocketride.schema import Question

question = Question()
question.addQuestion('What are the key findings?')

response = await client.chat(token='chat-token', question=question)
```

### Question

Question builder for AI chat operations. `Question` is a Pydantic model — you can also set any field via the constructor.

#### Constructor

```python
Question(expectJson: bool = False)

# All fields are constructor-settable, e.g.:
Question(expectJson=True, role='You are a financial analyst', filter=DocFilter(limit=10))
```

Fields: `type` (QuestionType), `filter` (DocFilter), `expectJson` (bool), `role` (str), `instructions`, `history`, `examples`, `context`, `goals`, `documents`, `questions`.

> **Builder methods return `None`, NOT the Question.** They mutate the object in place and CANNOT be chained. Write `q.addQuestion(...)` then `q.addContext(...)` as separate statements — `Question().addQuestion('x')` evaluates to `None` and will break your code.

```python
# WRONG - addQuestion returns None, so chat() receives None:
# question = Question().addQuestion('What changed?')

# CORRECT - build stepwise:
question = Question()
question.addQuestion('What changed?')
question.addContext('Focus on the 2024 filings')
```

- `addQuestion(text: str) -> None` — add the main question text. Most Question objects have exactly one.
- `addInstruction(title: str, instruction: str) -> None` — add a titled instruction to guide the AI's response (format, focus, style).
- `addExample(given: str, result: Union[dict, list, str]) -> None` — provide an example of the desired response format. Dict/list results are JSON-encoded automatically.
- `addContext(context: Union[str, dict, List[str], List[dict]]) -> None` — add contextual information (strings, dicts, or lists of either).
- `addHistory(item: QuestionHistory) -> None` — add one conversation history message for multi-turn context. `QuestionHistory` fields: `role` (`'user'`, `'system'`, or `'assistant'`) and `content` (str).
- `addGoal(goal: str) -> None` — add a high-level objective, rendered as a dedicated Goal section in the prompt, separate from instructions.
- `addDocuments(documents: Union[Doc, List[Doc]]) -> None` — add one or more documents for the AI to reference (instead of searching all content). Accepts `Doc` objects or plain strings (strings are wrapped into `Doc` automatically).

```python
from rocketride.schema import QuestionHistory

question.addHistory(QuestionHistory(role='user', content='Previous question'))
question.addHistory(QuestionHistory(role='assistant', content='Previous answer'))
```

### Structured JSON Responses (`expectJson`)

With `expectJson=True` the SDK injects strict JSON-only response instructions into the prompt and each answer comes back already parsed as a dict/list:

```python
question = Question(expectJson=True)
question.addQuestion('Extract email addresses and phone numbers')
question.addExample('Find contacts', {'emails': ['john@company.com'], 'phones': ['555-1234']})
question.addContext(source_document)

response = await client.chat(token=token, question=question)
structured = response['answers'][0] if response.get('answers') else {}
```

### Document Filters (`DocFilter`)

`DocFilter` controls how documents are searched, grouped, and returned. Attach one via `Question(filter=DocFilter(...))`. Fields (all optional):

- **Pagination**: `offset` (int, 0), `limit` (int, 25).
- **Grouping**: `fullDocuments` (bool, False — combine all chunks of the same document into one result), `fullTables` (bool, False — same for tables).
- **Selection**: `minChunkId`/`maxChunkId` (int — chunk-id range), `nodeId` (str — a specific node), `parent` (str — parent file/folder path), `name` (str — name pattern), `objectIds` (List[str]), `chunkIds` (List[int]), `tableIds` (List[int]), `isTable` (bool — only/exclude tables; None = both), `isDeleted` (bool — include/exclude deleted; None = both), `permissions` (List[int] — respect these permission levels).
- **AI processing**: `useQuickRank` (bool, False — AI rerank for relevance), `useGroupRank` (bool, False — AI rank of document groups), `followUpQuestions` (int, 5 — follow-up questions to generate), `context` (bool, False — include extra context with results).

```python
from rocketride.schema import DocFilter, Question

question = Question(filter=DocFilter(isTable=True, limit=20, useQuickRank=True))
question.addQuestion('What are the sales figures?')
```

### Chat System Pattern

When building a chat system, start the pipeline once as a global part of your application. `client.use()` is time-consuming, so starting it, processing one question, and stopping it is not a good pattern.

```python
# Startup (once): connect and start the chat pipeline
result = await client.use(filepath='chat_pipeline.pipe')
token = result['token']


async def my_chat(my_question: str) -> str:
    question = Question()
    question.addQuestion(my_question)
    response = await client.chat(token=token, question=question)
    answers = response.get('answers') or []
    return answers[0] if answers else 'No answer received'
```

### Importing Schema Types

Schema models can be imported directly from the top-level `rocketride` package, not only from `rocketride.schema` — `from rocketride import Question, Doc, DocGroup, DocFilter` works and is convenient when you also import `RocketRideClient`.

## 6. Cloud File Store

Every account has a private server-side file store. The `fs_*` methods give handle-based streaming I/O plus convenience wrappers. All paths are RELATIVE paths within the account store; `..` traversal and invalid characters are rejected client-side with `ValueError`, and destructive operations additionally reject empty or absolute-like paths. All methods raise `RuntimeError` when the server reports a failure.

### Handle-Based I/O

- `async fs_open(path: str, mode: str = 'r') -> Dict[str, Any]` — open a file handle. `mode` is `'r'` (read) or `'w'` (write). Returns `{'handle': str}`; read mode also includes `'size'` (int).
- `async fs_read(handle: str, offset: int = 0, length: int = 4_194_304) -> bytes` — read up to `length` bytes (default 4 MB) from a read handle at `offset`. Empty bytes means EOF.
- `async fs_write(handle: str, data: bytes) -> int` — write raw bytes to a write handle. Returns the number of bytes written.
- `async fs_close(handle: str, mode: str = 'r') -> None` — close a handle. `mode` must match the mode used in `fs_open`.

### File & Directory Operations

- `async fs_delete(path: str, *, if_version: Any = ANY_VERSION) -> None` — delete a file; with `if_version` (a version string), only while the file is at that version (else `STORE_VERSION_MISMATCH`: this request deleted nothing; a file that is gone is a mismatch too). On S3 the version is checked and then the file deleted, not in one atomic step: a writer that replaces the file between the two can have its file deleted. `if_version=None` is refused with `ValueError` ("must be absent" is a write's condition only).
- `async fs_list_dir(path: str = '') -> Dict[str, Any]` — list immediate children of a directory (default: account root). Returns `{'entries': [{'name', 'type', 'size'?, 'modified'?}], 'count'}`; file entries include `size` (bytes) and `modified` (epoch timestamp).
- `async fs_mkdir(path: str) -> None` — create a directory.
- `async fs_rmdir(path: str, *, recursive: bool = False) -> None` — remove a directory. `recursive=True` deletes contents; otherwise a non-empty directory raises `RuntimeError`.
- `async fs_stat(path: str) -> Dict[str, Any]` — metadata: `{'exists', 'type' ('file'|'dir'), 'size' (files), 'modified' (files)}`.
- `async fs_rename(old_path: str, new_path: str) -> None` — rename a file or directory (on object stores implemented as copy + delete; directories move recursively).
- `async fs_get_url(path: str, expires_in: int = 3600, download_name: str = None) -> str` — direct HTTP(S) URL for a file (presigned/SAS on cloud backends, signed server URL locally), usable in browsers for streaming or embedding. Pass `download_name` to force a browser download with that filename; leave `None` for inline serving.
- `async fs_read_many(paths: List[str]) -> List[Dict[str, Any]]` — batch-read many small files in one round trip (max 256 paths per call; 32 MiB total server-side). Missing/unreadable files are per-entry results, never a call failure. Returns one dict per requested path IN ORDER: `{'path': str, 'ok': bool, 'data': bytes | None, 'error': str | None}`.

### Convenience Wrappers

These handle open/read-loop/close internally:

- `async fs_read_string(path: str, encoding: str = 'utf-8') -> str` — read a whole file as a decoded string.
- `async fs_write_string(path: str, text: str, encoding: str = 'utf-8') -> None` — write a string to a file.
- `async fs_read_json(path: str) -> Any` — read and parse a JSON file.
- `async fs_write_json(path: str, obj: Any, if_version: Any = ANY_VERSION) -> None` — write an object as pretty-printed JSON; `if_version` as below.
- `async fs_read_json_versioned(path: str) -> VersionedJson` — read with the version of exactly what was read: `VersionedJson(value, version, versioned)`.
- `async fs_write_json_versioned(path: str, obj: Any, if_version: Any = ANY_VERSION) -> JsonWrite` — write and return `JsonWrite(version, versioned)`.

```python
await client.fs_write_json('configs/settings.json', {'threshold': 0.8})
url = await client.fs_get_url('configs/settings.json', expires_in=600)
```

**Write only if unchanged.** Read with `fs_read_json_versioned`, then pass `if_version=read.version` to `fs_write_json` / `fs_write_json_versioned` (or `fs_delete`): the server's storage refuses the write atomically when another writer changed the file in between, raising `CommandException` with `e.code == 'STORE_VERSION_MISMATCH'` (the refused attempt wrote nothing; an earlier request whose answer was lost, or on S3 an earlier attempt of the same call, may already have stored the bytes and another writer may since have replaced them: read again and decide). On a filesystem store the check holds among the writers that take the store's lock, which the versioned calls do; an unconditional write from an older client is not ordered against it. `if_version=None` is only for creating a file that must not exist yet (it writes only while no file is there), and a write conditions on a version string only; leaving it out (`ANY_VERSION`) is the unconditional write. The version is an **opaque string** (ETag, modification time): compare it for equality only, never parse it. `versioned` is `False` when the server predates versions (it also ignores `if_version`); a write whose `version` is `None` while `versioned` is `True` had none to tell, so read the version again before the next conditional write. `VersionedJson`, `JsonWrite` and `ANY_VERSION` import from `rocketride`.

```python
read = await client.fs_read_json_versioned('configs/settings.json')
# Only a version string conditions the write: None would ask for a create, and a server without versions ignores it
if not isinstance(read.version, str):
    raise RuntimeError('no version to write against: read again, or stop')
try:
    await client.fs_write_json_versioned(
        'configs/settings.json', {**read.value, 'threshold': 0.9}, if_version=read.version
    )
except CommandException as e:
    if e.code != 'STORE_VERSION_MISMATCH':
        raise
    # changed by someone else since the read: the refused attempt wrote nothing
```

## 7. Templates & Run Logs

### Pipeline Templates

Domain wrappers that store pipeline JSON under well-known store paths (`.templates/`):

- `async save_template(template_id: str, pipeline: Dict[str, Any]) -> None` — save a template pipeline. `template_id` must be a single path segment; `pipeline` a non-empty dict.
- `async get_template(template_id: str) -> Dict[str, Any]` — get a template by ID.
- `async delete_template(template_id: str) -> None` — delete a template by ID.
- `async get_all_templates() -> Dict[str, Any]` — list all templates with summaries: `{'templates': [{'id', 'name', 'description', 'sources', 'totalComponents'}], 'count'}`.

### Saved Log Files (Retired)

**Retired on RocketRide 4.0+:** `.logs/` is a system-owned tree (`SYSTEM_TREES`), so `rrext_store` rejects direct access for non-`sys.admin` callers with `.logs/ is system-owned (use its API)`. All four legacy methods below fail against 4.0+ servers. Use `client.log.*` (`rrext_log`) for server-recorded run logs, or store custom JSON documents with `fs_write_json` / `fs_read_json` under a regular path outside `.logs/`.

- `async save_log(project_id: str, source: str, contents: Dict[str, Any]) -> str` — retired; wrote `<source>-<startTime>.log` under `.logs/<project_id>/`.
- `async get_log(project_id: str, name: str) -> Dict[str, Any]` — retired; read from `.logs/<project_id>/`.
- `async delete_log(project_id: str, name: str) -> None` — retired; deleted from `.logs/<project_id>/`.
- `async list_logs(project_id: str, source: Optional[str] = None) -> list[dict]` — retired; listed `.logs/<project_id>/`.

### Run-Log Continuum (`client.log`)

Every run of a pipeline source, a pipeline you sent (run kind `dev`) or a deployed one (`deploy`), writes into a durable per-source event stream (the "continuum"). The `client.log` namespace reads it. On every method: pass `team_id` to address that TEAM's deploy continuum (deploy runs execute as the team; any teammate with monitor rights can watch/replay); omit it for your OWN stream, where `run_kind` selects the continuum: `''`/`'dev'` = your dev stream (your runs of pipelines you sent), `'deploy'` = your personal (@me) deploy stream. `run_kind` is ignored when `team_id` is set.

- `async log.streams(project_id: str, source: str) -> LogStreamsResult` — the continua of that source in each scope you may read (own `dev` for pipelines you sent, own `@me` deploy, each team deploy you can monitor, the org's for an org admin), each tagged with `teamId`, `teamName`, `runKind`, `ownerKind` and `owner` and carrying the chapters body. In each scope the published version's continuum comes first, then each pinned version's, ascending, with its `version` (pass it back as `version` to open that one).
- The scope of every method below: `team_id` addresses that team's deploy continuum, `run_kind` picks your own dev (default) or personal deploy stream, `owner` is the run's owner as a task row or a `streams()` entry carries it (`=user/<uid>`, `=team/<tid>`, `=org/<oid>`) passed back unchanged and wins over `team_id`, `team_id` also takes a deployment row's audience unchanged (`=org/<oid>` addresses the org's deploy stream, your own `=user/<uid>` your personal deploy stream), and `version` opens a pinned run's continuum (omitted: the published version's).
- `async log.chapters(project_id: str, source: str, *, team_id: str = '', run_kind: str = '', owner: str = '', version: int | None = None) -> LogChaptersResult` — a stream's chapters (one per run: begin/end times, starting seq, outcome), segment activity spans, the retained window, and the retention horizon: everything a timeline needs in one small read.
- `async log.read(project_id: str, source: str, *, team_id: str = '', run_kind: str = '', owner: str = '', version: int | None = None, from_seq=None, to_seq=None, from_time=None, to_time=None, to_segment=None, cursor=None, max_events=None, max_bytes=None, types=None) -> LogReadResult` — read a seq/time range of events, paged. Range forms: seq bounds, time bounds (omit the upper bound for "to now"), or from-time to to-segment. When the response carries `nextSeq`, pass it back as `cursor` to continue; a `truncatedAtSeq` flag means the request reached below the retention horizon, and `corruptLines` counts lines of the segment that could not be decoded and were skipped. `types` is a server-side event-type filter (e.g. `['output']`).
- `async log.segment(project_id: str, source: str, segment: int, *, team_id: str = '', run_kind: str = '', owner: str = '', version: int | None = None, offset: int = 0, max_bytes=None) -> LogSegmentResult` — fetch one segment's raw JSONL bytes, chunked by byte offset (whole-line-aligned chunks — each parses standalone). Repeat with the returned `nextOffset` until `final`. The segment table comes from `chapters()`. This is the bulk replay path.
- `async log.delete(project_id: str, source: str, *, team_id: str = '', run_kind: str = '', owner: str = '', version: int | None = None, before_time=None, all: bool = False) -> LogDeleteResult` — delete log data (destructive). `before_time` (epoch seconds) drops segments wholly older than the cutoff; `all=True` removes sealed segments, clears the chapter list, and deletes the control file (when no live writer is active, the next fresh run may restart `logSeq` from `1`; an engine kept idle from before the delete goes on above the old numbers). Calling `delete(..., all=True)` during a live run removes historical sealed segments while the active writer retains `lastSeq`, continues writing its live log (without a chapter entry), and recreates the control file so subsequent runs continue above that sequence; terminate the live run before deletion to wipe the stream and let `logSeq` restart from `1`. Returns the number of segments deleted. Team streams require control rights on the team.
- `log.open_event_stream(project_id: str, source: str, *, team_id: str = '', run_kind: str = '', owner: str = '', version: int | None = None) -> LogEventStream` — open a DVR session over one source continuum (synchronous constructor — no await). The session is unpositioned; call `seek()` first. Dispose with `close_event_stream()`.

```python
page = await client.log.read('proj-1', 'chat_1', from_seq=0, max_events=500)
for ev in page['events']:
    print(ev['event'], ev['body'].get('logSeq'))

# The org's stream, as streams() lists it for an org admin, read back by its owner;
# a pinned run of version 12 there has a continuum of its own
listed = (await client.log.streams('proj-1', 'chat_1'))['streams']
org = next((s for s in listed if s['owner'].startswith('=org/')), None)
if org:
    await client.log.chapters('proj-1', 'chat_1', owner=org['owner'])
    await client.log.chapters('proj-1', 'chat_1', owner=org['owner'], version=12)
```

### LogEventStream (the DVR)

The DVR session hides storage (segments, keyframes, deltas) behind positions, chapters, traces, and console. The protocol is **seed-then-stream**: `seek(pos)` positions the session; the `get_*()` calls seed panels from state-at-position; `play(speed, cb)` then delivers reconstructed events strictly AFTER the seed watermark, in order, paced by speed. Playing from a past position AUTO-PINS to live on catching the wall clock — replay flows into live with no seam.

```python
session = client.log.open_event_stream('proj-1', 'chat_1')
await session.seek('live')
status = await session.get_status()
await session.play(None, 0, lambda item: print(item['event']))
# ... later
session.close_event_stream()
```

- `async seek(pos: LogPosition) -> None` — position the session. `pos` is epoch seconds (float) or `'live'` (pin to now). Subsequent `get_*()` calls answer as of this position; `play()` continues from it. Seeking before the first surviving segment span (after deletion or eviction) succeeds without error or a truncation marker: seeded reads return empty state (`None`, `[]`, empty `open`/`closed`) when no segments survive or when the first surviving segment starts a run, or that segment's opening keyframe state if it is a mid-run continuation.
- `position() -> float` — the current position (epoch seconds); rides the wall clock while pinned to live.
- `async get_chapters() -> List[Dict[str, Any]]` — the stream's chapters (runs): begin/end/outcome per run.
- `async get_status() -> Optional[Dict[str, Any]]` — the full task-status snapshot as of the position, or `None` before the first status event.
- `async get_console(n: int) -> List[str]` — the last `n` console lines at the position (keyframe scrollback + output printed since; across a mid-run 16 MB or 24-hour segment seal, the keyframe scrollback is capped at 2,000 lines, 400 chars/line without a marker, with universal line-ending splitting via `splitlines()`).
- `async get_traces(n: int) -> LogTracesResult` — trace state at the position: `{'open': [...], 'closed': [...]}` — ALL in-flight traces plus the `n` most recently completed. `n` must be <= 50 (`ValueError` otherwise).
- `async get_trace(trace_id: int) -> LogTraceDetail` — one trace's complete event set. **Identity contract:** a trace is identified by its BEGIN event's continuum seq (flow events' `body.id` is a reused pipe slot and cannot name a trace). Raises `KeyError` when no trace begins at that seq or it fell below the retention horizon.
- `async play(pos: Optional[LogPosition], speed: float, cb: Callable) -> None` — stream reconstructed events to `cb`, in order, strictly after the seed watermark. `pos` optionally seeks first (`None` = play from the current position). `speed`: 0 = as fast as possible; 0.25/1/10 = time-scaled (1 = real time). `cb` receives `{'event': <event dict>}` items. Auto-pins to live on catching up; while pinned, delivery follows arrival.
- `pause() -> None` — freeze the position (unpins live; a later `play()` resumes here).
- `ingest_live(msg) -> None` — feed one live event from your own monitor subscription into the session (the session registers its own monitor when it is created, or with its first position or play when it was created outside a running event loop; use this when your host owns the event routing). Non-stamped events are ignored.
- `close_event_stream() -> None` — dispose the session (stops playback, clears caches). The session is unusable afterwards.
- `async show(pos: LogPosition, speed: float, cb: Callable) -> None` — **the one call**, "show this time, and play forward": it does `seek`, the status seed and `play` for you. `cb` receives exactly one `{'snapshot': {'position', 'status'}}` first (the state at `pos`; `status` is `None` when nothing is logged there), then `{'event': ...}` items in order, rolling into live. It works whether or not a log exists at `pos` (a stream that never logged gives a `None` status, then the first run's events when one starts); where `play()` pauses at the end of a finished recording, a shown stream goes live there; a server that cannot be reached yet is retried every second, and nothing is delivered before the snapshot. A read that fails after the snapshot (the connection dropped) is made again every second from the last event delivered, with no second snapshot. **The last transport call wins:** `seek`, `show`, `play` (with or without a position), `pause` and `close_event_stream` each take the session's one generation when called, and whatever an earlier call still has in flight (a position being read, a show before its snapshot, a pending retry) stops, so a late server answer never positions, snapshots or starts anything. `seek(pos)`, `show(pos)` and `play(pos)` stop the current delivery at once and keep what arrives for the delivery that follows; after a bare `seek` nothing is delivered until the next `play()`/`show()`. `play(None, speed, cb)` keeps the position and restarts delivery with the new callback, so after a `pause()` it resumes a shown stream. **Events arrive in order, once each:** a live event is handed to the callback as it lands only when delivery has caught up with the recording; while the session is still reading (a position, the history, a read being made again after a failure), it waits and is delivered in its turn, after everything recorded before it. **The log is the record; the connection is a faster copy of part of it:** once live, an event is handed over as it lands only when it is the very next one; when the connection skipped something (it dropped for a while; the server only records the run-begin, run-end and restart markers and never sends them), the session reads the log first and delivers what was missed, then the arrival. A connection that comes back does the same without waiting for an event to reveal the gap, so the end of a run that finished while you were disconnected still arrives. When gaps keep coming, the session starts at most four such catch-ups a second (each reads the end of the log and, when it has to, the catalog) and holds the arrivals meanwhile; nothing is lost. A run's end is followed by one more read of the log about a second later, so the run-end marker (recorded after the last event sent) arrives on a live stream too. **A callback that raises does not stop the stream:** the item counts as delivered, the failure is reported through the client's debug output (`on_debug_message`), and delivery continues with the next event. `cb` may be an `async def`: each call is scheduled (the stream does not wait for it), and one that raises is reported the same way. The session takes its own stream's live events from the client (its monitor is registered through the client's own ref-counted `add_monitor`, so a reconnect subscribes it again), so `ingest_live` is only for a host whose transport cannot hand them over; it drops duplicates, and an event whose stamps (project, source, run kind, audience, version) say it belongs to another stream. `close_event_stream()` may be called more than once.

```python
def on_item(item):
    if 'snapshot' in item:
        render(item['snapshot']['status'])  # once, first
    else:
        append(item['event'])  # every later event, in order


await session.show('live', 0, on_item)  # or an epoch-seconds float
```

## 8. Events & Monitoring

### Receiving Events

Provide an `on_event` callback (plain or async) at construction. Every server event arrives as a dict: `{'event': <type>, 'body': <event data>, 'seq': <int>, 'type': 'event'}`. Common event types include `apaevt_status_upload` (file upload progress), `apaevt_status_update` (task status), `apaevt_task` (task lifecycle), `output` (console output), `apaevt_flow` (trace/flow begin-end), and `apaevt_sse` (per-pipe SSE, dispatched automatically to `on_sse` callbacks). Errors raised inside your handler are logged and do not break the connection.

`apaevt_task` (the `task` event class; `TASK_EVENT` in `rocketride.types`) carries a `running` snapshot when you subscribe, then a `begin` when a control's run begins and an `end` when it ends, each with `name`, `projectId`, `source` and `controlId`, the control it is about (`controlId` is optional in `TASK_EVENT`: a server that predates it sends none). A `restart` says a restart put a new spec on a control that runs on, on the engine it was running on: its run goes on, so a list of running pipelines keeps its entry; a restart that moves the control to another engine sends an `end` instead, and a restart of a control whose run already ended sends nothing. An `end` carries `reason` when the run ended for one: `'restart'` when a restart moved the control off its engine (no run of it is live until its next request, which sends `begin`) or let an engine go, otherwise the stop's reason, such as `'user'` or `'ttl'` (a control terminated, expired or unpublished while its engine goes on serving other controls gets its own `end` with that reason). Key a list of running pipelines by `controlId`, since several controls of one `projectId` + `source` can run at once: add the entry on `begin` and drop the one whose `controlId` an `end` names, whatever its reason. The `running` snapshot lists each active task by `id` (the control's address) with `projectId`, `source` and `controlId`, so a list seeded from it keeps up with later events; a server that predates the row's `controlId` sends none, and then the way to bring the list up to date is to remove the `task` monitor and add it again, which sends a new snapshot.

```python
async def handle_events(event) -> None:
    if event['event'] == 'apaevt_status_upload':
        body = event['body']
        if body['action'] == 'write':
            print(f'Upload: {body["bytes_sent"] / body["file_size"]:.0%}')


client = RocketRideClient(on_event=handle_events)
```

### Monitor Subscriptions — THE Event API

`add_monitor` / `remove_monitor` / `clear_all_monitors` are the supported way to tell the server which event classes you want. Subscriptions are reference-counted per key (multiple consumers can add the same types independently) and are **automatically replayed after a reconnect**.

#### `async add_monitor(key: Dict[str, Any], types: List[str]) -> None`

Add a monitor subscription. If the key already exists, the new types are merged via reference counting and the merged set is sent to the server.

**MonitorKey semantics** — `key` is one of:

- `{'token': '...'}` — monitor a specific running task by token.
- `{'project_id': '...', 'source': '...'}` — monitor a source continuum by identity, optionally with:
  - `'pipe_id'` (int): scope to one data pipe;
  - `'team_id'` (str): address the team's DEPLOYED run (team scope is always the deploy continuum);
  - `'run_kind'` (str): teamless-scope selector — `'dev'` (or omitted) = your own run of a pipeline you sent; `'deploy'` = your PERSONAL (@me) deploy run (deploy-kind but user-owned, the one case team-presence cannot express). Any other value raises `ValueError`. Ignored when `'team_id'` is set.
  - `'version'` (int): a pinned run's version; a pinned run publishes under a key of its own. Omit it for the run of the rung's published version, which publishes under the key with no version: a key that names the published version's number gets none of that run's events.

Unknown keys in `key` (such as camelCase `'teamId'` instead of `'team_id'`, or extra fields on a token key) raise `ValueError` locally, and unknown `rrext_monitor` arguments are refused by the server.

`types` are event classes such as `['summary', 'flow']`, `['output']`, or `['all']`. Passing a bare string raises `TypeError`, and unknown event names are refused by the server with `TASK_INVALID_ARGUMENT`.

```python
# Your run of a pipeline you sent
await client.add_monitor({'project_id': 'proj-1', 'source': 'chat_1'}, ['summary', 'flow'])
await client.add_monitor({'project_id': 'proj-1', 'source': 'webhook_1', 'team_id': 'team-prod'}, ['all'])
await client.add_monitor({'token': token}, ['summary'])  # a running task by token
```

#### `async remove_monitor(key: Dict[str, Any], types: List[str]) -> None`

Remove a monitor subscription. Decrements reference counts for the given types; a type is only unsubscribed from the server when its count reaches 0. `key` must match the key used in `add_monitor`.

#### `async clear_all_monitors() -> None`

Remove all monitor subscriptions from this client (best-effort server unsubscribe, then clears the local registry).

#### `async identify(client_name: str) -> None`

Update this connection's display name on the server — useful so server-side monitoring shows a descriptive name (e.g. your app's name) instead of the generic client name sent at auth time.

#### `async set_events(token: str, event_types: List[str], pipe_id: int = None) -> None`

> **Deprecated.** Use `add_monitor()` / `remove_monitor()` instead. `set_events` still works (it issues the same underlying subscription for a task token) but is not reference-counted and is not the supported API going forward.

### Monitoring Pipeline Status

Prefer events over polling — no polling overhead, and updates arrive as they happen:

```python
async def event_notification(event) -> None:
    print(event['event'], event['body'])


client = RocketRideClient(on_event=event_notification)
await client.connect()

result = await client.use(filepath='pipeline.pipe')
await client.add_monitor({'token': result['token']}, ['summary'])
```

Polling with `get_task_status()` in an `asyncio.sleep` loop also works when events are impractical.

## 9. Deploy & Schedules

`client.deploy` manages **teams-as-environments** deployments. Vocabulary: **deploy** = copy a version to the server registry (`add`); **publish/point** = bind a team (environment) to a version (`deploy`). Every registry version is IMMUTABLE and sha256-locked — what was deployed is provably what runs. Teams ARE the environments (Staging, Production, ...): promotion and rollback are the same pointer move aimed at a different version or team. Every deploy and pointer change lands in an immutable audit history.

List-shaped reads (`list`, `versions`, `history`, `failures`) return the standard envelope `{'rows', 'total', 'page', 'pageSize'}` and accept `page`, `page_size`, `search`, `filters`, `sort` (`[{'field': ..., 'dir': 'asc'|'desc'}]`) keyword arguments; only supplied values are sent.

### `async deploy.add(pipeline=None, *, kind='pipe', data=None, metadata=None, comment=None, deploy_to=None) -> PublishResult`

Deploy an object to the server as the next immutable registry version — the ONE generic rail door for every kind. `kind='pipe'` (default): pass `pipeline`, the full definition dict; its `name` is REQUIRED (server-enforced — artifacts are immutable and the name renders on every deploy surface forever). `kind='app'`: pass `data`, one zip of the app's SOURCE (see [Apps](#10-apps)). `metadata` is an optional blob (e.g. provenance, `appRoot` for app zips); `comment` is a "what changed" note kept in the registry; `deploy_to` optionally points a team at the new version immediately (one-step add+deploy; pipes only). Returns `{'artifact': ...}` plus `'deployment'` when `deploy_to` was given.

### `async deploy.add_pipe(pipe_path: str, *, comment=None, deploy_to=None) -> PublishResult`

Pack one pipeline and deploy it as the next registry version (the call behind the DEPLOY card and `rocketride deploy add <pipe>`). The pipe rides as the artifact; the zip beside it carries the pipe at its root plus what the pipe's root `store` block names — the declared `readme` and `icon` (paths relative to the pipe file) and every file the README references (markdown images and links, HTML `<img src>`), laid out as they sit relative to the pipe. Every pipeline carries the block when it is deployed (a version stored by an earlier release can lack it): a pipe without one is packed with the default block added (its `readme` kept only when `README.md` sits beside the pipe; the file on disk is not rewritten). `icon` is optional. A declared or referenced file that is missing, or that resolves outside the pipe's directory, raises `ValueError` naming it before any call; a folder is not accepted. `deploy.add(pipeline)` stays the raw door for a pipeline dict. Pipe bundles are capped at 2,000 files (`MAX_PIPE_BUNDLE_FILES`) and 100 MiB unpacked (`MAX_PIPE_BUNDLE_BYTES`, in `rocketride._pipe_bundle`), matching the TypeScript packer. The block's keys and the pack rules: ROCKETRIDE_PIPELINES.md, "The `store` block".

```python
await client.deploy.add_pipe('./pipelines/docBrain/docBrain.pipe', comment='v2: faster OCR')
```

### `async deploy.create_pipe(pipe_id: str, *, workspace_root=None, name=None, dir='pipelines') -> dict`

Scaffold a new pipeline — the programmatic twin of `rocketride pipe new` (mirrors the TypeScript `deploy.createPipe`). Writes `<dir>/<pipe_id>/<pipe_id>.pipe` carrying `components: []`, `project_id`, `name`, `description: ''` and the default `store` block, plus a `README.md` stub and an empty `assets/` directory; the block names no icon and no icon file is written. `pipe_id` is one dot-free segment of letters, digits, `_` or `-`; the deploying organization attaches its developer id. Scaffolding only — `add_pipe` deploys it. Returns `{'folder', 'pipePath', 'files'}` (workspace-relative POSIX paths); raises `ValueError` on an invalid id, a `dir` outside the workspace, or an existing output file (the pipe and the README are never replaced).

```python
created = await client.deploy.create_pipe('ingest', name='Document ingest')
await client.deploy.add_pipe(created['pipePath'])
```

### `async deploy.deploy(project_id: str, version: int, team_id: str) -> Deployment`

Point an audience at a published version. Promotion (Staging to Production) and rollback (v3 to v2) are both this call — the audience's pointer moves, nothing else changes. The audience is always explicit (no default-team fallback): `'@<team>'` (a team by name) or `'=team/<tid>'` (a row's `teamId` passed back; either requires `task.control` on it; a bare team id is refused), `'@me'` (your own space), or `'@public'` (the store: your organization needs a developer id, and on a server that reviews only an approved `'ready'` version is accepted; a server without a reviewer takes any version that did not fail). No audience takes a seeded pipe or node version whose files were not all stored (its build `seeding` or `failed`): `Version N of X is not complete`. A pointer on `'@me'` or `'@public'` is stamped with your development team, which its schedules and run-now bill; every caller of a public pipe pays for their own calls. Raises, with nothing changed, when the version's stored artifact is missing, changed or could not be read, or another request moved the audience's deployment to another version, or removed it, between the looks before and after the read. A change after the last look, just before the registry writes the pointer, is overwritten.

#### What a version uses

When a version is added (`deploy.add`, `deploy.add_pipe`, `deploy.add_app`), the server records in its metadata, under `uses`, one `ConnectionUse` per node that takes a connection: `{node, title, provider, type, label, name, settings, platformNode, pipe?}` (`name` is the connection name the node gives; `settings` the node's stored values of the settings a connection narrows; `platformNode` whether the node is one of RocketRide's own; `pipe` the file's path in an app's bundle). The caller cannot set it. A version whose pipeline has a node that takes a connection and names none is refused: `Node "<id>" takes a <Label> connection and names none: set the name of the connection it runs on` (an app's: prefixed with the pipe's path). `Deployment['uses']` (`deploy.list`, `deploy.get`, `deploy.deploy`) and the `deploy.versions` rows carry the record; absent means not recorded, never "uses nothing". Publishing answers `unavailable` (from `deploy.deploy`, and from `deploy.add` with `deploy_to`): the uses whose type and name no active connection provides at the audience's levels (a team: the team and the workspace; the workspace or `@public`: the workspace; `@me`: your own three levels). Each entry carries `reason`: `no_connection_name`, `name_not_found`, `connection_disabled` or `sign_in_needed`; on a server that keeps consents, a use that is provided but whose node is not a platform node is listed too, with `admin_consent_needed`, until the connection's owner allows that node for the pipeline. It warns; it never blocks.

```python
pointed = await client.deploy.deploy('docBrain', 3, '@Sales')
for use in pointed.get('unavailable') or []:
    if use.get('reason') == 'admin_consent_needed':
        print(f'{use["node"]} waits for the owner of "{use["name"]}" to allow it')
    else:
        print(f'{use["node"]} needs a {use["label"]} connection called "{use["name"]}" for this team')
```

### Reads

- `async deploy.list(*, team_id=None, page=None, page_size=None, search=None, filters=None, sort=None) -> DeployListResult` — deployments visible to the caller: their teams, their own space and the organization's store rows. Each row's `teamId` (also `audience`) is the audience the server composed (`=user/<uid>`, `=team/<tid>`, `@public`), with the reader's `rung` and the `handle` to show; pass `teamId` back unchanged and never parse it. `team_id` restricts to one audience: a row's `teamId`, `'@me'`, `'@public'` or `'@<team>'` by name. Search covers projectId/pipelineName/teamId; filters e.g. `{'state': 'enabled'}`.
- `async deploy.get(project_id: str, team_id: str) -> Deployment` — one team's deployment of a project, registry-joined (version, state, schedules, actors).
- `async deploy.versions(project_id: str, *, page=None, page_size=None, search=None, filters=None, sort=None) -> DeployVersionsResult` — the org-registry versions of a project (the version strip), newest first. Each row carries `deletable`: whether `deploy.delete` would take it right now (no rung pins it, not in review, not building).
- `async deploy.artifact(project_id: str, version: int) -> PipelineConfig` — one immutable artifact's pipeline JSON from the registry (sha256-verified server-side on load). The source of truth for rendering a deployed version — never a local file, never a running task.
- `async deploy.history(project_id: str, *, team_id=None, page=None, page_size=None, search=None, filters=None, sort=None) -> DeployHistoryResult` — the immutable audit trail, newest first (who published what when, who put which version live where). Rows carry `seq` (stable append-order key) as identity; `filters` supports `at__gte`/`at__lte` in epoch seconds.
- `async deploy.failures(project_id: str, version: int | None = None, *, page=None, page_size=None, search=None, filters=None, sort=None) -> DeployFailuresResult` — why a deployment failed, newest first: its shared engine failed to start, stopped unexpectedly or exited with an error, or its schedule was refused. Each row is a history row (action `engine_failed`) with its record in `data`: `kind` (`'failed_to_start'`, `'stopped_unexpectedly'`, `'exited_with_error'` or `'schedule_refused'`), `sentence`, and when known `text`, `startedBy`, `audience`, `source` and `repeated` (how many more of the same version and kind were held back since the last row). `text` is the engine's own text of a failed start the publishing side started, or the server's own refusal of a scheduled run; `startedBy` stands in place of `text` on a failed start that a caller outside the publishing team started. A crash or an error exit carries neither. A version's rows are readable by an org admin. Any other caller needs `task.monitor` on at least one team, and then reads a version it published itself, or every version of a deployment that someone else pointed (a deploy or a rollback) at a team the caller monitors; a pointer the caller set does not count. With `version`, a caller who may not read it is answered as for a version that does not exist; without it, the rows are those of every version the caller may read. `deploy.history` shows the same rows without their `data`.

### State & Runs

- `async deploy.run(project_id: str, source_id: str, team_id: str) -> dict` — start one deployed source NOW (manual trigger). The run executes as the team and carries no human identity; billing attributes to the org and team, and who fired it is recorded in the audit history. The deployment must be enabled, and the source must not be a request source (a webhook, chat, dropper or tools source is refused: its callers start it). Returns `{'token', 'address', 'version'}`; a scan that finishes cleanly before it is seen running (a small folder) has started and returns the same way, and a run that fails raises its failure. A manual run has no run window: it executes until the pipeline finishes or the returned token is terminated (the schedule's `ttl` applies to scheduled fires only), so a long-lived pipeline can keep running and billing until it finishes or is terminated; disabling the deployment refuses new runs but does not stop one already going.
- `async deploy.disable(project_id: str, team_id: str) -> Deployment` — the kill switch: nothing new runs (schedules stop firing, manual runs are refused) until enabled again. A run already in progress is not stopped; terminate it by token.
- `async deploy.enable(project_id: str, team_id: str) -> Deployment` — enable a disabled deployment.
- `async deploy.remove(project_id: str, team_id: str) -> Deployment` — soft-remove one team's deployment. Listings hide it; the audit history and every registry artifact survive. Re-deploying any version revives it.
- `async deploy.delete(project_id: str, version: int) -> DeployDeleteResult` — delete ONE deployed version from the server (apps and pipes alike, the same door). Allowed only while nothing points at it: refused by name when any rung pins it (unpublish first), when it is in review (withdraw first), or while its build is queued/running. ALL of the version's server storage goes (registry JSON, content dir, registry entry); the history keeps the deploy line and gains a `delete` line (who, when), and the version number is never reused. Needs `task.control` on one of your teams (the deploy gate). Returns `{'projectId', 'version', 'kind', 'sha256', 'deleted', 'orgId'}`.

### Schedules

- `async deploy.set_schedule(project_id: str, source_id: str, schedule: str | None, team_id: str, *, ttl: int | None = None) -> Deployment` — set (or clear) one source's schedule on any publication of the pipe: a team, `'@me'` or `'@public'`; a scheduled run is billed to the team stamped on the pointer when it was published. `schedule` is a 5-field cron expression; `None` or `'manual'` clears it. `ttl` is **the run-window bound** in seconds — how long each scheduled run may execute before the server ends it; `None` = run each task until the pipeline finishes on its own. Editing cron/ttl preserves the paused flag (a new schedule starts unpaused). A request source is refused (its callers start it), and a listener's schedule needs a `ttl`.
- `async deploy.pause_schedule(project_id: str, source_id: str, team_id: str) -> Deployment` — pause ONE source's schedule; cron/ttl stay configured, it just stops firing until resumed.
- `async deploy.resume_schedule(project_id: str, source_id: str, team_id: str) -> Deployment` — resume a paused source schedule.
- `async deploy.set_source_config(project_id: str, source_id: str, team_id: str, *, trace_level: str | None = None, debug_out: bool = False) -> Deployment` — set one source's execution settings for deploy runs (scheduled and manual alike). `trace_level`: `'none'`|`'metadata'`|`'summary'`|`'full'` (`None` = the deploy default, full); `debug_out`: full task debug output. Editing the schedule never touches these.
- `async deploy.preview(schedule: str, count: int | None = None) -> SchedulePreview` — validate a cron expression and return its next occurrences: `{'valid', 'next'}` plus `'error'` when invalid. This is THE single cron evaluator — use it instead of parsing cron client-side, so previews can never disagree with what the scheduler fires.

**Write crons in the shapes the schedule editor understands.** The platform's
schedule UI offers named schedule types — On demand, Repeating interval, Daily,
Weekly, Advanced cron — and it maps a stored cron back into the friendly picker
only when the expression matches one of these exact shapes:

| Requirement | Cron to write |
|---|---|
| every N minutes | `*/N * * * *` |
| every N hours | `0 */N * * *` |
| daily at HH:MM | `M H * * *` |
| chosen weekdays at HH:MM | `M H * * 1,3,5` — a **comma list** of days, `0`=Sunday…`6`=Saturday |

Any other expression — day *ranges* like `1-5`, day-of-month or month fields,
steps outside the interval shapes — is valid cron and fires correctly, but the
UI can only show it as raw "Advanced cron", which users find confusing. Prefer
the shapes above whenever they express the requirement: for weekdays at 09:00
write `0 9 * * 1,2,3,4,5`, **not** `0 9 * * 1-5`.

### Worked Example: Schedule a Deployed Pipe for Mon/Wed/Fri, 08:00-15:00

**The cron says when a run STARTS; the ttl bounds how long it may RUN.** A "runs Monday, Wednesday, and Friday from 08:00 to 15:00" requirement is therefore two settings: a cron that fires at 08:00 on those days, and a ttl equal to the window length — 7 hours = 25200 seconds — so the run is ended by 15:00 even if the pipeline would keep going.

```python
# 1. Deploy the pipeline as a new immutable registry version
result = await client.deploy.add(pipeline, comment='nightly export v2')
version = result['artifact']['version']

# 2. Point the production team at that version
await client.deploy.deploy('my-project-guid', version, '@Production')

# 3. Sanity-check the cron (optional): next occurrences = Mon/Wed/Fri 08:00
preview = await client.deploy.preview('0 8 * * 1,3,5', count=3)

# 4. Schedule: fire 08:00 Mon(1)/Wed(3)/Fri(5); bound each run to 7h (ends by 15:00)
await client.deploy.set_schedule(
    'my-project-guid',
    'files_1',  # the source the schedule fires: a scan source, not a webhook
    '0 8 * * 1,3,5',
    '@Production',
    ttl=25200,  # 7 hours * 3600 s = the 08:00-15:00 run window
)
```

If you omit `ttl`, each scheduled run executes until the pipeline finishes on its own — correct for batch jobs that end naturally, wrong for always-on sources that must only occupy a window.

Only a source that drives itself takes a schedule or a run-now. A request source (`webhook`, `chat`, `dropper`, `tools`) is started by its callers, so `set_schedule`, `resume_schedule` and `deploy.run` refuse it with `"<name>" is a request source: its callers start it, so it takes no schedule or run-now` (clearing or pausing a stored schedule is still allowed). A listener (`telegram`, `discord`) never ends by itself, so its schedule needs a `ttl` (without one it is refused with `"<name>" is a listener source: it runs until its run window closes, so its schedule needs a run window`); its run-now runs until terminated. A scan source (`filesys`, object stores, …) and a source that declares no kind take both. A component that is not a source (a parser, a response node) takes neither, and is refused with `"<name>" is not a source: only a source takes a schedule or a run-now`. A scheduled fire or run-now of a scan that completes cleanly before it is seen running counts as a run that started, not a failure.

## 10. Apps

The app methods are the **automation layer under the App Builder UI** — everything the UI does to move an app from source to store, scriptable. The flow: pack and upload source (`deploy.add_app`), watch the build (`list_deployments`, `build_log`), bind versions to audiences (`publish_app`), and go through store review (`submit_app`, `withdraw_app`, `reply_app`).

**Scaffolding:** `await client.deploy.create_app(slug, template='Blank', display_name=..., ...)`
scaffolds a new app under `./apps/<slug>-ui`, the same templates as
`rocketride app create <slug>` and the App Builder wizard (mirrors the TypeScript
`deploy.createApp`). The files carry the slug alone: the organization that
deploys the app attaches its developer id. `developer_id` is deprecated and
ignored. Everything below (pack, deploy, publish, review) has full
Python parity.

**Packing and uploading:** `deploy.add_app` packs an app folder exactly as
the App Builder does — workspace-rooted zip layout, `appManifest.include`
honored, hierarchical gitignore filtering with the hard baseline
(node_modules/, dist/, .git/), symlink containment, and the 50MB zipped /
100MB uncompressed caps — then ships it through the registry rail. Every
step can narrate through `on_progress`, and `deploy.verify_app` runs the
same checks as a purely local dry run first (no server call): manifest
shape, id grammar, the listing fields' types and `mode`, declared assets,
include entries, pipe format markers, and the pack against the server's file
and size caps.

```python
# Run from the workspace root (or pass workspace_root=...); use the
# DEPLOY pair when the deploy target is a different server.
report = await client.deploy.verify_app('apps/reports-ui')
if not report.ok:
    for check in report.checks:
        print(f'{"OK " if check.ok else "FAIL"} {check.id}: {check.note}')
    raise SystemExit(1)
result = await client.deploy.add_app('apps/reports-ui', comment='v3: new settings panel')
```

The raw rail door remains for a zip you packed yourself:

```python
with open('my-app-source.zip', 'rb') as f:
    result = await client.deploy.add(kind='app', data=f.read(), comment='v3: new settings panel')
```

The zip contains the app's SOURCE (the server owns the build and never trusts client-produced binaries): either `package.json` + `src` at the zip root, or workspace-relative with `metadata={'appRoot': '<app folder>'}`. A new app deployment is born state `'private'` — an `@me`/`@team` binding may serve it immediately; reaching the public store requires review. Audience targets are `'@me'`, `'@<team>'` (a team by name), `'@public'`, or a pin's `audience` (`'=team/<tid>'`) passed back unchanged; the retired `'@team/...'` and `'@user'` are refused naming their replacement.

**Manifest check at deploy and publish.** The `appManifest` fields every caller's app entry carries (`name`, `description`, `icon`, `readme`, `categories`, `shells`, `mode`, `requiredPermissions`, `authenticated`, `public`, and `configuration`, read from `contributes.configuration` when the manifest has a `contributes` block) are held to their declared types, strictly: a list of strings is a JSON list of strings, a flag is `true` or `false`, and `mode` is `free`, `paywall` or `subscription`. A field set to `null` counts as left out. `deploy.add_app` / `deploy.add(kind='app')` is refused with `package.json appManifest cannot be deployed: appManifest.<field>: <why>; ...`, and `publish_app` of a version deployed before the check with `Version <n> of <appId> cannot be published: ...`, each naming every field that does not fit. A malformed entry already stored is left out of the sign-in of the users it reaches, with a server warning naming the app, instead of failing their sign-in: publish a corrected version.

- `async list_deployments(app_id: str) -> List[Dict[str, Any]]` — the app's deployed versions, newest first (the rail). Answered by role: the developer org sees its FULL rail (published or not); other callers see only versions serving on rows visible to them. Each entry carries its deployment `state`, its `buildStatus` (`'ok'` = servable bytes exist), the `buildPhase` the build reached and `buildEndedAt` (always present: epoch seconds, or `None` until the build ends), and a `rungs` list naming the audiences currently serving that version, and `uses` (what the version uses: one `ConnectionUse` per node that takes a connection in each of the app's pipes, with `pipe`).
- `async build_log(app_id: str, registry_version: int) -> Dict[str, Any]` — one version's durable server build log: the full phase-by-phase output of the build worker (error detail never rides the rail rows). Long logs serve their tail; an empty `log` means no log exists for the version. Developer-org gated. Returns `{'appId', 'version', 'log'}`.
- `async publish_app(app_id: str, registry_version: int, target: str) -> Dict[str, Any]` — bind a deployment to an audience; one verb covers first publish, promote, and rollback (the binding is a pure pointer). `'@public'` requires the deployment be `'ready'` (approved); `'@me'` and a team accept any non-`'failed'` deployment. Returns `{'publish': <the binding row>, 'uses'?, 'unavailable'?}`: `unavailable` lists the uses no active connection provides at the target's levels, and the uses waiting for an owner's consent (`reason` `admin_consent_needed`), as in §What a version uses (a warning; the publish stands).
- `async remove_app_publish(app_id: str, target: str) -> Dict[str, Any]` — remove an audience binding; the app stops serving to that audience. SOFT: registry versions and audit history survive; publishing again revives it.
- `async disable_app_publish(app_id: str, target: str) -> Dict[str, Any]` — disable an audience binding: serving stops, but the row STAYS in the where-live listing marked `'disabled'` (a visible off switch), unlike remove which hides it. Publishing any version to that audience re-enables it. Returns the `publish` binding row.
- `async where_app(app_id: str) -> List[Dict[str, Any]]` — the reverse index: which audiences serve which version. Returns pin rows (`{'rung', 'handle', 'audience', 'version', 'appVersion', 'state', 'deployedAt'}`): show `handle`, pass `audience` back unchanged as the publish/remove target.
- `async wait_for_app_build(app_id: str, registry_version: int, *, timeout=600.0, interval=3.0, on_status=None) -> Dict[str, Any]` — wait for a version's server build to finish (deploys return at once with `buildStatus: 'queued'`; publish needs `'ok'`); a version with no build (a pipeline) returns at once. Raises on a failed build or deploy, an unknown version, or the timeout
- Pure helpers exported from `rocketride` (twins of the TypeScript `deploy-helpers`): `parse_registry_version(value)` (positive int; accepts `3`, `'3'`, `'v3'`), `pick_publish_version(rail)` (newest non-failed version), `resolve_deploy_teams(client, deployments)`, `team_name_of(teams, team_id, own_user_id)`, `wire_team_id_of(team_id, own_user_id)`, `resolve_team_arg(value, teams)` (passes what was typed through: the server resolves `'@me'`, `'@public'`, `'@<team>'` by name in any case and a row's audience; `team_name_of` and `wire_team_id_of` are deprecated pass-throughs, as rows carry their `handle` and every verb takes a row's `teamId` back unchanged), `pipeline_name_from_path(path)`, `registry_id_of(slug, developer_id)` (the `<developerId>.<slug>` row name; `LOCAL_DEVELOPER_ID` when the org has none)
- `async developer_status() -> Dict[str, Any]` — the caller org's developer namespace (the `<developerId>` half of its app ids): `{'developerId', 'stripeAccountId', 'stripeAccountStatus'}`, `developerId` None until an org admin registers one
- `async register_developer(developer_id: str) -> Dict[str, Any]` — claim the org's developer id slug (org.admin, SaaS only)
- `async submit_app(app_id: str, registry_version: int) -> Dict[str, Any]` — submit a deployed version for store review: flips the deployment `'private'` to `'submit'` (it enters the review queue). Developer-org and developer-namespace gated. Returns the refreshed `artifact` rail entry.
- `async withdraw_app(app_id: str, registry_version: int) -> Dict[str, Any]` — withdraw a pending review (the developer's own cancel): flips `'submit'` back to `'private'`; history records the withdrawal. Only a version in `'submit'` withdraws.
- `async reply_app(app_id: str, message: str, registry_version: Optional[int] = None) -> Dict[str, Any]` — append a developer message to the app's review thread (the same history stream `deploy.history()` reads). Returns `{'replied': True, 'appId': app_id}`.

```python
rail = await client.list_deployments('acme.reports')
latest = rail[0]
if latest['buildStatus'] != 'ok':
    print((await client.build_log('acme.reports', latest['registryVersion']))['log'])
else:
    await client.publish_app('acme.reports', latest['registryVersion'], '@QA')
    await client.submit_app('acme.reports', latest['registryVersion'])
```

## 11. Account & Billing

### `client.account`

Account management: profile, API keys, organization, members, and teams.

**Profile:**

- `async get_profile() -> AccountProfile` — fetch the current user's profile.
- `async update_profile(**fields: str) -> None` — persist profile fields (`displayName`, `givenName`, etc.; all values strings, empty string = no change).
- `async set_team_order(order: list[str]) -> None` — set the user's team order in the active org: the first team publishing a name answers `@team` calls; the first team overall is the HOME team (runs of pipelines you send bill to it) and must carry `task.control`. Teams left out follow in membership order.
- `async set_dev_team(team_id: str) -> None` — make a team the HOME team: move it to the front of the team order.
- `async set_default_org(org_id: str) -> None` — switch the active org; the server tells all your connections (`apaext_org_changed`), and each keeps its current org until it reconnects.
- `async delete_account() -> None` — permanently delete the current user's account.

**Organization:**

- `async get_org(org_id: str) -> OrgDetail` — org detail (id, name, plan, memberCount, teamCount).
- `async update_org_name(org_id: str, name: str) -> None`

**API keys:**

- `async list_keys() -> list[ApiKeyRecord]`
- `async create_key(*, name: str, permissions: list[str] | None = None, expires_at: str | None = None, team_id: str | None = None, endpoints: list[str] | None = None) -> CreateKeyResult` — create a personal access token; returns `{'key': '<raw key>'}` (shown once — store it). With `team_id=None` the key inherits the user's teams and permissions; with `team_id` set, `permissions` must be provided and the key is scoped to that team. `endpoints` scopes the key to task addresses (`developerId.pipelineId.source`, or `developerId.pipelineId.*` for any source of that pipe); a key created with a scoped key inherits that scope and team and may only narrow them. Effective permissions are always intersected with the user's at auth time.
- `async revoke_key(key_id: str) -> None`

**Members:**

- `async list_members(org_id: str) -> list[MemberRecord]`
- `async invite(org_id: str, *, email: str, given_name: str, family_name: str, role: str, team_assignments: list[TeamAssignment] | None = None, dev_team_id: str | None = None) -> InvitedMember`: returns `{userId, displayName, email, role, status, devTeamId, teamOrder}` (`devTeamId` is the invitee's HOME team, the first of their team order). `dev_team_id` must be one of the `team_assignments` teams that grants `task.control`; when the invitee's `role` is `'admin'` any org team qualifies, a `'member'` invitee still needs that grant on the chosen team. `invite_member` takes the same arguments, returns `None`, and is deprecated.
- `async update_member_role(org_id: str, user_id: str, role: str) -> None`
- `async remove_member(org_id: str, user_id: str) -> None`
- `async resend_invite(org_id: str, user_id: str) -> None` — resend the invite email to a pending member.

**Teams:**

- `async list_teams(org_id: str) -> list[TeamRecord]`
- `async get_team_detail(org_id: str, team_id: str) -> TeamDetail` — full detail including member list.
- `async create_team(org_id: str, name: str) -> None` / `async delete_team(org_id: str, team_id: str) -> None`. A new team's name is at most 32 characters, counted after trimming and Unicode NFC normalization, and may not match another team's name in the organization ignoring case (or how a character is encoded); the server stores the NFC form. Teams made before this rule keep their names, however long.
- `async add_team_member(org_id: str, *, team_id: str, user_id: str, permissions: list[str]) -> None`
- `async update_team_member_perms(org_id: str, *, team_id: str, user_id: str, permissions: list[str]) -> None`
- `async remove_team_member(org_id: str, *, team_id: str, user_id: str) -> None`

```python
new_key = await client.account.create_key(name='ci-runner')
```

**Stored environment variables (removed):** `get_environment_keys()`, `get_env(scope, scope_id=None)` and `set_env(scope, env, scope_id=None)` keep their signatures but always raise `CommandException` (`rocketride.core.exceptions`): "Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections)." They send nothing to the server. Do not call them. Nothing fills a `${...}` placeholder in a pipeline: a node's key is its connection, chosen in Settings > Agent Connections. `client.set_env(env)` on the client itself is a different call and still works (section 2).

#### What members can do vs admins

Every operation above is role-checked server-side; an unauthorized call is refused with an explicit error (`'Admin role required ...'`) — nothing fails silently. The split for the documented operations:

- **Any org member**: their own profile (`get_profile`, `update_profile`, `set_team_order`, `set_dev_team`, `set_default_org`); their OWN API keys (`list_keys`, `create_key`, revoking their own); reading the org (`get_org`); listing members and teams and reading a team's detail; billing reads (`get_details`, `get_credit_balance`, `get_product_prices`) and promo codes (`validate_promo_code`, `redeem_promo_code`).
- **Org admin only**: renaming the org (`update_org_name`); member management (`invite`, `invite_member`, `update_member_role`, `remove_member`, `resend_invite`); revoking ANOTHER member's key (own-org keys only); creating teams (`create_team`); and every billing operation that moves money or reads the org's ledger — checkout/subscribe, portal, cancel, upgrade, credit purchases and top-ups, `get_usage_by_user`/`get_usage_by_team`/`get_usage_by_publication`, `get_transactions`, `get_transaction_distinct`.
- **Team admin** (the `team.admin` permission on that team; org admins pass implicitly): `delete_team`, `add_team_member`, `update_team_member_perms` and `remove_team_member`.

### `client.billing`

Billing and subscription operations: plans, checkout, portal, and compute credit wallets.

**Subscriptions:**

A call that takes an `app_id` takes `'rocketride.platform'` for RocketRide's own plans (Builder, Pro, Team), and an app's registry name for that app's plans.

- `async get_details(org_id: str) -> list[BillingDetail]` — per-app subscription rows for the org.
- `async get_product_prices(app_id: str) -> list[AppPrice]` — active plans for an app, month-first, formatted for a plan picker.
- `async create_checkout_session(org_id: str, app_id: str, price_id: str, promotion_code: str | None = None) -> SubscribeResult` — create a Stripe subscription; returns `{'clientSecret', 'subscriptionId', 'status', 'intentType', 'trialDays'}`. `clientSecret` is `None` when the first invoice is $0 — the subscription is already active. `intentType` is `'payment'`, or `'setup'` for a plan with a free trial (the card is saved, nothing is charged yet: confirm a SETUP); `trialDays` is the plan's trial length (0 = none); with a trial and a card on file `clientSecret` is `None` and the trial has started.
- `async confirm_pending(org_id: str, app_id: str, subscription_id: str) -> dict` — call after the browser confirmed the checkout, before Stripe's webhook lands; the server checks the subscription with Stripe and returns `{'status'}` (`incomplete`, or `active` / `trialing` / `past_due` when Stripe already reports it).
- `async validate_promo_code(org_id: str, code: str, price_id: str | None = None) -> PromoValidation` — resolve a promo code without side effects; unknown/expired codes return `{'valid': False, 'reason': ...}` and never raise. Pass `price_id` to also get the discounted first-invoice amount.
- `async redeem_promo_code(org_id: str, code: str) -> PromoRedemption` — redeem a credit-grant code ($0 subscription + immediate credits; `mode: 'credits_only'` when already subscribed). Discount-only codes are rejected — apply those at checkout.
- `async create_portal_session(org_id: str, return_url: str) -> dict` — Stripe Billing Portal session; returns `{'url'}`.
- `async cancel_subscription(org_id: str, app_id: str) -> dict` — schedule cancellation at period end (access retained until then).
- `async upgrade_subscription(org_id: str, app_id: str, new_price_id: str) -> dict` — swap to a different plan with automatic proration.

**Compute credits:**

- `async get_credit_balance(org_id: str) -> CreditBalance` — the org's credit balance with lifetime stats; cheap and safe to poll (~1 req/s).
- `async list_credit_packs() -> list[CreditPack]` — purchasable credit packs from the catalog.
- `async purchase_topup(org_id: str, price_id: str) -> dict` — charge the card on file for a top-up pack; returns `{'status'}` (`'succeeded'` or `'requires_action'`) plus `clientSecret` for 3DS when needed.
- `async create_credit_checkout(org_id: str, pack_id: str, return_url: str) -> dict` — one-off Stripe Checkout for a credit pack; returns `{'url'}`.
- `async create_topup_checkout(org_id: str, price_id: str, return_url: str) -> dict` — hosted Stripe Checkout for a token top-up pack, named by its Stripe price id; unlike `purchase_topup` it needs no card on file and no subscription (the tokens are credited when Stripe confirms the payment); org admins only; returns `{'url'}`.

**Transactions and usage:**

- `async get_transactions(org_id, scope=None, scope_id=None, page=None, page_size=None, since=None, sort=None, filters=None, search=None) -> TransactionsResult` — paginated credit-ledger detail. `scope` is `'org'`, `'team'`, or `'user'` (with `scope_id` for the latter two); an option left as None is not sent and the server's default applies (scope `'org'`, page 1, 50 rows); `since` is an ISO datetime; `sort`/`filters`/`search` follow the platform list convention (`field__gte`/`field__lte` for ranges).
- `async get_transaction_distinct(org_id: str, field: str) -> list` — distinct values of one ledger column (e.g. `'type'`) for checklist filters.
- `async get_usage_by_user(org_id: str)` / `async get_usage_by_team(org_id: str) -> list[UsageRollup]` — per-user / per-team consumption rollups, descending.
- `async get_lots(org_id: str, resource: str | None = None) -> list[TokenLot]` — the org's token lots (any member): the open ones in the order they are used (`order` 1 is used next), then the ones used up or expired in the last 180 days; each `{id, grantedAt, source, resource, units, remaining, paidCents, expiresAt, order}` (a lot holds ONE resource: `units` and `remaining` are amounts of `resource`, tokens only when it is `"tokens"`; `paidCents` is `None` for a free lot).
- `async get_usage_day(org_id: str, day: str, group_by: UsageGroupBy) -> UsageDayResult` — one UTC day (`'YYYY-MM-DD'`) of usage, grouped by `'user'`, `'team'`, `'subject'` (the publication), `'app'`, or `'detail'` (one row per user, team, publication and app, with all four ids and their labels); returns `{day, total: {tokens, requests}, rows}`, biggest token use first. Day detail is kept 180 days: an older day answers no rows and `detailUntil`.
- `async get_usage_days(org_id: str, since: str, until: str) -> UsageDaysResult` — daily totals `{days: [{day, tokens, requests, resources}]}`, oldest first; `since` inclusive, `until` EXCLUSIVE.
- `async get_usage_month(org_id: str, period_from: int, period_to: int, group_by: UsageGroupBy) -> list[UsageRow]` — usage per month (`YYYYMM`, both inclusive; sent as `from` / `to`) and group, newest month first; monthly totals are kept without limit.
- `async get_history(org_id: str, cursor: str | None = None, limit: int | None = None) -> BillingHistoryPage` — `{items, next?}`, newest first: payments, token grants and days of usage for the last 180 days, then one `rollup` line per kind (`rollupKind`) per month; each item has a stable `id`.
- `async get_earnings(org_id: str, period_from: int, period_to: int) -> EarningsResult` — what the org earned as a PUBLISHER: `rows` (one per published name, `kind` `'usage'` | `'subscription'` and month, with `requests`, `units` (what was used through the name, every resource added up), `state` `'accruing'` | `'held'` | `'payable'` | `'paid'` and `payDate`) for the months asked, and all-time `totals` `{earnedCents, paidCents, owedCents}`. Rows never name who paid.
- `async get_payouts(org_id: str) -> list[Payout]` — the org's monthly payouts as a publisher, newest first.
- `async get_shares(app_id: str) -> PublicationShares` — the revenue shares in force for a name the caller's org publishes (`{appId, usageSharePct, developerSharePct}`); any member of the publisher org.
- `async get_usage_by_publication(org_id: str, since: str | None = None, until: str | None = None) -> list[PublicationUsage]` — the org's OWN named-pipe usage per publication served (`pipe`, `rung`, `team`, `teamName`, `version`, `requestCount`, `credits`), descending; `since`/`until` are ISO datetimes bounding the UTC days counted; never other orgs' calls.

### `client.credentials` (Agent Connections)

The person's connections, as Settings > Agent Connections uses them; no call ever returns a secret. A connection is a keyring entry of one type, owned by the person (`scope='user'`), a team (`'team'`) or the workspace (`'org'`), with a name (1 to 64 letters, digits, spaces, `-`, `_`, `.`; compared without regard to case). A node names it in the pipeline file (`"config": {"connection": "OpenAI", ...}`), and a run finds that name for the node's type as the caller's own, else their home team's, else the workspace's; one found that is disabled, needs signing in again, or does not allow the node's value refuses the run (nothing falls through). ROCKETRIDE_PIPELINES.md "Connections" has the whole rule.

- `async context() -> ConnectionsContext` — who the person is to the screens: `user`, `homeTeam`, `teamsAdministered`, `workspace`, `workspaceAdmin`.
- `async types() -> list[CredentialTypeInfo]` — each type: `type`, `label`, `standardName` (the label made a name, `SharePoint (app)` → `SharePoint app`; what a node usually names), `description`, `fields`, `scopes` (each setting a connection of the type narrows: `{field, kind: 'choice' | 'number' | 'text', title, choices?, min?, max?}`, a choice `{value, title, service, serviceTitle, serviceKind?, deprecated?}`, `serviceKind` the first word of the service's `classType`; absent on a type that narrows none), `sendingFields` (the fields that decide where the key goes).
- `async list(*, type=None, scope=None, status=None) -> list[CredentialRecord]` — every connection the person can see: their own, their home team's, those of teams they administer, the workspace's. Each row: `id`, `scope`, `scopeId`, `scopeName`, `type`, `name`, `status`, `canEdit`, `used` (True when it is the row the person's own lookup of that type and name finds; a team's row the person overrides is False), `fields`, `scopes`, `createdAt`, `updatedAt`.
- `async get(credential_id) -> CredentialRecord` — one connection, with `secretFieldsHeld` (names only), or `heldUnknown` and `heldUnknownReason` when not known.
- `async create(*, type, scope, name, secret_fields, fields=None, team_id=None, scopes=None) -> CredentialSummary` — anyone creates their own; a team's takes an admin of that team, the workspace's a workspace admin. A connection of the same type and name as a team's or the workspace's is an override: the person's own runs use it. Each setting `scopes` leaves out (every one when it is None) allows everything: every choice, a number setting's whole range, every text value (`['*']`); an empty list allows nothing. `create` needs no `destination`.
- `async update(credential_id, *, name=None, fields=None, secret_fields=None, destination=None, status=None, scopes=None, clear_secret_fields=None) -> CredentialRecord` — rename (a pipeline naming the old name does not find it after the rename), enable or disable, change fields or the key, or replace what it allows (`scopes` replaces the whole map; the last write wins). `scopes` is never one of the `fields` (refused as `fields.scopes`).
- `async delete(credential_id)` — deletes it; a person who overrode a team's or the workspace's is back on that one.
- `async test(credential_id) -> CredentialTestResult` — `{ok, available, message?, results?, untested?}`; `available: False` means the type has no test, and a wrong key shows on the node's first call.

What a connection allows is a map by setting name (`CredentialScopes`): `{'model': ['claude-haiku-5-5']}`, `{'model': '*'}` (every choice, those added later included), `{'database': ['sales', 'logs-*']}`, `{'size': {'min': 1, 'max': 8}}`. A setting absent from the map allows nothing. In a text list, `*`, `?`, `[` and `]` make a value a pattern (`logs-*`), never the name it spells, so a database, bucket, collection or user whose name contains one cannot be reached through a connection.

```python
import os

openai = next(t for t in await client.credentials.types() if t['type'] == 'openai')
await client.credentials.create(
    type='openai',
    scope='user',
    name=openai['standardName'] or 'OpenAI',
    secret_fields={'apikey': os.environ['OPENAI_KEY']},
    scopes={'model': ['gpt-5.5', 'gpt-6.1-terra']},
)
# The pipeline names it: {'id': 'llm_1', 'provider': 'rocketride.llm_openai', 'config': {'connection': 'OpenAI', 'model': 'gpt-5.5'}}
for row in await client.credentials.list(type='openai'):
    print(row['name'], row['scope'], row['used'])
```

A start the server refuses for a node's connection raises `TASK_AUTH_REQUIRED` with `missing` (§Error Handling). Validate first: `client.validate(pipeline)` answers `credentials`, one entry per node that takes a connection (§`validate`). A started run's `credentials` is `{<node id>: NodeConnection}` (`{id, name, level}`): which connection each node got.

### `client.consent` (allowed agents and publishers)

A run of an agent or app published by another organization, or one in which a node that takes a connection is not a platform node (it receives the key itself), needs the consent of each connection's owner before its first start. RocketRide's own and your organization's publications made of platform nodes, and the open-source server, never ask. A run with no person behind it (a schedule, a webhook, run-now) is not asked either: it needs the same consents, already given by each connection's owner for the pipeline, and is refused with `admin_consent_needed` until then. Until it is given, the start is refused with `TASK_AUTH_REQUIRED`: `missing` entries with reason `consent_needed` (the person may answer) or `admin_consent_needed` (only an admin of a team's or the workspace's connection may), and `err.consent`, a `ConsentQuestion`: `{subject: {kind: 'pipeline' | 'app', publisherOrgId, publisher, name, version}, uses: [{node, type, label, name, level, connectionId, settings, platformNode, answerable, granted, ...}]}`. Consent is asked again when a later version uses another connection or a wider setting, or when the name finds another connection.

- `async answer(subject, uses, *, scope='subject') -> ConsentAnswerResult` — allows each use the caller may answer for: `scope='subject'` ("allow this agent") or `'publisher'` ("trust this publisher", never for a node that is not a platform node). Answers `{'grants', 'refused'}`; each refused use has its `text`.
- `async request(subject, uses) -> ConsentRequestResult` — for a team's or the workspace's connection the caller may not answer for: a request that waits for that level's admins. Answers `{'requests', 'refused'}`.
- `async list() -> ConsentListing` — `{'grants', 'requests'}`: the grants the caller may revoke and the waiting requests they may answer, each with an `id`.
- `async revoke(id)` — ends the live runs that rest on the grant, each stopped with reason `consent revoked` (a run another grant still covers goes on), and the next start it covered asks again. It ends the runs on the server process that takes it and on every process its message reaches; a run on a process the message does not reach continues until it ends, and the failure is logged. Returns `{id, revoked, ended}`. `async refuse(id)` — turns a waiting request down.
- `ConsentApi.answer_for(question)` (`from rocketride.consent import ConsentApi`) — the `(subject, uses)` to answer for every use in a question the person may answer and has not.

```python
from rocketride.consent import ConsentApi
from rocketride.core.exceptions import CommandException

try:
    await client.use(pipeline=pipeline)
except CommandException as err:
    if err.code != 'TASK_AUTH_REQUIRED' or not err.consent:
        raise
    # After the person says "allow this agent":
    subject, uses = ConsentApi.answer_for(err.consent)
    result = await client.consent.answer(subject, uses)
    for_admins = [u for u in err.consent['uses'] if not u['answerable'] and not u['granted']]
    if for_admins:
        await client.consent.request(subject, for_admins)
    print([r['text'] for r in result['refused']])
```

#### Updating a connection's key

An `update`'s `secret_fields` sets only the secret fields it names: each replaces its own and every other secret field the connection holds is kept, so a database login's read-only password and client key stay when its password changes. When the same update moves where the key goes (below), they replace the held ones whole, every required one included. `{}` is refused: a field left out is kept, so it would change nothing. To remove a held optional secret field, name it in `clear_secret_fields`; a required one is refused, since it can only be replaced.

An `update` that sends `secret_fields` must also send `destination`: the connection's sending fields as you read them, `{field: value}`. The server refuses the key when the connection will send it anywhere else after this update, so a member who moved the connection after you read it never receives your key. When the same update writes `fields` (they replace the connection's fields whole), `destination` is where the connection will send the key after it: the sending fields among those new `fields`, and for one left blank the field's declared default. `list()` shows a connection's fields as they are stored. A type with no sending fields (`sendingFields == []`) needs none.

An `update` whose `fields` change a sending field of a connection that holds a key, without a new key, is refused. Every non-secret field is a sending field, so this holds for a change of `url`, `region`, `user`, `accessKeyId` or any other such field: only the name, the status and what the connection allows (`scopes`) change without the key. The refusal names the first such field (`field` `'fields.url'` for a changed URL; `fields` names every one) and `requires` `'secretFields'` (the wire name of `secret_fields`), "Changing url needs the key entered again: a connection's key goes only where it was entered for". Nothing was written. Send the key again in `secret_fields` (with `destination` stating the new place). A connection that holds no key moves without one.

A script must read the connection, take its sending fields (named by `types()`, valued by `list()`; one the row leaves blank is read as its declared default, the `default` of its entry in the type's `fields`, so take that), check they point where it means the key to go, and send them back as `destination`. Echoing them unchecked states whatever someone else last set: a script that reads the connection and sends its fields back unchecked gets no protection from this rule. Check the address before you send a key, as the example below does.

```python
from rocketride.core.exceptions import CommandException

row = next(c for c in await client.credentials.list() if c['id'] == connection_id)
kind = next(t for t in await client.credentials.types() if t['type'] == row['type'])
# Each sending field as the server reads it: the row's value, or its declared default when the row leaves it blank
defaults = {f['path']: f.get('default') for f in kind['fields'] if 'path' in f}
destination = {}
for n in kind.get('sendingFields', []):
    value = row['fields'].get(n)
    value = defaults.get(n) if value in (None, '') else value
    if value not in (None, ''):
        destination[n] = value
# EVERY sending field must be what you approved, not only the URL, defaults included: an unexpected caCertificate
# would let whoever holds that CA stand in for the server. Here the key goes to this URL, with no CA of its own.
if destination != {'url': 'https://qdrant.example.com'}:
    raise RuntimeError(f'connection points at {destination}')
try:
    updated = await client.credentials.update(connection_id, secret_fields={'apikey': new_key}, destination=destination)
    print('key goes to', updated['sendingTo'])
except CommandException as e:
    if e.code == 'TASK_INVALID_ARGUMENT' and e.requires == 'destination':
        print(e.field, e.fields, e)  # read the connection again; see below
    raise
```

The refusals (`CommandException`, `code` `TASK_INVALID_ARGUMENT`; the words name fields, never values). Only a missing `destination` and a connection that points elsewhere carry `requires` `'destination'`; a `destination` of the wrong shape carries `field` alone:

- no `destination` (`requires` `'destination'`): `field` `'destination'`, "Say where this key goes: read the connection (credentials list) and send destination with its sending fields (credentials types names them as sendingFields), as you checked them";
- not an object, or naming a field that is not a sending field (no `requires`: fix the call): `field` `'destination'`, "destination is an object of the connection's sending fields by name" / "destination names apikey: no field deciding where a qdrant connection's key goes, which are url, caCertificate";
- not where the connection points (it was moved after you read it; `requires` `'destination'`): `field` `'destination.url'`, `fields` `['destination.url', ...]`, "This key would go elsewhere than you see: the connection's url is not what destination says. Read the connection again, check where it points, and send the key again with its sending fields as destination". Nothing was written: read the connection again, check it, and resend.

## 12. Dashboard & Tasks

Server-state snapshots and paginated task/connection views. These require the `task.monitor` permission (or wildcard `*`); a denied call raises `RuntimeError`.

- `async get_dashboard() -> DASHBOARD_RESPONSE` — a point-in-time server dashboard snapshot: `overview` metrics (e.g. `totalConnections`, `activeTasks`), `connections`, and `tasks`.
- `async list_connections(req: Optional[LIST_PAGE_REQUEST] = None) -> LIST_CONNECTIONS_RESPONSE` — one page of the caller's active connections, in the standard envelope `{'rows', 'total', 'page', 'pageSize'}`. `req` may carry `page`, `page_size`, `search`, `sort`, `filters` (server defaults apply for omitted keys). Default sort: registration order.
- `async list_tasks(req: Optional[LIST_PAGE_REQUEST] = None) -> LIST_TASKS_RESPONSE` — one page of the caller's tasks in the same envelope. Default sort: creation order.

```python
page = await client.list_tasks({'search': 'ocr', 'page_size': 10})
print(f'{page["total"]} tasks, showing {len(page["rows"])}')
```

## 13. Database

`client.database` issues raw SQL or Cypher directly against a database pipeline node (via the node's tool functions), **bypassing the LLM translation layer** the default `chat()` flow uses — and its safety checks: you are responsible for the statements you pass. On every method, `node_id=''` broadcasts to all tool-lane nodes and the first database node handles it; a transaction broadcasts only its `begin`, and its later calls go to the node that answered. Empty token/sql raise `ValueError`; server failures raise `RuntimeError` (`PipeException` inside a transaction).

A `query` is a standalone tool call: one statement, committed when it succeeds. A transaction belongs to one pipe: `transaction()` opens a pipe on the control, sends `begin` on it, runs each statement as a tool call on that pipe, and ends with `commit` or `rollback` and the pipe's close. There is no session id: the server refuses `session_id`, and so does the SDK, client-side.

- `async database.query(*, token: str, sql: str, node_id: str = '', session_id: str = '', params: list | dict | None = None) -> Dict[str, Any]` — execute a raw SQL/Cypher statement. `params` binds positional placeholders for SQL nodes (e.g. `[1, 'foo']` for `$1`, `$2`), or named placeholders as a dict for the graph nodes `rocketride_graph`, `graph_neo4j` and `graph_falkordb` (e.g. `{'rows': [...]}` for `UNWIND $rows`; bound values need no escaping and do not count toward `rocketride_graph`'s query-length limit). A non-empty `session_id` raises `ValueError` naming `transaction()`. Returns `{'rows': [...], 'affected_rows': int}`; `graph_falkordb` adds `'truncated': True` when it saved a write but cut its rows, at `max_execute_rows` or at the server's `RESULTSET_SIZE`.
- `async database.transaction(*, token: str, node_id: str = '') -> DatabaseTransaction` — begin a transaction on a pipe of its own (`from rocketride.database import DatabaseTransaction`). A refused `begin` (e.g. `allow_execute` off) closes the pipe and raises `PipeException`. With `node_id=''`, `begin` broadcasts to the pipe's tool-lane nodes and the first database node takes it; `begin`'s answer names that node (`nodeId`), and the transaction's later calls go to it instead of being broadcast, so no other node with an `execute` tool runs a statement outside the transaction. A server whose `begin` names no node leaves them broadcast: pin `node_id` then when the pipeline has more than one node with an `execute` tool. The handle:
  - `async tx.query(*, sql: str, params=None) -> Dict[str, Any]` — run a statement inside the transaction. A failed statement leaves the transaction open, as the node does: roll back, or `ROLLBACK TO SAVEPOINT <name>` after a `SAVEPOINT <name>`, before sending more (PostgreSQL refuses the commit until then). A statement that fails with `code` `PIPE_RECLAIMED` is the exception: the transaction has ended, and a savepoint rollback after it raises `RuntimeError`
  - `async tx.commit() -> Dict[str, Any]` — commit and close the pipe, whatever the commit answers; raises `RuntimeError` once the transaction has ended. A refused commit raises `PipeException` with `code` `TRANSACTION_NOT_COMMITTED` only when nothing was written in the transaction (a savepoint statement aside), and then nothing was committed; with `code` `PIPE_RECLAIMED` the pipe was reaped idle and the commit never ran, but on MySQL a DDL statement in the transaction had already committed the work before it. Every other failure, an answer that never came (`ConnectionError`, a timeout) included, leaves the outcome unknown: once any statement or insert-lane batch was sent in the transaction, whatever its SQL, some of it may be in the database, so neither a transaction of plain inserts lost with its connection nor, on PostgreSQL, a commit refused after a failed statement carries the code
  - `async tx.rollback() -> Dict[str, Any]` — roll back and close the pipe. Once the transaction has ended it never raises (so a rollback in an `except` never replaces the error it handles): `{'ok': True}` only when it certainly ended without a commit (rolled back, closed, or a commit refused with `TRANSACTION_NOT_COMMITTED`); `{'ok': False}` when it committed or when a commit's outcome is unknown (any other commit failure, the database refusing the COMMIT itself included, or an answer that never came or has not come yet) — the server may have applied it, so do not repeat its work on `{'ok': False}`. A rollback undoes only what the database itself can roll back, though it answers `{'ok': True}`: not work a statement commits by itself (MySQL DDL, which commits the transaction's earlier work too), and not writes to a table engine without transactions (MySQL's MyISAM) or to a database without them (ClickHouse)
  - `async tx.close() -> None` — close the pipe; an uncommitted transaction is rolled back by the server. Never raises; idempotent
  - `tx.is_open` — whether it still takes statements
  - `async with await client.database.transaction(...) as tx:` commits when the block ends and rolls back when it raises (a failing rollback never replaces the block's error); the pipe is closed either way
  - **Idle reap:** the server reaps a pipe that receives no call for 60 seconds and rolls its transaction back; like `tx.rollback()`, that undoes only what the database itself can roll back. The SDK sends no keepalive: keep a transaction's statements together and never hold one open across a wait for a person. After a reap the next statement or commit fails with `code` `PIPE_RECLAIMED`, the commit never ran, and `tx.rollback()` answers `{'ok': True}`; an `async with` block that caught that error and went on raises it again when it ends, unless it called `tx.rollback()` or `tx.close()`. The server remembers the last 1,024 pipes it reaped: a call on one reaped before those fails as on an unknown pipe, without the code. Of the pipes one task token opened, it keeps only the last 256 whose slot went to a later request, so on a busy token a late call can lose the code sooner. After a commit that failed so, `tx.rollback()` answers `{'ok': False}`; after a statement that did, `tx.rollback()` raises an error too, not always the same one (keep the statement's own error if you need it), and the transaction has then ended
  - **The insert lanes join it; a generated query is refused.** Nothing on the pipe waits for the transaction to end: the node's insert lanes run inside the open transaction and see its uncommitted writes, each batch in a savepoint released when the whole batch succeeds and rolled back to when it fails, which undoes what the database itself can roll back (as for `tx.rollback()`). The node's generated-query tools (`get_data`, `get_sql`) and its questions lane are refused while the transaction is open, on every database, before the LLM is asked: send the transaction's SQL with `tx.query()`, or commit or roll back first. After a failed statement has aborted the transaction, nothing more runs in it until you roll back
- `async database.begin_transaction(...)`, `async database.commit(*, token, session_id, ...)`, `async database.rollback(*, token, session_id, ...)` — **removed**: kept so old calls get a clear answer; each raises `ValueError` naming `transaction()`, `tx.commit()` and `tx.rollback()`, and sends nothing.
- `async database.dialect(*, token: str, node_id: str = '') -> DatabaseDialect` — discover the underlying engine: `POSTGRES` (`'postgres'`), `MYSQL` (`'mysql'`), `NEO4J` (`'neo4j'`), or `ARANGO` (`'arango'`, ArangoDB, a graph database). Raises `ValueError` when the node reports no dialect (i.e. it is not a database node).
- `async database.dialect_name(*, token: str, node_id: str = '') -> str` — the same `dialect` call, returning the node's identifier as a plain string (`'postgres'`, `'mysql'`, `'neo4j'`, `'arango'`, or any identifier a later database node reports). Raises `ValueError` when the node reports no identifier.

```python
async with await client.database.transaction(token=token, node_id='db_postgres_1') as tx:
    await tx.query(sql='INSERT INTO t (a) VALUES ($1)', params=[42])
    await tx.query(sql='UPDATE totals SET n = n + 1')
# committed here; rolled back if the block raised; the pipe is closed either way

# Or by hand: close() in a finally releases the pipe on every path
tx = await client.database.transaction(token=token, node_id='db_postgres_1')
try:
    await tx.query(sql='INSERT INTO t (a) VALUES ($1)', params=[43])
    await tx.commit()
finally:
    await tx.close()
```

**Graph bulk upsert** (`rocketride_graph`, see Pattern 14 in ROCKETRIDE_PIPELINES.md) — named
params, and MERGE then a separate `MATCH ... SET` (works on every AGE version; on AGE 1.6.0 the
MERGE and SET can also run as one call):

```python
rows = [{'id': 1, 'name': 'a'}, {'id': 2, 'name': 'b'}]
graph = {'token': token, 'node_id': 'rocketride_graph_1'}
await client.database.query(**graph, sql='UNWIND $rows AS row MERGE (:Item {id: row.id})', params={'rows': rows})
await client.database.query(
    **graph, sql='UNWIND $rows AS row MATCH (n:Item {id: row.id}) SET n.name = row.name', params={'rows': rows}
)
```

## 14. CLI

The package installs a `rocketride` command-line tool (`pip install
rocketride`, then `rocketride --help`). The TypeScript client installs the
same command with more `app` verbs and `deploy source-config`, but without
`diff` and `otel`, which only this package has. ROCKETRIDE_CLI.md has the
table of which package ships which command. The full reference
(workspace, validate, task, store, app, and deploy verbs, the `--json`
contract, and when to prefer it over SDK code) is ROCKETRIDE_CLI.md; every
deploy and app verb there fronts a `client.deploy.*` method from §Deploy.

## 15. Data Types & MIME

### Pipeline Configuration

```python
pipeline = {
    'components': [
        {
            'id': str,  # Unique component identifier
            'provider': str,  # Component type (e.g., 'rocketride.webhook', 'rocketride.parse', 'rocketride.response_text')
            'name': str,  # Human-readable name (optional)
            'description': str,  # Component description (optional)
            'config': dict,  # Component-specific configuration
            'ui': dict,  # UI-specific configuration (optional)
            'input': [  # Input connections (optional)
                {
                    'lane': str,  # Data lane/channel name
                    'from': str,  # Source component ID
                }
            ],
        }
    ],
    'source': str,  # Entry point component ID
    'schema': int,  # The pipeline format marker: 2
    'project_id': str,  # Project identifier
}
```

### Upload Result

```python
{
    'action': str,  # 'complete' or 'error' (final); progress events use 'open', 'write', 'close'
    'filepath': str,
    'bytes_sent': int,
    'file_size': int,
    'upload_time': float,  # seconds
    'result': dict,  # processing result (on complete)
    'error': str,  # error message (on error)
}
```

### Pipeline Result

`{'answers': list, 'name': str, 'result_types': dict, ...}` — answer values (chat responses) plus dynamic fields based on `result_types`.

### Task Status

`{'state': int, 'completed': bool, 'status': str, 'errors': list, ...}` — `state` is a `TASK_STATE` value: `0` NONE, `1` STARTING, `2` INITIALIZING, `3` RUNNING, `4` STOPPING, `5` COMPLETED, `6` CANCELLED; plus timing/performance fields. `awaitingRequestAfterRestart` (`True`) appears only on a control a restart moved off its engine, which reads stopped until its next request starts or joins the engine of its new pipeline.

### List Envelope

All paginated reads (`deploy.list`, `deploy.versions`, `deploy.history`, `deploy.failures`, `list_tasks`, `list_connections`, `billing.get_transactions`) return `{'rows': list, 'total': int, 'page': int, 'pageSize': int}`.

### MIME Types

The SDK auto-detects MIME types for common file extensions when uploading:

- `.json` -> `application/json`
- `.csv` -> `text/csv`
- `.txt` -> `text/plain`
- `.pdf` -> `application/pdf`
- `.jpg/.jpeg` -> `image/jpeg`
- `.png` -> `image/png`
- `.mp4` -> `video/mp4`
- `.mp3` -> `audio/mpeg`
- Default -> `application/octet-stream`

For data pipes, MIME types determine processing lanes:

- `application/rocketride-question` -> AI chat question format (the `questions` lane; used internally by `chat()`)
- `text/*` -> Text lane
- `image/*` -> Image lane
- `video/*` -> Video lane
- `audio/*` -> Audio lane
- Others -> Data lane

## 16. Profiling

Server-side cProfile sessions for finding where pipeline (or server) time
goes. One session at a time per target; `target` is a task token to profile
that pipeline's subprocess, or omitted to profile the server process.

```python
await client.cprofile_start(target=token, session='slow-parse-hunt')
# ... exercise the pipeline ...
await client.cprofile_stop(target=token)
report = await client.cprofile_report(target=token)  # full pstats text
tree = await client.cprofile_report_tree(target=token)  # call tree
```

- `cprofile_start(target=None, session=None)` — begin a session; returns
  status with session info and start time.
- `cprofile_stop(target=None)` — end it; returns session name and runtime.
- `cprofile_status(target=None)` — active/inactive, owner, runtime.
- `cprofile_report(target=None)` — the full pstats text report of the last
  completed session.
- `cprofile_report_tree(target=None, max_depth=None, min_pct=None,
  include_system=None, thread=None)` — the call tree (an option left as
  None is not sent; the server's defaults are 50, 0.1 and True) with `total_time`,
  `total_calls` and `functions` (exact per-function totals, as the text
  report prints them; a function under several callers splits its numbers
  between its copies in the tree); raise `min_pct` or lower `max_depth` to
  shrink it. Read the
  tree top-down: the widest cumulative-time branch under the run loop is
  the slow pipeline component. Pass `thread` to get one thread's tree
  instead of all threads merged.
- `cprofile_threads(target=None)` — the threads of the last session,
  busiest first: `id` (the `thread` to pass above), `name`, system thread id `tid`,
  `ttot`, `functions` and `calls`. Names are not unique; `tid` is.
- Session failures come back as data, not exceptions: `cprofile_start` while
  a session is active, and `cprofile_stop` with no session (or on a
  server-process session another connection started), return
  `{'status': 'error', 'message': ...}`. With no completed session,
  `cprofile_report` returns a placeholder text, and `cprofile_report_tree`
  and `cprofile_threads` return an `error` key. A missing `task.control`
  permission, or a `target` you may not control, raises `RuntimeError`.

## 17. Exceptions & Error Handling

### Exception Hierarchy

All SDK exceptions derive from `DAPException`, which wraps the raw DAP error result (exposed via `.dap_result`). Catch from broad to narrow:

```text
DAPException                      (base; wraps DAP error responses)
└── RocketRideException           (catch-all for any RocketRide error)
    ├── ConnectionException       (server unreachable, network, connection lost)
    │   └── AuthenticationException   (bad API key / credentials)
    ├── PipeException             (data-transfer failures; also a RuntimeError)
    ├── ExecutionException        (pipeline execution failures)
    └── ValidationException       (invalid input / pipeline configuration)
```

Every `DAPException` also exposes the packet's structured fields, so a caller classifies a failure without matching the message (written for people, and reworded at will):

- `code`: the server's machine-readable code (`TASK_NOT_REGISTERED`, `TASK_COMPLETED`, `TASK_AUTH_REQUIRED`, `NODE_NOT_ENTITLED`, `STORE_VERSION_MISMATCH` for a conditional store write or delete whose file moved on, ...), or `None`.
- `hint`: troubleshooting text the SDK attached for a developer, or `None`.
- `missing`: a tuple of `MissingCredential` dicts, the nodes a `TASK_AUTH_REQUIRED` refusal names (empty for any other failure). Each: `{node, type, label, name?, reason, level?, credentialId?, scopes?, pipe?, text}`. `name` is the connection name the node gives (absent for `no_connection_name`); `level` is whose connection the name found (`user`, `team`, `org`); `credentialId` is that connection's id, only when the person can view it; `scopes`, for `not_allowed`, is each `{field, value}` the connection does not allow; `text` is one sentence naming the connection. The table below gives each `reason`.
- `reason`: set when no node is to blame: `publisher_left` (a personal publication's unattended run whose publisher has left the organization), with an empty `missing`; else `None`.
- `authUrl`: the Agent Connections page; `None` on a server with no public web address (`RR_APP_URL` unset), where a client opens its own connection settings instead.
- `consent`: on a refusal that asks for consent, the `ConsentQuestion` (§`client.consent`); else `None`.
- `errors`: a tuple of `ParamRejection` dicts, the parameters a `TASK_PARAM_REJECTED` refusal names (empty for any other failure). Each: `{name, reason}`. `name` is the public name the call's `params` gave it (empty when `params` as a whole is refused); `reason` names it by that name with the choices, bounds or type it takes (`"linkValidity" must be one of [300, 900, 3600]`), or says `not a parameter of this pipeline`; never the setting inside the pipeline or the value sent.

| `reason` | `text` | Fix |
|---|---|---|
| `no_connection_name` | `has no connection yet: pick one in its settings, or add one` | Add `"connection": "<name>"` to the node's config |
| `name_not_found` | `no <Label> connection called "<name>" is available to you` | Add a connection of that type and name (yours, or an admin's for the team or workspace), or name one the person has |
| `connection_disabled` | `<name> (<whose>) is disabled` | Its owner enables it, or the person adds their own of that name |
| `sign_in_needed` | `<name> (<whose>) needs signing in again` | Its owner signs in again on the connection screen |
| `not_allowed` | `<name> (<whose>) does not allow <what>` | Use a value the connection allows, or its owner allows it (`credentials.update(id, scopes=...)`) |
| `connection_mismatch` | `<name> (<whose>) is for the <field> "<wanted>", not "<held>"` | Name a connection for that value, or set the node to the connection's |
| `no_keyring` | `no keyring on this server` | The server cannot read connections; ask its operator |
| `unavailable` | `the node has no connection of this type in this run` | The run is another person's; its owner fixes it |
| `consent_needed` | `<name> (<whose>) has not been allowed for this agent` | Answer the question: `client.consent.answer(...)` |
| `admin_consent_needed` | `<name> (<whose>) needs an admin's approval for this agent` | `client.consent.request(...)`, or override with your own connection |

`<whose>` is `yours`, `your team's` or `the organization's`. The message reads `The pipeline needs a credential for "<node>" (<type>: <text>)`.

```python
from rocketride.core.exceptions import CommandException

try:
    await client.use(pipeline=pipeline)
except CommandException as e:
    if e.code == 'TASK_AUTH_REQUIRED':
        for entry in e.missing:
            print(f'{entry["node"]}: {entry["text"]} [{entry["reason"]}]')
        print('Connections:', e.authUrl or 'Settings > Agent Connections')
```

### What Actually Raises What

- `connect()` / `login()`: `AuthenticationException` on rejected credentials; transport failures surface as connection errors.
- `use()`: `ValueError` (neither `pipeline` nor `filepath` given, or both), `FileNotFoundError` (bad `filepath`), `RuntimeError` (server refused to start or returned no token).
- `send()` / `send_files()` / `chat()` / pipe `open()`/`write()`/`close()`: `PipeException` on transfer failure. `PipeException` also inherits `RuntimeError`, so legacy `except RuntimeError` handlers still catch it.
- Every other typed API — `terminate()`, `restart()`, `validate()`, `get_services()`, all `fs_*` methods, and the `deploy`, `log`, `account`, `billing`, `database`, dashboard, and app methods — raises **`RuntimeError`** carrying the server's error message when the server signals failure; client-side argument problems raise `ValueError`.
- `ConnectionException`, `ExecutionException`, and `ValidationException` complete the importable hierarchy; current SDK code paths predominantly raise the types listed above.

```python
from rocketride import RocketRideException, AuthenticationException

try:
    await client.connect()
    result = await client.use(filepath='pipeline.pipe')
except AuthenticationException as e:
    print(f'Bad credentials: {e}')
except RocketRideException as e:
    print(f'RocketRide error: {e} (raw: {e.dap_result})')
except RuntimeError as e:
    print(f'Server-reported failure: {e}')
```

## 18. Best Practices

1. **Never block the asyncio event loop.** The SDK's transport, pending-request resolution, event delivery, reconnection, and DVR playback ALL run on the event loop your code shares. A blocking call (`time.sleep`, synchronous file/network I/O, CPU-heavy loops) stalls every in-flight request and every incoming event until it returns. Use `await asyncio.sleep(...)`, push blocking work into `await asyncio.to_thread(...)`, and keep `on_event`/`on_sse`/connection callbacks fast — hand heavy work off to a task or queue.
2. **Start pipelines once, reuse the token.** `client.use()` is time-consuming; a start-ask-stop cycle per request is an anti-pattern.
3. **Use context managers** (`async with RocketRideClient() as client`, `async with await client.pipe(...) as pipe`) for automatic cleanup.
4. **Handle exceptions at the right specificity** — `AuthenticationException` for credential UX, `PipeException` for transfer retries, `RuntimeError` for server-reported command failures, `RocketRideException` as the broad net.
5. **Use `add_monitor` for progress feedback** instead of polling `get_task_status()`; subscriptions survive reconnects automatically.
6. **Provide examples in AI questions** (`addExample`) for consistent formatting, and remember Question builder methods do NOT chain — they return `None`.
7. **Use structured responses** (`expectJson=True`) for data extraction; the answers come back already parsed.
8. **Stream large datasets with pipes** instead of one giant `send()` to bound memory usage.
9. **Enable `persist=True`** for long-running applications so the client reconnects without your intervention.
10. **Validate before you deploy**: `client.validate()` for pipeline configs, `client.deploy.preview()` for cron — both use the server's own evaluators, so they can never disagree with execution.
11. **Keep secrets in connections** (Settings > Agent Connections): only a node with no connection takes its key in its own setting. Nothing fills a `${...}` placeholder in a pipeline, and deployed artifacts are immutable and auditable, so never hard-code keys. Any other value is written in the node's setting; a per-request value is a pipeline parameter.
