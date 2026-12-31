---
title: "API Reference (Python SDK)"
sidebar_label: API Reference
description: "API reference for the RocketRide Python SDK: the client's public methods, sub-clients and result types, in one page."
sidebar_position: 10
---

# API Reference

The core public surface of the Python SDK. Constructor options and
environment variables are on [Configuration](/clients/python/configuration);
exceptions on [Error Handling](/clients/python/errors).

## RocketRideClient

### Connection

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `attach` | `async def attach(self, uri: Optional[str] = None, *, timeout: Optional[float] = None) -> None` | - | Opens the WebSocket without authenticating. If `uri` is provided and differs from the current URI, detaches first; if already attached to the same URI, this is a no-op. |
| `detach` | `async def detach(self) -> None` | - | Closes the transport and leaves the client detached. |
| `is_attached` | `def is_attached(self) -> bool` | `bool` | Whether the WebSocket transport is open, regardless of authentication. |
| `login` | `async def login(self, credential: Optional[str] = None, *, uri: Optional[str] = None, timeout: Optional[float] = None) -> ConnectResult` | `ConnectResult` | Authenticates over an attached transport (attaching first if needed). A differing `uri` detaches and re-attaches; a differing `credential` logs out (best-effort) before logging in; logging in again with the same credential is a no-op. |
| `logout` | `async def logout(self) -> None` | - | Deauthenticates (sends `deauth`) and clears client auth state while keeping the attachment. |
| `is_authenticated` | `def is_authenticated(self) -> bool` | `bool` | Whether the auth handshake has succeeded on the current connection. |
| `connect` | `async def connect(self, credential: Optional[str] = None, *, timeout: Optional[float] = None) -> ConnectResult` | `ConnectResult` | Opens the WebSocket and performs DAP auth. Optional `credential` overrides the constructor `auth` for this connection attempt. Optional `timeout` (ms) bounds the connect + auth handshake (non-persist only). In **persist** mode, on failure the client calls `on_connect_error` and retries; on **auth** failure it does not retry. |
| `disconnect` | `async def disconnect(self) -> None` | - | Closes the connection and cancels reconnection. |
| `is_connected` | `def is_connected(self) -> bool` | `bool` | Backward-compatible alias for `is_attached()` — `True` when the WebSocket is open; does not imply authentication. |
| `get_connection_info` | `def get_connection_info(self) -> dict` | `dict` | Returns `{ 'connected': bool, 'transport': str, 'uri': str }`. |
| `get_apikey` | `def get_apikey(self) -> Optional[str]` | `str \| None` | The API key in use. For debugging only; avoid logging in production. |
| `set_env` | `def set_env(self, env: Dict[str, str]) -> None` | - | Replaces the client's environment map. From then on its `ROCKETRIDE_APIKEY` is the credential the next `login()` / `connect()` sends when given none, ahead of the client's own `auth`; the server address is not changed (it is read once, when the client is created); nothing from it is sent to a run. A map without the key, such as `set_env({})`, leaves the credential the client holds: its `auth` until a login replaces it, then the credential of its last login or the `userToken` the server answered with, else the process environment's `ROCKETRIDE_APIKEY`. |

Context manager: `async with RocketRideClient(...) as client:` — entering calls
`connect()`, exiting calls `disconnect()`.

### Pipeline execution

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `use` | `async def use(self, *, token: str = None, filepath: str = None, pipeline: PipelineConfig = None, source: str = None, threads: int = None, use_existing: bool = None, args: List[str] = None, ttl: int = None, pipelineTraceLevel: str = None, name: str = None, env: Dict[str, str] = None, app_id: str = None, app: AppPipeRef = None) -> dict` | `dict` | Starts a pipeline. Requires exactly one of `filepath`, `pipeline` or `app` (an app's own pipe by reference, `{'appId', 'pipe', 'version'}`: the server loads it from that version of the app, which must be one it serves you, runs it only when the version shipped it unchanged; no `token` or `app_id` with it). `pipelineTraceLevel` sets run-log trace verbosity, `name` a task display name; `env` is deprecated and ignored, never sent: a pipeline reads no environment, so a secret comes from the connection a node names (`"connection": "<name>"`) and any other value is typed into the node. The start reply's `'credentials'` names the connection each node runs on (`{<node id>: NodeConnection}`); a node that cannot run on the connection it names refuses the start with `TASK_AUTH_REQUIRED`. `app_id` names the app the pipeline is run for (`developerId.slug`, sent as `appId`, attribution only): the server runs the spec in the app's namespace, stamps the usage with it and answers with `'appId'`; you pay as without it. `token` overrides the pipeline-id segment of the address (the pipeline's `project_id`); it is not a credential. The config's `project_id` is required (`invalid_argument`). Returns a dict with at least `'token'`, the control id (opaque, transient, valid for the life of the control; never persist it), `'address'` (the task's address `developerId.pipelineId[.source]`), `'reused'` and `'converged'`, and `'ignored'`. The pipeline runs as your own run on `@me`: when nothing serves the pipe for you a new run starts (`'reused': False`, `'converged': 'started'`); your run of the pipe answers as it is when it runs the same pipeline, and is restarted in place with the one you sent (same `'token'`) when it runs another, except your Play run, which answers as it runs until it ends; a run you reached by name from a published pipe becomes your own run of the one you sent (both `'reused': True`, `'converged': 'none'`). Only your own run is ever changed. `use_existing` validates and resolves the pipeline you sent first, then attaches to your run of that `(project_id, source)` as it runs. Runs of the same shape and node versions share an engine on standard settings: on a shared engine `threads` and `args` are not applied and are listed in `'ignored'`. The builder's Play runs on an engine of its own, where they apply. `'ignored'` also names `'pipeline'` when your run answered without the one you sent (a `use_existing` attach, or your Play run of that pipe), and `'env'` for a start that carries a non-empty one (this client sends none). Every start and restart checks credit (`OUT_OF_CREDITS`); a new run past the organization's limit on active runs is refused with `TASK_ENGINE_UNAVAILABLE`. A scan or listener source whose run finished cleanly before it was seen running counts as started. |
| `terminate` | `async def terminate(self, token: str) -> None` | - | Stops the pipeline and frees server resources. |
| `get_task_status` | `async def get_task_status(self, token: str) -> dict` | `dict` | Current task status (`completedCount`, `totalCount`, `completed`, `state`, `exitCode`, …). `awaitingRequestAfterRestart: True` only on a control a `restart()` moved off its engine, which reads stopped until its next request. |

