---
title: "API Reference (TypeScript SDK)"
sidebar_label: API Reference
description: "API reference for the RocketRide TypeScript SDK: the client's public methods, sub-clients and result types, in one page."
sidebar_position: 10
---

# API Reference

The core public surface of the TypeScript SDK. Constructor options and
environment variables are on [Configuration](/clients/typescript/configuration);
exceptions on [Error Handling](/clients/typescript/errors).

## RocketRideClient

### Connection

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `attach` | `attach(uri?: string, options?: { timeout?: number }): Promise<void>` | `Promise<void>` | Opens an anonymous WebSocket attachment without authenticating. Public `rrext_public_*` requests are available. A URI override becomes the current endpoint. |
| `detach` | `detach(): Promise<void>` | `Promise<void>` | Cancels pending login and reconnect work, closes a CONNECTING or OPEN transport, and leaves the client detached. An in-flight login rejects with cancellation reason `detached`. |
| `isAttached` | `isAttached(): boolean` | `boolean` | Whether the WebSocket transport is open, regardless of authentication. |
| `login` | `login(credential?: string \| PkceCredential, options?: { uri?: string; timeout?: number }): Promise<ConnectResult>` | `Promise<ConnectResult>` | Attaches if needed, authenticates, restores monitor subscriptions, and returns account data. The credential and URI may override construction-time values. |
| `logout` | `logout(): Promise<void>` | `Promise<void>` | Clears authentication while retaining an anonymous attachment. During an in-flight login it cancels all joined waiters with reason `logout` and establishes a fresh anonymous attachment. |
| `isAuthenticated` | `isAuthenticated(): boolean` | `boolean` | Whether authentication succeeded for the current attachment. |
| `connect` | `connect(credential?: string \| PkceCredential, options?: { uri?: string; timeout?: number }): Promise<ConnectResult>` | `Promise<ConnectResult>` | Compatibility method that performs attach and login as one foreground operation. |
| `disconnect` | `disconnect(): Promise<void>` | `Promise<void>` | Best-effort logout/deauthentication, then cancels pending work and detaches. |
| `isConnected` | `isConnected(): boolean` | `boolean` | Compatibility **alias for `isAttached()`**; it does not imply authentication. |
| `setEnv` | `setEnv(env: Record<string, string>): void` | `void` | Replaces the client's environment map, read only for the client's own connection: `login()` consults `ROCKETRIDE_APIKEY` when no credential is passed, ahead of the constructor `auth`. Nothing from it is sent to a run. |

