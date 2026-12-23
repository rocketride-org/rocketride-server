# Explorer Library (`shared/explorer`)

`apps/shared/src/explorer` holds the layers a database explorer needs beside
its own views: how it calls a node, where its saved connections live, how its
sidebar and its document frames talk, what history it keeps, and how it
speaks to a screen reader. SQL Explorer (`apps/sql-ui`) is the first user of
the session, the docKey routing, the active-key store, the history store,
the announcer and the statement strip. Its saved-database list, bridge and
ops are its own (`apps/sql-ui/src/connect/savedDatabases.ts`, `sqlBridge.ts`,
`ops/`): its records name a keyring connection, records in an older shape are
kept apart, and a refused open carries what the frame acts on, none of which
the shared store, bridge and ops below model. Those three serve explorers
whose records are plain: Graph Explorer (`apps/graph-ui`) uses all of them.
Everything is a factory: an app passes its own names and creates **one
instance per realm at module scope**, so the in-shell sidebar and frame share
it. Apps import from the barrel, `shared/explorer`.

## Endpoint and session

| Export | What it is |
|---|---|
| `ExplorerEndpoint` | One node of a pipe: `key` (`${address}:${nodeId}`), `address`, `pipelineName`, `nodeId`, `nodeName`, optional `provider`. |
| `ExplorerClient` | `Pick<RocketRideClient, 'tool' \| 'interfaces'>`, the client slice an explorer calls. |
| `endpointKey`, `endpointFromChoice` | Build the key, or the endpoint of a `PipePicker` choice. |
| `createExplorerSession(client, endpoint, options)` | `invoke(tool, input, { idempotent? })`: one tool borrow on the endpoint's address. |

Session options: `addressFor(key)` returns the address an endpoint answers on
now (a revived direct connection gets a new control id); `reviveFor(key)`
returns the revival, if any; `idempotentTools` lists the tools that may be
retried once after a revival. A call that is not idempotent is re-sent in
one case only: it was refused with `TASK_NOT_REGISTERED` (its run was gone
before it reached the node), so it never ran. A call refused with
`TASK_STOPPED` revives the endpoint for the next call and is not sent again.
SQL passes its resolver's `directAddressFor` and `revivalFor`, with
`get_schema`, `refresh_schema` and `dialect`; `execute` opts in per statement.

## Saved connections

`createSavedConnectionsStore({ storePath, logPrefix, log, accept })`
keeps the user's list in one server-store file per app (Graph:
`.workspace/rocketride.graph.json`). Records extend `SavedConnectionBase`
(`id`, `name`).

- Only the **owner realm** (the one rendering the sidebar list) calls
  `load(client)`, which installs the writer. A failed read other than "file
  not found" installs none, so nothing can overwrite the file with an empty
  list; the newest of overlapping loads wins.
- `upsert` before the first load or during any load is queued and applied once
  it lands. After a failed load it rejects at once, until the next load starts.
- `upsert` returns a promise that resolves once the store write landed. It
  rejects when the write or the load failed, or when `reset()` closes the list
  before a queued save was written. A caller that needs nothing durable may
  ignore it.
- `remove` works only in the owner realm while the status is `ready`. During a
  load, or after one failed, it removes nothing and only reports through `log`
  (as a failed read or write also does), so offer a delete only when the list
  is ready.
- Document realms call `apply(list)` with the controller's published list: a
  read-only replica. An identical list is ignored, which stops the
  publish/apply loop when both realms share the store.
- `reset()` is skipped while any listener remains.
- `accept(record)` drops stored records the app can no longer use.

## Bridge, ops and navigation

`createExplorerBridge({ store, active, serveOps, sendSave })` returns:

- `createSidebarBridge(ctx)`: the controller. It publishes the retained
  `connections` state once the list is ready and on every change, follows
  `active` and `openError`, and serves the app's ops (saves among them).
  Open failures reach `subscribeError` as an
  `ExplorerOpenFailure` with `connId: null` and `chooseConnections: false`;
  in the shell the frame handles an authorization refusal itself.
- `attachDocumentHost(ctx)`: the frame side, ref-counted per realm. It applies
  `connections` as the replica and sends `active` on change and whenever the
  document becomes visible again.
- `sendConnectionSave(ctx, conn)`: an editor document's save, sent through
  the app's `sendSave` (its save op). It resolves once the controller's
  store write landed and rejects when it failed, so the editor closes only
  on a save that landed.