### Data

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `pipe` | `async def pipe(self, token: str, objinfo: dict = None, mime_type: str = None, provider: str = None, on_sse=None, params: dict = None, pipeline_trace_level: PipelineTraceLevel = None) -> DataPipe` | `DataPipe` | Creates a **streaming** pipe: open, then one or more writes, then close. Default MIME: `'application/octet-stream'`. `on_sse` receives server-sent events. `params` maps public names (the pipeline's `parameters` map) to per-call values; an unknown name is refused by the server. `pipeline_trace_level` is the trace level of the pipe's transaction: it rides the open and the engine binds the pipe at it; None uses the control's own level. |
| `submit` | `async def submit(self, *, name: str = None, pipeline: PipelineConfig = None, filepath: str = None, source: str = None, params: dict = None, data: str \| bytes = None, objinfo: dict = None, mimetype: str = None, on_sse=None, threads: int = None, args: List[str] = None, ttl: int = None, pipeline_trace_level: str = None, app_id: str = None, app: AppPipeRef = None) -> SUBMIT_RESULT` | `SUBMIT_RESULT` | One request through a named or inline pipeline (`use()` plus one `send()`). Exactly one of `name`/`pipeline`/`filepath`/`app` (an app's own pipe by reference, as on `use()`). A bare name is resolved rung by rung (`@me`, your teams in team order, `@org`, `@public`): on each rung your run there answers as it is (on `@me`, a pipeline you sent included), else that rung's publication starts one, before any later rung is looked at; a name with a `:<version>` is always answered by a run of that published version, never by a pipeline you sent; a rooted one (`@<team>/...`, `=team/<tid>/...`, `@me/...`) walks only that rung and never falls through; a spec (`project_id` required) follows the rules of `use()`: your run of the pipe answers as it is for the same pipeline and is restarted in place for another (your Play run answers as it runs), and a new run starts when nothing serves you. `ttl` is ignored on a name call; `threads` and `args` are not applied on a shared engine and are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply. Data up to `SUBMIT_INLINE_MAX` goes inline; larger, or with `on_sse`, streams. `app_id` names the app a spec is run for, as on `use()`; a name call ignores it and lists `appId` in `ignored`. Returns the close body plus `token` (the control id), `address`, `resolved`, `team`, `version`, `engineKey`, `converged`, `ignored`, and `appId` for a spec run started for an app. |
| `send` | `async def send(self, token: str, data: str \| bytes, objinfo: dict = None, mimetype: str = None, on_sse=None, params: dict = None) -> PIPELINE_RESULT` | `PIPELINE_RESULT` | Sends data in **one shot** (open, write once, close). No MIME auto-detection — default is `'application/octet-stream'`. `params` maps public names (the pipeline's `parameters` map) to per-call values; an unknown name is refused by the server. |
| `send_files` | `async def send_files(self, files: List[str \| Tuple[str, dict] \| Tuple[str, dict, str]], token: str, max_concurrent: int = 5) -> List[UPLOAD_RESULT]` | `List[UPLOAD_RESULT]` | Uploads files concurrently, at most `max_concurrent` at once (a positive integer, or `ValueError`). **Requires an API key** (`RuntimeError` without one); a missing file raises `ValueError`. Progress via `on_event` as `apaevt_status_upload`. |

### Events

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `add_monitor` | `async def add_monitor(self, key: Dict[str, Any], types: List[str]) -> None` | - | Adds a reference-counted monitor subscription; events are delivered to `on_event`. Key: `{'token': ...}` or `{'project_id': ..., 'source': ...}` (+ optional `'pipe_id'`, `'team_id'`). |
| `remove_monitor` | `async def remove_monitor(self, key: Dict[str, Any], types: List[str]) -> None` | - | Removes a monitor subscription; a type unsubscribes from the server only when its reference count reaches zero. |
| `set_events` | `async def set_events(self, token: str, event_types: List[str], pipe_id: int = None) -> None` | - | **Deprecated** — use `add_monitor`/`remove_monitor`. Subscribes the task to the given event types. |

### Services, validation, and ping

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `get_services` | `async def get_services(self) -> SERVICES_RESPONSE` | `SERVICES_RESPONSE` | Lightweight **summaries** of every service, plus a deduplicated `icons` table and the server `version`. A summary carries `credentials` or `secrets` where they apply, so the list alone says which nodes need a credential, and of which type. One service's full definition comes from `get_service`. |
| `get_service` | `async def get_service(self, service: str) -> dict` | `dict` | One service's full definition (config schema included). **Raises** `ValueError` (empty name) or `RuntimeError` (unknown service); never returns `None`. |
| `validate` | `async def validate(self, pipeline: PipelineConfig = None, *, source: str = None, app: AppPipeRef = None, app_id: str = None, structure_only: bool = False) -> dict` | `dict` | Validates a pipeline configuration without starting it; returns errors and warnings. Exactly one of `pipeline` or `app` (an app's own pipe by reference, loaded as `use()` loads it). `app_id` (optional, `developerId.slug`, sent as `appId`) names the app the pipeline is run for, as on `use()`. `'credentials'` has one entry per node that takes a connection, bound or not for you (`CREDENTIAL_BINDING`); validation writes nothing and needs no project id. Pass `structure_only=True` to skip the connection lookups (no `'credentials'`) while keeping static structure, wiring, config, and credential-declaration validation. A by-reference validate answers its diagnostics only: no `pipeline` or `component` (the pipe is the publisher's; its text is the app's own file, `pipe`, in the app's source). A whole pipeline without `"schema": 2` at its root is refused: the call fails with an error naming the marker to add. A single component sent alone carries no marker. |
| `ping` | `async def ping(self) -> None` | - | Liveness check; raises on failure. (A legacy `token` argument is accepted but not sent.) |

### Chat

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `chat` | `async def chat(self, *, token: str, question: Question, on_sse=None) -> PIPELINE_RESULT` | `PIPELINE_RESULT` | Sends the `Question` to the pipeline and returns the result. `on_sse` streams server-sent events (e.g. token-by-token output). See [Chat](/clients/python/chat). |

### Store (file access)

Paths are **relative** to the store root; absolute-like paths are rejected. See
[File Storage](/clients/python/storage) for the workflow.

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `fs_open` | `async def fs_open(self, path: str, mode: str = 'r') -> dict` | `dict` | Open a handle. Returns `{'handle': str}`; read mode also includes `'size'` (int). |
| `fs_read` | `async def fs_read(self, handle: str, offset: int = 0, length: int = 4_194_304) -> bytes` | `bytes` | Read up to `length` bytes (default 4 MB) from `offset`. Empty bytes = EOF. |
| `fs_write` | `async def fs_write(self, handle: str, data: bytes) -> int` | `int` | Write raw bytes to a write handle. Returns the number of bytes written. |
| `fs_close` | `async def fs_close(self, handle: str, mode: str = 'r') -> None` | - | Close a handle. `mode` must match the mode passed to `fs_open`. |
| `fs_read_string` | `async def fs_read_string(self, path: str, encoding: str = 'utf-8') -> str` | `str` | Read an entire file as a decoded string. |
| `fs_write_string` | `async def fs_write_string(self, path: str, text: str, encoding: str = 'utf-8') -> None` | - | Write a string to a file (overwrites). |
| `fs_read_json` | `async def fs_read_json(self, path: str) -> Any` | `Any` | Read and parse a JSON file. |
| `fs_read_json_versioned` | `async def fs_read_json_versioned(self, path: str) -> VersionedJson` | `VersionedJson` | Read and parse a JSON file with the version of exactly what was read: `VersionedJson(value, version, versioned)`. The version is an opaque string: compare it for equality only. `versioned` is `False` when the server predates versions. |
| `fs_write_json` | `async def fs_write_json(self, path: str, obj: Any, if_version: Any = ANY_VERSION) -> None` | - | Serialize an object to JSON and write it. With `if_version` the write is conditional, as for `fs_write_json_versioned`. |
| `fs_write_json_versioned` | `async def fs_write_json_versioned(self, path: str, obj: Any, if_version: Any = ANY_VERSION) -> JsonWrite` | `JsonWrite` | Write JSON and return `JsonWrite(version, versioned)`. `if_version`: a version string writes only while the file is still at it; `None` writes only while no file is there; left out, unconditional. A condition that does not hold raises `CommandException` with `code` `STORE_VERSION_MISMATCH`: the refused attempt wrote nothing (an earlier request whose answer was lost, or on S3 an earlier attempt of the same call, may already have stored the bytes, and another writer may since have replaced them). Condition a write on a version string only; `None` is for creating a file that must not exist yet. `version` is `None` when there is none to tell; `versioned` is `False` when the server predates versions (and then ignored `if_version`). |
| `fs_list_dir` | `async def fs_list_dir(self, path: str = '') -> dict` | `dict` | List immediate children: `{entries: [{name, type, size?, modified?}], count}`. |
| `fs_stat` | `async def fs_stat(self, path: str) -> dict` | `dict` | Metadata: `{exists, type, size, modified}` (`size`/`modified` for files only). |
| `fs_mkdir` | `async def fs_mkdir(self, path: str) -> None` | - | Create a directory. |
| `fs_rmdir` | `async def fs_rmdir(self, path: str, *, recursive: bool = False) -> None` | - | Remove a directory. `recursive=True` deletes contents. |
| `fs_rename` | `async def fs_rename(self, old_path: str, new_path: str) -> None` | - | Rename or move a file/directory (copy+delete on object stores; recursive for directories). |
| `fs_delete` | `async def fs_delete(self, path: str, *, if_version: Any = ANY_VERSION) -> None` | - | Delete a file. With `if_version` (a version string), only while the file is at that version (else `STORE_VERSION_MISMATCH`: the refused attempt deleted nothing; a file that is gone is a mismatch too). On S3 the version is checked and then the file deleted, not in one atomic step: a writer that replaces the file between the two can have its file deleted. `None` is refused (`ValueError`): it means "must be absent" for a write only. |
| `fs_get_url` | `async def fs_get_url(self, path: str, expires_in: int = 3600, download_name: str = None) -> str` | `str` | Time-limited HTTP(S) URL for direct browser access; inline by default, `download_name` forces `Content-Disposition: attachment`. |
| `fs_read_many` | `async def fs_read_many(self, paths: List[str]) -> List[Dict[str, Any]]` | `List[Dict]` | Batch-read many small files in one round trip (max 256 paths / 32 MiB total). Per-entry failures (`ok: False` + `error`), request order, `data` as `bytes`. |

### Database

Raw SQL through a pipeline database node (requires `allow_execute: true` on the
node). The TypeScript SDK additionally offers a Drizzle ORM driver over this
surface (`rocketride/drizzle`), plus a deprecated Sequelize binding.

A `query` is a standalone tool call, committed when it succeeds. A transaction
belongs to one pipe: `transaction()` opens a pipe, sends `begin` on it, runs its
statements there and ends with `commit` or `rollback` and the pipe's close. The
server reaps a pipe that receives no call for 60 seconds and rolls its
transaction back; the SDK sends no keepalive, so keep a transaction's statements
together. After that the next statement or commit fails with `code`
`PIPE_RECLAIMED`, the transaction has ended, and `rollback()` answers `ok: True`.
An `async with` block that caught that error and went on raises it again when it
ends, unless it called `rollback()` or `close()`.
The server remembers the last 1,024 pipes it reaped: a call on one reaped before those fails as on an unknown pipe, without the code. Of the pipes one task token opened, it keeps only the last 256 whose slot went to a later request, so on a busy token a late call can lose the code sooner. After a commit that failed so, `rollback()` answers `ok: False`; after a statement that did, `rollback()` raises an error too, not always the same one (keep the statement's own error if you need it), and the transaction has then ended.
The node's insert lanes on that pipe join the open transaction and
see its uncommitted writes, each batch in a savepoint that a failed batch is
rolled back to (what that undoes is what a rollback undoes, below). Its
generated-query tools and its questions lane are refused while
the transaction is open: send the transaction's SQL with `tx.query()`, or
commit or roll back first.

| Method | Signature | Description |
| --- | --- | --- |
| `database.query` | `async def query(*, token, sql, node_id='', session_id='', params=None) -> dict` | Execute raw SQL or Cypher through the pipeline's `execute` tool function, as one committed statement; `params` is a positional list for SQL nodes, or a dict keyed by placeholder name for the graph nodes (`rocketride_graph`, `graph_neo4j`, `graph_falkordb`); returns `{rows, affected_rows}`, plus `truncated: True` from `graph_falkordb` when it saved a write but cut its rows, at `max_execute_rows` or at the server's `RESULTSET_SIZE`. A non-empty `session_id` raises `ValueError` naming `transaction()`. |
| `database.transaction` | `async def transaction(*, token, node_id='') -> DatabaseTransaction` | Begin a transaction on a pipe of its own. `async with await client.database.transaction(...) as tx:` commits when the block ends and rolls back when it raises; the pipe is closed either way. With `node_id=''` only `begin` is broadcast: the transaction's later calls go to the node that answered it (`begin`'s answer names it as `nodeId`). A server whose `begin` names no node leaves them broadcast, so pass `node_id` when the pipeline has more than one node with an `execute` tool. |
| `DatabaseTransaction.query` | `async def query(*, sql, params=None) -> dict` | Run a statement inside the transaction. A failed statement leaves it open for a rollback (or a rollback to a savepoint), except one that fails with `code` `PIPE_RECLAIMED` (the pipe was reaped idle), which ends it. |
| `DatabaseTransaction.commit` | `async def commit() -> dict` | Commit and close the pipe, whatever the commit answers. A refused commit raises `PipeException` with `code` `TRANSACTION_NOT_COMMITTED` only when nothing was written in the transaction (a savepoint statement aside), and then nothing was committed; with `code` `PIPE_RECLAIMED` the pipe was reaped idle and the commit never ran, but on MySQL a DDL statement in the transaction had already committed the work before it. Every other failure, an answer that never came included, leaves the outcome unknown: once any statement or insert-lane batch was sent in the transaction, whatever its SQL, some of it may be in the database, so neither a transaction of plain inserts lost with its connection nor, on PostgreSQL, a commit refused after a failed statement carries the code. |
| `DatabaseTransaction.rollback` | `async def rollback() -> dict` | Roll back and close the pipe; once the transaction has ended it never raises. `ok: True` only when it certainly ended without a commit; `ok: False` when it committed or a commit's outcome is unknown, so its work must not be repeated then. A rollback undoes only what the database itself can roll back, though it answers `ok: True`: not work a statement commits by itself (MySQL DDL, which commits the transaction's earlier work too), and not writes to a table engine without transactions (MySQL's MyISAM) or to a database without them (ClickHouse). |
| `DatabaseTransaction.close` | `async def close() -> None` | Close the pipe; an uncommitted transaction is rolled back by the server. Never raises. |
| `DatabaseTransaction.is_open` | `is_open: bool` | Whether the transaction still takes statements. |
| `database.begin_transaction` | `async def begin_transaction(*, token, node_id='')` | **Removed**: raises `ValueError` naming `transaction()`. |
| `database.commit` | `async def commit(*, token, session_id, node_id='')` | **Removed**: raises `ValueError` naming `tx.commit()`. |
| `database.rollback` | `async def rollback(*, token, session_id, node_id='')` | **Removed**: raises `ValueError` naming `tx.rollback()`. |
| `database.dialect` | `async def dialect(*, token, node_id='') -> DatabaseDialect` | The target node's SQL dialect. |
| `database.dialect_name` | `async def dialect_name(*, token, node_id='') -> str` | The target node's database identifier as a plain string, including ones `DatabaseDialect` does not list. |

### Deploy (`client.deploy`)

See [Deployments](/clients/python/deploy) for the model.

| Method | Signature | Returns |
| --- | --- | --- |
| `deploy.add` | `async def add(self, pipeline=None, *, kind='pipe', data=None, metadata=None, comment=None, deploy_to=None) -> PublishResult` | `PublishResult` |
| `deploy.add_app` | `async def add_app(self, app_root, *, workspace_root=None, comment=None, metadata=None, on_progress=None) -> PublishResult` | `PublishResult` |
| `deploy.add_pipe` | `async def add_pipe(self, pipe_path, *, comment=None, deploy_to=None) -> PublishResult` | `PublishResult` |
| `deploy.create_pipe` | `async def create_pipe(self, pipe_id, *, workspace_root=None, name=None, dir='pipelines') -> dict` | `{folder, pipePath, files}` |
| `deploy.create_app` | `async def create_app(self, slug, *, workspace_root=None, template='Blank', display_name=None, developer_id=None, sidebar=False, status_footer=True, doc_tabs=False, install=True, server_base_url=None, on_progress=None) -> dict` | `{appId, folder, files, vendored, installed}` |
| `deploy.verify_app` | `async def verify_app(self, app_root, *, workspace_root=None) -> AppVerifyReport` | `AppVerifyReport` |
| `deploy.deploy` | `async def deploy(self, project_id, version, team_id) -> Deployment` | `Deployment` |
| `deploy.list` | `async def list(self, *, team_id=None, page=None, page_size=None, search=None, filters=None, sort=None) -> DeployListResult` | `DeployListResult` |
| `deploy.get` | `async def get(self, project_id, team_id) -> Deployment` | `Deployment` |
| `deploy.versions` | `async def versions(self, project_id, *, page=None, ...) -> DeployVersionsResult` | `DeployVersionsResult` |
| `deploy.history` | `async def history(self, project_id, *, team_id=None, page=None, ...) -> DeployHistoryResult` | `DeployHistoryResult` |
| `deploy.failures` | `async def failures(self, project_id, version=None, *, page=None, ...) -> DeployFailuresResult` | `DeployFailuresResult` |
| `deploy.disable` | `async def disable(self, project_id, team_id) -> Deployment` | `Deployment` |
| `deploy.enable` | `async def enable(self, project_id, team_id) -> Deployment` | `Deployment` |
| `deploy.remove` | `async def remove(self, project_id, team_id) -> Deployment` | `Deployment` |
| `deploy.delete` | `async def delete(self, project_id, version) -> DeployDeleteResult` | `DeployDeleteResult` |
| `deploy.set_schedule` | `async def set_schedule(self, project_id, source_id, schedule, team_id, *, ttl=None) -> Deployment` | `Deployment` |
| `deploy.pause_schedule` | `async def pause_schedule(self, project_id, source_id, team_id) -> Deployment` | `Deployment` |
| `deploy.resume_schedule` | `async def resume_schedule(self, project_id, source_id, team_id) -> Deployment` | `Deployment` |
| `deploy.set_source_config` | `async def set_source_config(self, project_id, source_id, team_id, ...) -> Deployment` | `Deployment` |
| `deploy.run` | `async def run(self, project_id, source_id, team_id) -> dict` | `{token, address, version}` |
| `deploy.artifact` | `async def artifact(self, project_id, version) -> PipelineConfig` | `PipelineConfig` |
| `deploy.preview` | `async def preview(self, schedule, count=None) -> SchedulePreview` | `SchedulePreview` |

Each version records what it uses: `Deployment['uses']` and `DeployArtifact['uses']`
(a list of `ConnectionUse`), one entry per node that takes a connection, read by the
server when the version was created. A version whose pipeline has a node that takes
a connection and names none is refused. `deploy.deploy` answers `unavailable`: the
uses whose connection no level of the audience provides (a warning; the publish goes
ahead); with `deploy_to`, `PublishResult['unavailable']` does the same. See
[Connections](/clients/python/credentials#what-a-version-uses).

### Credentials (`client.credentials`)

See [Connections](/clients/python/credentials) for the model: a node names its
connection in its config (`"connection": "<name>"`), and a run finds that name as
the caller's own, else their home team's, else the workspace's. No method returns
a secret.

| Method | Signature | Returns |
| --- | --- | --- |
| `credentials.context` | `async def context(self) -> ConnectionsContext` | `{user, homeTeam, teamsAdministered, workspace, workspaceAdmin}` |
| `credentials.types` | `async def types(self) -> list[CredentialTypeInfo]` | The connection types, by label: `type`, `label`, `standardName`, `description`, `fields`, `sendingFields`, and `scopes` (the settings a connection may narrow) |
| `credentials.list` | `async def list(self, *, type=None, scope=None, status=None) -> list[CredentialRecord]` | Every connection you can see: your own, your home team's, those of teams you administer, the workspace's; each row has `canEdit` and `used` (the row your own lookup of its type and name finds) |
| `credentials.get` | `async def get(self, credential_id) -> CredentialRecord` | One row, plus `secretFieldsHeld` (names only) |
| `credentials.create` | `async def create(self, *, type, scope, name, secret_fields, fields=None, team_id=None, scopes=None) -> CredentialSummary` | The new connection's summary |
| `credentials.update` | `async def update(self, credential_id, *, name=None, fields=None, secret_fields=None, clear_secret_fields=None, destination=None, status=None, scopes=None) -> CredentialRecord` | The connection now; renames, enables or disables, changes fields, sends a new key (with `destination`), or changes what it allows (`scopes`, the map); `sendingTo` when it carried a key |
| `credentials.delete` | `async def delete(self, credential_id) -> None` | `None`; a node that names it then finds the next level's of that name |
| `credentials.test` | `async def test(self, credential_id) -> CredentialTestResult` | `{ok, available, message?, results?, untested?}`; no type has a test today, so it answers `available: False` and sends nothing to the provider |

### Consent (`client.consent`)

See [Connections](/clients/python/credentials#consent): before a run hands a
connection to an agent another organization published, or to a node that is not
a platform node, the connection's owner allows it.

| Method | Signature | Returns |
| --- | --- | --- |
| `consent.answer` | `async def answer(self, subject, uses, *, scope='subject') -> ConsentAnswerResult` | `{grants, refused}`: allows each use you may answer for; `scope='publisher'` trusts the publisher (platform nodes only) |
| `consent.request` | `async def request(self, subject, uses) -> ConsentRequestResult` | `{requests, refused}`: waiting requests for the admins of a team's or the workspace's connection |
| `consent.list` | `async def list(self) -> ConsentListing` | `{grants, requests}`, each with an `id` |
| `consent.revoke` | `async def revoke(self, id) -> ConsentRevokeResult` | `{id, revoked, ended}`: `ended` counts the live runs on the grant this server process is ending (a restart may replace one); the next start it covered asks again |
| `consent.refuse` | `async def refuse(self, id) -> None` | `None`; the waiting request goes |
| `ConsentApi.answer_for` | `ConsentApi.answer_for(question) -> tuple[ConsentSubject, list[ConsentUseAnswer]]` | The `(subject, uses)` to answer for a refusal's `consent` question |

### App publish ladder

See [Deployments](/clients/python/deploy#app-publish-ladder) for the model.
The `deploy.`-prefixed verbs below (`add`, `add_app`, `add_pipe`, `create_app`, `create_pipe`, `verify_app`)
live on `client.deploy`; the unprefixed verbs are methods on the client itself
(`client.publish_app(...)`).

| Method | Signature | Description |
| ------ | --------- | ----------- |
| `deploy.add` | `async def add(self, pipeline=None, *, kind='pipe', data=None, metadata=None, comment=None, deploy_to=None) -> PublishResult` | The ONE rail door (on the `client.deploy` namespace): deploy any kind of object as the next immutable registry version. `kind='pipe'` (default) takes a `pipeline` dict; `kind='app'` takes ONE `data` zip of the app's SOURCE (the server performs the build; client-produced binaries are never trusted), retained and unpacked at receipt, born deployment-state `private`. The app id must be inside your developer namespace. |
| `deploy.add_app` | `async def add_app(self, app_root, *, workspace_root=None, comment=None, metadata=None, on_progress=None) -> PublishResult` | Pack an app folder's source and deploy it as the next registry version — the one call behind the App Builder's Deploy button and CI scripts. Packs by the App Builder rules (workspace-rooted zip, `appManifest.include`, hierarchical gitignore + the hard node_modules/dist/.git baseline, symlink containment, 50MB zipped / 100MB uncompressed caps); `on_progress` narrates one line per step. A path that RESOLVES outside the workspace is not packed: a file or folder resolving outside is left out and named on `on_progress` (and in `verify_app`'s report) while the pack still succeeds, and an `appManifest.include` entry or app folder that leads outside is refused by name. Only paths the walk reaches are reported: a link inside a directory the ignore rules exclude is never visited, so it is neither packed nor named. A hard link is not a resolved path and is not detected either, so a hard link inside the workspace to a file outside it is packed. Deploying activates nothing — bind an audience with `publish_app` afterwards. The server refuses an `appManifest` whose entry fields (`name`, `description`, `icon`, `readme`, `categories`, `shells`, `mode`, `requiredPermissions`, `authenticated`, `public`, `configuration`) do not fit their declared types, naming each field (`appManifest.<field>: <why>`). |
| `deploy.add_pipe` | `async def add_pipe(self, pipe_path, *, comment=None, deploy_to=None) -> PublishResult` | Pack one pipeline and deploy it as the next registry version — the call behind the DEPLOY card and `rocketride deploy add <pipe>`. The zip carries the `.pipe` plus what its root `store` block names: the declared `readme` and `icon` and every file the README references, laid out relative to the pipe. Every pipeline carries the block when it is deployed (a version stored by an earlier release can lack it): a pipe without one is packed with the default block added (`icon` is optional). A missing or out-of-tree declared/referenced file is refused by name. A number the file writes that this client cannot read back as written is refused by name: `NaN`, `Infinity`, `-Infinity`, a literal that overflows to one of them (`1e400`), and a nonzero literal that underflows to zero. The TypeScript client refuses the same spellings, so one `.pipe` reads the same way in each. `deploy.add(pipeline)` stays the raw door for a pipeline dict. Without `deploy_to`, deploying activates nothing — publish a rung afterward; with it, the named team moves to the new version in the same call. |
| `deploy.create_pipe` | `async def create_pipe(self, pipe_id, *, workspace_root=None, name=None, dir='pipelines') -> dict` | Scaffold a new pipeline — the programmatic twin of `rocketride pipe new`. Writes `<dir>/<pipe_id>/<pipe_id>.pipe` with the default `store` block, a `README.md` stub and an empty `assets/` directory; no icon file is written. Scaffolding only — `add_pipe` deploys it. Returns the TypeScript `CreatedPipe` keys (`folder`, `pipePath`, `files`). |
| `deploy.create_app` | `async def create_app(self, slug, *, workspace_root=None, template='Blank', display_name=None, developer_id=None, sidebar=False, status_footer=True, doc_tabs=False, install=True, server_base_url=None, on_progress=None) -> dict` | Scaffold a new app in the workspace — the programmatic twin of the App Builder's New App wizard, rendering the identical templates. Writes `./apps/<slug>-ui`, vendors the connected server's shell + client packages, and runs the workspace install. The files carry the slug alone: the organization that deploys the app attaches its developer id, so the registry name becomes `<developerId>.<slug>` at deploy. `developer_id` is deprecated and ignored. Scaffolding only — the lifecycle (`verify_app` → `add_app` → `publish_app`) follows. Returns the TypeScript `CreatedApp` keys (`appId`, `folder`, `files`, `vendored`, `installed`). |
| `deploy.verify_app` | `async def verify_app(self, app_root, *, workspace_root=None) -> AppVerifyReport` | The no-side-effect precheck for `add_app` — purely local, no server call: manifest shape and id grammar, declared icon/README assets, `appManifest.include` entries, and a pack dry run against the size caps. Server-side concerns (the build, store review) are out of scope. |
| `list_deployments` | `async def list_deployments(self, app_id) -> list[dict]` | The version rail, newest first — the developer org sees its FULL rail (published or not), other callers only their visible versions. Each entry (`registryVersion`, `appVersion`, `sha256`, `publishedAt`, `author`, `message`, `state`, `buildStatus`, `buildPhase`, `buildEndedAt`, `rungs`) carries its deployment `state`, its build lifecycle (`buildStatus` — 'ok' = servable — plus the `buildPhase` it reached and `buildEndedAt`, which is always present: epoch seconds, or `None` until the build ends), and the `rungs` naming the audiences bound to it. No error text rides the rail: read it with `build_log`. |
| `submit_app` | `async def submit_app(self, app_id, registry_version) -> dict` | Submit a deployed version for review — flips the deployment `private` → `submit`. |
| `withdraw_app` | `async def withdraw_app(self, app_id, registry_version) -> dict` | Withdraw a pending review — the developer's own cancel: flips the deployment `submit` → `private`, the version leaves the admin queue and history records `withdrawn`. Only a version in `submit` withdraws. Developer-org + namespace gated, like submit. |
| `reply_app` | `async def reply_app(self, app_id, message, registry_version=None) -> dict` | Append a developer message to the app's review thread — rides `deployment_history` as a `reply` row (side `'developer'`), the same stream `deploy.history()` reads. Developer-org + namespace gated, like submit. |
| `build_log` | `async def build_log(self, app_id, registry_version) -> dict` | One version's durable server build log — the full phase-by-phase output stored beside the version's artifacts (no error text rides the rail rows). Long logs serve their tail; empty `log` = none. Developer-org gated. |
| `publish_app` | `async def publish_app(self, app_id, registry_version, target) -> dict` | Bind a deployment to `@me`, `@<team>` (by name), `=team/<tid>` (a pin's audience), or `@public`; the retired `@team/...` and `@user` are refused, naming their replacement. The binding is a pure pointer born `enabled`. `@public` requires the deployment be `ready`; `@me`/`@team` accept any non-`failed` deployment. Pinning ANOTHER org's public app to `@me`/`@team` is the version selector; publishing your own app requires the id to be in your namespace. A version whose `appManifest` entry fields do not fit their declared types is refused (`Version <n> of <appId> cannot be published: ...`, naming each field). Returns `{publish, uses?, unavailable?}`: what the version uses, and the uses no connection provides at the audience's level or above (a warning). |
| `remove_app_publish` | `async def remove_app_publish(self, app_id, target) -> dict` | Remove an audience binding — the app stops serving to that audience and the row leaves the where-live listing. SOFT: registry versions and audit history survive; publishing to the audience again revives it. Returns the final `publish` binding row (state `removed`). |
| `disable_app_publish` | `async def disable_app_publish(self, app_id, target) -> dict` | Disable an audience binding — serving stops, but the row STAYS in the where-live listing marked `disabled` (a visible off switch), unlike `remove_app_publish`. Publishing any version to that audience re-enables it. Returns the `publish` binding row (state `disabled`). |
| `where_app` | `async def where_app(self, app_id) -> list[dict]` | The reverse index: `{rung, handle, audience, version, appVersion, state, deployedAt}` per audience — `state` is the bound deployment's review state. `audience` is the publish/remove target: pass it back unchanged to `publish_app`, `remove_app_publish` or `disable_app_publish`; `handle` is for display only. |
| `wait_for_app_build` | `async def wait_for_app_build(self, app_id, registry_version, *, timeout=600.0, interval=3.0, on_status=None) -> dict` | Wait for one version's server build — deploying returns at once with `buildStatus: 'queued'`, and publish/submit/serve gate on a finished (`ok`) build. Polls the rail; a version with no build (a pipeline) returns at once. Raises on a failed build or deploy, an unknown version, or the timeout. |
| `developer_status` | `async def developer_status(self) -> dict` | The caller org's developer namespace — the `<developerId>` half of every app id it owns: `{developerId, stripeAccountId, stripeAccountStatus}`, `developerId` None until an org admin registers one. Readable on both editions. |
| `register_developer` | `async def register_developer(self, developer_id) -> dict` | Claim the caller org's developer id slug (org.admin, self-service, SaaS only). |

Serving needs no verb: a version's bundle loads from the stable
`/apps/<app_id>/v<N>/remoteEntry.js` URL constructed from its registry
version number, with entitlement enforced by the serve route on every
request (registry ints ONLY — semver is display).

### App marketplace + developer verbs

Two raw DAP commands carry this surface (call via
`client.call("<command>", {"subcommand": ...})`):

- **`rrext_deploy_app`** — the developer-account + review verbs (claiming a
  developerId is a deploy PREREQUISITE, not a marketplace action): the
  `developer_*` family and `submit`.
- **`rrext_app`** — the pure marketplace: browse (`list`/`get`/`list_mine`),
  install (`desktop_add`/`desktop_remove`), admin review (`admin_*`), and
  pricing (`pricing_*`).

Grouped families (the `developer_*`/`submit` rows are on
`rrext_deploy_app`; the rest on `rrext_app`):

| Subcommand family | Subcommands | Guard | Purpose |
| ----------------- | ----------- | ----- | ------- |
| developer_* | `developer_register` · `developer_stripe` · `developer_dashboard` · `developer_status` | org.admin (register) | Claim the org's developer id slug + Stripe Connect onboarding. |
| submit | `submit` · `withdraw` · `reply` | developer org + namespace | Submit a deployed version for review (flips the DEPLOYMENT `private` → `submit`), cancel a pending review, or append a developer message to the review thread. |
| catalog | `list` · `get` · `list_mine` · `desktop_add` · `desktop_remove` | authenticated | Browse reachable apps, the developer's own rail view, and desktop membership; `desktop_add`/`desktop_remove` take an app id or a published agent's address (`developerId.pipeId`). |
| admin_* | `admin_queue` · `admin_approve` · `admin_reject` · `admin_reply` · `admin_reseed` | sys.admin | Store review over the DEPLOYMENTS: the queue is deployments in `submit`; `admin_approve(appId, version)` → `ready`, `admin_reject(appId, version)` → `rejected`. |
| pricing_* | `pricing_list` · `pricing_create` · `pricing_delete` | developer org | Manage Stripe price tiers for a monetized app. |

**Review model.** The review state lives on the DEPLOYMENT. Going public is a
three-step flow: `submit` (deployment → `submit`, enters the admin queue) →
`admin_approve` (→ `ready`) → `publish_app @public` (point the public binding at
the `ready` version). A reject flips the deployment `rejected`; the developer
fixes and deploys a NEW version. `@me`/`@team` bindings need no approval.

### Run logs (`client.log`)

See [Run Logs](/clients/python/logs) for the continuum model and the DVR session.

## DataPipe

Returned by `await client.pipe(...)`. One streaming upload: **open → write (one or
more) → close**. Also an async context manager: entering calls `open()`, exiting
calls `close()`.

| Property | Type | Description |
| --- | --- | --- |
| `is_opened` | `bool` | Whether the pipe is open. |
| `pipe_id` | `int \| None` | Server-assigned pipe ID after `open()`. |

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `open` | `async def open(self) -> DataPipe` | `self` | Opens the pipe; required before `write()`. |
| `write` | `async def write(self, buffer: bytes) -> None` | - | Writes a chunk. Pipe must be open; payload must be `bytes`. |
| `write_streamed` | `async def write_streamed(self, buffer: bytes) -> None` | - | Writes one buffer as a stream of frames, acknowledged by the window instead of once per chunk (see [Streamed writes](/connect/websocket#streamed-writes-rrext_write_stream)). One call is one write to the pipeline. Only for a server that names `stream` in `serverFeatures`; `send()` checks that and uses it by itself. One write of a pipe runs at a time, so overlapping calls never mix their frames. A `close()` on a streamed write the server did not take whole fails and finishes no object. After a stream fails the SDK also asks the server to cancel the pipe's request, as a best effort: a refusal is ignored, and when the caller's own task is cancelled the cancel is sent without being waited for. |
| `close` | `async def close(self) -> PIPELINE_RESULT` | `PIPELINE_RESULT` | Closes the pipe and returns the processing result. After an accepted `cancel()`, `close()` raises `PipeException` code `TASK_CANCELLED` instead of returning a result; it still releases the pipe. |
| `cancel` | `async def cancel(self) -> None` | - | Cancels the request in flight: the pending `write()` fails with code `TASK_CANCELLED` at the next node boundary. A node mid-step finishes it first, and a cancel during the last node lets that write complete. The pipe stays open: call `close()` afterwards to release it. After an accepted cancel, `close()` finishes nothing (what the pipe still held is dropped, and no node's close-time work completes the object) and raises a `PipeException` whose code is `TASK_CANCELLED`. A cancel is accepted until the engine's close pass begins: while `close()` frames the end of the object and while the nodes' flush pass runs (where a text body is worked on and the nodes finish their output), it still lands. A cancel sent once the close pass has begun is refused with a `PipeException` saying it is too late, because a node may already have committed the object, and `close()` then returns the object's result as usual. Work a node finished before the cancel landed is not undone. |
| `tool` | `async def tool(self, *, tool: str, node_id: str = '', input: dict = None) -> Any` | `Any` | Invokes a pipeline tool function through the pipe. |

`open()` sends one open request. A `PipeException` from it carries the
server's message, `hint` (the common causes) and `code`; a "Connect call
failed" answer, which the engine gives while the pipeline's data listener is
still starting, is raised like any other refusal, as the TypeScript client
does.

## Question

From `rocketride.schema`. Build a question for
`client.chat(token=..., question=question)`.

```python
Question(
    type: QuestionType = QuestionType.QUESTION,
    filter: DocFilter = None,
    expectJson: bool = False,
    cachePrefix: bool = False,
    role: str = '',
)
```

`QuestionType`: `QUESTION`, `SEMANTIC`, `KEYWORD`, `GET`, `PROMPT`.

| Method | Signature | Description |
| --- | --- | --- |
| `addInstruction` | `addInstruction(self, title: str, instruction: str)` | Adds an instruction (e.g. "Use bullet points"). |
| `addExample` | `addExample(self, given: str, result: dict \| list \| str)` | Adds an example input/output; `result` can be dict/list (JSON-serialized). |
| `addContext` | `addContext(self, context: str \| dict \| List[str] \| List[dict])` | Adds context. |
| `addHistory` | `addHistory(self, item: QuestionHistory)` | Adds a history item for multi-turn chat. |
| `addQuestion` | `addQuestion(self, question: str)` | Appends the question text. |
| `addDocuments` | `addDocuments(self, documents: Doc \| List[Doc])` | Adds documents for the AI to reference. |
| `addGoal` | `addGoal(self, goal: str)` | Adds a goal statement for the AI. |
| `getPrompt` | `getPrompt(self, has_previous_json_failed: bool = False) -> str` | Returns the full prompt (internal). |
| `messages` | field, default `[]` | The conversation, as `UserMessage` / `AssistantMessage` items. Non-empty switches the question to turn mode (native tool calling). See [Chat](/clients/python/chat#native-tool-calling). |
| `tools` | field, default `[]` | `Tool(name, description, inputSchema)` items the model may call. Turn mode only. |
| `addMessage` | `addMessage(self, message: UserMessage \| AssistantMessage \| dict)` | Appends a message, such as `answer.message`. Raises `ValueError` if the question uses a field turn mode rejects. |
| `addToolResult` | `addToolResult(self, callId: str, content: str, isError: bool = False)` | Adds a tool result to the user message after the assistant turn that made the call. Raises `ValueError` for an unknown `callId` or a duplicate result for the same `callId`. |
| `checkTurn` | `checkTurn(self)` | Checks the turn-mode rules, including refusing unmatched or duplicate tool results (parsing runs it); raises `ValueError` naming the broken rule. |
| `cachePrefix` | field, default `False` | Set to `True` when the question will be sent again with only its context, documents, goals or questions changed (an agent loop). A provider with prompt caching (the Anthropic node, and Claude models on the Bedrock node) may then cache the unchanging start of the prompt: role, instructions, examples and history. Other providers ignore it. |

## Answer

From `rocketride.schema`. Parses chat response content — see
[Chat](/clients/python/chat#parse-the-response-with-answer) for semantics.

| Member | Signature | Description |
| --- | --- | --- |
| `setAnswer` | `setAnswer(self, value: str \| dict \| list)` | Stores the response value, validating/parsing it as JSON when `expectJson` is `True`. |
| `getText` | `getText(self) -> str` | The answer as plain text. |
| `getJson` | `getJson(self) -> Optional[dict]` | The parsed JSON. Returns `None` only when no answer has been set; **raises `ValueError`** on invalid JSON. |
| `isJson` | `isJson(self) -> bool` | Returns the `expectJson` flag (does not inspect content). |
| `parsePython` | `parsePython(self, value: str) -> Any` | Extracts Python code from a code block in the response. |
| `tokens` | field | Turn-total LLM token usage reported by the server. |
| `fromResult` | `Answer.fromResult(result: dict, key: str = 'answers') -> Answer` | Classmethod. Reads the answer a turn-mode `client.chat()` returned. A text entry gives a text `Answer`. Raises `ValueError` if `result` has no entry under `key`. |
| `message` | field | The model's turn (`AssistantMessage`). Set only in turn mode. |
| `stopReason` | field | `end_turn`, `tool_use`, `max_tokens`, `stop_sequence` or `refusal` today; a `str`, so a reason a newer server adds is kept as it came ([how an answer may change](/clients/python/chat#the-answer-entry-and-how-it-may-change)). Set on every answer with content (`end_turn` when the node set none) and on a turn. |
| `error` | field | `AnswerError(code, message, reason?)` when the call failed, on any question (the answer then has no content); `code` is `tools_unsupported`, `invalid_request` or `provider_error` today, and a code or `reason` a newer server adds is kept as it came. |
| `toolCalls` | `toolCalls(self) -> List[ToolCallBlock]` | The calls in `message`, in order. Empty for a text answer. |

## Types

- **PIPELINE_RESULT**: TypedDict with `name`, `path`, `objectId`, optional `result_types`, and dynamic fields.
- **UPLOAD_RESULT**: Per-file result with `action`, `filepath`, `error?`, `result?`, `upload_time?`, etc.
- **TASK_STATUS**: Task status with `completedCount`, `totalCount`, `completed`, `state`, `exitCode`, and many more fields. `awaitingRequestAfterRestart: Optional[bool]` is `True` only on a control a restart moved off its engine; it defaults to `None` and `model_dump()` leaves it out while it is `None`.
- **TASK_EVENT**: the `apaevt_task` body union (`TASK_EVENT_RUNNING`, `TASK_EVENT_BEGIN`, `TASK_EVENT_END`, `TASK_EVENT_RESTART`). `TASK_EVENT_END` has an optional `reason`: `'restart'` when a restart moved the control off its engine or let an engine go, otherwise the stop's reason (`'user'`, `'ttl'`, ...).
- **Exceptions**: every `DAPException` exposes `code` and `hint` beside `dap_result`, and for a `TASK_AUTH_REQUIRED` refusal `missing` (a tuple of `MissingCredential`), `reason` (`'publisher_left'` when no node is to blame, else `None`) and `authUrl` (the Agent Connections page, or `None`); see [Error Handling](/clients/python/errors#connection-refusals). For a `TASK_PARAM_REJECTED` refusal, `errors` (a tuple of `ParamRejection`, `{name, reason}`, one per refused parameter by its public name); see [Parameter refusals](/clients/python/errors#parameter-refusals).
- **ConnectResult**: Identity payload returned by `connect()`/`login()` — `userToken`, `userId`, `displayName`, organizations, apps, teams (all optional). `endpoints` (`list[str] | None`) is the API key's task-address scope (`developerId.pipelineId.source` or `developerId.pipelineId.*` patterns the key may reach); `None` means an unscoped key.
- **SERVICES_RESPONSE**: `{ 'services': dict, 'icons'?, 'version'? }` — the result of `get_services()`; each entry is a **SERVICE_SUMMARY**.
- **SERVICE_SUMMARY**: A service's display fields (`title`, `protocol`, `classType`, `capabilities`, `description`, `lanes`, `input`, `invoke`, `tile`, `icon`, `documentation`, ...), plus `credentials` (a **SERVICE_CREDENTIALS**: present only on a node with a `credentials` block) or `secrets` (a list of **SERVICE_SECRET_FIELD**: present only on a node with no `credentials` block whose own settings hold a secret), and `sha256`: the digest of the node version the server serves this caller (a published node's publish digest; for a node the server runs from its own node sources, a digest of its full definition, which changes when the definition does). A client that keeps definitions asks `get_service` again only for a node whose digest changed; a summary with no `sha256` (from a server that predates it) says nothing about change, so that node must be fetched again every time.
- **SERVICE_CREDENTIALS**: `{ 'type': str, 'label'?: str, 'scopes'?: list, 'when'?: dict }` — the connection type the node runs on (its resolved `credentials` block): it takes its key from a connection of that type, which its config names (`"connection": "<name>"`). `scopes` names the node's own settings a connection may narrow (`{'field': ...}` entries). `when`, when present, says when the node takes a connection: each root setting named maps to the values that make it apply (`None` is the setting absent or empty); with no `when`, it always does.
- **SERVICE_PROPERTY**: one resolved configuration property (`name`, `path`, `deprecated`, and the authored members). `deprecated: True` keeps the property working where a value is stored and stops offering it: a form hides it unless a value is stored, it is never required, and validation warns of it. A list choice carries it as a third member (`["echo", "Echo", {"deprecated": true}]`) and a selector branch as a member (`{title, deprecated, properties}`); a deprecated choice is never a default.
- **SERVICE_SECRET_FIELD**: `{ 'path': str, 'title': str, 'required': bool }` — one setting of the node's own config that holds a secret, by where it is written, never its value; `required` is `False` for a setting inside each row of a list.
- **SERVICE_DEFINITION**: A `SERVICE_SUMMARY` plus the configuration: the resolved `properties` (every leaf with its dotted `path`) and `params` (the `param`-flagged properties, in schema order). The TypedDict does not declare these dynamic keys; read them with `definition.get('properties')` / `definition.get('params')`. The TypeScript SDK types them as `ServiceProperty` and `ServiceParamDescriptor`. Its `sha256` is the digest of the version this answer is, which can differ from the list's when the node was published between the two requests; it describes the answer and is not part of the definition.
- **PROTOCOL_CAPS**: `Flag` for `SERVICE_SUMMARY['capabilities']` (`GPU`, `INVOKE`, `NETWORK`, ...); `PROTOCOL_CAPS.MULTITENANT` (`1 << 17`) is retired: no node carries it and the server reads it nowhere. Engines are shared by the pipeline's shape and node versions, across callers and rungs, a pipeline you send included; the builder's Play runs get an engine of their own, and a pipeline whose entry source drives itself (a listener or poller) gets an engine per run. A pipeline with a RocketRide cloud database node takes the shared engine of its rung like any other.
- **DAPMessage**: Dict with `type`, `seq`, and optional `command`, `arguments`, `body`, `success`, `message`, `event`, `token`, etc.
- **PipelineConfig**: Pipeline definition with `name`, `description`, `schema` (the format marker, `2`; a pipeline without it is refused), `version`, `components`, `source`, `project_id`.
- **QuestionHistory**: `{ 'role': str, 'content': str }`.
- **QuestionExample**: `{ 'given': str, 'result': str }`.
- **QuestionType** / **QuestionText**: question kind enum and text wrapper from `rocketride.schema`.
- **Deploy types**: `DeployArtifact`, `Deployment`, `DeploymentSchedule`, `DeployActor`, `DeployHistoryEntry`, `DeployFailure`, `DeployFailureData`, `PublishResult`, `DeployListResult`, `DeployVersionsResult`, `DeployHistoryResult`, `DeployFailuresResult`, `SchedulePreview`, `AppVerifyReport`, `AppVerifyCheck` (from `rocketride.types`).
- **Credential types**: `ConnectionsContext`, `ConnectionsTeam`, `CredentialTypeInfo`, `CredentialSummary`, `CredentialRecord`, `CredentialScope`, `CredentialStatus`, `CredentialTestResult`, `CredentialTargetResult` (from `rocketride.types`); see [Connections](/clients/python/credentials). `CredentialTypeInfo` carries `standardName` (the type's label made a connection name, or `None`); `CredentialSummary` and `CredentialRecord` carry `canEdit` and `used`.
- **NodeConnection**: `{id, name, level}` — the connection one node of a run uses: the start, `use()` and `submit()` results' `credentials`, by node id. Never a secret.
- **ConnectionUse**: `{node, title, provider, type, label, name, settings, platformNode, pipe?}` — one node of a version's pipelines that takes a connection, as the server recorded it when the version was created. Answered as `uses` on `Deployment`, `DeployArtifact`, the catalog entries and the `list_deployments` entries, and as `unavailable` (the uses no connection provides at the publication's level or above) on `Deployment`, `PublishResult` and the `publish_app` reply. A version with no `uses` records nothing: read it as "not recorded".
- **Validation types**: `CREDENTIAL_BINDING` (one entry of the validation result's `credentials`: `{node, type, label, name, status, reason?, message?, level?, connection?, missing?}`, `status` `bound`, `unbound`, `insufficient` or `unchecked`), `CREDENTIAL_BINDING_REASON` (from `rocketride.types`), and `MissingCredential` (one entry of a refusal's `missing`, from `rocketride.core.exceptions`).

### Additional client surface

Further public methods, present in both SDKs, in brief:

| Area | Methods |
| --- | --- |
| Generic invoke | `call(command, ...)` — any DAP command; `tool(...)` — invoke a pipeline tool function <!-- language-specific --> |
| Task helpers | `get_task_token`, `get_task_pipeline`, `restart` |
| Pipe interfaces | `interfaces(address)` — the callable nodes of the publication that answers an address, by catalog classType, and what each source is (kind, entry, title, lanes); a pure read, no engine started |
| Identity | `get_account_info`; static `get_server_info`, `normalize_uri` |
| Monitors | `clear_all_monitors`, `identify` (plus `add_monitor`/`remove_monitor` above) |
| Template storage | `save_template`, `get_template`, `delete_template`, `get_all_templates` |
| Log storage (retired) | `save_log`, `get_log`, `delete_log`, `list_logs` — retired on 4.0+ because `.logs/` is system-owned (`rrext_store` rejects non-`sys.admin` calls); use [`client.log`](/clients/python/logs) (`rrext_log`) for run logs, or `fs_*` outside `.logs/` for custom files |
| Dashboard | `get_dashboard`, `list_connections`, `list_tasks` |
| Profiling | `cprofile_start`, `cprofile_stop`, `cprofile_status`, `cprofile_report`, `cprofile_report_tree`, `cprofile_threads` |
| Namespaces | `client.account`, `client.billing` (account and billing APIs) |

## Advanced: low-level DAP

For commands not covered by the typed surface.

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `build_request` | `def build_request(self, command: str, *, token: str = None, arguments: dict = None, data: bytes \| str = None) -> dict` | `dict` | Builds a DAP request message. |
| `request` | `async def request(self, request: dict, timeout: float = None) -> dict` | `dict` | Sends the request and returns the response. `timeout` in ms overrides the default for this call. Use `did_fail(response)` before trusting `body`. |
| `dap_request` | `async def dap_request(self, command: str, arguments: dict = None, token: str = None, timeout: float = None) -> dict` | `dict` | Shorthand: builds and sends in one call. Python-only — in TypeScript, compose `buildRequest()` + `request()`. <!-- language-specific --> |
| `did_fail` | `def did_fail(self, request: dict) -> bool` | `bool` | `True` when the response indicates failure (`success === False`). |

```python
# Two-step (build then request)
req = client.build_request('rrext_monitor', token=token, arguments={'types': ['summary']})
res = await client.request(req, timeout=5000)

# One-step with dap_request
res = await client.dap_request('rrext_services', {}, timeout=5000)

if client.did_fail(res):
    raise RuntimeError(res.get('message', 'Request failed'))
```
