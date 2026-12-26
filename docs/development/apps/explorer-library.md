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
whose records are plain: Vector Explorer (`apps/vector-ui`) keeps its list in
the shared store. Everything is a factory: an app passes its own names and creates **one
instance per realm at module scope**, so the in-shell sidebar and frame share
it. Apps import from the barrel, `shared/explorer`.

## Endpoint and session

| Export | What it is |
|---|---|
| `ExplorerEndpoint` | One node of a pipe: `key` (`${address}:${nodeId}`), `address`, `pipelineName`, `nodeId`, `nodeName`, optional `provider`. |
| `endpointFromChoice` | The endpoint of a `PipePicker` choice. |
| `createExplorerSession(client, endpoint, options)` | `invoke(tool, input, { idempotent? })`: one tool borrow on the endpoint's address. `client` is the `tool`, `interfaces` and `pipe` slice of `RocketRideClient`. |
| `LANES` | The lane names an explorer looks for in the `sources` of `interfaces()`: `anyFile`, `storeAdd`, `storeSearch`. |

Session options: `addressFor(key)` returns the address an endpoint answers on
now (a revived direct connection gets a new control id); `reviveFor(key)`
returns the revival, if any; `idempotentTools` lists the tools that may be
retried once after a revival. A call that is not idempotent is re-sent in
one case only: it was refused with `TASK_NOT_REGISTERED` (its run was gone
before it reached the node), so it never ran. A call that is not idempotent
and is refused with `TASK_STOPPED` revives the endpoint for the next call and
is not sent again; an idempotent one is retried.
SQL passes its resolver's `directAddressFor` and `revivalFor`, with
`get_schema`, `refresh_schema` and `dialect`; `execute` opts in per statement.

## Saved connections

`createSavedConnectionsStore({ storePath, logPrefix, log, accept })`
keeps the user's list in one server-store file per app. Records extend `SavedConnectionBase`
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
- `remove` returns the same kind of promise, but is never queued for a load: it
  rejects and removes nothing where no writer is installed (a document realm,
  during a load, or after one failed). `ready` alone does not prove a writer,
  since `apply` sets it too. Offer a delete only in the owner realm while
  `ready`, and show a rejection.
- Changes are written one at a time, and each joins the list once its write
  landed. After a failed write the list is what the file has, and no later
  write carries the failed change. A change still waiting its turn when the
  list is reloaded or closed rejects.
- Document realms call `apply(list)` with the controller's published list: a
  read-only replica. An identical list is ignored, which stops the
  publish/apply loop when both realms share the store.
- `reset()` is skipped while any listener remains.
- `accept(record)` drops stored records the app can no longer use.

## Bridge, ops and navigation

`createExplorerBridge({ store, active, serveOps, sendSave })` returns:

- `createSidebarBridge(ctx)`: the controller. Call its `dispose()` when the
  sidebar unmounts: until then it listens to the store, so `reset()` is
  skipped. It publishes the retained `connections` state once the list is
  ready and on every change, follows `active` and `openError`, and serves the
  app's ops (saves among them). Open failures reach `subscribeError` as an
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
text, 1 KiB error) and `MAX_HISTORY_BAG_CHARS` (256 KiB).

- It writes only while a `HistoryPrefsBridge` is mounted (the shell files a
  write under the app active at write time); the last detach drops a pending
  write.
- Writes batch for 300 ms, except the recording switch, which writes through.
- Runs that finish before the switch is read wait until hydrate.
- Before each write, `history/trim.ts` collapses repeats, bounds text and
  errors, caps the count (pins go last) and keeps the bag within budget.

Runs reach the store through a bus from `createRunEvents()`: the runner calls
`emitRun(endpointKey, entry)` and never knows whether history is on.

## Announcer

`announce(text)` speaks a short outcome politely; repeating a sentence still
re-announces it. Mount `LiveRegion` once per app. Errors belong in the
shell's `Banner`, which announces assertively.

`StatementStrip({ runs, selected, onSelect, formatLabel })` draws one button per statement of a multi-statement run (`index`, `outcome`, optional `startLine`/`endLine`); SQL passes `formatRunLabel`.

## Sending files

`explorer/pipe/send.ts` sends a file to a pipeline's source:
`sendFile(client, address, file, params, callbacks, signal?)` streams it over
one pipe, reports the bytes sent and stops when `signal` is aborted, and `runLimited(items, limit, task)` runs several
at once. The Playground and Vector Explorer use both. It is not in the barrel: import it by its
path, `shared/explorer/pipe/send`.

## Tests

The suites sit next to their source and run under `./builder shared:test`,
which first typechecks them with `apps/shared/tsconfig.test.json` (the
package's own `tsconfig.json` excludes test files).
The shared test stub (`apps/shared/scripts/stub-shell.cjs`) serves the
shell's identity `typedToolChannel`, its op client and server, and a
`ConnectionManager` with no client, so the bridge and ops run in node.