- `createLocalSidebarBridge({ open, openEditor })` for the full app, where
  sidebar and frame share a document. Its open failures carry the
  connection's `connId`, and `chooseConnections` is true when the run was
  refused with `TASK_AUTH_REQUIRED`.

The protocol maps are `ExplorerStateMap<C>` and `ExplorerEventMap<C>`.
Endpoint lifecycle stays in the controller realm because direct-mode temp
pipelines are refcounted, and saves commit there because that realm owns
the list: `serveEndpointOps(channel, names, { get, resolve, release, save })`
and `createEndpointOpsClient(channel, names)` take the app's op names
(`<tool>.resolveEndpoint`, `<tool>.releaseEndpoint`, `<tool>.saveConnection`). A
resolve refused by the server answers as a value
(`EndpointResolveReply`), and the client throws it again with the server's
`code`, since only an error's message would cross the channel. `needRealmClient()`
returns the realm's connected client or throws `Not connected to a server.`
Statement traffic never goes through the controller.

`createActiveKeyStore()` holds which endpoint's document has focus.
`activeEndpointKey(state, readKey)` derives that key from a Documents
store's state: the active group's active editor, read with the app's URI
reader (SQL: `endpointKeyFromAnyUri` in `apps/sql-ui/src/docs.ts`), or null.
`editorDocKey` and `parseEditorDocKey` handle the `edit:<id>` / `edit:*new*`
docKey family.