Join/supersede semantics for concurrent logins are described on
[Connection](/clients/typescript/connection#concurrent-logins). The client also
supports `await using` (`Symbol.asyncDispose`).

### Pipeline execution

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `use` | `use(options?: { token?: string; filepath?: string; pipeline?: PipelineConfig; source?: string; threads?: number; useExisting?: boolean; args?: string[]; ttl?: number; pipelineTraceLevel?: 'none' \| 'metadata' \| 'summary' \| 'full'; name?: string; env?: Record<string, string>; appId?: string; app?: AppPipeRef }): Promise<Record<string, any> & { token: string }>` | `Promise<{ token, ... }>` | Starts a pipeline. Pass either `pipeline` (object, used as-is — do not wrap it), `filepath` (Node only) or `app` (an app's own pipe by reference, `{ appId, pipe, version }`: the server loads it from that version of the app, which must be one it serves you, runs it only when the version shipped it unchanged; in an app on the shell loaded from a deployed version pass `{ pipe }` and the app's client fills the rest, while a dev preview (no deployed version; the server holds no dev state) names `version` itself and a `local.<slug>` preview runs by body only; no `token` or `appId` with it). `pipelineTraceLevel` sets run-log trace verbosity, `name` a task display name; `env` is deprecated and ignored, never sent: a pipeline reads no environment, so a secret comes from the connection a node names (`"connection": "<name>"`) and any other value is typed into the node. The start reply's `credentials` names the connection each node runs on (`{ <node id>: NodeConnection }`); a node that cannot run on the connection it names refuses the start with `TASK_AUTH_REQUIRED`. `appId` names the app the pipeline is run for (`developerId.slug`, attribution only): the server runs the spec in the app's namespace, stamps the usage with it and answers with `appId`; you pay as without it. The config's `project_id` is required (`invalid_argument`). Returns at least `token`, the control id (opaque, transient, valid for the life of the control; never persist it), `address` (the task's address `developerId.pipelineId[.source]`), `reused` and `converged`, and `ignored`. The pipeline runs as your own run on `@me`: when nothing serves the pipe for you a new run starts (`reused: false`, `converged: 'started'`); your run of the pipe answers as it is when it runs the same pipeline, and is restarted in place with the one you sent (same `token`) when it runs another, except your Play run, which answers as it runs until it ends; a run you reached by name from a published pipe becomes your own run of the one you sent (both `reused: true`, `converged: 'none'`). Only your own run is ever changed. `useExisting` validates and resolves the pipeline you sent first, then attaches to your run of that `(project_id, source)` as it runs. Runs of the same shape and node versions share an engine on standard settings: on a shared engine `threads` and `args` are not applied and are listed in `ignored`. The builder's Play runs on an engine of its own, where they apply. `ignored` also names `pipeline` when your run answered without the one you sent (a `useExisting` attach, or your Play run of that pipe), and `env` for a start that carries a non-empty one (this client sends none). Every start and restart checks credit (`OUT_OF_CREDITS`); a new run past the organization's limit on active runs is refused with `TASK_ENGINE_UNAVAILABLE`. A scan or listener source whose run finished cleanly before it was seen running counts as started. The server derives the address; a caller-supplied `token` overrides only its pipeline-id segment (the pipeline's `project_id`) and is not a credential. |
| `validate` | `validate(options: { pipeline?: PipelineConfig \| Record<string, unknown>; app?: AppPipeRef; source?: string; appId?: string; structureOnly?: boolean }): Promise<ValidationResult>` | `Promise<ValidationResult>` | Validates a pipeline configuration without starting it; returns errors and warnings. Exactly one of `pipeline` or `app` (an app's own pipe by reference, loaded as `use()` loads it). `appId` (optional, `developerId.slug`) names the app the pipeline is run for, as on `use()`. `credentials` has one entry per node that takes a connection, bound or not for you (`CredentialBinding`); validation writes nothing and needs no project id. Pass `structureOnly: true` to skip the connection lookups (no `credentials`) while keeping static structure, wiring, config, and credential-declaration validation. A by-reference validate answers its diagnostics only: no `pipeline` or `component` (the pipe is the publisher's; its text is the app's own file, `pipe`, in the app's source). A whole pipeline without `"schema": 2` at its root is refused: the call fails with an error naming the marker to add. A single component sent alone carries no marker. |
| `terminate` | `terminate(token: string): Promise<void>` | - | Stops the pipeline for that token and frees server resources. |
| `getTaskStatus` | `getTaskStatus(token: string, options?: { timeout?: number \| false }): Promise<TASK_STATUS>` | `Promise<TASK_STATUS>` | Current task status (`completedCount`, `totalCount`, `completed`, `state`, `exitCode`, …). `awaitingRequestAfterRestart: true` only on a control a `restart()` moved off its engine, which reads stopped until its next request. Per-call `timeout` defaults to 15000 ms; pass `false` to disable. |

### Data

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `pipe` | `pipe(token: string, objinfo?: Record<string, any>, mimeType?: string, provider?: string, onSSE?, team?, params?, pipelineTraceLevel?: PipelineTraceLevel): Promise<DataPipe>` | `Promise<DataPipe>` | Creates a **streaming** data pipe: open, one or more writes, close. Default MIME: `application/octet-stream`. `token` is a control id or an address, bare or rooted. `team` is retired: pass `undefined` (any value throws). `onSSE` receives server-sent events. `params` maps public names (the pipeline's `parameters` map) to per-call values; an unknown name is refused by the server. `pipelineTraceLevel` is the trace level of the pipe's transaction: it rides the open and the engine binds the pipe at it; omitted, the control's own level applies. |
| `submit` | `submit(options?: { name?: string; pipeline?: PipelineConfig; filepath?: string; source?: string; params?: Record<string, unknown>; data?: string \| Uint8Array; objinfo?: Record<string, unknown>; mimetype?: string; onSSE?; threads?: number; args?: string[]; ttl?: number; pipelineTraceLevel?: string; appId?: string; app?: AppPipeRef }): Promise<SUBMIT_RESULT>` | `Promise<SUBMIT_RESULT>` | One request through a named or inline pipeline (`use()` plus one `send()`). Exactly one of `name`/`pipeline`/`filepath`/`app` (an app's own pipe by reference, as on `use()`). A bare name is resolved rung by rung (`@me`, your teams in team order, `@org`, `@public`): on each rung your run there answers as it is (on `@me`, a pipeline you sent included), else that rung's publication starts one, before any later rung is looked at; a name with a `:<version>` is always answered by a run of that published version, never by a pipeline you sent; a rooted one (`@<team>/...`, `=team/<tid>/...`, `@me/...`) walks only that rung and never falls through; a spec (`project_id` required) follows the rules of `use()`: your run of the pipe answers as it is for the same pipeline and is restarted in place for another (your Play run answers as it runs), and a new run starts when nothing serves you. `ttl` is ignored on a name call; `threads` and `args` are not applied on a shared engine and are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply. Data up to `SUBMIT_INLINE_MAX` goes inline; larger, or with `onSSE`, streams. `appId` names the app a spec is run for, as on `use()`; a name call ignores it and lists it in `ignored`. Returns the close body plus `token` (the control id), `address`, `resolved`, `team`, `version`, `engineKey`, `converged`, `ignored`, and `appId` for a spec run started for an app. |
| `send` | `send(token: string, data: string \| Uint8Array, objinfo?: Record<string, any>, mimetype?: string, onSSE?, team?, params?): Promise<PIPELINE_RESULT \| undefined>` | `Promise<PIPELINE_RESULT \| undefined>` | Sends data in **one shot** (open, write once, close). No MIME auto-detection — default is `application/octet-stream`. `team` is retired: pass `undefined` (any value throws). `params` maps public names (the pipeline's `parameters` map) to per-call values; an unknown name is refused by the server. |
| `sendFiles` | `sendFiles(files: Array<{ file: File; objinfo?: Record<string, any>; mimetype?: string }>, token: string, maxConcurrent?: number): Promise<UPLOAD_RESULT[]>` | `Promise<UPLOAD_RESULT[]>` | Uploads browser `File` objects through a worker pool capped at `maxConcurrent` (default **5**; must be a positive integer, else `RangeError`). Results resolve in the same order as `files`. Progress via `onEvent` as `apaevt_status_upload`. |

### Events

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `addMonitor` | `addMonitor(key: MonitorKey, types: string[]): Promise<void>` | - | Adds a reference-counted monitor subscription; events are delivered to `onEvent`. `MonitorKey` is `{ token }` or `{ projectId, source, pipeId?, teamId? }`. |
| `removeMonitor` | `removeMonitor(key: MonitorKey, types: string[]): Promise<void>` | - | Removes a monitor subscription; a type unsubscribes from the server only when its reference count reaches zero. |
| `setEvents` | `setEvents(token: string, eventTypes: string[], pipeId?: number): Promise<void>` | - | **Deprecated** — use `addMonitor`/`removeMonitor`. Subscribes the task (or optional pipe) to the given event types. |

### Services, validation, and ping

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `getServices` | `getServices(): Promise<ServicesResponse>` | `Promise<ServicesResponse>` | Lightweight **summaries** of every service, plus a deduplicated `icons` table and the server `version`. A summary carries `credentials` or `secrets` where they apply, so the list alone says which nodes need a credential, and of which type. One service's full definition comes from `getService`. |
| `getService` | `getService(service: string): Promise<ServiceDefinition>` | `Promise<ServiceDefinition>` | One service's full definition (resolved `properties` and `params` included). **Throws** on failure — it never resolves to `undefined`. |
| `ping` | `ping(token?: string): Promise<void>` | - | Liveness check; throws on failure. Optional `token` for task-scoped ping. |

### Chat

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `chat` | `chat(options: { token: string; question: Question; onSSE? }): Promise<PIPELINE_RESULT>` | `Promise<PIPELINE_RESULT>` | Sends the `Question` to the pipeline and returns the result. `onSSE` streams server-sent events (e.g. token-by-token output). See [Chat](/clients/typescript/chat). |

### Convenience

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `getConnectionInfo` | `getConnectionInfo(): { connected: boolean; transport: string; uri: string }` | object | Current connection state and URI. |
| `getApiKey` | `getApiKey(): string \| undefined` | `string \| undefined` | The API key in use (debugging only; avoid logging in production). |

### Static

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `withConnection` | `RocketRideClient.withConnection<T>(config: RocketRideClientConfig, callback: (client: RocketRideClient) => Promise<T>): Promise<T>` | `Promise<T>` | Creates a client, calls `connect()`, runs `callback(client)`, then `disconnect()` in a `finally` block. In Python, use `async with RocketRideClient(...)` instead. <!-- language-specific --> |

### Store (file access)

Paths are **relative** to the store root; a leading `/` or `\` names the same path
under the root, except for `fsRmdir`, `fsRename`, `fsGetUrl` and `fsReadMany`, which
reject it. See
[File Storage](/clients/typescript/storage) for the workflow.

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `fsOpen` | `fsOpen(path: string, mode?: 'r' \| 'w'): Promise<{ handle: string; size?: number }>` | `Promise<{ handle; size? }>` | Open a handle (`mode` default `'r'`). Read mode also returns `size`. |
| `fsRead` | `fsRead(handle: string, offset?: number, length?: number): Promise<Uint8Array>` | `Promise<Uint8Array>` | Read up to `length` bytes (default 4 MB) from `offset`. Empty array = EOF. |
| `fsWrite` | `fsWrite(handle: string, data: Uint8Array): Promise<number>` | `Promise<number>` | Write raw bytes to a write handle. Resolves to the number of bytes written. |
| `fsClose` | `fsClose(handle: string, mode: 'r' \| 'w'): Promise<void>` | `Promise<void>` | Close a handle. `mode` must match the mode passed to `fsOpen`. |
| `fsReadString` | `fsReadString(path: string): Promise<string>` | `Promise<string>` | Read an entire file as a UTF-8 string. |
| `fsWriteString` | `fsWriteString(path: string, text: string): Promise<void>` | `Promise<void>` | Write a UTF-8 string to a file (overwrites). |
| `fsReadJson` | `fsReadJson<T = any>(path: string): Promise<T>` | `Promise<T>` | Read and parse a JSON file. |
| `fsReadJsonVersioned` | `fsReadJsonVersioned<T = any>(path: string): Promise<{ value: T; version?: string \| null }>` | `Promise<{ value; version? }>` | Read and parse a JSON file with the version of exactly what was read, for a later `ifVersion`. The version is an opaque string: compare it for equality only. `version` is absent when the server predates versions. |
| `fsWriteJson` | `fsWriteJson(path: string, obj: any, options?: { ifVersion?: string \| null }): Promise<void>` | `Promise<void>` | Serialize an object to JSON and write it. With `ifVersion` the write is conditional, as for `fsWriteJsonVersioned`. |
| `fsWriteJsonVersioned` | `fsWriteJsonVersioned(path: string, obj: any, options?: { ifVersion?: string \| null }): Promise<string \| null \| undefined>` | `Promise<string \| null \| undefined>` | Write JSON and return the new version. `ifVersion`: a version string writes only while the file is still at it; `null` writes only while no file is there; left out, unconditional. A condition that does not hold throws `CommandException` with `code` `STORE_VERSION_MISMATCH`: the refused attempt wrote nothing (an earlier request whose answer was lost, or on S3 an earlier attempt of the same call, may already have stored the bytes, and another writer may since have replaced them). Condition a write on a version string only; `null` is for creating a file that must not exist yet. Returns `null` when the server has no version to tell, `undefined` when it predates versions (and then ignored `ifVersion`). |
| `fsListDir` | `fsListDir(path?: string): Promise<{ entries: Array<{ name; type: 'file' \| 'dir'; size?; modified? }>; count }>` | `Promise<{ entries; count }>` | List immediate children (default: store root). |
| `fsStat` | `fsStat(path: string): Promise<{ exists: boolean; type?: 'file' \| 'dir'; size?; modified? }>` | `Promise<{...}>` | File/dir metadata (`size`/`modified` for files only). |
| `fsMkdir` | `fsMkdir(path: string): Promise<void>` | `Promise<void>` | Create a directory. |
| `fsRmdir` | `fsRmdir(path: string, recursive?: boolean): Promise<void>` | `Promise<void>` | Remove a directory. `recursive` (default `false`) deletes contents. |
| `fsRename` | `fsRename(oldPath: string, newPath: string): Promise<void>` | `Promise<void>` | Rename or move a file/directory (copy+delete on object stores; recursive for directories). |
| `fsDelete` | `fsDelete(path: string, options?: { ifVersion?: string }): Promise<void>` | `Promise<void>` | Delete a file. With `ifVersion`, only while the file is at that version (else `STORE_VERSION_MISMATCH`: the refused attempt deleted nothing; a file that is gone is a mismatch too). On S3 the version is checked and then the file deleted, not in one atomic step: a writer that replaces the file between the two can have its file deleted. An empty `ifVersion` or `null` is refused (`Error`) before anything is sent. |
| `fsGetUrl` | `fsGetUrl(path: string, expiresIn?: number, downloadName?: string): Promise<string>` | `Promise<string>` | Time-limited HTTP(S) URL for direct browser access; inline by default, `downloadName` forces `Content-Disposition: attachment`. `expiresIn` in seconds (default 3600). |
| `fsReadMany` | `fsReadMany(paths: string[]): Promise<Array<{ path, ok, data?, error? }>>` | `Promise<Array>` | Batch-read many small files in one round trip (max 256 paths / 32 MiB total). Per-entry failures (`ok: false` + `error`), request order, `data` as `Uint8Array`. |

### Database

Raw SQL through a pipeline database node (requires `allow_execute: true` on the
node).

A `query` is a standalone tool call, committed when it succeeds. A transaction
belongs to one pipe: `transaction()` opens a pipe, sends `begin` on it, runs its
statements there and ends with `commit` or `rollback` and the pipe's close. The
server reaps a pipe that receives no call for 60 seconds and rolls its
transaction back; the SDK sends no keepalive, so keep a transaction's statements
together. After that the next statement or commit fails with `code`
`PIPE_RECLAIMED`, the transaction has ended, and `rollback()` answers `ok: true`.
The callback form rejects with that error even when `fn` caught it and resolved,
unless `fn` called `rollback()` or `close()`.
The server remembers the last 1,024 pipes it reaped: a call on one reaped before those fails as on an unknown pipe, without the code. Of the pipes one task token opened, it keeps only the last 256 whose slot went to a later request, so on a busy token a late call can lose the code sooner. After a commit that failed so, `rollback()` answers `ok: false`; after a statement that did, `rollback()` throws an error too, not always the same one (keep the statement's own error if you need it), and the transaction has then ended.
The node's insert lanes on that pipe join the open transaction and
see its uncommitted writes, each batch in a savepoint that a failed batch is
rolled back to (what that undoes is what a rollback undoes, below). Its
generated-query tools and its questions lane are refused while
the transaction is open: send the transaction's SQL with `tx.query()`, or
commit or roll back first.

| Method | Signature | Description |
| --- | --- | --- |
| `database.query` | `database.query({ token, sql, nodeId?, sessionId?, params?, rowMode? }): Promise<{ rows, affected_rows, truncated? }>` | Execute raw SQL or Cypher through the pipeline's `execute` tool function, as one committed statement. `params` is a positional array for SQL nodes, or an object keyed by placeholder name for the graph nodes (`rocketride_graph`, `graph_neo4j`, `graph_falkordb`). When `graph_falkordb` saves a write but cuts its rows, at `max_execute_rows` or at the server's `RESULTSET_SIZE`, the result also carries `truncated: true`. `rowMode: 'array'` returns positional rows (TypeScript only; the Python SDK has no `row_mode`). A non-empty `sessionId` rejects naming `transaction()`. |
| `database.transaction` | `database.transaction({ token, nodeId? }): Promise<DatabaseTransaction>`; `database.transaction({ token, nodeId? }, fn): Promise<T>` | Begin a transaction on a pipe of its own. With `fn`: commits when it resolves, rolls back when it rejects, closes the pipe either way, and returns its result. With no `nodeId` only `begin` is broadcast: the transaction's later calls go to the node that answered it (`begin`'s answer names it as `nodeId`). A server whose `begin` names no node leaves them broadcast, so pass `nodeId` when the pipeline has more than one node with an `execute` tool. |
| `DatabaseTransaction.query` | `tx.query({ sql, params?, rowMode? }): Promise<{ rows, affected_rows, truncated? }>` | Run a statement inside the transaction. A failed statement leaves it open for a rollback (or a rollback to a savepoint), except one that fails with `code` `PIPE_RECLAIMED` (the pipe was reaped idle), which ends it. |
| `DatabaseTransaction.commit` | `tx.commit(): Promise<{ ok }>` | Commit and close the pipe, whatever the commit answers. A refused commit rejects with a `PipeException` whose `code` is `TRANSACTION_NOT_COMMITTED` only when nothing was written in the transaction (a savepoint statement aside), and then nothing was committed; with `code` `PIPE_RECLAIMED` the pipe was reaped idle and the commit never ran, but on MySQL a DDL statement in the transaction had already committed the work before it. Every other failure, an answer that never came included, leaves the outcome unknown: once any statement or insert-lane batch was sent in the transaction, whatever its SQL, some of it may be in the database, so neither a transaction of plain inserts lost with its connection nor, on PostgreSQL, a commit refused after a failed statement carries the code. |
| `DatabaseTransaction.rollback` | `tx.rollback(): Promise<{ ok }>` | Roll back and close the pipe; once the transaction has ended it never rejects. `ok: true` only when it certainly ended without a commit; `ok: false` when it committed or a commit's outcome is unknown, so its work must not be repeated then. A rollback undoes only what the database itself can roll back, though it answers `ok: true`: not work a statement commits by itself (MySQL DDL, which commits the transaction's earlier work too), and not writes to a table engine without transactions (MySQL's MyISAM) or to a database without them (ClickHouse). |
| `DatabaseTransaction.close` | `tx.close(): Promise<void>` | Close the pipe; an uncommitted transaction is rolled back by the server. Never rejects. |
| `DatabaseTransaction.isOpen` | `tx.isOpen: boolean` | Whether the transaction still takes statements. |
| `database.beginTransaction` | `database.beginTransaction({ token, nodeId? })` | **Removed** (kept in the frozen contract): rejects naming `transaction()`. |
| `database.commit` | `database.commit({ token, sessionId, nodeId? })` | **Removed** (kept in the frozen contract): rejects naming `tx.commit()`. |
| `database.rollback` | `database.rollback({ token, sessionId, nodeId? })` | **Removed** (kept in the frozen contract): rejects naming `tx.rollback()`. |
| `database.dialect` | `database.dialect({ token, nodeId? }): Promise<DatabaseDialect>` | The target node's SQL dialect. |
| `database.dialectName` | `database.dialectName({ token, nodeId? }): Promise<string>` | The target node's database identifier as a plain string, including ones `DatabaseDialect` does not list (ArangoDB's `'arango'`). |
| `drizzle` | `drizzle({ client, token, nodeId?, ...DrizzleConfig }): PgDatabase` (from `rocketride/drizzle`) | Build a Drizzle ORM instance whose Postgres driver transports SQL and transactions over the pipeline. See [Drizzle over Pipelines](/clients/typescript/database-drizzle). <!-- language-specific --> |
| `database.sequelize` | `database.sequelize({ Sequelize, token, nodeId?, sequelizeOptions? }): Sequelize` | **Deprecated** — prefer `rocketride/drizzle`. Build a Sequelize v6 instance whose Postgres dialect transports SQL over the pipeline. See [Sequelize over Pipelines](/clients/typescript/database-sequelize). <!-- language-specific --> |

### Deploy (`client.deploy`)

See [Deployments](/clients/typescript/deploy) for the model.

| Method | Description |
| --- | --- |
| `deploy.add({kind?, pipeline?, data?, metadata?, comment?, deployTo?})` | The ONE rail door: deploy any kind of object as the next immutable registry version. `kind:'pipe'` (default) takes a `pipeline` dict; `kind:'app'` takes ONE `data` zip of the app's SOURCE — the server performs the build (client-produced binaries are never trusted); the zip is retained and unpacked at receipt, born deployment-state `private`. The app id must be inside your developer namespace. |
| `deploy.addApp(appRoot, { workspaceRoot?, comment?, metadata?, onProgress? }): Promise<PublishResult>` | Pack an app folder's source and deploy it as the next registry version — the one call behind the App Builder's Deploy button and CI scripts. Packs by the App Builder rules (workspace-rooted zip, `appManifest.include`, hierarchical gitignore + the hard node_modules/dist/.git baseline, symlink containment, 50MB zipped / 100MB uncompressed caps); `onProgress` receives one line per step. A path that RESOLVES outside the workspace is not packed: a file or folder resolving outside is left out and named on `onProgress` (and in `verifyApp`'s report) while the pack still succeeds, and an `appManifest.include` entry or app folder that leads outside is refused by name. Only paths the walk reaches are reported: a link inside a directory the ignore rules exclude is never visited, so it is neither packed nor named. A hard link is not a resolved path and is not detected either, so a hard link inside the workspace to a file outside it is packed. Deploying activates nothing — bind an audience with `publishApp` afterwards. |
| `deploy.addPipe(pipePath, { comment?, deployTo? }): Promise<PublishResult>` | Pack one pipeline and deploy it as the next registry version — the call behind the DEPLOY card and `rocketride deploy add <pipe>` (Node.js only). The zip carries the `.pipe` plus what its root `store` block names: the declared `readme` and `icon` and every file the README references, laid out relative to the pipe. Every pipeline carries the block when it is deployed (a version stored by an earlier release can lack it): a pipe without one is packed with the default block added (`icon` is optional). A missing or out-of-tree declared/referenced file is refused by name. A number the file writes that this client cannot read back as written is refused, naming the literal and the file: an integer beyond 2^53 - 1 (returned rounded), a literal that overflows (returned as `Infinity`, which `JSON.stringify` then writes as `null`), and a nonzero literal that underflows to zero. The zip carries the pipe's own bytes while the dict sent beside it is parsed from them, so either would have the artifact and its description disagree. Carry such a value as a string, or write one the file can keep; for a long INTEGER the Python client reads the digits exactly. Without `deployTo`, deploying activates nothing — publish a rung afterward; with it, the named team moves to the new version in the same call. |
| `deploy.createPipe(pipeId, { workspaceRoot?, name?, dir? }): Promise<CreatedPipe>` | Scaffold a new pipeline — the programmatic twin of `rocketride pipe new` (Node.js only). Writes `<dir>/<pipeId>/<pipeId>.pipe` with the default `store` block, a `README.md` stub and an empty `assets/` directory; no icon file is written. Scaffolding only — `addPipe` deploys it. |
| `deploy.createApp(slug, { template?, displayName?, developerId?, sidebar?, statusFooter?, docTabs?, install?, workspaceRoot?, serverBaseUrl?, onProgress? }): Promise<CreatedApp>` | Scaffold a new app in the workspace — the programmatic twin of the App Builder's New App wizard, rendering the identical templates (Node.js only). Writes `./apps/<slug>-ui`, vendors the connected server's shell + client packages, and runs the workspace install. The files carry the slug alone: the organization that deploys the app attaches its developer id, so the registry name becomes `<developerId>.<slug>` at deploy. `developerId` is deprecated and ignored. Scaffolding only — nothing is deployed. |
| `deploy.verifyApp(appRoot, { workspaceRoot? }): Promise<AppVerifyReport>` | The no-side-effect precheck for `addApp` — purely local, no server call: manifest shape and id grammar, declared icon/README assets, `appManifest.include` entries, and a pack dry run against the size caps. Server-side concerns (the build, store review) are out of scope. |
| `deploy.deploy(projectId, version, teamId)` | Point a team at a version — promotion and rollback alike. The reply's `unavailable` lists the version's `uses` whose connection no level of the audience provides: a warning; the publish goes ahead. |
| `deploy.list({ teamId?, page?, pageSize?, search?, filters?, sort? }?)` | Deployments visible to you, standard `{ rows, total, page, pageSize }` envelope. `teamId` restricts to one team; omitted = your member teams plus your personal space (the whole org for an org admin). |
| `deploy.get(projectId, teamId)` | One team's deployment, registry-joined. |
| `deploy.versions(projectId, params?)` | Registry versions (the version strip), newest first. |
| `deploy.history(projectId, { teamId?, page?, pageSize?, search?, filters?, sort? }?)` | The immutable audit trail, newest first, server-paged. `teamId` restricts to one team's pointer changes (org-wide publish rows always ride along). |
| `deploy.failures(projectId, { version?, page?, pageSize?, search?, filters?, sort? }?)` | Why a deployment failed (engine failed to start, stopped unexpectedly, exited with an error, a node failed to start for a request, or schedule refused), newest first, server-paged. Rows are `DeployFailure`: history rows with their record in `data`; `text` (a failed start the publishing side started, or a schedule refusal) or `startedBy` (a failed start an outside caller started). Readable by an org admin, or, for a caller with `task.monitor` on some team, by the version's publisher or by a caller with `task.monitor` on a team someone else pointed at the deployment; `history` shows the same rows without `data`. |
| `deploy.disable(projectId, teamId)` | The kill switch: nothing runs until enabled again. |
| `deploy.enable(projectId, teamId)` | Enable a disabled deployment. |
| `deploy.remove(projectId, teamId)` | Soft remove — history and artifacts survive forever. |
| `deploy.delete(projectId, version)` | Delete one deployed version's storage from the server; refused while a rung pins it, it is in review, or its build runs. The number is never reused. Returns `DeployDeleteResult`. |
| `deploy.setSchedule(projectId, sourceId, schedule, teamId, options?)` | Set (or clear with `null`) one source's cron schedule; the paused flag is untouched. |
| `deploy.pauseSchedule(projectId, sourceId, teamId)` | Pause ONE schedule — cron/ttl kept, it just stops firing. |
| `deploy.resumeSchedule(projectId, sourceId, teamId)` | Resume a paused schedule. |
| `deploy.setSourceConfig(projectId, sourceId, teamId, options?)` | Per-source execution settings for deploy runs (`traceLevel`, `debugOut`). |
| `deploy.run(projectId, sourceId, teamId)` | Start one deployed source NOW (manual trigger); returns `{ token, address, version }`. |
| `deploy.artifact(projectId, version)` | One immutable version's pipeline JSON, sha256-verified server-side. |
| `deploy.preview(schedule, count?)` | THE single cron evaluator: validity + next occurrences. |

Each version records what it uses: `Deployment.uses` and `DeployArtifact.uses`
(`ConnectionUse[]`), one entry per node that takes a connection, read by the server
when the version was created. A version whose pipeline has a node that takes a
connection and names none is refused. With `deployTo`, `PublishResult.unavailable`
lists the uses the target's levels provide no connection for. See
[Connections](/clients/typescript/credentials#what-a-version-uses).

Returns mirror the Python table: `add`/`addApp` → `PublishResult`; `createApp` →
`CreatedApp`; `verifyApp` → `AppVerifyReport`; `deploy`, `get`,
`disable`, `enable`, `remove`, `setSchedule`, `pauseSchedule`, `resumeSchedule`,
`setSourceConfig` → `Deployment`; `list`/`versions`/`history`/`failures` →
`DeployListEnvelope<T>`; `run` → `{ token, address, version }`; `artifact` →
`PipelineConfig`; `preview` → `SchedulePreview`; `delete` → `DeployDeleteResult`.

### Credentials (`client.credentials`)

See [Connections](/clients/typescript/credentials) for the model: a node names its
connection in its config (`"connection": "<name>"`), and a run finds that name as
the caller's own, else their home team's, else the workspace's. No method returns
a secret.

| Method | Description |
| --- | --- |
| `credentials.context(): Promise<ConnectionsContext>` | Who you are to the connection screens: `{ user, homeTeam, teamsAdministered, workspace, workspaceAdmin }`. |
| `credentials.types(): Promise<CredentialTypeInfo[]>` | The connection types, by label: `type`, `label`, `standardName`, `description`, `fields`, `sendingFields?`, and `scopes?` (the settings a connection may narrow). |
| `credentials.list(filter?: CredentialListFilter): Promise<CredentialRecord[]>` | Every connection you can see: your own, your home team's, those of teams you administer, the workspace's. Each row has `canEdit` and `used` (the row your own lookup of its type and name finds). |
| `credentials.get(credentialId): Promise<CredentialRecord>` | One row, plus `secretFieldsHeld` (names only). |
| `credentials.create(params: CreateCredentialParams): Promise<CredentialSummary>` | Add a connection for you, a team you administer, or the workspace: `{ type, scope, teamId?, name, fields?, secretFields, scopes? }`. |
| `credentials.update(credentialId, changes: UpdateCredentialParams): Promise<CredentialRecord>` | Rename, enable or disable, change fields, send a new key (with `destination`), or change what it allows (`scopes`, the map); `sendingTo` when it carried a key. |
| `credentials.delete(credentialId): Promise<void>` | Delete a connection; a node that names it then finds the next level's of that name. |
| `credentials.test(credentialId): Promise<CredentialTestResult>` | `{ ok, available, message?, results?, untested? }`; no type has a test today, so it answers `available: false` and sends nothing to the provider. |

### Consent (`client.consent`)

See [Connections](/clients/typescript/credentials#consent): before a run hands a
connection to an agent another organization published, or to a node that is not
a platform node, the connection's owner allows it.

| Method | Description |
| --- | --- |
| `consent.answer({ subject, uses, scope? }): Promise<ConsentAnswerResult>` | `{ grants, refused }`: allows each use you may answer for; `scope: 'publisher'` trusts the publisher (platform nodes only). |
| `consent.request({ subject, uses }): Promise<ConsentRequestResult>` | `{ requests, refused }`: waiting requests for the admins of a team's or the workspace's connection. |
| `consent.list(): Promise<ConsentListing>` | `{ grants, requests }`, each a `ConsentRecord` with an `id`. |
| `consent.revoke(id): Promise<ConsentRevokeResult>` | `{ id, revoked, ended }`: `ended` counts the live runs on the grant this server process is ending (a restart may replace one). The next start it covered asks again. |
| `consent.refuse(id): Promise<void>` | The waiting request goes. |
| `ConsentApi.answerFor(question): ConsentAnswerParams` | The `answer` arguments for a refusal's `consent` question. |

### App publish ladder

See [Deployments](/clients/typescript/deploy#app-publish-ladder) for the model.
The `deploy.`-prefixed verbs below (`add`, `addApp`, `addPipe`, `createApp`, `createPipe`, `verifyApp`)
live on `client.deploy`; the unprefixed verbs are methods on the client itself
(`client.publishApp(...)`).

| Method | Signature | Description |
| ------ | --------- | ----------- |
| `deploy.add` | `deploy.add({kind?, pipeline?, data?, metadata?, comment?, deployTo?}): Promise<PublishResult>` | The ONE rail door: deploy any kind of object as the next immutable registry version. `kind:'pipe'` (default) takes a `pipeline` dict; `kind:'app'` takes ONE `data` zip of the app's SOURCE — the server performs the build (client-produced binaries are never trusted); the zip is retained and unpacked at receipt, born deployment-state `private`. The app id must be inside your developer namespace. |
| `deploy.addApp` | `deploy.addApp(appRoot, { workspaceRoot?, comment?, metadata?, onProgress? }): Promise<PublishResult>` | Pack an app folder's source and deploy it as the next registry version — the one call behind the App Builder's Deploy button and CI scripts. Packs by the App Builder rules (workspace-rooted zip, `appManifest.include`, hierarchical gitignore + the hard node_modules/dist/.git baseline, symlink containment, 50MB zipped / 100MB uncompressed caps); `onProgress` receives one line per step. A path that RESOLVES outside the workspace is not packed: a file or folder resolving outside is left out and named on `onProgress` (and in `verifyApp`'s report) while the pack still succeeds, and an `appManifest.include` entry or app folder that leads outside is refused by name. Only paths the walk reaches are reported: a link inside a directory the ignore rules exclude is never visited, so it is neither packed nor named. A hard link is not a resolved path and is not detected either, so a hard link inside the workspace to a file outside it is packed. Deploying activates nothing — bind an audience with `publishApp` afterwards. The server refuses an `appManifest` whose entry fields (`name`, `description`, `icon`, `readme`, `categories`, `shells`, `mode`, `requiredPermissions`, `authenticated`, `public`, `configuration`) do not fit their declared types, naming each field (`appManifest.<field>: <why>`). |
| `deploy.addPipe` | `deploy.addPipe(pipePath, { comment?, deployTo? }): Promise<PublishResult>` | Pack one pipeline and deploy it as the next registry version — the call behind the DEPLOY card and `rocketride deploy add <pipe>` (Node.js only). The zip carries the `.pipe` plus what its root `store` block names: the declared `readme` and `icon` and every file the README references, laid out relative to the pipe. Every pipeline carries the block when it is deployed (a version stored by an earlier release can lack it): a pipe without one is packed with the default block added (`icon` is optional). A missing or out-of-tree declared/referenced file is refused by name. A number the file writes that this client cannot read back as written is refused, naming the literal and the file: an integer beyond 2^53 - 1 (returned rounded), a literal that overflows (returned as `Infinity`, which `JSON.stringify` then writes as `null`), and a nonzero literal that underflows to zero. The zip carries the pipe's own bytes while the dict sent beside it is parsed from them, so either would have the artifact and its description disagree. Carry such a value as a string, or write one the file can keep; for a long INTEGER the Python client reads the digits exactly. `deploy.add({ kind: 'pipe', pipeline })` stays the raw door for a pipeline dict. Without `deployTo`, deploying activates nothing — publish a rung afterward; with it, the named team moves to the new version in the same call. |
| `deploy.createPipe` | `deploy.createPipe(pipeId, { workspaceRoot?, name?, dir? }): Promise<CreatedPipe>` | Scaffold a new pipeline — the programmatic twin of `rocketride pipe new` (Node.js only). Writes `<dir>/<pipeId>/<pipeId>.pipe` with the default `store` block, a `README.md` stub and an empty `assets/` directory; no icon file is written. Scaffolding only — `addPipe` deploys it. Returns `{ folder, pipePath, files }`. |
| `deploy.createApp` | `deploy.createApp(slug, { template?, displayName?, developerId?, sidebar?, statusFooter?, docTabs?, install?, workspaceRoot?, serverBaseUrl?, onProgress? }): Promise<CreatedApp>` | Scaffold a new app in the workspace — the programmatic twin of the App Builder's New App wizard, rendering the identical templates (Node.js only). Writes `./apps/<slug>-ui`, vendors the connected server's shell + client packages, and runs the workspace install. The files carry the slug alone: the organization that deploys the app attaches its developer id, so the registry name becomes `<developerId>.<slug>` at deploy. `developerId` is deprecated and ignored. Scaffolding only — the lifecycle (`verifyApp` → `addApp` → `publishApp`) follows. |
| `deploy.verifyApp` | `deploy.verifyApp(appRoot, { workspaceRoot? }): Promise<AppVerifyReport>` | The no-side-effect precheck for `addApp` — purely local, no server call: manifest shape and id grammar, declared icon/README assets, `appManifest.include` entries, and a pack dry run against the size caps. Server-side concerns (the build, store review) are out of scope. |
| `listDeployments` | `listDeployments(appId): Promise<Array<{registryVersion, appVersion, sha256, publishedAt, author, message, state, buildStatus, buildPhase, buildEndedAt?, rungs}>>` | The version rail, newest first — the developer org sees its FULL rail (published or not), other callers only their visible versions. Each entry carries its deployment `state`, its build lifecycle (`buildStatus` — 'ok' = servable — plus the `buildPhase` it reached and `buildEndedAt`: epoch seconds, or `null` until the build ends), and the `rungs` naming the audiences bound to it. No error text rides the rail: read it with `buildLog`. |
| `submitApp` | `submitApp(appId, registryVersion): Promise<{artifact}>` | Submit a deployed version for store review — flips the deployment `private` → `submit` (it enters the admin queue). Developer-org + namespace gated. |
| `withdrawApp` | `withdrawApp(appId, registryVersion): Promise<{artifact}>` | Withdraw a pending review — the developer's own cancel: flips the deployment `submit` → `private` (leaves the admin queue, back to draft; history records `withdrawn`). Only a version in `submit` withdraws. Developer-org + namespace gated. |
| `replyApp` | `replyApp(appId, message, registryVersion?): Promise<{replied, appId}>` | Append a developer message to the app's review thread — the developer half of the reviewer conversation. Rides `deployment_history` as a `reply` row (side `'developer'`), the same stream `deploy.history()` reads. Developer-org + namespace gated. |
| `buildLog` | `buildLog(appId, registryVersion): Promise<{appId, version, log}>` | One version's durable server build log — the full phase-by-phase output the build worker stores beside the version's artifacts (no error text rides the rail rows). Long logs serve their tail; `''` = no log. Developer-org gated. |
| `publishApp` | `publishApp(appId, registryVersion, target): Promise<{publish, uses?, unavailable?}>` | Bind a deployment to `@me`, `@<team>` (by name), `=team/<tid>` (a pin's audience), or `@public`; the retired `@team/...` and `@user` are refused, naming their replacement. The binding is a pure pointer born `enabled`. `@public` requires the deployment be `ready` (approved); `@me`/`@team` accept any non-`failed` deployment. Pinning ANOTHER org's public app to `@me`/`@team` is the version selector and is allowed; publishing your own app requires the id to be in your namespace. A version whose `appManifest` entry fields do not fit their declared types is refused (`Version <n> of <appId> cannot be published: ...`, naming each field). Returns `{ publish, uses?, unavailable? }`: what the version uses, and the uses no connection provides at the audience's level or above (a warning). |
| `removeAppPublish` | `removeAppPublish(appId, target): Promise<{publish}>` | Remove an audience binding — the app stops serving to that audience and the row leaves the where-live listing. SOFT: registry versions and audit history survive; publishing to the audience again revives it. Returns the final binding row (state `removed`). |
| `disableAppPublish` | `disableAppPublish(appId, target): Promise<{publish}>` | Disable an audience binding — serving stops, but the row STAYS in the where-live listing marked `disabled` (a visible off switch), unlike `removeAppPublish`. Publishing any version to that audience re-enables it. Returns the binding row (state `disabled`). |
| `whereApp` | `whereApp(appId): Promise<Array<{rung, handle, audience, version, appVersion, state, deployedAt?}>>` | The reverse index: one row per audience serving the app — `state` is the bound DEPLOYMENT's review state. `audience` is the publish/remove target: pass it back unchanged to `publishApp`, `removeAppPublish` or `disableAppPublish`; `handle` is for display only. |
| `waitForAppBuild` | `waitForAppBuild(appId, registryVersion, { timeoutMs?, intervalMs?, onStatus? }): Promise<RailEntry>` | Wait for one version's server build — deploying returns at once with `buildStatus: 'queued'`, and publish/submit/serve gate on a finished (`ok`) build. Polls the rail; a version with no build (a pipeline) returns at once. Throws on a failed build (read it with `buildLog`) or deploy, an unknown version, or the timeout (default 10 minutes). |
| `developerStatus` | `developerStatus(options?: { timeout?: number }): Promise<{developerId, stripeAccountId, stripeAccountStatus}>` | The caller org's developer namespace — the `<developerId>` half of every app id it owns. `developerId` is `null` until an org admin registers one. Readable on both editions (OSS answers the fixed namespace its sessions carry). `options.timeout` bounds the request in ms; on expiry it rejects and a late reply is ignored. |
| `registerDeveloper` | `registerDeveloper(developerId, options?: { timeout?: number }): Promise<Record<string, unknown>>` | Claim the caller org's developer id slug (org.admin, self-service, SaaS only). `options.timeout` bounds the request in ms; a timed-out claim may still land, so re-check `developerStatus()`. |

Serving needs no verb: a version's bundle loads from the stable
`/apps/<appId>/v<N>/remoteEntry.js` URL constructed from its registry
version number, with entitlement enforced by the serve route on every
request (registry ints ONLY — semver is display).

### App marketplace + developer verbs

Two raw DAP commands carry this surface (call via
`client.call('<command>', { subcommand, ... })`):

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
| submit | `submit` · `withdraw` · `reply` | developer org + namespace | Submit a deployed version for review (flips the DEPLOYMENT `private` → `submit`), cancel a pending review, or append a developer message to the review thread (sugar over `submitApp`/`withdrawApp`/`replyApp`). |
| catalog | `list` · `get` · `list_mine` · `desktop_add` · `desktop_remove` | authenticated | Browse reachable apps, the developer's own rail view, and desktop membership; `desktop_add`/`desktop_remove` take an app id or a published agent's address (`developerId.pipeId`). |
| admin_* | `admin_queue` · `admin_approve` · `admin_reject` · `admin_reply` · `admin_reseed` | sys.admin | Store review over the DEPLOYMENTS: the queue is deployments in `submit`; `admin_approve(appId, version)` flips it `ready`, `admin_reject(appId, version)` flips it `rejected`. |
| pricing_* | `pricing_list` · `pricing_create` · `pricing_delete` | developer org (owns the app_products row) | Manage Stripe price tiers for a monetized app. |

**Review model.** The review state lives on the DEPLOYMENT (`deployment_artifacts.state`).
`@me`/`@team` bindings need no approval — they serve any non-`failed`
deployment at once. Going public is a three-step flow: `submit` (deployment →
`submit`, enters the admin queue) → `admin_approve` (→ `ready`) → `publishApp
@public` (point the public binding at the now-`ready` version). A reject flips
the deployment `rejected`; the developer fixes and deploys a NEW version. The
store serves only public bindings whose deployment is `ready`.

### Run logs (`client.log`)

See [Run Logs](/clients/typescript/logs) for the continuum model and the DVR
session.

### Additional client surface

Further public methods, present in both SDKs, in brief:

| Area | Methods |
| --- | --- |
| Generic invoke | `call(command, ...)` — any DAP command; `tool(...)` — invoke a pipeline tool function <!-- language-specific --> |
| Task helpers | `getTaskToken`, `getTaskPipeline`, `restart` |
| Pipe interfaces | `interfaces(address)` — the callable nodes of the publication that answers an address, by catalog classType, and what each source is (kind, entry, title, lanes); a pure read, no engine started |
| Identity | `getAccountInfo`, `getOrgId`; static `getServerInfo`, `normalizeUri` |
| Monitors | `clearAllMonitors`, `identify` (plus `addMonitor`/`removeMonitor` above) |
| Template storage | `saveTemplate`, `getTemplate`, `deleteTemplate`, `getAllTemplates` |
| Log storage (retired) | `saveLog`, `getLog`, `deleteLog`, `listLogs` — retired on 4.0+ because `.logs/` is system-owned (`rrext_store` rejects non-`sys.admin` calls); use [`client.log`](/clients/typescript/logs) (`rrext_log`) for run logs, or `fs*` outside `.logs/` for custom files |
| Dashboard | `getDashboard`, `listConnections`, `listTasks` |
| Profiling | `cprofileStart`, `cprofileStop`, `cprofileStatus`, `cprofileReport`, `cprofileReportTree`, `cprofileThreads` |
| Namespaces | `client.account`, `client.billing` (account and billing APIs) |

## DataPipe

Returned by `client.pipe()`. One streaming upload: **open → write (one or more) →
close**. The server assigns a `pipeId` on open; `close()` finalizes the stream and
returns the pipeline result.

| Member | Type | Description |
| --- | --- | --- |
| `isOpened` | `boolean` (getter) | Whether the pipe has been opened and not yet closed. |
| `pipeId` | `number \| undefined` (getter) | Server-assigned pipe ID; set after `open()`. |

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `open` | `open(): Promise<DataPipe>` | `Promise<DataPipe>` | Opens the pipe on the server. Must be called before `write()`. |
| `write` | `write(buffer: Uint8Array): Promise<void>` | - | Writes a chunk. Pipe must be open. |
| `writeStreamed` | `writeStreamed(buffer: Uint8Array): Promise<void>` | - | Writes one buffer as a stream of frames, acknowledged by the window instead of once per chunk (see [Streamed writes](/connect/websocket#streamed-writes-rrext_write_stream)). One call is one write to the pipeline. Only for a server that names `stream` in `serverFeatures`; `send()` checks that and uses it by itself. One write of a pipe runs at a time, so overlapping calls never mix their frames. A `close()` on a streamed write the server did not take whole fails and finishes no object. After a stream fails the SDK also asks the server to cancel the pipe's request, as a best effort: a refusal is ignored. |
| `close` | `close(): Promise<PIPELINE_RESULT \| undefined>` | `Promise<PIPELINE_RESULT \| undefined>` | Closes the pipe and returns the processing result. No-op if already closed. After an accepted `cancel()`, `close()` rejects with `PipeException` code `TASK_CANCELLED` instead of returning a result; it still releases the pipe. |
| `cancel` | `cancel(): Promise<void>` | - | Cancels the request in flight: the pending `write()` rejects with code `TASK_CANCELLED` at the next node boundary. A node mid-step finishes it first, and a cancel during the last node lets that write complete. The pipe stays open: call `close()` afterwards to release it. After an accepted cancel, `close()` finishes nothing (what the pipe still held is dropped, and no node's close-time work completes the object) and rejects with a `PipeException` whose code is `TASK_CANCELLED`. A cancel is accepted until the engine's close pass begins: while `close()` frames the end of the object and while the nodes' flush pass runs (where a text body is worked on and the nodes finish their output), it still lands. A cancel sent once the close pass has begun is refused with a `PipeException` saying it is too late, because a node may already have committed the object, and `close()` then returns the object's result as usual. Work a node finished before the cancel landed is not undone. |
| `tool` | `tool<T = any>(tool: string, nodeId = '', input: Record<string, unknown> = {}): Promise<T>` | `Promise<T>` | Invokes a pipeline tool function through the pipe. |

## Question

From `rocketride`. Build a question for `client.chat({ token, question })`.

```typescript
constructor(options?: {
  type?: QuestionType;
  filter?: DocFilter;
  expectJson?: boolean;
  cachePrefix?: boolean;
  role?: string;
})
```

`QuestionType`: `QUESTION`, `SEMANTIC`, `KEYWORD`, `GET`, `PROMPT`.

| Method | Signature | Description |
| --- | --- | --- |
| `addInstruction` | `addInstruction(title: string, instruction: string): void` | Adds an instruction for the AI (e.g. "Answer in bullet points"). |
| `addExample` | `addExample(given: string, result: string \| object \| any[]): void` | Adds an example input/output so the AI can match format. |
| `addContext` | `addContext(context: string \| object \| string[] \| object[]): void` | Adds context (e.g. "Q4 2024 data"). |
| `addHistory` | `addHistory(item: QuestionHistory): void` | Adds a history item (`{ role, content }`) for multi-turn chat. |
| `addQuestion` | `addQuestion(question: string): void` | Appends the main question text. |
| `addDocuments` | `addDocuments(documents: Doc \| Doc[]): void` | Adds documents for the AI to reference. |
| `addGoal` | `addGoal(goal: string): void` | Adds a goal statement for the AI. |
| `getPrompt` | `getPrompt(hasPreviousJsonFailed?: boolean): string` | Returns the full prompt (internal use). |
| `messages` | field, default `[]` | The conversation, as `UserMessage` / `AssistantMessage` items. Non-empty switches the question to turn mode (native tool calling). See [Chat](/clients/typescript/chat#native-tool-calling). |
| `tools` | field, default `[]` | `{ name, description?, inputSchema? }` items the model may call. Turn mode only. |
| `addMessage` | `addMessage(message: Message): void` | Appends a message, such as `answer.message`. Throws if the question uses a field turn mode rejects. |
| `addToolResult` | `addToolResult(callId: string, content: string, isError?: boolean): void` | Adds a tool result to the user message after the assistant turn that made the call. Throws for an unknown `callId` or a duplicate result for the same `callId`. |
| `checkTurn` | `checkTurn(): void` | Checks the turn-mode rules, including refusing unmatched or duplicate tool results (`fromDict` runs it); throws an `Error` naming the broken rule. |
| `cachePrefix` | field, default `false` | Set to `true` when the question will be sent again with only its context, documents, goals or questions changed (an agent loop). A provider with prompt caching (the Anthropic node, and Claude models on the Bedrock node) may then cache the unchanging start of the prompt: role, instructions, examples and history. Other providers ignore it. |

## Answer

Parses chat response content — see
[Chat](/clients/typescript/chat#parse-the-response-with-answer) for semantics.

```typescript
constructor(expectJson?: boolean)  // default false
```

| Method | Signature | Description |
| --- | --- | --- |
| `setAnswer` | `setAnswer(value: string \| object \| unknown[]): void` | Stores the response value, validating/parsing it as JSON when `expectJson` is `true`. |
| `getText` | `getText(): string` | The stored answer as plain text. |
| `getJson` | `getJson(): unknown` | The stored answer as parsed JSON; **throws** if it is not JSON-compatible. |
| `isJson` | `isJson(): boolean` | Returns the `expectJson` flag this `Answer` was constructed with (does not inspect content). |
| `Answer.parsePython` | `parsePython(value: string): string` | Static. Extracts Python code from a code block in the response. |
| `Answer.fromResult` | `fromResult(result: PIPELINE_RESULT, key?: string): Answer` | Static. Reads the answer a turn-mode `client.chat()` returned. A text entry gives a text `Answer`. Throws if `result` has no entry under `key`. |
| `message` | field | The model's turn (`AssistantMessage`). Set only in turn mode. |
| `stopReason` | field | `end_turn`, `tool_use`, `max_tokens`, `stop_sequence` or `refusal` today; the type takes any string, so a reason a newer server adds is kept as it came ([how an answer may change](/clients/typescript/chat#the-answer-entry-and-how-it-may-change)). Set on every answer with content (`end_turn` when the node set none) and on a turn. |
| `error` | field | `{ code, message, reason? }` when the call failed, on any question (the answer then has no content); `code` is `tools_unsupported`, `invalid_request` or `provider_error` today, and a code or `reason` a newer server adds is kept as it came. |
| `toolCalls` | getter | The calls in `message`, in order. Empty for a text answer. |
| `tokens` | field | Turn token usage, set by `fromResult`. |

## Types

- **DAPMessage**: `{ type, seq, command?, arguments?, body?, success?, message?, request_seq?, event?, token?, data?, trace? }`.
- **TASK_STATUS**: Task status with `completedCount`, `totalCount`, `completed`, `state`, `exitCode`, and many more fields. `awaitingRequestAfterRestart?: boolean` is `true` only on a control a restart moved off its engine, and absent otherwise.
- **TaskEvent**: the `apaevt_task` body union (`running`, `begin`, `end`, `restart`). The `end` body has an optional `reason?: string`: `'restart'` when a restart moved the control off its engine or let an engine go, otherwise the stop's reason (`'user'`, `'ttl'`, ...).
- **Exceptions**: every `DAPException` exposes `code?` and `hint?` beside `dapResult`, and for a `TASK_AUTH_REQUIRED` refusal `missing` (`MissingCredential[]`), `reason?` (`publisher_left` when no node is to blame) and `authUrl?` (the Agent Connections page); see [Error Handling](/clients/typescript/errors#connection-refusals). For a `TASK_PARAM_REJECTED` refusal, `errors` (`ParamRejection[]`, `{ name, reason }`, one per refused parameter by its public name); see [Parameter refusals](/clients/typescript/errors#parameter-refusals).
- **PIPELINE_RESULT**: `{ name, path, objectId, result_types?, [key: string]: any }`.
- **PipelineConfig**: Pipeline definition with `name`, `description`, `schema` (the format marker, `2`; a pipeline without it is refused), `version`, `components`, `source`, `project_id`.
- **UPLOAD_RESULT**: Per-file result with e.g. `action` (`'complete'` \| `'error'`), `filepath`, `error?`, `result?`, `upload_time?`.
- **SignupProperties**: Version 1 analytics context with experiment, variant, UUID assignment/exposure, message revision and a 30-minute exposure window; never an authorization claim. <!-- language-specific -->
- **normalizeSignupProperties(value, now?)**: Validates untrusted context and returns a copy or `null`; the account service validates its experiment/catalog separately. <!-- language-specific -->
- **PkceCredential**: PKCE code, verifier and redirect URI, plus optional consent-aware `signupProperties` [signup attribution](/clients/typescript/connection#optional-signup-attribution).
- **ConnectResult**: Identity payload returned by `connect()`/`login()` — user, organizations, apps, teams. `endpoints?: string[] \| null` is the API key's task-address scope (`developerId.pipelineId.source` or `developerId.pipelineId.*` patterns the key may reach); `null`/absent means an unscoped key. Not to be confused with `ServerInfoResult.endpoints`, the server's `{ api, ui }` URLs.
- **ServicesResponse**: `{ services: Record<string, ServiceSummary>, icons?, version? }` — the result of `getServices()`.
- **ServiceSummary**: A service's display fields (`title`, `protocol`, `classType`, `capabilities`, `description`, `lanes`, `input`, `invoke`, `tile`, `icon`, `documentation`, ...), plus `credentials?: ServiceCredentials` (present only on a node with a `credentials` block) or `secrets?: ServiceSecretField[]` (present only on a node with no `credentials` block whose own settings hold a secret), and `sha256?: string`: the digest of the node version the server serves this caller (a published node's publish digest; for a node the server runs from its own node sources, a digest of its full definition, which changes when the definition does). A client that keeps definitions asks `getService` again only for a node whose digest changed; a summary with no `sha256` (from a server that predates it) says nothing about change, so that node must be fetched again every time.
- **ServiceCredentials**: `{ type: string, label?: string, scopes?: Array<string \| Record<string, unknown>>, when?: Record<string, Array<string \| null>> }` — the connection type the node runs on (its resolved `credentials` block): it takes its key from a connection of that type, which its config names (`"connection": "<name>"`). `scopes` names the node's own settings a connection may narrow (`{ field: ... }` entries). `when`, when present, says when the node takes a connection: each root setting named maps to the values that make it apply (`null` is the setting absent or empty); with no `when`, it always does.
- **ServiceSecretField**: `{ path: string, title: string, required: boolean }` — one setting of the node's own config that holds a secret, by where it is written, never its value; `required` is `false` for a setting inside each row of a list.
- **ServiceDefinition**: A `ServiceSummary` plus `properties?: ServiceProperty[]` (the resolved configuration properties, every leaf with its `path`) and `params?: ServiceParamDescriptor[]` (the `param`-flagged properties, in schema order). Its `sha256` is the digest of the version this answer is, which can differ from the list's when the node was published between the two requests; it describes the answer and is not part of the definition.
- **ServiceProperty**: `{ name, path?, deprecated?, ...authored members }` — `path` is the dotted key the leaf's value is stored under (`access`, `service.customerId`); a property every branch of a selector references identically is hoisted to the parent path; absent on a grouped subsection. `deprecated: true` keeps the property working where a value is stored and stops offering it: a form hides it unless a value is stored, it is never required, and validation warns of it. A list choice carries it as a third member (`["echo", "Echo", { "deprecated": true }]`) and a selector branch as a member (`{ title?, deprecated?, properties? }`); a deprecated choice is never a default. <!-- language-specific -->
- **ServiceParamValue**: `string \| number \| boolean` — the value space of a pipeline parameter. <!-- language-specific -->
- **ServiceParamDescriptor**: `{ field, type, title, description, default, enum?, minimum?, maximum? }` — one pipeline parameter; `field` is the target leaf's `path`, and `type`/`title`/`description`/`default` are `null` when the node declares none. <!-- language-specific -->
- **PROTOCOL_CAPS**: Bit flags for `ServiceSummary.capabilities` (`GPU`, `INVOKE`, `NETWORK`, ...); `PROTOCOL_CAPS.MULTITENANT` (`1 << 17`) is retired: no node carries it and the server reads it nowhere. Engines are shared by the pipeline's shape and node versions, across callers and rungs, a pipeline you send included; the builder's Play runs get an engine of their own, and a pipeline whose entry source drives itself (a listener or poller) gets an engine per run. A pipeline with a RocketRide cloud database node takes the shared engine of its rung like any other.
- **QuestionHistory**: `{ role: string, content: string }` · **QuestionExample**: `{ given: string, result: string }` · **QuestionType**/**QuestionText**.
- **Deploy types**: `DeployArtifact`, `Deployment`, `DeploymentSchedule`, `DeployActor`, `DeployHistoryEntry`, `DeployFailure`, `DeployFailureData`, `PublishResult`, `DeployListEnvelope<T>` (the generic list/versions/history/failures envelope), `DeployListParams`, `SchedulePreview`, `AppVerifyReport`, `AppVerifyCheck` (from `rocketride`).
- **Credential types**: `ConnectionsContext`, `ConnectionsTeam`, `CredentialTypeInfo`, `CredentialSummary`, `CredentialRecord`, `CredentialScope`, `CredentialStatus`, `CredentialTestResult`, `CredentialTargetResult` (from `rocketride`); see [Connections](/clients/typescript/credentials). `CredentialTypeInfo` carries `standardName` (the type's label made a connection name, or `null`); `CredentialSummary` and `CredentialRecord` carry `canEdit` and `used`.
- **NodeConnection**: `{ id, name, level }` — the connection one node of a run uses: the start, `use()` and `submit()` results' `credentials`, by node id. Never a secret.
- **ConnectionUse**: `{ node, title, provider, type, label, name, settings, platformNode, pipe? }` — one node of a version's pipelines that takes a connection, as the server recorded it when the version was created. Answered as `uses` on `Deployment`, `DeployArtifact`, `AppManifestEntry` and the `listDeployments` entries, and as `unavailable` (the uses no connection provides at the publication's level or above) on `Deployment`, `PublishResult` and the `publishApp` reply. A version with no `uses` records nothing: read it as "not recorded".
- **Validation types**: `CredentialBinding` (one entry of `ValidationResult.credentials`: `{ node, type, label, name, status, reason?, message?, level?, connection?, missing? }`, `status` `bound`, `unbound`, `insufficient` or `unchecked`), `CredentialBindingReason`, and `MissingCredential` (one entry of a refusal's `missing`).
- **Credential parameter types**: `CreateCredentialParams`, `UpdateCredentialParams`, `CredentialListFilter`: the argument objects of `credentials.create`, `credentials.update` and `credentials.list` (from `rocketride`; Python takes the same values as keyword arguments). <!-- language-specific -->
- **CreatedApp**: `deploy.createApp`'s result — `{ appId, folder, files, vendored, installed }` (from `rocketride`; Python's `create_app` returns the same keys as a plain dict). <!-- language-specific -->
- **CreatedPipe**: `deploy.createPipe`'s result — `{ folder, pipePath, files }` (from `rocketride`; Python's `create_pipe` returns the same keys as a plain dict). <!-- language-specific -->
- **PipeStoreBlock**, **BillingPlan**, **STORE_KEYS**, **STORE_MODES**: the pipeline `store` listing block and its plan shape, with the pure rules `defaultStoreBlock()`, `validateStoreBlock(store)`, `scanReadmeReferences(markdown)` and `pipeStoreFiles(store, readmeText, readmePath)` (from `rocketride`; browser-safe). <!-- language-specific -->
- **Drizzle types** (from `rocketride/drizzle`): `DrizzleOverPipesOptions`, `RocketRideDrizzle<TSchema>`; transport interface `DrizzleDatabaseLike` and the transaction handle `DatabaseTransaction` from `rocketride` (see [Drizzle over Pipelines](/clients/typescript/database-drizzle)). <!-- language-specific -->
- **Sequelize types** (deprecated): `CreateSequelizeOptions`, `SequelizeConstructor` (see [Sequelize over Pipelines](/clients/typescript/database-sequelize)). <!-- language-specific -->

## Advanced: low-level DAP

For commands not covered by the typed surface. TypeScript composes
`buildRequest()` + `request()` (the one-step `dap_request` shorthand is
Python-only).

| Method | Signature | Returns | Description |
| --- | --- | --- | --- |
| `buildRequest` | `buildRequest(command: string, options?: { token?: string; arguments?: Record<string, unknown>; data?: Uint8Array \| string }): DAPMessage` | `DAPMessage` | Builds a DAP request message with the next sequence number. |
| `request` | `request(request: DAPMessage, timeout?: number): Promise<DAPMessage>` | `Promise<DAPMessage>` | Sends the request and returns the response. `timeout` (ms) overrides the config default for this call. Check `didFail(response)` before using `response.body`. |
| `didFail` | `didFail(request: DAPMessage): boolean` | `boolean` | `true` when the passed response indicated failure (`success === false`). |

```typescript
const req = client.buildRequest('rrext_monitor', { token, arguments: { types: ['summary'] } });
const res = await client.request(req, 5000);
if (client.didFail(res)) throw new Error(res.message);
```