`routeDocKey(docKey, { parseEditor, parseNode })` routes a dev-tool frame's
docKey to an `ExplorerDocRoute`: no key is `landing`; an editor key is
`editor`; a key the node parser reads with a node is `node`; any other key,
a bare address included, is `connection` (a saved record's id). SQL
passes `parseEditorDocKey` and the pipe tools' `parseToolDocKey`
(`<address>/<nodeId>`), as `routeSqlDocKey` and `activeSqlEndpointKey` in
`apps/sql-ui/src/docs.ts`.

## History

`createHistoryStore({ historyKey, recordingKey, textField, readEntry, limits,
maxBagChars, subscribeRuns })` keeps per-connection run history in workspace
prefs. SQL passes `sql.history`, `sql.historyRecording`, the `sql` field,
`historyEntryReader('sql')`, `DEFAULT_HISTORY_LIMITS` (100 entries, 8 KiB
text, 1 KiB error) and `MAX_HISTORY_BAG_CHARS` (256 KiB). Graph passes
`graph.history`, `graph.historyRecording`, the `cypher` field and the same
bounds, and records from the shared runner's `record` hook
(`apps/graph-ui/src/userData/history.ts`).

- It writes only while a `HistoryPrefsBridge` is mounted (the shell files a
  write under the app active at write time); the last detach drops a pending
  write.
- Writes batch for 300 ms, except the recording switch, which writes through.
- Runs that finish before the switch is read wait until hydrate.
- When two realms write one key (a dev-tool frame and the full app), each
  write re-reads the stored bag and keeps the entries the other realm added
  or removed since this store last read or wrote it, including across a
  detach. Only a realm that flipped a switch writes the switch map.
- When the connection moves to another server or user, the store drops
  everything it holds for the earlier one (entries, the batch not yet
  written, held runs, recording switches) when it next notices: on a
  connection status, a new bag, a run, a write or a switch flip. A run started
  before that is not recorded when it ends. The same user at the same server
  keeps what was waiting; at another address (a local engine restarted on
  another port) it is dropped, as the shell's workspace store does.
- The new owner's runs wait for the next bag the bridge is given, then are
  listed and written with its entries. Under the shell
  (`useOptionalWorkspace()` is there) the bridge detaches while the workspace
  is read again, so that bag is the new file's. In a VS Code frame it stays
  attached: the earlier entries stay listed after the sign-in until the frame
  hears the connection status, or a new bag if that comes first.
- Limit, in a frame: the bag is empty while the new file is being read, and
  the store cannot tell that from a user with no history. If any pref is
  written in the frame, or a bridge is mounted, during the read, the store
  takes the empty bag as the new owner's, and any history write of theirs
  before the file lands replaces what is saved there: a run replaces the
  history, a recording-switch flip replaces the history and the switches.
  With no such write the file is left alone and its entries are listed when
  it lands.
- Before each write, `history/trim.ts` collapses repeats, bounds text and
  errors, caps the count (pins go last) and keeps the bag within budget.

Runs reach the store through a bus from `createRunEvents()`: an app's runner
(SQL's own, or the shared runner's `record` hook) calls
`emitRun(endpointKey, entry)` and never knows whether history is on.

## Saved queries and Ask

`createSavedQueriesStore({ prefKey, textField, noun, comment, sizeAcross })`
keeps named query text per connection in workspace prefs. SQL passes
`sql.savedQueries`, the `sql` field, `statement`, `--` and `'all'`; Graph
passes `graph.savedQueries`, `cypher`, `query`, `//` and `'connection'`
(`apps/*/src/{sql,userData}/savedQueries.ts`).

- Each edit re-reads the key, applies one change and writes it, then reads
  it back: a write dropped where no prefs provider is mounted is refused
  with "Not saved: preferences are not available here."
- Bounds: 50 shown per connection, 16,384 characters of text, 120 of name,
  256 KB. `'connection'` counts the size of what this connection's drawer
  shows; `'all'` counts the whole key. Only a change that grows the counted
  size is refused, so a full list can still be tidied.
- Reads apply the same bounds; entries this build cannot read are kept.

`SavedQueriesPanel` is the drawer over a store (`store`, `endpoint`,
`editorText`, `onOpen`, `persistKey`, `privacyNotice`); the view decides
whether opening one over unrun text asks first. `AskBar` takes
`ask(question, current)`: the app calls its node and hands usable text on
itself while `current()` holds, and returns any other reply
(`refused`, `answer`, `failed`) for the bar to show with `wording`'s label.
`refusal` disables the bar with its reason; a change of `scope`, or unmount
when a `scope` is given, drops a pending answer.

## Announcer

`announce(text)` speaks a short outcome politely; repeating a sentence still
re-announces it. Mount `LiveRegion` once per app. Errors belong in the
shell's `Banner`, which announces assertively.

`StatementStrip({ runs, selected, onSelect, formatLabel })` draws one button per statement of a multi-statement run (`index`, `outcome`, optional `startLine`/`endLine`); SQL passes `formatRunLabel`.

## Statement runner

`runner/` runs an editor's statements against a node. The rules live in
`runStatementBatch(targets, hooks, view, ticket)`, which imports no React:

- statements are sent one at a time, in order, and the first failure ends
  the batch: the rest are `skipped`, never rolled back;
- every batch holds a ticket (`createRunTickets()`, on the latest gate in
  `apps/shared/src/utils/latestGate.ts`, one per runner). Once a newer batch
  takes a ticket, or Stop waiting, `dropRun` or an unmount makes the tickets stale,
  nothing more is sent, and a late answer or late failure is dropped: never
  shown, never recorded;
- each finished statement reaches the `record` hook once.

The app's hooks are `initRun(target, index)` (its run type extends
`IStatementRunBase` with its text and result fields), `execute(run,
ticket)` (throw for any failure, including one found in the answer),
`settle(run, result, ms)`, `describeFailure(message, error)` (the banner's
`headline` and `verbatim` text), and optional `record`, `onFailure` and
`now`. `abandonRuns` marks the statement in flight `abandoned` (it may still
be running on the node) and the unsent ones `skipped`.

`useStatementRunner(config)` binds a batch to React state. Beside the hooks
it takes `canRun`, `supersede`, `onStart`, `onFinished` and `onStopped`, and
returns `runs`, `running`, `inFlight`, `selectedRun`/`setSelectedRun` (the
statement whose result is shown), `failure`, `abandonNotice`,
`runTargets(targets)`, `stopWaiting()` and `dropRun(notice)`. A run started
while a batch runs is ignored, unless `supersede` is set: then the batch in
progress is dropped (its statement in flight marked `abandoned`) and the
new run starts. Set it only for statements that cannot write, since the
replaced one may still finish on the node. Stop waiting is offered while a
statement is in flight; it does not cancel the statement, and its answer is
dropped. `dropRun(notice)` drops the batch the same way for a reason that is
not the user's (Graph calls it when its session changes) and shows
`notice` in place of the Stop waiting sentence. `attachRunnerLifetime`
is the mount effect: it sets the mounted flag on every setup (StrictMode)
and makes the tickets stale on unmount, and a closed document records
nothing. Graph Explorer is the first caller; SQL Explorer keeps its own
runner for now.

## Errors

`errors.ts` gives every failed tool call one kind and one sentence.
`describeError(thrown)` returns `{ kind, sentence, message, code? }`: the
message verbatim, the server's `code` copied from the thrown value (never
parsed from its text), and the kind and sentence below. An app that finds a
failure in an answer throws `ExplorerToolError({ kind, tool, message,
code? })`, which keeps its kind. `isStaleError` tells a dropped-result
marker.

| Kind | When | Sentence |
|---|---|---|
| `raised` | The call threw: a database error, a refusal, a bad argument; any code not listed below | The server refused the call. |
| `invalid` | The answer was `{valid: false}` with an `error`, or with neither an `error` nor an `answer` | The node refused the query. |
| `store` | `{success: false, error}` (store and vector tools) | The store reported a failure. |
| `error-envelope` | `{error, columns: [], rows: []}` (FalkorDB's legacy `query`) | The node answered with an error. |
| `malformed` | The answer is not the shape the tool documents | The node sent an answer this tool cannot read. |
| `timeout` | No answer came back: the request timed out, or the connection was lost or never made. The SDK rejects these with a bare `Error` (no subclass, no `code`) whose message is one of its transport messages (`Request timed out after`, `Connection lost`, `Server is not connected` ...); any other bare `Error` is `raised` | The server did not answer: the connection failed or the wait ran out. |
| `upgrade` | The server or node does not offer the call | The server does not offer this call; it needs an upgrade. |
| `unavailable` | No running task answers for the endpoint | The pipeline is not running, so the node cannot answer. |
| `stale` | The answer belongs to a superseded request | A newer request replaced this one. |

Codes: `TASK_NOT_REGISTERED`, `TASK_COMPLETED`, `TASK_STOPPED`,
`TASK_ENGINE_UNAVAILABLE` and `TASK_ENGINE_START_FAILED` are `unavailable`;
`TASK_VERSION_MISMATCH` is `upgrade`; every other `TaskError` and
`CommandException` code is `raised`. The engine's refusal of a tool the
node does not have (`No handler found for tool "…"`, `data_conn.py`) has no
code, so its message makes it `upgrade`. `TRANSACTION_NOT_COMMITTED` is
`raised` with its own sentence, "Nothing was saved: the transaction was not
committed."
Any other thrown value without a code (an SDK exception, a `TypeError`, a
string) is `raised`.

`checkValidFlag(value, tool)` is the `valid` check of `get_data`,
`get_query` and `read_query`: it returns the `invalid` (or, for a value
that is not an object, `malformed`) error to throw, or null.
`{valid: false, answer}` with no error is a prose answer and passes.

## Execute gate

`executeGate.ts` keeps, per endpoint key and module-level, whether a node has
refused `execute`. Neither the database nor the graph base reports
`allow_execute` up front, so `learnExecuteOff(key, message, reason?)` learns
it from a failure that `isExecuteRefusal(message)` matches (the refusal of
`db_instance_base.py`, `graph_instance_base.py` and db_hotdata, matched only
where the message starts), keeps the
first `reason` (by default the message itself) and returns whether it
matched. `useExecuteGate(key)` reads `{ off, reason }`,
`gatedControl(gate, otherwise)` gives a shell Button its `disabled` and
`disabledReason`, and `clearExecuteOff(key)` is the app's Try again. SQL
Explorer passes its fixed sentence as the reason; Graph Explorer's write
console shows the node's. The gate is the app's memory of a refusal, not a
permission check.

## Row inspector

`RowInspector({ open, title, fields, json, note, onClose })` shows one
result row in full in a modal DetailPanel (a record is modal): one section
per field, in order, so a repeated column name shows twice, each value with
a Copy button, and a footer with Copy row as JSON and Close. The app passes
the JSON and the note, since only it knows what its values lose in transit.
Copy outcomes are announced. sql-ui keeps its own `CellInspector`.

## Tests

The suites sit next to their source and run under `./builder shared:test`,
which first typechecks them with `apps/shared/tsconfig.test.json` (the
package's own `tsconfig.json` excludes test files).
The shared test stub (`apps/shared/scripts/stub-shell.cjs`) serves the
shell's identity `typedToolChannel`, its op client and server, and a
`ConnectionManager` with no client by default, so the bridge and ops run in
node. It
draws `DetailPanel`, `Section` and `LabelValue` in place, so
`RowInspector.test.tsx` renders the drawer with `renderToStaticMarkup`.
The runner is tested in `runner/batch.test.ts` with a fake session whose
answers the test releases: the batch rules at `runStatementBatch`,
`attachRunnerLifetime` by hand, and the hook's `supersede` and `dropRun`
through a runner taken from one static render (its actions work on refs).
